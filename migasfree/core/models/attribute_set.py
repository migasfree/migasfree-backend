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

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import m2m_changed, pre_delete, pre_save
from django.dispatch import receiver
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from ...utils import sort_depends
from . import Attribute, MigasLink, Property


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
    def process(attributes):
        if not attributes:
            return []

        property_set = Property.objects.get(prefix='SET', sort='basic')

        depends = AttributeSet.sets_dependencies()
        sets = []
        with contextlib.suppress(ValueError):
            sets = sort_depends(depends)

        if not sets:
            return []

        id_to_name = dict(AttributeSet.objects.filter(id__in=sets).values_list('id', 'name'))

        inc_map = {}
        for sid, attr_id in AttributeSet.included_attributes.through.objects.filter(
            attributeset_id__in=sets
        ).values_list('attributeset_id', 'attribute_id'):
            inc_map.setdefault(sid, set()).add(attr_id)

        exc_map = {}
        for sid, attr_id in AttributeSet.excluded_attributes.through.objects.filter(
            attributeset_id__in=sets
        ).values_list('attributeset_id', 'attribute_id'):
            exc_map.setdefault(sid, set()).add(attr_id)

        existing_attrs = dict(Attribute.objects.filter(property_att=property_set).values_list('value', 'id'))
        attr_set = set(attributes)

        att_id = []
        for item in sets:
            inc = inc_map.get(item)
            if not inc or not (inc & attr_set):
                continue
            if not exc_map.get(item, set()).isdisjoint(attr_set):
                continue

            name = id_to_name[item]
            set_attr_id = existing_attrs.get(name)
            if set_attr_id is None:
                att = Attribute.objects.create(property_set, name)
                set_attr_id = att.id
                existing_attrs[name] = set_attr_id

            att_id.append(set_attr_id)
            attr_set.add(set_attr_id)
            # IMPORTANT: appends attribute to attribute list
            attributes.append(set_attr_id)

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
