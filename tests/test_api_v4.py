import json
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpRequest
from django.test import TestCase, override_settings

from migasfree.api_v4 import errmfs
from migasfree.api_v4.api import get_computer, register_computer, upload_computer_info
from migasfree.api_v4.api.packages import get_package_data, upload_server_set
from migasfree.api_v4.views.client_api import api_v4
from migasfree.api_v4.views.public_api import computer_label, get_computer_info, get_key_repositories
from migasfree.client.models import Computer
from migasfree.core.models import (
    Attribute,
    BasicProperty,
    Domain,
    PackageSet,
    Platform,
    Project,
    Property,
    UserProfile,
)
from migasfree.core.views.safe import PMS_TASK_TIMEOUT_SECONDS
from migasfree.utils import uuid_change_format


class TestComputerAPI(TestCase):
    @classmethod
    def setUpTestData(cls):
        property_att = Property.objects.create(
            prefix='SET',
            sort='basic',
            name='Attribute Set',
            enabled=True,
            kind='N',
            language=1,
            code="print 'All Systems'",
        )
        Property.objects.create(prefix='HST', name='Hostname')
        Attribute.objects.create(description='', value='All Systems', property_att=property_att)

        cls.user = UserProfile.objects.create(
            username='test', email='test@test.com', password='test', is_superuser=True
        )

        platform = Platform.objects.create(name='Linux')
        project = Project.objects.create(name='Vitalinux', platform=platform, pms='apt', architecture='amd64')

        cls.computer1 = Computer.objects.create(
            uuid='12345678-1234-1234-1234-123456789012',
            name='Computer1',
            project=project,
        )
        cls.computer1.mac_address = '001122334455'
        cls.computer1.save()

        cls.computer2 = Computer.objects.create(
            uuid='01234567-0123-0123-0123-012345678901',
            name='Computer2',
            project=project,
        )
        cls.computer2.mac_address = '667788990011'
        cls.computer2.save()

        cls.computer3 = Computer.objects.create(
            uuid='00000000-9999-9999-9999-999999999999',
            name='Computer3',
            project=project,
        )
        cls.computer3.mac_address = '999999999999'
        cls.computer3.save()

    def test_get_computer_by_uuid(self):
        computer = get_computer(None, self.computer1.uuid)
        assert computer == self.computer1

    def test_get_computer_by_uuid_endian_format_changed(self):
        computer = get_computer(None, uuid_change_format(self.computer1.uuid))
        assert computer == self.computer1

    def test_get_computer_by_mac_address(self):
        computer = get_computer(None, self.computer3.uuid)
        assert computer == self.computer3

    def test_get_computer_by_name_compatibility_mode(self):
        computer = get_computer(self.computer1.name, self.computer1.uuid)
        assert computer == self.computer1

    def test_get_computer_by_name_compatibility_mode_client_lt_3(self):
        computer = get_computer(self.computer1.name, '01234567-0123-0123-0123-012345678901')
        assert computer == self.computer2

    def test_get_computer_not_found(self):
        computer = get_computer(None, '12345678-1234-1234-1234-123456789013')
        assert computer is None

    def test_get_computer_invalid_uuid(self):
        computer = get_computer(None, '12345678-1234-1234-1234-12345678901')
        assert computer is None

    def test_get_computer_invalid_name_and_uuid(self):
        computer = get_computer('Invald name', '12345678-1234-1234-1234-12345678901')
        assert computer is None

    def test_upload_computer_info_ok(self):
        request = HttpRequest()
        request.method = 'POST'

        data = {
            'upload_computer_info': {
                'computer': {
                    'hostname': 'localhost',
                    'ip': '127.0.0.1',
                    'platform': 'Linux',
                    'project': 'Vitalinux',
                    'user': 'tux',
                    'user_fullname': 'tux',
                },
                'attributes': {'HST': 'localhost'},
            }
        }

        response = upload_computer_info(
            request, 'localhost', '12345678-1234-1234-1234-12345678901', self.computer1, data
        )
        response = response['upload_computer_info.return']

        assert isinstance(response, dict)
        assert 'faultsdef' in response
        assert 'repositories' in response
        assert 'packages' in response
        assert 'devices' in response
        assert 'base' in response
        assert 'hardware_capture' in response

    def test_resgister_computer(self):
        request = HttpRequest()
        request.method = 'POST'

        uuid = '12345678-1234-1234-1234-123456789015'
        platform_name = 'Apple'
        project_name = 'Leopard'
        computer_name = 'number5'
        data = {
            'username': self.user.username,
            'password': 'test',
            'platform': platform_name,
            'project': project_name,
            'pms': 'apt',
            'fqdn': f'{computer_name}.domain.com',
            'name': computer_name,
            'uuid': uuid,
            'ip': '192.168.1.22',
        }

        register_computer(request, computer_name, uuid, None, data)

        self.assertEqual(Platform.objects.filter(name=platform_name).exists(), True)
        self.assertEqual(Project.objects.filter(name=project_name).exists(), True)
        self.assertEqual(Computer.objects.filter(name=computer_name).exists(), True)

    @override_settings(MIGASFREE_AUTOREGISTER=True, MIGASFREE_ALLOW_PROJECT_AUTOCREATE=False)
    def test_unauthenticated_cannot_autocreate_project_or_platform(self):
        request = HttpRequest()
        request.method = 'POST'
        data = {
            'username': '',
            'password': '',
            'platform': 'EvilOS',
            'project': 'EvilProj',
            'pms': 'apt',
            'fqdn': 'evil.local',
            'ip': '192.168.1.50',
        }
        resp = register_computer(request, 'evil-pc', '12345678-0000-0000-0000-000000000099', None, data)
        self.assertEqual(resp['register_computer.return']['errmfs']['code'], errmfs.CAN_NOT_REGISTER_COMPUTER)
        self.assertFalse(Platform.objects.filter(name='EvilOS').exists())
        self.assertFalse(Project.objects.filter(name='EvilProj').exists())

    @override_settings(
        MIGASFREE_AUTOREGISTER=True,
        MIGASFREE_ALLOW_PROJECT_AUTOCREATE=True,
        MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS=['10.0.0.0/8'],
    )
    def test_unauthenticated_blocked_outside_allowed_networks(self):
        request = HttpRequest()
        request.method = 'POST'
        request.META['REMOTE_ADDR'] = '203.0.113.10'
        data = {
            'username': '',
            'password': '',
            'platform': 'Linux',
            'project': 'Vitalinux',
            'pms': 'apt',
            'fqdn': 'pc.local',
            'ip': '203.0.113.10',
        }
        resp = register_computer(request, 'outside-pc', '12345678-0000-0000-0000-000000000098', None, data)
        self.assertEqual(resp['register_computer.return']['errmfs']['code'], errmfs.CAN_NOT_REGISTER_COMPUTER)

    @override_settings(MIGASFREE_AUTOREGISTER=True, MIGASFREE_ALLOW_PROJECT_AUTOCREATE=True)
    def test_invalid_pms_rejected_on_project_autocreate(self):
        request = HttpRequest()
        request.method = 'POST'
        data = {
            'username': '',
            'password': '',
            'platform': 'Linux',
            'project': 'BadPmsProj',
            'pms': 'invalid-pms',
            'fqdn': 'pc.local',
            'ip': '127.0.0.1',
        }
        resp = register_computer(request, 'badpms-pc', '12345678-0000-0000-0000-000000000097', None, data)
        self.assertEqual(resp['register_computer.return']['errmfs']['code'], errmfs.CAN_NOT_REGISTER_COMPUTER)
        self.assertFalse(Project.objects.filter(name='BadPmsProj').exists())

    @override_settings(MIGASFREE_AUTOREGISTER=True, MIGASFREE_ALLOW_PROJECT_AUTOCREATE=False)
    def test_cross_project_hijack_blocked_in_register_and_sync(self):
        other_project = Project.objects.create(
            name='OtherProj',
            platform=self.computer1.project.platform,
            pms='apt',
            architecture='amd64',
            auto_register_computers=True,
        )
        request = HttpRequest()
        request.method = 'POST'
        resp_reg = register_computer(
            request,
            self.computer1.name,
            self.computer1.uuid,
            self.computer1,
            {'username': '', 'password': '', 'platform': 'Linux', 'project': other_project.name, 'pms': 'apt'},
        )
        self.assertEqual(resp_reg['register_computer.return']['errmfs']['code'], errmfs.CAN_NOT_REGISTER_COMPUTER)

        resp_sync = upload_computer_info(
            request,
            self.computer1.name,
            self.computer1.uuid,
            self.computer1,
            {
                'upload_computer_info': {
                    'computer': {'platform': 'Linux', 'project': other_project.name, 'user': 'tux'},
                    'attributes': {},
                }
            },
        )
        self.assertEqual(resp_sync['upload_computer_info.return']['errmfs']['code'], errmfs.CAN_NOT_REGISTER_COMPUTER)
        self.computer1.refresh_from_db()
        self.assertEqual(self.computer1.project.name, 'Vitalinux')

    @override_settings(MIGASFREE_AUTOREGISTER=False, MIGASFREE_ALLOW_PROJECT_AUTOCREATE=False)
    def test_failed_register_logs_failure_not_success(self):
        request = HttpRequest()
        request.method = 'POST'
        request.META['REMOTE_ADDR'] = '127.0.0.1'
        payload = json.dumps(
            {
                'register_computer': {
                    'username': 'bad\r\nuser',
                    'password': 'wrong',
                    'platform': 'NewOS',
                    'project': 'NewProj',
                    'pms': 'apt',
                }
            }
        ).encode('utf-8')
        request.FILES['message'] = SimpleUploadedFile('pc.12345678-0000-0000-0000-000000000077.register_computer', payload)
        with self.assertLogs('migasfree', level='WARNING') as logs:
            api_v4(request)
        joined = '\n'.join(logs.output)
        self.assertIn('Register failed', joined)
        self.assertNotIn('Register success', joined)
        self.assertNotIn('bad\r\nuser', joined)

    def test_unsubscribed_scope_and_ip_allowlist_in_register_computer(self):
        BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'Computer ID'})
        # 1. Unsubscribed computer cannot re-register
        self.computer1.status = 'unsubscribed'
        self.computer1.save(update_fields=['status'])
        req = HttpRequest()
        req.method = 'POST'
        req.META['REMOTE_ADDR'] = '10.0.0.5'
        with override_settings(MIGASFREE_AUTOREGISTER=True, MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS=[]):
            resp_unsub = register_computer(
                req,
                self.computer1.name,
                self.computer1.uuid,
                self.computer1,
                {'username': '', 'password': '', 'platform': 'Linux', 'project': 'Vitalinux', 'pms': 'apt'},
            )
        self.assertEqual(resp_unsub['register_computer.return']['errmfs']['code'], errmfs.UNSUBSCRIBED_COMPUTER)

        # 2. IP allowlist enforced even when global MIGASFREE_AUTOREGISTER=False and project allows it
        self.computer1.status = 'intended'
        self.computer1.save(update_fields=['status'])
        self.computer1.project.auto_register_computers = True
        self.computer1.project.save(update_fields=['auto_register_computers'])
        with override_settings(
            MIGASFREE_AUTOREGISTER=False,
            MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS=['192.168.100.0/24'],
        ):
            resp_ip = register_computer(
                req,
                'new-pc',
                '12345678-0000-0000-0000-000000000088',
                None,
                {'username': '', 'password': '', 'platform': 'Linux', 'project': 'Vitalinux', 'pms': 'apt'},
            )
        self.assertEqual(resp_ip['register_computer.return']['errmfs']['code'], errmfs.CAN_NOT_REGISTER_COMPUTER)

        # 3. Domain-scoped user cannot hijack out-of-scope computer into domain_preference
        dom = Domain.objects.create(name='R3-H04-Dom')
        scoped = UserProfile.objects.create_user(username='r3_h04_user', password='pw', is_superuser=False)
        scoped.domains.add(dom)
        scoped.domain_preference = dom
        scoped.save()
        scoped.user_permissions.add(Permission.objects.get(codename='change_computer'))
        scoped.user_permissions.add(Permission.objects.get(codename='add_computer'))
        with override_settings(MIGASFREE_AUTOREGISTER=False, MIGASFREE_AUTOREGISTER_ALLOWED_NETWORKS=[]):
            resp_scope = register_computer(
                req,
                self.computer1.name,
                self.computer1.uuid,
                self.computer1,
                {
                    'username': 'r3_h04_user',
                    'password': 'pw',
                    'platform': 'Linux',
                    'project': 'Vitalinux',
                    'pms': 'apt',
                },
            )
        self.assertEqual(resp_scope['register_computer.return']['errmfs']['code'], errmfs.USER_DOES_NOT_HAVE_PERMISSION)
        self.assertEqual(dom.included_attributes.count(), 0)

    def test_get_package_data_uses_timeout_and_suppresses_missing_tempfile(self):
        uploaded = SimpleUploadedFile('no-standard-name.bin', b'fake-pkg')
        async_result = MagicMock()
        async_result.get.return_value = {'name': 'pkg', 'version': '1.0', 'architecture': 'amd64'}

        with (
            patch('migasfree.api_v4.api.packages.Package.normalized_name', return_value=(None, None, None)),
            patch('migasfree.api_v4.api.packages.save_tempfile', return_value='/tmp/missing-v4-pkg'),
            patch('migasfree.api_v4.api.packages.package_metadata.apply_async', return_value=async_result),
            patch('migasfree.api_v4.api.packages.os.remove', side_effect=FileNotFoundError),
        ):
            name, version, arch = get_package_data(uploaded, self.computer1.project)

        async_result.get.assert_called_once_with(timeout=PMS_TASK_TIMEOUT_SECONDS)
        self.assertEqual((name, version, arch), ('pkg', '1.0', 'amd64'))

    def test_upload_server_set_rejects_traversal_packageset(self):
        req = HttpRequest()
        req.FILES['package'] = SimpleUploadedFile('pkg_1.0_amd64.deb', b'fake-deb')
        resp = upload_server_set(
            req,
            self.computer1.name,
            self.computer1.uuid,
            self.computer1,
            {'project': self.computer1.project.name, 'store': 'third', 'packageset': '../escape'},
        )
        self.assertEqual(resp['upload_server_set.return']['errmfs']['code'], errmfs.GENERIC)
        self.assertFalse(PackageSet.objects.filter(name='../escape').exists())

    def test_client_api_unwrap_uses_project_slug(self):
        mixed_project = Project.objects.create(
            name='Ubuntu-24.04',
            pms='apt',
            architecture='amd64',
            platform=self.computer1.project.platform,
        )
        comp = Computer.objects.create(
            name='pc-slug',
            uuid='22222222-2222-2222-2222-222222222222',
            project=mixed_project,
            ip_address='127.0.0.1',
            forwarded_ip_address='127.0.0.1',
        )
        msg_name = f'{comp.name}.{comp.uuid}.upload_computer_info'
        req = HttpRequest()
        req.method = 'POST'
        req.META['REMOTE_ADDR'] = '127.0.0.1'
        req.FILES['message'] = SimpleUploadedFile(msg_name, b'payload')

        with (
            patch('migasfree.api_v4.views.client_api.SafeConnectionMixin.verify_mtls_identity'),
            patch(
                'migasfree.api_v4.views.client_api.unwrap',
                return_value={'errmfs': {'code': errmfs.INVALID_SIGNATURE, 'info': 'bad'}},
            ) as mock_unwrap,
            patch('migasfree.api_v4.views.client_api.wrap_command_result', return_value=b'ok'),
        ):
            api_v4(req)

        self.assertEqual(mock_unwrap.call_args.args[1], mixed_project.slug)
        self.assertNotEqual(mixed_project.slug, mixed_project.name)

    def test_public_api_views_apply_rate_limiting(self):
        cache.clear()
        rates = {'anon': '1/minute', 'user': '1000/minute', 'project_keys': '1/minute'}
        req = HttpRequest()
        req.META['REMOTE_ADDR'] = '198.51.100.7'
        req.META['SERVER_NAME'] = 'testserver'
        req.META['SERVER_PORT'] = '80'

        with (
            override_settings(REST_FRAMEWORK={'DEFAULT_THROTTLE_RATES': rates}),
            patch('migasfree.api_v4.views.public_api.get_computer', return_value=self.computer1),
            patch('migasfree.api_v4.views.public_api.gpg_get_key', return_value='PUBKEY'),
        ):
            self.assertEqual(get_computer_info(req, self.computer1.uuid).status_code, 200)
            resp_info = get_computer_info(req, self.computer1.uuid)
            self.assertEqual(resp_info.status_code, 429)
            self.assertEqual(resp_info['Retry-After'], '60')

            cache.clear()
            self.assertEqual(computer_label(req, self.computer1.uuid).status_code, 200)
            self.assertEqual(computer_label(req, self.computer1.uuid).status_code, 429)

            self.assertEqual(get_key_repositories(req).status_code, 200)
            resp_key = get_key_repositories(req)
            self.assertEqual(resp_key.status_code, 429)
            self.assertEqual(resp_key['Retry-After'], '60')
