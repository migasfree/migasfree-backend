# Copyright (c) 2024-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2024-2026 Alberto Gacías <alberto@migasfree.org>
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
import shutil

import redis
from celery import Celery
from celery.signals import task_postrun

from ...utils import get_setting, safe_join, sanitize_filename
from ..decorators import unique_task
from . import get_pms

logger = logging.getLogger('celery')

MIGASFREE_FQDN = get_setting('MIGASFREE_FQDN')
MIGASFREE_PUBLIC_DIR = get_setting('MIGASFREE_PUBLIC_DIR')
MIGASFREE_STORE_TRAILING_PATH = get_setting('MIGASFREE_STORE_TRAILING_PATH')
MIGASFREE_TMP_TRAILING_PATH = get_setting('MIGASFREE_TMP_TRAILING_PATH')

CELERY_BROKER_URL = get_setting('CELERY_BROKER_URL')


app = Celery('migasfree', broker=CELERY_BROKER_URL, backend=CELERY_BROKER_URL, fixups=[])


def symlink(source_path, target_path, name):
    """
    SAMPLE:
    source_path: /var/lib/migasfree-backend/public/prj1/tmp/dists/prj1/PKGS
    target_path: ../../../../stores/org
    name: migasfree-play_1.8.1_amd64.deb
    """

    safe_name = sanitize_filename(name)
    target = safe_join(source_path, safe_name)
    if not os.path.lexists(target):
        os.symlink(os.path.join(target_path, safe_name), target)


@app.task(time_limit=120, soft_time_limit=90)
def package_metadata(pms_name, package):
    return get_pms(pms_name).package_metadata(package)


@app.task(time_limit=120, soft_time_limit=90)
def package_info(pms_name, package):
    return get_pms(pms_name).package_info(package)


@app.task(bind=True, time_limit=7200, soft_time_limit=7140)
@unique_task(app)
def create_repository_metadata(self, payload):
    deployment = payload
    project = deployment['project']
    deployment_id = deployment['id']

    pms = get_pms(project['pms'])

    # ADD INFO IN REDIS
    con = redis.from_url(CELERY_BROKER_URL)
    con.hset(f'migasfree:repos:{deployment_id}', mapping={'name': deployment['name'], 'project': project['name']})
    con.sadd('migasfree:watch:repos', deployment_id)

    tmp_path = None
    try:
        project_slug = sanitize_filename(project['slug'])
        deployment_slug = sanitize_filename(deployment['slug'])
        tmp_path = safe_join(
            MIGASFREE_PUBLIC_DIR,
            project_slug,
            MIGASFREE_TMP_TRAILING_PATH,
            *pms.relative_path.split('/')[1:],
            deployment_slug,
        )
        stores_path = os.path.join(
            '../' * (len(os.path.join(project_slug, pms.relative_path).split('/')) + 1), MIGASFREE_STORE_TRAILING_PATH
        )  # IMPORTANT! -> IS RELATIVE

        repository_path = safe_join(MIGASFREE_PUBLIC_DIR, project_slug, pms.relative_path, deployment_slug)

        pkg_tmp_path = safe_join(tmp_path, pms.components)
        if not os.path.exists(pkg_tmp_path):
            os.makedirs(pkg_tmp_path)

        # Symlinks for packages
        for package in deployment['available_packages']:
            store_slug = sanitize_filename(package['store'].get('slug') or package['store']['name'])
            symlink(pkg_tmp_path, os.path.join(stores_path, store_slug), package['fullname'])

        # Metadata in TMP
        logger.info(
            "Creating repository metadata for deployment: '%s' in project: '%s'", deployment['name'], project['name']
        )

        ret, output, error = pms.create_repository(path=tmp_path, arch=project['architecture'])

        if ret == 0:
            # Swap TMP into REPOSITORY on the same filesystem without extra copy
            os.makedirs(os.path.dirname(repository_path), exist_ok=True)
            backup_path = f'{repository_path}.old'
            shutil.rmtree(backup_path, ignore_errors=True)
            if os.path.exists(repository_path):
                os.replace(repository_path, backup_path)
            try:
                os.replace(tmp_path, repository_path)
                tmp_path = None
            except Exception:
                if os.path.exists(backup_path) and not os.path.exists(repository_path):
                    os.replace(backup_path, repository_path)
                raise
            shutil.rmtree(backup_path, ignore_errors=True)
        else:
            logger.error(
                "Skipping repository swap for deployment '%s' in project '%s': create_repository returned %s",
                deployment['name'],
                project['name'],
                ret,
            )

        return ret, output if ret == 0 else error, deployment['name'], project['name']
    finally:
        if tmp_path and os.path.exists(tmp_path):
            shutil.rmtree(tmp_path, ignore_errors=True)
        con.delete(f'migasfree:repos:{deployment_id}')
        con.srem('migasfree:watch:repos', deployment_id)
        con.close()


@app.task(time_limit=300, soft_time_limit=270)
def remove_repository_metadata(payload):
    """
    Payload must contain:
    - project: {slug: ..., pms: ...}
    - slug: the deployment slug to remove
    """
    project = payload['project']
    pms = get_pms(project['pms'])
    project_slug = sanitize_filename(project['slug'])
    slug = sanitize_filename(payload['slug'])

    deployment_path = safe_join(MIGASFREE_PUBLIC_DIR, project_slug, pms.relative_path, slug)
    if os.path.exists(deployment_path):
        shutil.rmtree(deployment_path, ignore_errors=True)


@task_postrun.connect
def handle_postrun(sender=None, **kwargs):
    if getattr(sender, 'name', None) == 'migasfree.core.pms.tasks.create_repository_metadata':
        state = kwargs.get('state')
        retval = kwargs.get('retval')
        msg = None

        if state == 'SUCCESS' and retval:
            ret, output, deployment_name, project_name = retval
            if ret == 0:
                msg = f'Repository metadata for deployment [{deployment_name}] in project [{project_name}] created'
            else:
                msg = (
                    'An error occurred during repository metadata creation'
                    f' for deployment [{deployment_name}]'
                    f' in project [{project_name}]: {output}'
                )
        elif state == 'REJECTED':
            # Extract info from payload in kwargs
            # kwargs['kwargs'] is {'payload': {...}}
            payload = kwargs.get('kwargs', {}).get('payload', {})
            deployment_id = payload.get('id', 'unknown')

            msg = (
                'Repository metadata creation for deployment ID'
                f' [{deployment_id}] could not be performed.'
                ' Review configuration.'
            )
        elif state == 'FAILURE':
            msg = f'CRITICAL: Repository metadata creation task failed: {kwargs.get("exception")}'

        if not msg:
            return

        try:
            # DIRECTLY to Redis - Total Decoupling Mode
            con = redis.from_url(CELERY_BROKER_URL)
            con.lpush('migasfree:notifications:queue', msg)
            con.close()

        except Exception as e_redis:
            logger.error('CRITICAL: Could not push notification to Redis: %s', e_redis)
