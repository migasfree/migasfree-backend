import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import requests
from asgiref.testing import ApplicationCommunicator
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TransactionTestCase
from rest_framework import status
from rest_framework.test import APITestCase

from migasfree.client.consumers import TUNNEL_TICKET_PREFIX, TunnelConsumer
from migasfree.client.models import Computer
from migasfree.client.permissions import IsPackager
from migasfree.core.models import (
    BasicProperty,
    ClientAttribute,
    Platform,
    Project,
    Scope,
    UserProfile,
)


class _TunnelCommunicator(ApplicationCommunicator):
    def __init__(self, computer_id, query_string):
        super().__init__(
            TunnelConsumer.as_asgi(),
            {
                'type': 'websocket',
                'path': f'/ws/tunnel/computers/{computer_id}/',
                'query_string': query_string.encode('utf-8'),
                'headers': [],
                'subprotocols': [],
                'url_route': {'kwargs': {'computer_id': computer_id}},
            },
        )

    async def connect(self, timeout=1):
        await self.send_input({'type': 'websocket.connect'})
        response = await self.receive_output(timeout)
        if response['type'] == 'websocket.accept':
            return True, None
        return False, response.get('code', 1000)

    async def close_code_after_accept(self, timeout=1):
        await self.send_input({'type': 'websocket.connect'})
        msg = await self.receive_output(timeout)
        if msg['type'] == 'websocket.accept':
            msg = await self.receive_output(timeout)
        return msg.get('code')


