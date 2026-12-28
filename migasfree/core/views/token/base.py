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

import csv
import io
from dataclasses import dataclass, field

from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist
from django.db.models.fields.related import ManyToManyField
from django.http import HttpResponse
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def _sanitize_csv_cell(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return '1' if value else '0'
    text = str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return f"'{text}"
    return text


def _resolve_field_value(obj, field_path):
    parts = field_path.split('__')
    current = obj
    for idx, part in enumerate(parts):
        if current is None:
            return ''
        is_last = idx == len(parts) - 1
        meta = getattr(current, '_meta', None)
        if is_last and meta is not None:
            try:
                model_field = meta.get_field(part)
            except Exception:
                model_field = None
            if isinstance(model_field, ManyToManyField):
                return ','.join(str(pk) for pk in getattr(current, part).values_list('pk', flat=True))
            if model_field is not None and model_field.is_relation and model_field.many_to_one:
                return getattr(current, model_field.attname)
        current = getattr(current, part, None)
    return current


@dataclass(frozen=True)
class _CsvExportSpec:
    app_label: str
    model_name: str
    fields: tuple[str, ...] | None = None
    exclude: tuple[str, ...] = ()
    export_order: tuple[str, ...] | None = None
    extra: dict = field(default_factory=dict)
    overrides: dict = field(default_factory=dict)

    def get_headers(self):
        model = apps.get_model(self.app_label, self.model_name)
        if self.export_order is not None:
            return list(self.export_order)
        if self.fields is not None:
            return list(self.fields)
        names = [
            f.name
            for f in [*model._meta.concrete_fields, *model._meta.many_to_many]
            if f.name not in self.exclude
        ]
        for extra_name in self.extra:
            if extra_name not in names:
                names.append(extra_name)
        return names

    def render_csv(self, queryset):
        headers = self.get_headers()
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(headers)

        for obj in queryset:
            row = []
            for name in headers:
                if name in self.overrides:
                    val = self.overrides[name](obj)
                elif name in self.extra:
                    val = self.extra[name](obj)
                else:
                    val = _resolve_field_value(obj, name)
                row.append(_sanitize_csv_cell(val))
            writer.writerow(row)

        return buffer.getvalue()


_EXPORT_SPECS = {
    # app_catalog
    'application': _CsvExportSpec('app_catalog', 'Application'),
    'category': _CsvExportSpec('app_catalog', 'Category'),
    'policy': _CsvExportSpec('app_catalog', 'Policy'),
    # client
    'computer': _CsvExportSpec(
        'client',
        'Computer',
        exclude=('software_history', 'software_inventory', 'sync_attributes', 'default_logical_device'),
        overrides={
            'project': lambda obj: obj.project.name,
            'sync_user': lambda obj: obj.sync_user,
        },
    ),
    'error': _CsvExportSpec('client', 'Error'),
    'fault': _CsvExportSpec('client', 'Fault'),
    'faultdefinition': _CsvExportSpec('client', 'FaultDefinition'),
    'migration': _CsvExportSpec('client', 'Migration'),
    'notification': _CsvExportSpec('client', 'Notification'),
    'packagehistory': _CsvExportSpec(
        'client',
        'PackageHistory',
        fields=('id', 'computer', 'computer__name', 'package', 'package__fullname', 'install_date', 'uninstall_date'),
        export_order=(
            'id',
            'computer',
            'computer__name',
            'package',
            'package__fullname',
            'install_date',
            'uninstall_date',
        ),
    ),
    'statuslog': _CsvExportSpec('client', 'StatusLog'),
    'synchronization': _CsvExportSpec('client', 'Synchronization'),
    'user': _CsvExportSpec('client', 'User'),
    # core
    'attributeset': _CsvExportSpec(
        'core',
        'AttributeSet',
        export_order=(
            'id',
            'name',
            'enabled',
            'description',
            'included_attributes',
            'excluded_attributes',
            'longitude',
            'latitude',
        ),
    ),
    'clientattribute': _CsvExportSpec(
        'core',
        'ClientAttribute',
        export_order=('id', 'property_att', 'prefix', 'value', 'description', 'computers', 'latitude', 'longitude'),
        extra={
            'computers': lambda obj: obj.total_computers(),
            'prefix': lambda obj: obj.property_att.prefix,
        },
    ),
    'clientproperty': _CsvExportSpec(
        'core',
        'ClientProperty',
        fields=('id', 'prefix', 'name', 'enabled', 'kind', 'sort', 'auto_add', 'language', 'code'),
    ),
    'deployment': _CsvExportSpec('core', 'Deployment'),
    'domain': _CsvExportSpec('core', 'Domain'),
    'group': _CsvExportSpec('auth', 'Group'),
    'package': _CsvExportSpec('core', 'Package'),
    'packageset': _CsvExportSpec('core', 'PackageSet'),
    'platform': _CsvExportSpec('core', 'Platform'),
    'project': _CsvExportSpec(
        'core',
        'Project',
        fields=('id', 'name', 'pms', 'auto_register_computers', 'platform__name'),
        export_order=('id', 'name', 'pms', 'auto_register_computers', 'platform__name'),
    ),
    'schedule': _CsvExportSpec('core', 'Schedule'),
    'scope': _CsvExportSpec('core', 'Scope'),
    'serverattribute': _CsvExportSpec(
        'core',
        'ServerAttribute',
        export_order=('id', 'property_att', 'prefix', 'value', 'description', 'computers', 'latitude', 'longitude'),
        extra={
            'computers': lambda obj: obj.total_computers(),
            'prefix': lambda obj: obj.property_att.prefix,
        },
    ),
    'serverproperty': _CsvExportSpec(
        'core',
        'ServerProperty',
        fields=('id', 'prefix', 'name', 'enabled', 'kind', 'sort'),
    ),
    'store': _CsvExportSpec('core', 'Store'),
    'userprofile': _CsvExportSpec('core', 'UserProfile', exclude=('user_ptr', 'password')),
    # device
    'capability': _CsvExportSpec('device', 'Capability'),
    'connection': _CsvExportSpec('device', 'Connection'),
    'device': _CsvExportSpec(
        'device',
        'Device',
        export_order=('id', 'name', 'model', 'connection', 'available_for_attributes', 'data', 'computers'),
        extra={'computers': lambda obj: obj.total_computers()},
    ),
    'driver': _CsvExportSpec('device', 'Driver'),
    'manufacturer': _CsvExportSpec('device', 'Manufacturer'),
    'model': _CsvExportSpec(
        'device',
        'Model',
        fields=('id', 'name', 'manufacturer', 'manufacturer__name', 'device_type', 'device_type__name', 'connections'),
        export_order=(
            'id',
            'name',
            'manufacturer',
            'manufacturer__name',
            'device_type',
            'device_type__name',
            'connections',
        ),
    ),
    'logical': _CsvExportSpec(
        'device',
        'Logical',
        fields=(
            'id',
            'device',
            'device__name',
            'capability',
            'capability__name',
            'alternative_capability_name',
            'attributes',
        ),
        export_order=(
            'id',
            'device',
            'device__name',
            'capability',
            'capability__name',
            'alternative_capability_name',
            'attributes',
        ),
    ),
    'type': _CsvExportSpec('device', 'Type'),
}


class ExportViewSet(viewsets.ViewSet):
    @action(methods=['get', 'post'], detail=False)
    def export(self, request):
        class_name = self.basename
        spec = _EXPORT_SPECS.get(class_name)
        if spec is None:
            raise NotFound(f'Export not supported for {class_name}')

        if request.method == 'POST':
            new_params = request.GET.copy()
            new_params.update(request.data)
            request._request.GET = new_params

        csv_data = spec.render_csv(self.filter_queryset(self.get_queryset()))

        response = HttpResponse(
            csv_data,
            status=status.HTTP_200_OK,
            content_type='text/csv',
        )
        response['Content-Disposition'] = f'attachment; filename="{self.basename}.csv"'

        return response


class MigasViewSet(viewsets.ViewSet):
    @action(methods=['get'], detail=True)
    def relations(self, request, pk=None):
        app = self.queryset.model._meta.app_label
        model = self.queryset.model._meta.model_name

        try:
            response = apps.get_model(app, model).objects.get(pk=pk).relations(request)

            return Response(response, status=status.HTTP_200_OK)
        except ObjectDoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

    @action(methods=['get'], detail=True)
    def badge(self, request, pk=None):
        app = self.queryset.model._meta.app_label
        model = self.queryset.model._meta.model_name

        try:
            response = apps.get_model(app, model).objects.get(pk=pk).badge()

            return Response(response, status=status.HTTP_200_OK)
        except ObjectDoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

    @action(methods=['post'], detail=False, url_path='filter')
    def filter_list(self, request, *args, **kwargs):
        """
        Generic endpoint to list with filters via POST.
        Allows to bypass the URL length limit for large filters (e.g: id__in).
        """
        new_params = request.GET.copy()
        new_params.update(request.data)
        request._request.GET = new_params

        queryset = self.filter_queryset(self.get_queryset())

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)
