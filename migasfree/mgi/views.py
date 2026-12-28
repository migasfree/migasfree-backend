# Copyright (c) 2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2026 Alberto Gacías <alberto@migasfree.org>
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
from urllib.parse import quote

import requests
from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from ..core.permissions import IsSuperUser
from ..core.views import MigasViewSet
from .filters import BuildFilter, ConfigFilter, FlavourFilter, ReleaseFilter
from .models import Build, Config, Flavour, Release
from .serializers import BuildSerializer, ConfigSerializer, FlavourSerializer, ReleaseSerializer

logger = logging.getLogger(__name__)
MANAGER_REQUEST_TIMEOUT_SECONDS = 15.0


@extend_schema(tags=['mgi'])
class ConfigViewSet(viewsets.ModelViewSet, MigasViewSet):
    permission_classes = [IsSuperUser]
    queryset = Config.objects.all()
    serializer_class = ConfigSerializer
    filterset_class = ConfigFilter
    search_fields = ('template_id', 'base_os')
    ordering_fields = '__all__'
    ordering = ('id',)

    def get_queryset(self):
        if self.request is None:
            return Config.objects.none()

        return Config.objects.scope(self.request.user.userprofile)


@extend_schema(tags=['mgi'])
class FlavourViewSet(viewsets.ModelViewSet, MigasViewSet):
    permission_classes = [IsSuperUser]
    queryset = Flavour.objects.all()
    serializer_class = FlavourSerializer
    filterset_class = FlavourFilter
    search_fields = ('name', 'description', 'hostname')
    ordering_fields = '__all__'
    ordering = ('name',)

    def get_queryset(self):
        if self.request is None:
            return Flavour.objects.none()

        return Flavour.objects.scope(self.request.user.userprofile)


