# Copyright (c) 2015-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2015-2026 Alberto Gacías <alberto@migasfree.org>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import logging
import os
import ssl
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import urljoin

import redis
import requests
from celery import Celery, shared_task
from django.db import connection
from django.db.models import OuterRef, Subquery

from ..client.models import Notification
from ..utils import get_setting, is_safe_url, normalize_line_breaks
from .decorators import unique_task
from .models import Deployment, ScheduleDelay

logger = logging.getLogger('celery')

CELERY_BROKER_URL = get_setting('CELERY_BROKER_URL')

app = Celery('migasfree', broker=CELERY_BROKER_URL, backend=CELERY_BROKER_URL, fixups=[])


@app.task(bind=True, time_limit=3600)
@unique_task(app)
def migrate_db(self):
    # Please, don't move this import from here
    from django.core.management import call_command

    call_command('migrate', interactive=False)


@shared_task(time_limit=300)
def update_deployment_start_date():
    """
    Daily task that updates the start date of deployments
    that have auto_restart=True and have completed deployment.
    """
    newest_delay_qs = ScheduleDelay.objects.filter(schedule=OuterRef('schedule')).order_by('-delay')

    deployments = (
        Deployment.objects.filter(auto_restart=True, schedule__isnull=False)
        .annotate(
            last_delay_days=Subquery(newest_delay_qs.values('delay')[:1]),
            last_duration_days=Subquery(newest_delay_qs.values('duration')[:1]),
        )
        .filter(last_delay_days__isnull=False)
    )

    today = datetime.today().date()

    for deployment in deployments:
        start_date = deployment.start_date
        last_delay_date = start_date + timedelta(days=deployment.last_delay_days)
        last_duration_date = last_delay_date + timedelta(days=deployment.last_duration_days)

        if today >= last_duration_date:
            new_start_date = last_duration_date + timedelta(days=1)
            deployment.start_date = new_start_date
            deployment.save()
            logger.info('Updated the start date of deployment %s to %s', deployment.name, new_start_date)


@shared_task(time_limit=3600, soft_time_limit=3540)
def remove_orphan_files_from_external_deployments():
    deployments = Deployment.objects.filter(source=Deployment.SOURCE_EXTERNAL, frozen=False)
    for deploy in deployments:
        path = deploy.path()
        if not os.path.isdir(path):
            continue

        for root, _, files in os.walk(path):
            for _file in files:
                file_path = os.path.join(root, _file)
                relative_path = file_path.split(f'{deploy.slug}/', 1)[1]
                url = urljoin(f'{deploy.base_url}/', relative_path)
                if not is_safe_url(url):
                    logger.warning('Skipping unsafe URL: %s', url)
                    continue

                try:
                    with urllib.request.urlopen(
                        urllib.request.Request(url, method='HEAD'),
                        context=ssl.create_default_context(),
                        timeout=30,
                    ) as response:
                        headers = response.getheaders()

                        if response.status == requests.codes.not_found:
                            logger.warning('File %s not found at server. Removed.', file_path)
                            os.remove(file_path)
                            continue

                        file_size = os.path.getsize(file_path)

                        content_length = None
                        for header in headers:
                            if header[0].lower() == 'content-length':
                                content_length = int(header[1])
                                break

                        if content_length is not None and file_size != content_length:
                            logger.warning(
                                'File size %s (%d) does not match the size on the server (%d). Removed.',
                                file_path,
                                file_size,
                                content_length,
                            )
                            os.remove(file_path)

                except urllib.error.HTTPError as e:
                    logger.error('HTTP error accessing %s: %d %s', url, e.code, e.reason)
                    if e.code == requests.codes.not_found:
                        logger.warning('File %s not found at server. Removed.', file_path)
                        os.remove(file_path)
                except ConnectionResetError as e:
                    logger.error('Connection reset accessing %s: %s', url, e)
                except urllib.error.URLError as e:
                    if str(requests.codes.not_found) in str(e.reason):
                        logger.warning('File %s not found at server. Removed.', file_path)
                        os.remove(file_path)
                    else:
                        logger.error('Error accessing %s: %s', url, e)


