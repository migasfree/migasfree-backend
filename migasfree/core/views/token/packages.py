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

from celery.exceptions import TimeoutError as CeleryTimeoutError
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext
from drf_spectacular.openapi import OpenApiParameter
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, parsers, status, viewsets
from rest_framework.decorators import action, permission_classes
from rest_framework.response import Response

from ....mixins import DatabaseCheckMixin
from ....utils import sanitize_filename, save_tempfile
from ...filters import PackageFilter, PackageSetFilter
from ...models import Package, PackageSet, Project, Store
from ...permissions import StrictDjangoModelPermissions
from ...pms import get_available_mimetypes, tasks
from ...serializers import (
    PackageSerializer,
    PackageSetSerializer,
    PackageSetWriteSerializer,
)
from ...services.package_set_copy import PackageSetCopyService
from ...validators import MimetypeValidator
from .base import ExportViewSet, MigasViewSet

PMS_TASK_TIMEOUT_SECONDS = 15


@extend_schema(tags=['packages'])
@extend_schema(
    parameters=[
        OpenApiParameter(
            name='search',
            location=OpenApiParameter.QUERY,
            description='Fields: fullname',
            type=str,
        )
    ],
    methods=['GET'],
)
@permission_classes((StrictDjangoModelPermissions,))
class PackageViewSet(
    DatabaseCheckMixin,
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
    MigasViewSet,
    ExportViewSet,
):
    queryset = Package.objects.select_related(
        'project',
        'project__platform',
        'store',
        'store__project',
    ).prefetch_related(
        'deployment_set',
        'packageset_set',
    )
    serializer_class = PackageSerializer
    filterset_class = PackageFilter
    parser_classes = (parsers.MultiPartParser, parsers.FormParser, parsers.JSONParser)
    ordering_fields = '__all__'
    ordering = ('fullname', 'version', 'project__name')
    search_fields = ('fullname',)

    def get_queryset(self):
        if self.request is None:
            return Package.objects.none()

        return Package.objects.scope(self.request.user.userprofile)

    def create(self, request, *args, **kwargs):
        data = dict(request.data)

        if 'fullname' not in data and 'files' in data and len(data['files']) > 0:
            data['fullname'] = data['files'][0].name
        elif isinstance(data.get('fullname'), list) and data['fullname']:
            data['fullname'] = data['fullname'][0]

        try:
            data['fullname'] = sanitize_filename(data['fullname'])
        except (KeyError, ValueError) as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if 'name' not in data:
            data['name'], data['version'], data['architecture'] = Package.normalized_name(data['fullname'])

        store = get_object_or_404(Store.objects.scope(request.user.userprofile), pk=data['store'][0])

        if 'files' in data and len(data['files']) > 0:
            try:
                MimetypeValidator(get_available_mimetypes())(data['files'][0])
            except ValidationError as exc:
                return Response({'detail': exc.messages}, status=status.HTTP_400_BAD_REQUEST)

        if not data['name']:
            package_path = save_tempfile(data['files'][0])
            try:
                response = tasks.package_metadata.apply_async(
                    kwargs={'pms_name': store.project.pms, 'package': package_path},
                    queue=f'pms-{store.project.pms}',
                ).get(timeout=PMS_TASK_TIMEOUT_SECONDS)
            except (TimeoutError, CeleryTimeoutError):
                return Response(
                    {'detail': gettext('Package inspection timed out')},
                    status=status.HTTP_504_GATEWAY_TIMEOUT,
                )
            finally:
                if os.path.exists(package_path):
                    os.remove(package_path)
            if response['name']:
                data['name'] = response['name']
                data['version'] = response['version']
                data['architecture'] = response['architecture']

        try:
            package = Package.objects.create(
                fullname=data['fullname'],
                name=data['name'],
                version=data['version'],
                architecture=data['architecture'],
                project=store.project,
                store=store,
                file_=data['files'][0],
            )

            serializer = PackageSerializer(package)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except IntegrityError:
            return Response(
                {'detail': gettext('Package already exists')},
                status=status.HTTP_400_BAD_REQUEST,
            )

    def destroy(self, request, pk=None):
        instance = self.get_object()
        self.perform_destroy(instance)

        queryset = self.filter_queryset(self.get_queryset())
        if queryset.filter(pk=instance.pk).exists() and instance.store is not None:
            return Response(
                {'detail': gettext('The element has relations and cannot be removed')},
                status=status.HTTP_403_FORBIDDEN,
            )

        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(methods=['get'], detail=False)
    def orphan(self, request):
        """
        Returns packages that are not in any deployment
        """
        serializer = PackageSerializer(self.get_queryset().filter(deployment__id=None, store__isnull=False), many=True)

        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True)
    def info(self, request, pk=None):
        obj = self.get_object()

        if obj.store is None:
            return Response(
                {'detail': gettext('The package has no store on the server')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            response = tasks.package_info.apply_async(
                kwargs={
                    'pms_name': obj.project.pms,
                    'package': Package.path(obj.project.slug, obj.store.slug, obj.fullname),
                },
                queue=f'pms-{obj.project.pms}',
            ).get(timeout=PMS_TASK_TIMEOUT_SECONDS)
        except (TimeoutError, CeleryTimeoutError):
            return Response(
                {'detail': gettext('Package inspection timed out')},
                status=status.HTTP_504_GATEWAY_TIMEOUT,
            )

        return Response({'data': response}, status=status.HTTP_200_OK)


@extend_schema(tags=['package-sets'])
@extend_schema(
    parameters=[
        OpenApiParameter(
            name='search',
            location=OpenApiParameter.QUERY,
            description='Fields: name',
            type=str,
        )
    ],
    methods=['GET'],
)
@permission_classes((StrictDjangoModelPermissions,))
class PackageSetViewSet(DatabaseCheckMixin, viewsets.ModelViewSet, MigasViewSet, ExportViewSet):
    queryset = PackageSet.objects.select_related(
        'project',
        'project__platform',
        'store',
        'store__project',
    ).prefetch_related(
        'packages',
        'packages__project',
        'packages__store',
    )
    serializer_class = PackageSetSerializer
    filterset_class = PackageSetFilter
    parser_classes = (parsers.MultiPartParser, parsers.FormParser, parsers.JSONParser)
    search_fields = ('name',)
    ordering_fields = '__all__'
    ordering = ('project__name', 'name')

    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return PackageSetWriteSerializer

        return PackageSetSerializer

    def get_queryset(self):
        if self.request is None:
            return PackageSet.objects.none()

        return PackageSet.objects.scope(self.request.user.userprofile).distinct()

    def _upload_packages(self, project, store, files):
        new_pkgs = []
        for file_ in files:
            try:
                MimetypeValidator(get_available_mimetypes())(file_)
            except ValidationError as exc:
                return {'error': exc.messages[0] if exc.messages else gettext('Invalid file type')}

            try:
                safe_fullname = sanitize_filename(file_.name)
            except ValueError as exc:
                return {'error': str(exc)}

            name, version, architecture = Package.normalized_name(safe_fullname)
            if not name:
                package_path = save_tempfile(file_)
                try:
                    response = tasks.package_metadata.apply_async(
                        kwargs={'pms_name': project.pms, 'package': package_path},
                        queue=f'pms-{project.pms}',
                    ).get(timeout=PMS_TASK_TIMEOUT_SECONDS)
                except (TimeoutError, CeleryTimeoutError):
                    return {'error': gettext('Package inspection timed out')}
                finally:
                    if os.path.exists(package_path):
                        os.remove(package_path)
                if response['name']:
                    name = response['name']
                    version = response['version']
                    architecture = response['architecture']

            if not name or not version or not architecture:
                return {'error': gettext('Package %s has an incorrect name format') % file_.name}

            try:
                pkg = Package.objects.create(
                    fullname=safe_fullname,
                    name=name,
                    version=version,
                    architecture=architecture,
                    project=project,
                    store=store,
                    file_=file_,
                )
            except IntegrityError:
                return {'error': gettext('Package %s is duplicated in store %s') % (safe_fullname, store.name)}

            new_pkgs.append(str(pkg.id))

        return new_pkgs

    def create(self, request, *args, **kwargs):
        files = request.data.getlist('files')
        if files:
            try:
                project_id = int(request.data.get('project', 0))
                store_id = int(request.data.get('store', 0))
            except (TypeError, ValueError):
                return Response(
                    {'detail': gettext('Invalid project or store ID.')},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            user = request.user.userprofile
            project = get_object_or_404(Project.objects.scope(user), id=project_id)
            store = get_object_or_404(Store.objects.scope(user), id=store_id)

            if store.project_id != project.id:
                return Response(
                    {'detail': gettext('Store does not belong to the specified project.')},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            packages = request.data.getlist('packages', [])
            packages = list(filter(None, packages))
            upload_packages = self._upload_packages(project, store, files)
            if isinstance(upload_packages, dict):
                return Response(upload_packages, status=status.HTTP_400_BAD_REQUEST)
            packages.extend(upload_packages)
            request.data.setlist('packages', packages)

        return super().create(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        obj = self.get_object()

        files = request.data.getlist('files')
        if files:
            packages = request.data.getlist('packages', [])
            packages = list(filter(None, packages))
            upload_packages = self._upload_packages(obj.project, obj.store, files)
            if isinstance(upload_packages, dict):
                return Response(upload_packages, status=status.HTTP_400_BAD_REQUEST)
            packages.extend(upload_packages)
            request.data.setlist('packages', packages)

        return super().partial_update(request, *args, **kwargs)

    @action(methods=['post'], detail=True)
    def copy(self, request, pk=None):
        """
        Copies this PackageSet (and its packages) to a target project.

        Request body: { "project": <project_id> }
        Returns: operation result dict with created/skipped information.
        """
        pset = self.get_object()
        project_id = request.data.get('project')

        if not project_id:
            return Response(
                {'detail': gettext('"project" field is required.')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            target_project_id = int(project_id)
        except (TypeError, ValueError):
            return Response(
                {'detail': gettext('Invalid project ID.')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if pset.project_id == target_project_id:
            return Response(
                {'detail': gettext('Source and destination project must be different.')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            target = Project.objects.scope(request.user.userprofile).get(pk=target_project_id)
        except Project.DoesNotExist:
            return Response(
                {'detail': gettext('Target project not found.')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        result = PackageSetCopyService(pset, target).copy()
        return Response(result, status=status.HTTP_200_OK)
