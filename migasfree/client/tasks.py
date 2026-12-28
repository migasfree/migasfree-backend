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


from celery import shared_task
from celery.exceptions import Reject
from django.core.exceptions import ObjectDoesNotExist
from django.db import connection, transaction
from django.utils import timezone

from ..core.models import Package
from .models import Computer


@shared_task(queue='default', time_limit=600, soft_time_limit=540)
def update_software_inventory(computer_id, inventory):
    try:
        computer = Computer.objects.get(pk=computer_id)
    except ObjectDoesNotExist as exc:
        raise Reject(reason='Computer does not exist') from exc

    if inventory and isinstance(inventory, list):
        pkgs = []
        for fullname in inventory:
            if fullname:
                name, version, architecture = Package.normalized_name(fullname)
                if not name:
                    continue

                pkgs.append((name, version, architecture, fullname))

        if pkgs:
            update_software_inventory_raw(pkgs, computer.id, computer.project.id)


def update_software_inventory_raw(pkgs, computer_id, project_id):
    now = timezone.localtime(timezone.now())

    with transaction.atomic():
        cursor = connection.cursor()

        if not pkgs:
            return

        # GENERATE PLACEHOLDERS AND PARAMS
        # pkgs is list of (name, version, architecture, fullname)
        # VALUES (%s, %s, %s, %s), (%s, %s, %s, %s), ...
        placeholders = ','.join(['(%s, %s, %s, %s)'] * len(pkgs))
        params = [item for sublist in pkgs for item in sublist]

        # UPDATE UNINSTALL M2M
        sql = f"""
        SELECT P.package_id
        FROM (VALUES {placeholders}) tmp(name, version, architecture, fullname)
        RIGHT JOIN (
            SELECT core_package.id as package_id, core_package.name,
                core_package.version, core_package.architecture, core_package.fullname
            FROM core_package
                LEFT JOIN client_packagehistory ON core_package.id=client_packagehistory.package_id
            WHERE client_packagehistory.computer_id=%s
                AND core_package.project_id=%s
        ) AS P ON tmp.name=P.name AND tmp.version=P.version AND tmp.architecture=P.architecture
        WHERE tmp.name IS NULL;
        """
        cursor.execute(sql, [*params, computer_id, project_id])
        to_remove = [x[0] for x in cursor.fetchall()]

        if to_remove:
            # Secure this IN clause too
            placeholders_remove = ','.join(['%s'] * len(to_remove))
            sql = f"""
            UPDATE client_packagehistory SET uninstall_date=%s
            WHERE client_packagehistory.package_id IN ({placeholders_remove})
                AND uninstall_date IS NULL
                AND computer_id=%s;
            """
            cursor.execute(sql, [str(now), *to_remove, computer_id])

        # INSERT PKG
        sql = f"""
        SELECT tmp.name, tmp.version, tmp.architecture, tmp.fullname
        FROM (VALUES {placeholders}) tmp(name, version, architecture, fullname)
        LEFT JOIN (
            SELECT core_package.name, core_package.version,
                core_package.architecture, core_package.fullname
            FROM core_package
                WHERE core_package.project_id=%s
        ) AS P ON tmp.name=P.name AND tmp.version=P.version
            AND tmp.architecture=P.architecture AND tmp.fullname=P.fullname
        WHERE P.name IS NULL;
        """
        cursor.execute(sql, [*params, project_id])
        to_add = [
            (
                x[0],  # name
                x[1],  # version
                x[2],  # architecture
                x[3],  # fullname
                project_id,
            )
            for x in cursor.fetchall()
        ]

        if to_add:
            # Use executemany or bulk_create via ORM would be better, but sticking to SQL structure for now.
            # Constructing VALUES for INSERT
            placeholders_insert = ','.join(['(%s, %s, %s, %s, %s)'] * len(to_add))
            params_insert = [item for sublist in to_add for item in sublist]

            sql = f"""
            INSERT INTO core_package(name, version, architecture, fullname, project_id)
            VALUES {placeholders_insert};
            """
            cursor.execute(sql, params_insert)

        # INSERT M2M
        # Need placeholders for the VALUES inside the subquery
        sql = f"""
        SELECT P.id
        FROM (VALUES {placeholders}) tmp(name, version, architecture, fullname)
        RIGHT JOIN (
            SELECT core_package.id AS id, core_package.name, core_package.version, core_package.architecture
            FROM core_package
            LEFT JOIN (
                SELECT package_id, computer_id
                FROM client_packagehistory
                WHERE computer_id=%s AND uninstall_date IS NULL
            ) AS C ON core_package.id=C.package_id
            WHERE core_package.project_id=%s AND C.computer_id IS NULL
        ) AS P ON tmp.name=P.name AND tmp.version=P.version AND tmp.architecture=P.architecture
        WHERE tmp.name IS NOT NULL;
        """
        cursor.execute(sql, [*params, computer_id, project_id])
        to_m2m_history = [(computer_id, x[0], str(now)) for x in cursor.fetchall()]

        if to_m2m_history:
            placeholders_m2m = ','.join(['(%s, %s, %s)'] * len(to_m2m_history))
            params_m2m = [item for sublist in to_m2m_history for item in sublist]

            sql = f"""
            INSERT INTO client_packagehistory(computer_id, package_id, install_date)
            VALUES {placeholders_m2m};
            """
            cursor.execute(sql, params_m2m)
