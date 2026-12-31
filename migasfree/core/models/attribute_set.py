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

import contextlib
import threading
import uuid

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete, pre_save
from django.dispatch import receiver
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from ...utils import sort_depends
from . import Attribute, MigasLink, Property

_PROCESS_CACHE_VERSION_KEY = 'attributeset:process:version'
_PROCESS_CACHE_LOCK = threading.Lock()
_PROCESS_CACHE_STATE = {'version': None, 'plan': None}


def _get_process_cache_version():
    try:
        version = cache.get(_PROCESS_CACHE_VERSION_KEY)
        if version is None:
            version = uuid.uuid4().hex
            cache.set(_PROCESS_CACHE_VERSION_KEY, version, timeout=None)
        return version
    except Exception:
        return None


def _invalidate_process_cache():
    with _PROCESS_CACHE_LOCK:
        _PROCESS_CACHE_STATE['version'] = None
        _PROCESS_CACHE_STATE['plan'] = None
    with contextlib.suppress(Exception):
        cache.set(_PROCESS_CACHE_VERSION_KEY, uuid.uuid4().hex, timeout=None)


class AttributeSetManager(models.Manager):
    def scope(self, user):
        qs = super().get_queryset()
        if user and not user.is_view_all():
            qs = qs.filter(id__in=user.get_attributes()).distinct()

        return qs


