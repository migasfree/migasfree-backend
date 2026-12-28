import asyncio
import re
import urllib.parse
from contextlib import suppress

import websockets
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied

from migasfree.core.models.user_profile import UserProfile

ALLOWED_TUNNEL_SERVICES = frozenset({'ssh', 'vnc', 'exec'})
TUNNEL_TICKET_TTL_SECONDS = 30
TUNNEL_TICKET_PREFIX = 'tunnel_ticket:'
SSH_USERNAME_RE = re.compile(r'^[a-zA-Z0-9._][a-zA-Z0-9._-]{0,63}$')
WS_CLOSE_BAD_REQUEST = 4000


@database_sync_to_async
def consume_tunnel_ticket(ticket, computer_id, service):
    if not ticket or not isinstance(ticket, str):
        return None

    key = f'{TUNNEL_TICKET_PREFIX}{ticket.strip()}'
    payload = cache.get(key)
    if not isinstance(payload, dict):
        return None

    # Delete immediately; in Redis/LocMemCache only the first caller gets a truthy return
    if not cache.delete(key):
        return None

    if str(payload.get('computer_id')) != str(computer_id):
        return None
    if payload.get('service') != service:
        return None

    user_id = payload.get('user_id')
    if user_id is None:
        return None

    return get_user_model().objects.filter(pk=user_id, is_active=True).first()


@database_sync_to_async
def validate_user_scope(user, computer_id):
    if not user.is_superuser and not (user.is_staff and user.has_perm('client.remote_access_computer')):
        return False

    try:
        profile = UserProfile.objects.get(id=user.id)
        profile.check_scope(computer_id)
        return True
    except (UserProfile.DoesNotExist, PermissionDenied):
        return False


class TunnelConsumer(AsyncWebsocketConsumer):
    channel_layer_alias = None

    async def connect(self):
        self.computer_id = self.scope['url_route']['kwargs']['computer_id']

        query_string = self.scope.get('query_string', b'').decode('utf-8')
        query_params = urllib.parse.parse_qs(query_string)

        ticket = query_params.get('ticket', [None])[0]
        service = (query_params.get('service', [''])[0] or '').strip().lower()
        username = query_params.get('user', [None])[0] if service == 'ssh' else None

        if not ticket or service not in ALLOWED_TUNNEL_SERVICES:
            await self.accept()
            await self.close(code=WS_CLOSE_BAD_REQUEST)
            return

        if service == 'ssh' and username and not SSH_USERNAME_RE.fullmatch(username):
            await self.accept()
            await self.close(code=WS_CLOSE_BAD_REQUEST)
            return

        user = await consume_tunnel_ticket(ticket, self.computer_id, service)
        if not user:
            await self.accept()
            await self.close(code=4401)
            return

        is_authorized = await validate_user_scope(user, self.computer_id)
        if not is_authorized:
            await self.accept()
            await self.close(code=4003)
            return

        manager_url = settings.MIGASFREE_MANAGER_URL
        ws_base = manager_url.replace('http://', 'ws://').replace('https://', 'wss://').rstrip('/')
        upstream_url = (
            f'{ws_base}/manager/v1/private/tunnel/ws/agents/{self.computer_id}'
            f'?service={urllib.parse.quote(service, safe="")}'
        )
        if username:
            upstream_url += f'&username={urllib.parse.quote(username, safe="")}'

        headers = {'X-SSL-Client-CN': f'CN=manager,OU=ADMINS,O={settings.MIGASFREE_FQDN}'}
        try:
            self.upstream = await websockets.connect(upstream_url, additional_headers=headers)
        except Exception:
            await self.accept()
            await self.close(code=4004)
            return

        await self.accept()
        self.upstream_task = asyncio.ensure_future(self.forward_upstream())

    async def disconnect(self, close_code):
        if hasattr(self, 'upstream_task'):
            self.upstream_task.cancel()
        if hasattr(self, 'upstream'):
            with suppress(Exception):
                await self.upstream.close()

    async def receive(self, text_data=None, bytes_data=None):
        if hasattr(self, 'upstream'):
            if text_data is not None:
                await self.upstream.send(text_data)
            elif bytes_data is not None:
                await self.upstream.send(bytes_data)

    async def forward_upstream(self):
        try:
            async for message in self.upstream:
                if isinstance(message, bytes):
                    await self.send(bytes_data=message)
                else:
                    await self.send(text_data=message)
        except websockets.exceptions.ConnectionClosed:
            pass
        except asyncio.CancelledError:
            pass
        finally:
            with suppress(Exception):
                await self.close()
