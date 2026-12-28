# Copyright (c) 2021-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2021-2026 Alberto Gacías <alberto@migasfree.org>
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

import asyncio
from contextlib import suppress

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework.authtoken.models import Token
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

from migasfree.core.models.user_profile import UserProfile

AUTH_TIMEOUT_SECONDS = 5
AUTH_FAILED_CLOSE_CODE = 4401
AUTH_FORBIDDEN_CLOSE_CODE = 4403


@database_sync_to_async
def authenticate_token(token_str):
    if not token_str or not isinstance(token_str, str):
        return None

    token_str = token_str.strip()
    if not token_str:
        return None

    try:
        token = Token.objects.select_related('user').get(key=token_str)
        if token.user.is_active:
            return token.user
    except Token.DoesNotExist:
        pass

    try:
        access_token = AccessToken(token_str)
        user_id = access_token.get('user_id')
        if user_id is not None:
            user = get_user_model().objects.filter(pk=user_id, is_active=True).first()
            if user:
                return user
    except (TokenError, ValueError, TypeError):
        pass

    return None


@database_sync_to_async
def is_authorized_for_global_alerts(user):
    if user.is_superuser:
        return True
    if not user.is_staff:
        return False
    profile = UserProfile.objects.filter(pk=user.pk).first()
    return bool(profile and profile.is_view_all())


class StatsConsumer(AsyncJsonWebsocketConsumer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.authenticated = False
        self._joined_group = False
        self._auth_timeout_task = None

    async def _auth_timeout(self):
        try:
            await asyncio.sleep(AUTH_TIMEOUT_SECONDS)
            if not self.authenticated:
                with suppress(Exception):
                    await self.send_json({'type': 'auth_error', 'detail': 'Authentication timeout'})
                await self.close(code=AUTH_FAILED_CLOSE_CODE)
        except asyncio.CancelledError:
            pass

    def _cancel_auth_timeout(self):
        if self._auth_timeout_task and not self._auth_timeout_task.done():
            self._auth_timeout_task.cancel()
        self._auth_timeout_task = None

    async def connect(self):
        await self.accept()

        if not getattr(settings, 'MIGASFREE_ALERTS_WS_REQUIRE_AUTH', True):
            self.authenticated = True
            await self.channel_layer.group_add('stats', self.channel_name)
            self._joined_group = True
            return

        self._auth_timeout_task = asyncio.ensure_future(self._auth_timeout())

    async def receive_json(self, content, **kwargs):
        if self.authenticated:
            return

        if not isinstance(content, dict) or content.get('type') != 'auth':
            await self.send_json({'type': 'auth_error', 'detail': 'Authentication required'})
            await self.close(code=AUTH_FAILED_CLOSE_CODE)
            return

        user = await authenticate_token(content.get('token'))
        if not user:
            await self.send_json({'type': 'auth_error', 'detail': 'Invalid token'})
            await self.close(code=AUTH_FAILED_CLOSE_CODE)
            return

        if not await is_authorized_for_global_alerts(user):
            self._cancel_auth_timeout()
            await self.send_json({'type': 'auth_error', 'detail': 'Forbidden'})
            await self.close(code=AUTH_FORBIDDEN_CLOSE_CODE)
            return

        self._cancel_auth_timeout()
        self.scope['user'] = user
        self.authenticated = True
        await self.channel_layer.group_add('stats', self.channel_name)
        self._joined_group = True
        await self.send_json({'type': 'auth_ok'})

    async def disconnect(self, code):
        self._cancel_auth_timeout()
        if self._joined_group:
            await self.channel_layer.group_discard('stats', self.channel_name)
            self._joined_group = False

    async def send_alerts(self, event):
        if self.authenticated:
            await self.send_json(event['text'])