# FIXME: Consider migrating to GeoDjango (django.contrib.gis) and using PointField for better spatial support.
# https://docs.djangoproject.com/en/5.2/ref/contrib/gis/
class AttributeSet(models.Model, MigasLink):
    name = models.CharField(
        verbose_name=_('name'),
        max_length=50,
        unique=True,
        db_comment='attribute set name',
    )

    description = models.TextField(
        verbose_name=_('description'),
        null=True,
        blank=True,
        db_comment='attribute set description',
    )

    enabled = models.BooleanField(
        verbose_name=_('enabled'),
        default=True,
        db_comment='indicates whether the attribute set is enabled',
    )

    included_attributes = models.ManyToManyField(
        Attribute,
        related_name='attributeset_included',
        blank=True,
        verbose_name=_('included attributes'),
    )

    excluded_attributes = models.ManyToManyField(
        Attribute,
        related_name='attributeset_excluded',
        blank=True,
        verbose_name=_('excluded attributes'),
    )

    longitude = models.FloatField(
        verbose_name=_('longitude'),
        null=True,
        blank=True,
        db_comment="longitude of the attribute set's geoposition",
    )

    latitude = models.FloatField(
        verbose_name=_('latitude'),
        null=True,
        blank=True,
        db_comment="latitude of the attribute set's geoposition",
    )

    objects = AttributeSetManager()

    def get_summary(self):
        return f'({gettext(self._meta.verbose_name)}) {self.description}'

    def __str__(self):
        return self.name

    def related_objects(self, model, user):
        """
        Returns Queryset with the related computers based in attributes
        """
        if model != 'computer':
            return None

        from ...client.models import Computer

        return (
            Computer.productive.scope(user)
            .filter(sync_attributes__in=self.included_attributes.all())
            .exclude(sync_attributes__in=self.excluded_attributes.all())
            .distinct()
        )

    def clean(self):
        super().clean()

        if self.id:
            att_set = AttributeSet.objects.get(pk=self.id)
            if (
                att_set.name != self.name
                and Attribute.objects.filter(
                    property_att=Property.objects.get(prefix='SET', sort='basic'), value=self.name
                ).exists()
            ):
                raise ValidationError(_('Duplicated name'))

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None):
        super().save(force_insert=force_insert, force_update=force_update, using=using, update_fields=update_fields)

        Attribute.objects.get_or_create(
            property_att=Property.objects.get(prefix='SET', sort='basic'), value=self.name, defaults={'description': ''}
        )

    @staticmethod
    def sets_dependencies():
        enabled_sets = list(AttributeSet.objects.filter(enabled=True).values_list('id', 'name'))
        if not enabled_sets:
            return {}

        sets = {sid: [] for sid, _ in enabled_sets}
        id_to_name = dict(enabled_sets)
        name_to_id = {name: sid for sid, name in enabled_sets}

        for through_model in (AttributeSet.included_attributes.through, AttributeSet.excluded_attributes.through):
            rows = (
                through_model.objects.filter(
                    attributeset_id__in=sets.keys(),
                    attribute__property_att__prefix='SET',
                )
                .exclude(attribute__value__iexact='All Systems')
                .values_list('attributeset_id', 'attribute__value')
            )
            for sid, value in rows:
                if value == id_to_name[sid]:
                    continue
                dep_id = name_to_id.get(value)
                if dep_id is None:
                    dep_id = AttributeSet.objects.get(name=value).id
                    name_to_id[value] = dep_id
                sets[sid].append(dep_id)

        return sets

    @staticmethod
    def _build_process_plan():
        property_set = Property.objects.get(prefix='SET', sort='basic')
        enabled_sets = list(AttributeSet.objects.filter(enabled=True).values_list('id', 'name'))
        if not enabled_sets:
            return {
                'property_set_id': property_set.id,
                'sets': (),
                'id_to_name': {},
                'inc_map': {},
                'exc_map': {},
                'existing_attrs': {},
            }

        id_to_name = dict(enabled_sets)
        name_to_id = {name: sid for sid, name in enabled_sets}
        enabled_ids = tuple(id_to_name.keys())
        depends = {sid: [] for sid in enabled_ids}

        existing_attrs = dict(Attribute.objects.filter(property_att_id=property_set.id).values_list('value', 'id'))
        set_attr_id_to_name = {aid: val for val, aid in existing_attrs.items() if val.lower() != 'all systems'}

        inc_map = {}
        for sid, attr_id in AttributeSet.included_attributes.through.objects.filter(
            attributeset_id__in=enabled_ids
        ).values_list('attributeset_id', 'attribute_id'):
            inc_map.setdefault(sid, set()).add(attr_id)
            set_name = set_attr_id_to_name.get(attr_id)
            if set_name and set_name != id_to_name[sid]:
                dep_id = name_to_id.get(set_name)
                if dep_id is None:
                    dep_id = AttributeSet.objects.get(name=set_name).id
                    name_to_id[set_name] = dep_id
                depends[sid].append(dep_id)

        exc_map = {}
        for sid, attr_id in AttributeSet.excluded_attributes.through.objects.filter(
            attributeset_id__in=enabled_ids
        ).values_list('attributeset_id', 'attribute_id'):
            exc_map.setdefault(sid, set()).add(attr_id)
            set_name = set_attr_id_to_name.get(attr_id)
            if set_name and set_name != id_to_name[sid]:
                dep_id = name_to_id.get(set_name)
                if dep_id is None:
                    dep_id = AttributeSet.objects.get(name=set_name).id
                    name_to_id[set_name] = dep_id
                depends[sid].append(dep_id)

        sets = ()
        with contextlib.suppress(ValueError):
            sets = tuple(sort_depends(depends))

        return {
            'property_set_id': property_set.id,
            'sets': sets,
            'id_to_name': id_to_name,
            'inc_map': {sid: frozenset(ids) for sid, ids in inc_map.items()},
            'exc_map': {sid: frozenset(ids) for sid, ids in exc_map.items()},
            'existing_attrs': existing_attrs,
        }

    @staticmethod
    def _get_process_plan():
        version = _get_process_cache_version()
        if version is not None:
            with _PROCESS_CACHE_LOCK:
                if _PROCESS_CACHE_STATE['version'] == version and _PROCESS_CACHE_STATE['plan'] is not None:
                    return _PROCESS_CACHE_STATE['plan']

        plan = AttributeSet._build_process_plan()
        if version is not None:
            with _PROCESS_CACHE_LOCK:
                _PROCESS_CACHE_STATE['version'] = version
                _PROCESS_CACHE_STATE['plan'] = plan
        return plan

    @staticmethod
    def process(attributes):
        if not attributes:
            return []

        plan = AttributeSet._get_process_plan()
        sets = plan['sets']
        if not sets:
            return []

        id_to_name = plan['id_to_name']
        inc_map = plan['inc_map']
        exc_map = plan['exc_map']
        existing_attrs = plan['existing_attrs']
        property_set_id = plan['property_set_id']
        attr_set = set(attributes)
        created_missing = False

        att_id = []
        for item in sets:
            inc = inc_map.get(item)
            if not inc or not (inc & attr_set):
                continue
            exc = exc_map.get(item)
            if exc and not exc.isdisjoint(attr_set):
                continue

            name = id_to_name[item]
            set_attr_id = existing_attrs.get(name)
            if set_attr_id is None:
                att = Attribute.objects.create(Property.objects.get(pk=property_set_id), name)
                set_attr_id = att.id
                created_missing = True

            att_id.append(set_attr_id)
            attr_set.add(set_attr_id)
            # IMPORTANT: appends attribute to attribute list
            attributes.append(set_attr_id)

        if created_missing:
            _invalidate_process_cache()

        return att_id

    class Meta:
        app_label = 'core'
        verbose_name = _('Attribute Set')
        verbose_name_plural = _('Attribute Sets')
        db_table_comment = 'attribute sets'


