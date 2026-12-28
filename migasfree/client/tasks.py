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

SQL_BATCH_SIZE = 1000


def _batched(items, batch_size=SQL_BATCH_SIZE):
    for i in range(0, len(items), batch_size):
        yield items[i : i + batch_size]


@shared_task(time_limit=600, soft_time_limit=540)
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

        # Pass parallel arrays via unnest() to stay well below PostgreSQL's 65,535 bind-parameter limit
        names = [p[0] for p in pkgs]
        versions = [p[1] for p in pkgs]
        architectures = [p[2] for p in pkgs]
        fullnames = [p[3] for p in pkgs]

        # UPDATE UNINSTALL M2M
        sql = """
        SELECT P.package_id
        FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[])
            AS tmp(name, version, architecture, fullname)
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
        cursor.execute(sql, [names, versions, architectures, fullnames, computer_id, project_id])
        to_remove = [x[0] for x in cursor.fetchall()]

        if to_remove:
            for batch in _batched(to_remove):
                placeholders_remove = ','.join(['%s'] * len(batch))
                sql = f"""
                UPDATE client_packagehistory SET uninstall_date=%s
                WHERE client_packagehistory.package_id IN ({placeholders_remove})
                    AND uninstall_date IS NULL
                    AND computer_id=%s;
                """
                cursor.execute(sql, [str(now), *batch, computer_id])

        # INSERT PKG
        sql = """
        SELECT tmp.name, tmp.version, tmp.architecture, tmp.fullname
        FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[])
            AS tmp(name, version, architecture, fullname)
        LEFT JOIN (
            SELECT core_package.name, core_package.version,
                core_package.architecture, core_package.fullname
            FROM core_package
                WHERE core_package.project_id=%s
        ) AS P ON tmp.name=P.name AND tmp.version=P.version
            AND tmp.architecture=P.architecture AND tmp.fullname=P.fullname
        WHERE P.name IS NULL;
        """
        cursor.execute(sql, [names, versions, architectures, fullnames, project_id])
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
            for batch in _batched(to_add):
                placeholders_insert = ','.join(['(%s, %s, %s, %s, %s)'] * len(batch))
                params_insert = [item for sublist in batch for item in sublist]

                sql = f"""
                INSERT INTO core_package(name, version, architecture, fullname, project_id)
                VALUES {placeholders_insert};
                """
                cursor.execute(sql, params_insert)

        # INSERT M2M
        sql = """
        SELECT P.id
        FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[])
            AS tmp(name, version, architecture, fullname)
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
        cursor.execute(sql, [names, versions, architectures, fullnames, computer_id, project_id])
        to_m2m_history = [(computer_id, x[0], str(now)) for x in cursor.fetchall()]

        if to_m2m_history:
            for batch in _batched(to_m2m_history):
                placeholders_m2m = ','.join(['(%s, %s, %s)'] * len(batch))
                params_m2m = [item for sublist in batch for item in sublist]

                sql = f"""
                INSERT INTO client_packagehistory(computer_id, package_id, install_date)
                VALUES {placeholders_m2m};
                """
                cursor.execute(sql, params_m2m)
