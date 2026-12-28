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

from drf_spectacular.openapi import OpenApiParameter
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action, permission_classes
from rest_framework.response import Response

from ....core.permissions import StrictDjangoModelPermissions
from ....core.views import ExportViewSet, MigasViewSet
from ....mixins import DatabaseCheckMixin
from ... import models, serializers
from ...filters import FaultFilter


@extend_schema(tags=['faults'])
@extend_schema(
    parameters=[
        OpenApiParameter(
            name='search', location=OpenApiParameter.QUERY, description='Fields: created_at, result', type=str
        )
    ],
    methods=['GET'],
)
@permission_classes((StrictDjangoModelPermissions,))
class FaultViewSet(
    DatabaseCheckMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
    MigasViewSet,
    ExportViewSet,
):
    queryset = models.Fault.objects.all()
    serializer_class = serializers.FaultSerializer
    filterset_class = FaultFilter
    search_fields = ('created_at', 'result')
    ordering_fields = '__all__'
    ordering = ('-created_at',)

    def get_serializer_class(self):
        if self.action in ['update', 'partial_update', 'destroy']:
            return serializers.FaultWriteSerializer

        return serializers.FaultSerializer

    def get_queryset(self):
        if self.request is None:
            return models.Fault.objects.none()

        return models.Fault.objects.scope(self.request.user.userprofile)

    @action(methods=['get'], detail=False, url_path='user')
    def user_choices(self, request):
        response = {
            'choices': dict(models.Fault.USER_FILTER_CHOICES),
        }

        return Response(response, status=status.HTTP_200_OK)