@receiver(pre_save, sender=AttributeSet)
def pre_save_attribute_set(sender, instance, **kwargs):
    if instance.id:
        att_set = AttributeSet.objects.get(pk=instance.id)
        if instance.name != att_set.name:
            att = Attribute.objects.get(
                property_att=Property.objects.get(prefix='SET', sort='basic'), value=att_set.name
            )
            att.update_value(instance.name)


@receiver(pre_delete, sender=AttributeSet)
def pre_delete_attribute_set(sender, instance, **kwargs):
    Attribute.objects.filter(
        property_att=Property.objects.get(prefix='SET', sort='basic'), value=instance.name
    ).delete()


@receiver(m2m_changed, sender=AttributeSet.included_attributes.through)
@receiver(m2m_changed, sender=AttributeSet.excluded_attributes.through)
def prevent_circular_dependencies(sender, instance, action, reverse, model, pk_set, **kwargs):
    if action != 'pre_add':
        return

    if not reverse:
        depends = AttributeSet.sets_dependencies()
        atts_id = [int(x) for x in pk_set]
        depends[instance.id] = list(
            AttributeSet.objects.filter(
                name__in=Attribute.objects.filter(id__in=atts_id, property_att__prefix='SET').values_list(
                    'value', flat=True
                )
            ).values_list('id', flat=True)
        )

        try:
            sort_depends(depends)
        except ValueError as e:
            depends = e.args[1]
            if instance.id in depends:
                del depends[instance.id]

            review = list(AttributeSet.objects.filter(id__in=list(depends.keys())).values_list('name', flat=True))
            raise ValidationError(_('Review circular dependencies: %s') % ', '.join(review)) from e


@receiver(post_save, sender=AttributeSet)
@receiver(post_delete, sender=AttributeSet)
def invalidate_process_cache_on_set_change(sender, instance, **kwargs):
    _invalidate_process_cache()


@receiver(m2m_changed, sender=AttributeSet.included_attributes.through)
@receiver(m2m_changed, sender=AttributeSet.excluded_attributes.through)
def invalidate_process_cache_on_m2m_change(sender, action, **kwargs):
    if action in ('post_add', 'post_remove', 'post_clear'):
        _invalidate_process_cache()


@receiver(post_save, sender=Attribute)
@receiver(post_delete, sender=Attribute)
def invalidate_process_cache_on_set_attribute_change(sender, instance, **kwargs):
    plan = _PROCESS_CACHE_STATE['plan']
    if plan is not None and instance.property_att_id == plan['property_set_id']:
        _invalidate_process_cache()