@shared_task(time_limit=180)
def process_notification_queue():
    con = redis.from_url(CELERY_BROKER_URL)
    messages = []
    while True:
        msg = con.rpop('migasfree:notifications:queue')
        if not msg:
            break
        messages.append(msg.decode('utf-8'))
    con.close()

    if messages:
        # We must normalize like save() method in Notification model
        Notification.objects.bulk_create([Notification(message=normalize_line_breaks(msg)) for msg in messages])
        logger.info('Processed %d notifications from Redis queue', len(messages))


@shared_task(time_limit=600, soft_time_limit=540)
def purge_orphan_attributes():
    """
    Weekly task that removes dynamic client attributes (p.sort = 'client')
    not associated with any computer and not referenced by any configuration
    entity (deployments, scopes, domains, attribute sets, schedule delays,
    singularities, fault definitions, policies, applications, or devices).

    Attributes belonging to 'basic' properties (SET, CID, PLT, IP, PRJ, USR)
    and 'server' properties (tags manually created in the server) are strictly
    excluded to guarantee that administrative tags and framework invariants
    are never deleted.
    """
    # All M2M tables and their corresponding FK column to core_attribute
    m2m_tables = [
        ('client_computer_sync_attributes', 'attribute_id'),
        ('client_computer_tags', 'serverattribute_id'),
        ('core_deployment_included_attributes', 'attribute_id'),
        ('core_deployment_excluded_attributes', 'attribute_id'),
        ('core_scope_included_attributes', 'attribute_id'),
        ('core_scope_excluded_attributes', 'attribute_id'),
        ('core_domain_included_attributes', 'attribute_id'),
        ('core_domain_excluded_attributes', 'attribute_id'),
        ('core_attributeset_included_attributes', 'attribute_id'),
        ('core_attributeset_excluded_attributes', 'attribute_id'),
        ('core_scheduledelay_attributes', 'attribute_id'),
        ('core_singularity_included_attributes', 'attribute_id'),
        ('core_singularity_excluded_attributes', 'attribute_id'),
        ('client_faultdefinition_included_attributes', 'attribute_id'),
        ('client_faultdefinition_excluded_attributes', 'attribute_id'),
        ('app_catalog_policy_included_attributes', 'attribute_id'),
        ('app_catalog_policy_excluded_attributes', 'attribute_id'),
        ('app_catalog_policygroup_included_attributes', 'attribute_id'),
        ('app_catalog_policygroup_excluded_attributes', 'attribute_id'),
        ('app_catalog_application_available_for_attributes', 'attribute_id'),
        ('device_device_available_for_attributes', 'attribute_id'),
        ('device_logical_attributes', 'attribute_id'),
    ]

    not_exists_clauses = ' AND '.join(
        f'NOT EXISTS (SELECT 1 FROM {table} WHERE {table}.{col} = a.id)'
        for table, col in m2m_tables
    )

    # Skip 'basic' and 'server' (tags) properties — only clean up dynamic
    # client attributes ('client' sort) collected during computer syncs.
    sql = f"""
        DELETE FROM core_attribute
        WHERE id IN (
            SELECT a.id
            FROM core_attribute a
            JOIN core_property p ON a.property_att_id = p.id
            WHERE p.sort = 'client'
              AND {not_exists_clauses}
        )
    """

    with connection.cursor() as cursor:
        cursor.execute(sql)
        deleted_count = cursor.rowcount

    if deleted_count > 0:
        msg = f'Purged {deleted_count} orphan attributes (no computers, no cross-references).'
        logger.info(msg)
        Notification.objects.create(msg)
    else:
        logger.info('No orphan attributes found to purge.')

    return deleted_count