class TestRemoteAccessTicketEndpoint(APITestCase):
    def setUp(self):
        cache.clear()
        self.prop_cid, _ = BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'COMPUTER ID'})
        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(
            name='TunnelProj', pms='apt', architecture='amd64', platform=self.platform
        )
        self.comp_a = Computer.objects.create(name='pc-ta', uuid='uuid-ta', project=self.project)
        self.comp_b = Computer.objects.create(name='pc-tb', uuid='uuid-tb', project=self.project)
        self.comp_a.status = 'assigned'
        self.comp_a.save(update_fields=['status'])
        self.comp_b.status = 'assigned'
        self.comp_b.save(update_fields=['status'])

        self.user = UserProfile.objects.create(
            username='tunnel_user', email='tu@test.com', password='secret', is_staff=True
        )
        attr_a, _ = ClientAttribute.objects.get_or_create(property_att=self.prop_cid, value=str(self.comp_a.id))
        self.comp_a.sync_attributes.add(attr_a)
        scope = Scope.objects.create(name='TunnelScopeA', user=self.user, domain=None)
        scope.included_attributes.add(attr_a)
        self.user.scope_preference = scope
        self.user.save(update_fields=['scope_preference'])

        self.client.force_authenticate(user=self.user)

    def test_requires_remote_access_permission_and_staff(self):
        # No permission
        resp = self.client.post(
            f'/api/v1/token/computers/{self.comp_a.id}/remote-access/ticket/',
            {'service': 'ssh'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

        # view_computer alone must NOT allow issuing tunnel tickets (reader)
        view_perm = Permission.objects.get(codename='view_computer')
        self.user.user_permissions.add(view_perm)
        resp_view_only = self.client.post(
            f'/api/v1/token/computers/{self.comp_a.id}/remote-access/ticket/',
            {'service': 'ssh'},
            format='json',
        )
        self.assertEqual(resp_view_only.status_code, status.HTTP_403_FORBIDDEN)

        # remote_access_computer without is_staff must NOT allow issuing tickets (migasfree-play)
        remote_perm = Permission.objects.get(codename='remote_access_computer')
        self.user.user_permissions.add(remote_perm)
        self.user = UserProfile.objects.get(pk=self.user.pk)
        self.client.force_authenticate(user=self.user)
        self.user.is_staff = False
        self.user.save(update_fields=['is_staff'])
        resp_non_staff = self.client.post(
            f'/api/v1/token/computers/{self.comp_a.id}/remote-access/ticket/',
            {'service': 'ssh'},
            format='json',
        )
        self.assertEqual(resp_non_staff.status_code, status.HTTP_403_FORBIDDEN)

    def test_issues_ticket_within_scope_and_blocks_out_of_scope_and_bad_service(self):
        view_perm = Permission.objects.get(codename='view_computer')
        remote_perm = Permission.objects.get(codename='remote_access_computer')
        self.user.user_permissions.add(view_perm, remote_perm)

        bad_scope = self.client.post(
            f'/api/v1/token/computers/{self.comp_b.id}/remote-access/ticket/',
            {'service': 'ssh'},
            format='json',
        )
        self.assertEqual(bad_scope.status_code, status.HTTP_404_NOT_FOUND)

        bad_service = self.client.post(
            f'/api/v1/token/computers/{self.comp_a.id}/remote-access/ticket/',
            {'service': 'ssh&evil=1'},
            format='json',
        )
        self.assertEqual(bad_service.status_code, status.HTTP_400_BAD_REQUEST)

        ok = self.client.post(
            f'/api/v1/token/computers/{self.comp_a.id}/remote-access/ticket/',
            {'service': 'vnc'},
            format='json',
        )
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        ticket = ok.json()['ticket']
        self.assertEqual(ok.json()['expires_in'], 30)
        stored = cache.get(f'{TUNNEL_TICKET_PREFIX}{ticket}')
        self.assertEqual(stored, {'user_id': self.user.id, 'computer_id': self.comp_a.id, 'service': 'vnc'})

    @patch('migasfree.client.views.token.computers.requests.get')
    def test_remote_access_hides_manager_exception_details(self, mock_get):
        view_perm = Permission.objects.get(codename='view_computer')
        remote_perm = Permission.objects.get(codename='remote_access_computer')
        self.user.user_permissions.add(view_perm, remote_perm)
        mock_get.side_effect = requests.ConnectionError('secret internal manager host 10.0.0.5')

        resp = self.client.get(f'/api/v1/token/computers/{self.comp_a.id}/remote-access/')
        self.assertEqual(resp.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(resp.json()['error'], 'Could not connect to manager')

    @patch('migasfree.client.views.token.computers.requests.get')
    def test_remote_access_get_requires_perm_and_filters_response(self, mock_get):
        view_perm = Permission.objects.get(codename='view_computer')
        self.user.user_permissions.add(view_perm)

        denied = self.client.get(f'/api/v1/token/computers/{self.comp_a.id}/remote-access/')
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        mock_get.assert_not_called()

        remote_perm = Permission.objects.get(codename='remote_access_computer')
        self.user.user_permissions.add(remote_perm)
        self.user = UserProfile.objects.get(pk=self.user.pk)
        self.client.force_authenticate(user=self.user)
        mock_resp = MagicMock(status_code=status.HTTP_200_OK)
        mock_resp.json.return_value = {
            'id': self.comp_a.id,
            'name': self.comp_a.name,
            'services': ['ssh', 'vnc'],
            'relay': 'wss://example.com/tunnel',
            'server_ip': '10.0.0.9',
            'client_cn': 'UUID_CERT-1',
        }
        mock_get.return_value = mock_resp

        ok = self.client.get(f'/api/v1/token/computers/{self.comp_a.id}/remote-access/')
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        data = ok.json()
        self.assertEqual(data['status'], 'online')
        self.assertEqual(data['services'], ['ssh', 'vnc'])
        self.assertNotIn('server_ip', data)
        self.assertNotIn('client_cn', data)

    def test_is_packager_requires_add_and_change_package(self):
        perm_change = Permission.objects.get(content_type__app_label='core', codename='change_package')
        perm_add = Permission.objects.get(content_type__app_label='core', codename='add_package')
        packager = UserProfile.objects.create_user(username='pkg_user', password='pw', is_staff=True)
        packager.user_permissions.add(perm_change)

        request = MagicMock(data={'username': 'pkg_user', 'password': 'pw'})
        permission = IsPackager()
        self.assertFalse(permission.has_permission(request, None))

        packager.user_permissions.add(perm_add)
        self.assertTrue(permission.has_permission(request, None))


class TestTunnelConsumerTickets(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.prop_cid, _ = BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'COMPUTER ID'})
        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(
            name='TunnelWsProj', pms='apt', architecture='amd64', platform=self.platform
        )
        self.computer = Computer.objects.create(name='pc-ws', uuid='uuid-ws', project=self.project)
        self.user = UserProfile.objects.create(
            username='ws_tunnel', email='wst@test.com', password='secret', is_active=True, is_staff=True
        )
        self.user.user_permissions.add(Permission.objects.get(codename='remote_access_computer'))

    def _put_ticket(self, ticket, computer_id=None, service='ssh', user_id=None):
        cache.set(
            f'{TUNNEL_TICKET_PREFIX}{ticket}',
            {
                'user_id': self.user.id if user_id is None else user_id,
                'computer_id': self.computer.id if computer_id is None else computer_id,
                'service': service,
            },
            timeout=30,
        )

    def test_ticket_is_single_use_and_strips_vnc_user(self):
        self._put_ticket('tok-once', service='vnc')
        self._put_ticket('tok-ssh', service='ssh')
        mock_upstream = AsyncMock()
        mock_upstream.__aiter__.return_value = iter([])

        async def run():
            with patch('migasfree.client.consumers.websockets.connect', new=AsyncMock(return_value=mock_upstream)) as mc:
                c1 = _TunnelCommunicator(self.computer.id, 'ticket=tok-once&service=vnc&user=secret%26x%3D1')
                ok, _ = await c1.connect()
                self.assertTrue(ok)
                called_url = mc.call_args.args[0]
                self.assertNotIn('username=', called_url)
                await c1.send_input({'type': 'websocket.disconnect', 'code': 1000})

                c_ssh = _TunnelCommunicator(self.computer.id, 'ticket=tok-ssh&service=ssh&user=admin.user-1')
                ok_ssh, _ = await c_ssh.connect()
                self.assertTrue(ok_ssh)
                self.assertIn('?service=ssh&username=admin.user-1', mc.call_args.args[0])
                await c_ssh.send_input({'type': 'websocket.disconnect', 'code': 1000})

                c2 = _TunnelCommunicator(self.computer.id, 'ticket=tok-once&service=vnc')
                code = await c2.close_code_after_accept()
                self.assertEqual(code, 4401)

        asyncio.run(run())

    def test_rejects_legacy_token_and_invalid_service(self):
        async def run():
            c1 = _TunnelCommunicator(self.computer.id, 'token=legacy-secret&service=ssh')
            self.assertEqual(await c1.close_code_after_accept(), 4000)

            self._put_ticket('tok-bad-svc', service='ssh')
            c2 = _TunnelCommunicator(self.computer.id, 'ticket=tok-bad-svc&service=ssh%26foo%3Dbar')
            self.assertEqual(await c2.close_code_after_accept(), 4000)

        asyncio.run(run())

    def test_rejects_mismatched_computer_or_inactive_user(self):
        self._put_ticket('tok-wrong-cid', computer_id=999999, service='ssh')
        inactive = UserProfile.objects.create(
            username='ws_inactive', email='wsi@test.com', password='secret', is_active=False
        )
        self._put_ticket('tok-inactive', service='ssh', user_id=inactive.id)

        async def run():
            c1 = _TunnelCommunicator(self.computer.id, 'ticket=tok-wrong-cid&service=ssh')
            self.assertEqual(await c1.close_code_after_accept(), 4401)

            c2 = _TunnelCommunicator(self.computer.id, 'ticket=tok-inactive&service=ssh')
            self.assertEqual(await c2.close_code_after_accept(), 4401)

        asyncio.run(run())

    def test_rejects_user_without_remote_access_permission_or_staff(self):
        no_perm_user = UserProfile.objects.create(
            username='ws_noperm', email='wsnp@test.com', password='secret', is_active=True, is_staff=True
        )
        no_perm_user.user_permissions.add(Permission.objects.get(codename='view_computer'))
        self._put_ticket('tok-noperm', service='ssh', user_id=no_perm_user.id)

        non_staff = UserProfile.objects.create(
            username='ws_nonstaff', email='wsns@test.com', password='secret', is_active=True, is_staff=False
        )
        non_staff.user_permissions.add(Permission.objects.get(codename='remote_access_computer'))
        self._put_ticket('tok-nonstaff', service='ssh', user_id=non_staff.id)

        async def run():
            c1 = _TunnelCommunicator(self.computer.id, 'ticket=tok-noperm&service=ssh')
            self.assertEqual(await c1.close_code_after_accept(), 4003)

            c2 = _TunnelCommunicator(self.computer.id, 'ticket=tok-nonstaff&service=ssh')
            self.assertEqual(await c2.close_code_after_accept(), 4003)

        asyncio.run(run())

    def test_rejects_invalid_ssh_username_and_allows_valid_username(self):
        self._put_ticket('tok-good-user', service='ssh')

        async def run():
            for bad_user in ('-oProxyCommand=id', 'user@host', 'root;id', 'a' * 65):
                c_bad = _TunnelCommunicator(self.computer.id, f'ticket=tok-unused&service=ssh&user={bad_user}')
                self.assertEqual(await c_bad.close_code_after_accept(), 4000, msg=bad_user)

            mock_ws = AsyncMock()
            mock_ws.__aiter__.return_value = []
            with patch('migasfree.client.consumers.websockets.connect', new=AsyncMock(return_value=mock_ws)) as mock_conn:
                c_good = _TunnelCommunicator(self.computer.id, 'ticket=tok-good-user&service=ssh&user=admin_1.test-ok')
                accepted, _ = await c_good.connect()
                self.assertTrue(accepted)
                self.assertIn('&username=admin_1.test-ok', mock_conn.call_args[0][0])

        asyncio.run(run())
