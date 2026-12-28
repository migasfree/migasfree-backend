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

import ipaddress
import os

from django.conf import settings
from django.contrib import auth
from django.utils.translation import gettext
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import permissions as drf_permissions
from rest_framework import serializers, status, views
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from ...core.models import Platform, Project
from ...core.pms import get_available_pms
from ...secure import create_server_keys, generate_rsa_keys, gpg_get_key
from ...utils import get_client_ip, read_file
from .. import permissions


class PackagerKeysView(views.APIView):
    authentication_classes = ()
    permission_classes = (permissions.IsPackager,)

    @extend_schema(
        description='Returns the public and private keys needed to configure the Migasfree Client'
        ' so it can upload packages.',
        request=inline_serializer(
            name='PackagerKeysRequest',
            fields={
                'username': serializers.CharField(),
                'password': serializers.CharField(),
            },
        ),
        responses={
            status.HTTP_200_OK: inline_serializer(
                name='PackagerKeysResponse',
                fields={
                    settings.MIGASFREE_PUBLIC_KEY: serializers.CharField(),
                    settings.MIGASFREE_PACKAGER_PRI_KEY: serializers.CharField(),
                },
            )
        },
        tags=['public'],
    )
    def post(self, request):
        pub_server_key_file = os.path.join(settings.MIGASFREE_KEYS_DIR, settings.MIGASFREE_PUBLIC_KEY)
        if not os.path.exists(pub_server_key_file):
            create_server_keys()

        pub_server_key = read_file(pub_server_key_file)
        priv_packager_key = read_file(os.path.join(settings.MIGASFREE_KEYS_DIR, settings.MIGASFREE_PACKAGER_PRI_KEY))

        return Response(
            {settings.MIGASFREE_PUBLIC_KEY: pub_server_key, settings.MIGASFREE_PACKAGER_PRI_KEY: priv_packager_key}
        )


class ProjectKeysRateThrottle(AnonRateThrottle):
    scope = 'project_keys'


def _is_ip_allowed_for_autoregister(ip_address):
    allowed = getattr(settings, 'MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS', None)
    if not allowed:
        return True

    if not ip_address:
        return False

    try:
        ip_obj = ipaddress.ip_address(ip_address)
    except ValueError:
        return False

    for network in allowed:
        try:
            if ip_obj in ipaddress.ip_network(network, strict=False):
                return True
        except ValueError:
            continue

    return False


class ProjectKeysView(views.APIView):
    authentication_classes = ()
    permission_classes = (drf_permissions.AllowAny,)
    throttle_classes = (ProjectKeysRateThrottle,)
    user = None

    def get_object(self, name, pms, platform_name, architecture, ip_address):
        try:
            return Project.objects.get(name=name)
        except Project.DoesNotExist as exc:
            is_authorized_creator = bool(
                self.user
                and self.user.is_authenticated
                and (
                    self.user.is_superuser
                    or (self.user.has_perm('core.add_project') and self.user.has_perm('core.add_platform'))
                )
            )
            can_autocreate = (
                getattr(settings, 'MIGASFREE_ALLOW_PROJECT_AUTOCREATE', False)
                and settings.MIGASFREE_AUTOREGISTER
                and _is_ip_allowed_for_autoregister(ip_address)
            )
            if not is_authorized_creator and not can_autocreate:
                raise PermissionDenied() from exc

            platform = Platform.objects.get_or_create_from_client(platform_name, ip_address)
            if not platform:
                raise PermissionDenied() from exc

            project = Project.objects.register_from_client(name, pms, architecture, platform, ip_address)
            if not project:
                raise PermissionDenied() from exc

            return project

    @extend_schema(
        description='Returns the public and private keys needed to configure the Migasfree Client',
        request=inline_serializer(
            name='ProjectKeysRequest',
            fields={
                'username': serializers.CharField(),
                'password': serializers.CharField(),
                'project': serializers.CharField(),
                'pms': serializers.CharField(),
                'platform': serializers.CharField(),
                'architecture': serializers.CharField(),
            },
        ),
        responses={
            status.HTTP_200_OK: inline_serializer(
                name='ProjectKeysResponse',
                fields={
                    settings.MIGASFREE_PUBLIC_KEY: serializers.CharField(),
                    'migasfree-client.pri': serializers.CharField(),
                },
            )
        },
        tags=['public'],
    )
    def post(self, request):
        self.user = auth.authenticate(username=request.data.get('username'), password=request.data.get('password'))
        if self.user and not self.user.is_authenticated:
            raise PermissionDenied()

        ip_address = get_client_ip(request)  # notifications purpose only
        project_name = request.data.get('project')
        pms = request.data.get('pms')
        platform_name = request.data.get('platform')
        architecture = request.data.get('architecture')

        # FIXME why not validate model in create method?
        available_pms = dict(get_available_pms()).keys()
        if pms not in available_pms:
            return Response(
                {'error': gettext(f'PMS must be one of {available_pms}')}, status=status.HTTP_400_BAD_REQUEST
            )

        project = self.get_object(project_name, pms, platform_name, architecture, ip_address)

        if (
            not settings.MIGASFREE_AUTOREGISTER
            and not project.auto_register_computers
            and (self.user is None or (not self.user.is_superuser and not self.user.has_perm('client.add_computer')))
        ):
            raise PermissionDenied()

        if (
            (self.user is None or not self.user.is_authenticated)
            and settings.MIGASFREE_AUTOREGISTER
            and not _is_ip_allowed_for_autoregister(ip_address)
        ):
            raise PermissionDenied()

        priv_project_key_file = os.path.join(settings.MIGASFREE_KEYS_DIR, f'{project.slug}.pri')
        if not os.path.exists(priv_project_key_file):
            generate_rsa_keys(project.slug)

        pub_server_key_file = os.path.join(settings.MIGASFREE_KEYS_DIR, settings.MIGASFREE_PUBLIC_KEY)
        if not os.path.exists(pub_server_key_file):
            create_server_keys()

        pub_server_key = read_file(pub_server_key_file)
        priv_project_key = read_file(priv_project_key_file)

        return Response({settings.MIGASFREE_PUBLIC_KEY: pub_server_key, 'migasfree-client.pri': priv_project_key})


class RepositoriesKeysView(views.APIView):
    authentication_classes = ()
    permission_classes = (drf_permissions.AllowAny,)
    serializer_class = None

    @extend_schema(
        description='Returns the repositories public key',
        responses={
            status.HTTP_200_OK: inline_serializer(
                name='RepositoriesKeysResponse',
                fields={
                    'public_key': serializers.CharField(),
                },
            )
        },
        tags=['public'],
    )
    def get(self, request):
        return Response({'public_key': gpg_get_key('migasfree-repository')})
