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

import os
import shutil

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils._os import safe_join
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from ..pms import get_available_pms, get_pms
from ..validators import validate_project_pms
from . import MigasLink, Platform


class DomainProjectManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().select_related('platform')

    def scope(self, user):
        qs = self.get_queryset()
        if user and not user.is_view_all():
            qs = qs.filter(id__in=user.get_projects())

        return qs


class ProjectManager(DomainProjectManager):
    def create(self, name, pms, architecture, platform, auto_register_computers=False):
        obj = Project()
        obj.name = name
        obj.pms = pms
        obj.architecture = architecture
        obj.platform = platform
        obj.auto_register_computers = auto_register_computers
        obj.save()

        return obj

    def register_from_client(self, name, pms, architecture, platform, ip_address=None):
        from django.conf import settings
        from django.utils.translation import gettext_lazy as _

        from ...client.models import Notification

        obj = self.create(
            name=name,
            pms=pms,
            architecture=architecture,
            platform=platform,
            auto_register_computers=settings.MIGASFREE_AUTOREGISTER,
        )

        if ip_address:
            msg = _('Project [%s] with PMS [%s] registered by IP [%s].') % (name, pms, ip_address)
            Notification.objects.create(message=msg)

        return obj


class Project(models.Model, MigasLink):
    """
    Custom Distribution: 'AZLinux-XX' or 'Vitalinux-X' or 'MyCustomProject-X'
    This is 'your personal distribution', a set of computers with a determinate
    Distribution for customize.
    """

    name = models.CharField(
        verbose_name=_('name'),
        max_length=50,
        unique=True,
        db_comment='project name',
    )

    slug = models.SlugField(
        verbose_name=_('slug'),
        max_length=50,
        unique=True,
        db_comment='project name slug',
    )

    pms = models.CharField(
        choices=get_available_pms(),
        max_length=50,
        verbose_name=_('package management system'),
        validators=[validate_project_pms],
        db_comment="package management system utilized in the project's operating system",
    )

    architecture = models.CharField(
        verbose_name=_('architecture'),
        max_length=20,
        db_comment='project architecture (amd64, i386, x86, x64, ...)',
    )

    auto_register_computers = models.BooleanField(
        verbose_name=_('auto register computers'),
        default=False,
        help_text=_('Is not needed a user for register computers in database and get the keys.'),
        db_comment='if true, it allows you to register the computer from a client automatically',
    )

    platform = models.ForeignKey(
        Platform,
        on_delete=models.CASCADE,
        verbose_name=_('platform'),
        db_comment='related platform',
    )

    objects = ProjectManager()

    def clean(self):
        super().clean()

        if ' ' in self.name:
            raise ValidationError(_('Name cannot contain spaces'))
        if not slugify(self.name):
            raise ValidationError({'name': _('Name must produce a valid non-empty slug')})

    def __str__(self):
        return self.name

    @staticmethod
    def path(name):
        return os.path.join(settings.MIGASFREE_PUBLIC_DIR, name)

    @staticmethod
    def repositories_path(name):
        return os.path.join(Project.path(name), settings.MIGASFREE_REPOSITORY_TRAILING_PATH)

    @staticmethod
    def stores_path(name):
        return os.path.join(Project.path(name), settings.MIGASFREE_STORE_TRAILING_PATH)

    def _create_dirs(self):
        repos = self.repositories_path(self.slug)
        if not os.path.exists(repos):
            os.makedirs(repos)

        stores = self.stores_path(self.slug)
        if not os.path.exists(stores):
            os.makedirs(stores)

    @staticmethod
    def get_project_names():
        return Project.objects.values_list('id', 'name').order_by('name')

    def get_pms(self):
        return get_pms(self.pms)

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None):
        self.slug = slugify(self.name)
        if not self.slug:
            raise ValidationError({'name': _('Name must produce a valid non-empty slug')})
        self._create_dirs()

        super().save(force_insert=force_insert, force_update=force_update, using=using, update_fields=update_fields)

    class Meta:
        app_label = 'core'
        verbose_name = _('Project')
        verbose_name_plural = _('Projects')
        ordering = ['name']
        db_table_comment = 'defines a customized set of computers with a specific distribution'


@receiver(pre_delete, sender=Project)
def delete_project(sender, instance, **kwargs):
    if not instance.slug:
        return

    base = os.path.normpath(settings.MIGASFREE_PUBLIC_DIR)
    path = safe_join(base, instance.slug)
    if os.path.isdir(path) and not os.path.islink(path) and os.path.normpath(path) != base:
        shutil.rmtree(path)