@extend_schema(tags=['mgi'])
class ReleaseViewSet(viewsets.ModelViewSet, MigasViewSet):
    permission_classes = [IsSuperUser]
    queryset = Release.objects.all()
    serializer_class = ReleaseSerializer
    filterset_class = ReleaseFilter
    search_fields = ('name', 'description')
    ordering_fields = '__all__'
    ordering = ('-created_at',)

    def get_queryset(self):
        if self.request is None:
            return Release.objects.none()

        return Release.objects.scope(self.request.user.userprofile)

    @action(detail=True, methods=['post'], url_path='build')
    def build(self, request, pk=None):
        """Trigger an MGI golden image build for this release through the manager."""
        release = self.get_object()

        headers = {}
        if request.auth:
            headers['Authorization'] = f'Bearer {request.auth}'

        try:
            base_url = settings.MIGASFREE_MANAGER_URL
            url = f'{base_url.rstrip("/")}/manager/v1/internal/mgi/build'
            response = requests.post(url, json={'release_id': release.id}, headers=headers, timeout=MANAGER_REQUEST_TIMEOUT_SECONDS)

            if response.ok:
                return Response(response.json(), status=status.HTTP_202_ACCEPTED)
            else:
                logger.warning('Manager build error for release %s: HTTP %s %s', release.id, response.status_code, response.text)
                return Response(
                    {'error': f'Manager responded with HTTP {response.status_code}'},
                    status=response.status_code,
                )
        except Exception as e:
            logger.error('Could not connect to manager for release %s build: %s', release.id, e)
            return Response(
                {'error': 'Could not connect to manager'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


@extend_schema(tags=['mgi'])
class BuildViewSet(viewsets.ModelViewSet, MigasViewSet):
    permission_classes = [IsSuperUser]
    queryset = Build.objects.all()
    serializer_class = BuildSerializer
    filterset_class = BuildFilter
    search_fields = ('task_id',)
    ordering_fields = '__all__'
    ordering = ('-id',)

    def get_queryset(self):
        if self.request is None:
            return Build.objects.none()

        return Build.objects.scope(self.request.user.userprofile)

    @action(detail=True, methods=['get'], url_path='status')
    def status(self, request, pk=None):
        """Get the real-time build task status from the manager."""
        build = self.get_object()

        if not build.task_id:
            return Response(
                {'error': 'Build record has no associated task_id'},
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        headers = {}
        if request.auth:
            headers['Authorization'] = f'Bearer {request.auth}'

        try:
            base_url = settings.MIGASFREE_MANAGER_URL
            url = f'{base_url.rstrip("/")}/manager/v1/internal/mgi/build/{quote(str(build.task_id), safe="")}/status'
            response = requests.get(url, headers=headers, timeout=MANAGER_REQUEST_TIMEOUT_SECONDS)

            if response.ok:
                return Response(response.json(), status=status.HTTP_200_OK)
            else:
                logger.warning('Manager status error for build %s: HTTP %s %s', build.id, response.status_code, response.text)
                return Response(
                    {'error': f'Manager responded with HTTP {response.status_code}'},
                    status=response.status_code,
                )
        except Exception as e:
            logger.error('Could not connect to manager for build %s status: %s', build.id, e)
            return Response(
                {'error': 'Could not connect to manager'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'], url_path='logs')
    def logs(self, request, pk=None):
        """Get the real-time build task logs from the manager."""
        build = self.get_object()

        if not build.task_id:
            return Response(
                {'error': 'Build record has no associated task_id'},
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        start = request.query_params.get('start', '0')

        headers = {}
        if request.auth:
            headers['Authorization'] = f'Bearer {request.auth}'

        try:
            base_url = settings.MIGASFREE_MANAGER_URL
            url = f'{base_url.rstrip("/")}/manager/v1/internal/mgi/build/{quote(str(build.task_id), safe="")}/logs'
            response = requests.get(url, headers=headers, params={'start': start}, timeout=MANAGER_REQUEST_TIMEOUT_SECONDS)

            if response.ok:
                return Response(response.json(), status=status.HTTP_200_OK)
            else:
                logger.warning('Manager logs error for build %s: HTTP %s %s', build.id, response.status_code, response.text)
                return Response(
                    {'error': f'Manager responded with HTTP {response.status_code}'},
                    status=response.status_code,
                )
        except Exception as e:
            logger.error('Could not connect to manager for build %s logs: %s', build.id, e)
            return Response(
                {'error': 'Could not connect to manager'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='publish')
    def publish(self, request, pk=None):
        """Publish an MGI build image, enabling it in the catalog."""
        build = self.get_object()

        try:
            base_url = settings.MIGASFREE_MANAGER_URL
            url = f'{base_url.rstrip("/")}/manager/v1/internal/mgi/builds/{build.id}/publish'
            headers = {}
            if request.auth:
                headers['Authorization'] = f'Bearer {request.auth}'
            response = requests.post(url, headers=headers, timeout=MANAGER_REQUEST_TIMEOUT_SECONDS)

            if response.ok:
                build.published = True
                build.save(update_fields=['published'])
                return Response(response.json(), status=status.HTTP_200_OK)
            else:
                logger.warning('Manager publish error for build %s: HTTP %s %s', build.id, response.status_code, response.text)
                return Response(
                    {'error': f'Manager responded with HTTP {response.status_code}'},
                    status=response.status_code,
                )
        except Exception as e:
            logger.error('Could not connect to manager for build %s publish: %s', build.id, e)
            return Response(
                {'error': 'Could not connect to manager'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='unpublish')
    def unpublish(self, request, pk=None):
        """Unpublish an MGI build image, disabling it in the catalog."""
        build = self.get_object()

        try:
            base_url = settings.MIGASFREE_MANAGER_URL
            url = f'{base_url.rstrip("/")}/manager/v1/internal/mgi/builds/{build.id}/unpublish'
            headers = {}
            if request.auth:
                headers['Authorization'] = f'Bearer {request.auth}'
            response = requests.post(url, headers=headers, timeout=MANAGER_REQUEST_TIMEOUT_SECONDS)

            if response.ok:
                build.published = False
                build.save(update_fields=['published'])
                return Response(response.json(), status=status.HTTP_200_OK)
            else:
                logger.warning('Manager unpublish error for build %s: HTTP %s %s', build.id, response.status_code, response.text)
                return Response(
                    {'error': f'Manager responded with HTTP {response.status_code}'},
                    status=response.status_code,
                )
        except Exception as e:
            logger.error('Could not connect to manager for build %s unpublish: %s', build.id, e)
            return Response(
                {'error': 'Could not connect to manager'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    def destroy(self, request, *args, **kwargs):
        """Delete MGI build, triggering cleanup of directories and catalogs in the manager."""
        build = self.get_object()

        try:
            base_url = settings.MIGASFREE_MANAGER_URL
            url = f'{base_url.rstrip("/")}/manager/v1/internal/mgi/builds/{build.id}'
            headers = {}
            if request.auth:
                headers['Authorization'] = f'Bearer {request.auth}'

            response = requests.delete(url, headers=headers, timeout=MANAGER_REQUEST_TIMEOUT_SECONDS)
            if not response.ok:
                logger.warning(
                    f'Manager deletion failed for build {build.id}. '
                    f'Status: {response.status_code}, Detail: {response.text}'
                )
        except Exception as e:
            logger.warning(f'Could not connect to manager for build deletion: {e}')

        return super().destroy(request, *args, **kwargs)
