# Copyright (c) 2018-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2018-2026 Alberto Gacías <alberto@migasfree.org>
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

from django.conf import settings
from django.contrib.auth.hashers import identify_hasher
from django.contrib.auth.models import (
    Group,
    UserManager,
)
from django.contrib.auth.models import (
    User as UserSystem,
)
from django.core.exceptions import PermissionDenied
from django.db import connection, models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from rest_framework.authtoken.models import Token

from .migas_link import MigasLink


class UserProfile(UserSystem, MigasLink):
    domains = models.ManyToManyField(
        'Domain',
        blank=True,
        verbose_name=_('domains'),
        related_name='domains',
    )

    domain_preference = models.ForeignKey(
        'Domain',
        blank=True,
        verbose_name=_('domain'),
        null=True,
        on_delete=models.SET_NULL,
        db_comment='domain that the user currently has selected in the application',
    )

    scope_preference = models.ForeignKey(
        'Scope',
        blank=True,
        verbose_name=_('scope'),
        null=True,
        on_delete=models.SET_NULL,
        db_comment='scope that the user currently has selected in the application',
    )

    objects = UserManager()

    def is_view_all(self):
        return not self.domain_preference and not self.scope_preference

    def get_computers(self):
        status_tuple = ('assigned', 'reserved', 'unknown')
        params = []

        if self.domain_preference:
            sql_domain = """
(
    SELECT DISTINCT computer_id
    FROM client_computer_sync_attributes
    INNER JOIN client_computer ON client_computer.id=client_computer_sync_attributes.computer_id
    WHERE attribute_id IN (
        SELECT attribute_id
        FROM core_domain_included_attributes
        WHERE domain_id=%s
    ) AND client_computer.status IN %s
    EXCEPT
    SELECT DISTINCT computer_id
    FROM client_computer_sync_attributes
    WHERE attribute_id IN (
        SELECT attribute_id
        FROM core_domain_excluded_attributes
        WHERE domain_id=%s
    )
)
"""
            params.extend([self.domain_preference_id, status_tuple, self.domain_preference_id])
        else:
            sql_domain = ''

        if self.scope_preference:
            sql_scope = """
(
    SELECT DISTINCT computer_id
    FROM client_computer_sync_attributes
    INNER JOIN client_computer ON client_computer.id=client_computer_sync_attributes.computer_id
    WHERE attribute_id IN (
        SELECT attribute_id
        FROM core_scope_included_attributes
        WHERE scope_id=%s
    ) AND client_computer.status IN %s
    EXCEPT
    SELECT DISTINCT computer_id
    FROM client_computer_sync_attributes
    WHERE attribute_id IN (
        SELECT attribute_id
        FROM core_scope_excluded_attributes
        WHERE scope_id=%s
    )
)
"""
            params.extend([self.scope_preference_id, status_tuple, self.scope_preference_id])
        else:
            sql_scope = ''

        if not sql_domain and not sql_scope:
            return []

        operator = ' INTERSECT' if (self.domain_preference and self.scope_preference) else ''
        sql = f'SELECT ARRAY(\n{sql_domain}\n{operator}\n{sql_scope}\n)'

        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()[0][0]

    def get_attributes(self):
        attributes = []
        computers = self.get_computers()
        if computers:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT ARRAY(
                        SELECT DISTINCT attribute_id
                        FROM client_computer_sync_attributes
                        WHERE computer_id IN %s
                    ) AS attributes""",
                    [tuple(computers)],
                )
                attributes = cursor.fetchall()[0][0]

        return attributes

    def get_domain_tags(self):
        tags = []
        if self.domain_preference:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT ARRAY(
                        SELECT serverattribute_id
                        FROM core_domain_tags
                        WHERE domain_id=%s
                    ) AS attributes""",
                    [self.domain_preference.id],
                )
                tags = cursor.fetchall()[0][0]

        return tags

    def get_projects(self):
        projects = []
        computers = self.get_computers()
        if computers:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT ARRAY(
                        SELECT DISTINCT project_id
                        FROM client_computer
                        WHERE id IN %s
                    ) AS projects""",
                    [tuple(computers)],
                )
                projects = cursor.fetchall()[0][0]

        return projects

    def get_token(self):
        if self.id and Token.objects.filter(user__id=self.id).exists():
            return Token.objects.filter(user__id=self.id).first().key

        return ''

    def check_scope(self, computer_id):
        if self.is_view_all():
            return

        computers = self.get_computers()
        if not computers or int(computer_id) not in computers:
            raise PermissionDenied

    def update_token(self):
        if self.id:
            if Token.objects.filter(user__id=self.id).exists():
                Token.objects.get(user__id=self.id).delete()

            token = Token.objects.create(user=self)
            return token.key

        return ''

    def update_scope(self, value):
        self.scope_preference = value if value > 0 else None
        self.save()

    def update_domain(self, value):
        self.domain_preference = value if value > 0 else None
        self.save()

    def is_domain_admin(self):
        if not self.is_superuser:
            domain_admin = Group.objects.filter(name='Domain Admin').first()
            if domain_admin and domain_admin in self.groups.all():
                return True

        return False

    def update_password(self, new_password):
        self.password = new_password
        self.save()

    def save(self, *args, **kwargs):
        if not self.password:
            super().set_unusable_password()
        elif not self.password.startswith('!'):
            try:
                identify_hasher(self.password)
            except (ValueError, TypeError):
                super().set_password(self.password)

        super().save(*args, **kwargs)

    class Meta:
        app_label = 'core'
        verbose_name = _('User Profile')
        verbose_name_plural = _('User Profiles')
        db_table_comment = 'stores user-specific settings and preferences'


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_auth_token(sender, instance=None, created=False, **kwargs):
    if created:
        Token.objects.create(user=instance)
