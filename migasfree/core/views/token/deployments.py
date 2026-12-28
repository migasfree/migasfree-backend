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

from django.utils.translation import gettext
from django_redis import get_redis_connection
from drf_spectacular.openapi import OpenApiParameter
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action, permission_classes
from rest_framework.response import Response

from ....mixins import DatabaseCheckMixin
from ...filters import DeploymentFilter
from ...models import Deployment, ExternalSource, InternalSource, Project
from ...permissions import StrictDjangoModelPermissions
from ...pms import tasks
from ...serializers import (
    DeploymentListSerializer,
    DeploymentSerializer,
    DeploymentWriteSerializer,
    ExternalSourceSerializer,
    ExternalSourceWriteSerializer,
    InternalSourceSerializer,
    InternalSourceWriteSerializer,
)
from ...services.deployment_copy import DeploymentCopyService
from .base import ExportViewSet, MigasViewSet


@extend_schema(tags=['deployments'])
@extend_schema(
    parameters=[
        OpenApiParameter(
            name='search',
            location=OpenApiParameter.QUERY,
            description='Fields: name, packages_to_install, packages_to_remove,'
            ' default_preincluded_packages, default_included_packages, default_excluded_packages',
            type=str,
        )
    ],
    methods=['GET'],
)
@permission_classes((StrictDjangoModelPermissions,))
class DeploymentViewSet(DatabaseCheckMixin, viewsets.ModelViewSet, MigasViewSet, ExportViewSet):
    queryset = Deployment.objects.select_related(
        'project',
        'project__platform',
        'schedule',
        'domain',
    ).prefetch_related(
        'schedule__delays',
        'schedule__delays__attributes',
        'included_attributes',
        'included_attributes__property_att',
        'excluded_attributes',
        'excluded_attributes__property_att',
        'available_packages',
        'available_packages__store',
        'available_package_sets',
        'available_package_sets__packages',
    )
    serializer_class = DeploymentSerializer
    filterset_class = DeploymentFilter
    search_fields = (
        'name',
        'packages_to_install',
        'packages_to_remove',
        'default_preincluded_packages',
        'default_included_packages',
        'default_excluded_packages',
    )
    ordering_fields = '__all__'
    ordering = ('name', 'project__name')

    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return DeploymentWriteSerializer

        if self.action == 'list':
            return DeploymentListSerializer

        return DeploymentSerializer

    def get_queryset(self):
        if self.request is None:
            return Deployment.objects.none()

        return self.queryset.scope(self.request.user.userprofile)


@extend_schema(tags=['deployments'])
@permission_classes((StrictDjangoModelPermissions,))
class InternalSourceViewSet(DatabaseCheckMixin, viewsets.ModelViewSet, MigasViewSet):
    queryset = InternalSource.objects.select_related(
        'project',
        'project__platform',
        'schedule',
        'domain',
    ).prefetch_related(
        'schedule__delays',
        'schedule__delays__attributes',
        'included_attributes',
        'included_attributes__property_att',
        'excluded_attributes',
        'excluded_attributes__property_att',
        'available_packages',
        'available_packages__store',
        'available_package_sets',
        'available_package_sets__packages',
    )
    serializer_class = InternalSourceSerializer
    filterset_class = DeploymentFilter
    ordering_fields = '__all__'
    ordering = ('name', 'project__name')

    def get_serializer_class(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return InternalSourceWriteSerializer

        return InternalSourceSerializer

    def get_queryset(self):
        if self.request is None:
            return InternalSource.objects.none()

        return self.queryset.scope(self.request.user.userprofile)

    @action(methods=['get'], detail=True)
    def metadata(self, request, pk=None):
        deploy = self.get_object()
        pms = deploy.pms()
        if not pms:
            return Response(
                {'detail': gettext('Unsupported PMS for this deployment')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        tasks.create_repository_metadata.apply_async(
            queue=f'pms-{pms.name}', kwargs={'payload': deploy.get_repository_metadata_payload()}
        )

        return Response({'detail': gettext('Operation received')}, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=False)
    def generating(self, request):
        con = get_redis_connection()
        result = con.smembers('migasfree:watch:repos')

        serializer = DeploymentSerializer(self.get_queryset().filter(pk__in=result), many=True)

        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_path='copy')
    def copy(self, request, pk=None):
        """
        Copy an internal deployment to another project.

        Request body:
            { "project": <int: target_project_id> }

        Response (200) when created::

            {
              "created": true,
              "deployment_id": 42,
              "deployment_name": "my-deployment",
              "copied_packages": 5,
              "copied_package_sets": 2
            }

        Response (200) when name collision::

            {
              "created": false,
              "skipped_name": "my-deployment",
              "copied_packages": 0,
              "copied_package_sets": 0
            }
        """
        deploy = self.get_object()

        project_id = request.data.get('project')
        if not project_id:
            return Response(
                {'detail': gettext('Target project is required')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            target_project = Project.objects.scope(request.user.userprofile).get(pk=project_id)
        except Project.DoesNotExist:
            return Response(
                {'detail': gettext('Target project not found')},
                status=status.HTTP_404_NOT_FOUND,
            )

        if target_project.id == deploy.project_id:
            return Response(
                {'detail': gettext('Source and target project must be different')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        result = DeploymentCopyService(deploy, target_project).copy()
        return Response(result, status=status.HTTP_200_OK)


@extend_schema(tags=['deployments'])
@permission_classes((StrictDjangoModelPermissions,))
class ExternalSourceViewSet(DatabaseCheckMixin, viewsets.ModelViewSet, MigasViewSet):
    queryset = ExternalSource.objects.select_related(
        'project',
        'project__platform',
        'schedule',
        'domain',
    ).prefetch_related(
        'schedule__delays',
        'schedule__delays__attributes',
        'included_attributes',
        'included_attributes__property_att',
        'excluded_attributes',
        'excluded_attributes__property_att',
    )
    serializer_class = ExternalSourceSerializer
    filterset_class = DeploymentFilter
    ordering_fields = '__all__'
    ordering = ('name', 'project__name')

    def get_queryset(self):
        if self.request is None:
            return ExternalSource.objects.none()

        return self.queryset.scope(self.request.user.userprofile)

    def get_serializer_class(self):
        if self.action == 'create' or self.action == 'update' or self.action == 'partial_update':
            return ExternalSourceWriteSerializer

        return ExternalSourceSerializer
