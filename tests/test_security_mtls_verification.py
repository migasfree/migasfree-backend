from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase, TestCase
from rest_framework import status

from migasfree.client.models import Computer
from migasfree.client.views.safe.computer import SafeComputerViewSet
from migasfree.core.mixins import SafeConnectionMixin
from migasfree.core.models import BasicProperty, Platform, Project


class TestSafeConnectionMtlsVerification(SimpleTestCase):
    def setUp(self):
        self.mixin = SafeConnectionMixin()
        self.factory = RequestFactory()
        self.uuid = '201F1C33-F9DD-4197-9773-67CF86B63A5C'
        self.valid_dn = f'/O=org/OU=COMPUTERS/CN={self.uuid}_123'

    def test_no_mtls_headers_allowed(self):
        req = self.factory.post('/api/v1/safe/computers/')
        self.mixin.verify_mtls_identity(req, self.uuid)

    def test_nginx_none_without_cn_allowed(self):
        req = self.factory.post('/api/v1/safe/computers/', HTTP_X_SSL_CLIENT_VERIFY='NONE')
        self.mixin.verify_mtls_identity(req, self.uuid)

    def test_haproxy_zero_and_nginx_success_with_matching_cn_allowed(self):
        for verify_val in ('0', 'SUCCESS', 'success'):
            with self.subTest(verify=verify_val):
                req = self.factory.post(
                    '/api/v1/safe/computers/',
                    HTTP_X_SSL_CLIENT_CN=self.valid_dn,
                    HTTP_X_SSL_CLIENT_VERIFY=verify_val,
                )
                self.mixin.verify_mtls_identity(req, self.uuid)

    def test_invalid_verify_status_rejected_with_or_without_cn(self):
        for verify_val in ('10', '18', 'FAILED:self-signed', 'NONE'):
            with self.subTest(verify=verify_val, with_cn=True):
                req = self.factory.post(
                    '/api/v1/safe/computers/',
                    HTTP_X_SSL_CLIENT_CN=self.valid_dn,
                    HTTP_X_SSL_CLIENT_VERIFY=verify_val,
                )
                with self.assertRaises(PermissionDenied):
                    self.mixin.verify_mtls_identity(req, self.uuid)

        for verify_val in ('10', '20', 'FAILED:expired'):
            with self.subTest(verify=verify_val, with_cn=False):
                req = self.factory.post('/api/v1/safe/computers/', HTTP_X_SSL_CLIENT_VERIFY=verify_val)
                with self.assertRaises(PermissionDenied):
                    self.mixin.verify_mtls_identity(req, self.uuid)

    def test_mismatched_cn_uuid_rejected(self):
        req = self.factory.post(
            '/api/v1/safe/computers/',
            HTTP_X_SSL_CLIENT_CN='/O=org/OU=COMPUTERS/CN=00000000-0000-0000-0000-000000000000_999',
            HTTP_X_SSL_CLIENT_VERIFY='0',
        )
        with self.assertRaises(PermissionDenied):
            self.mixin.verify_mtls_identity(req, self.uuid)

    def test_cn_present_without_verify_header_still_validates_uuid(self):
        req = self.factory.post('/api/v1/safe/computers/', HTTP_X_SSL_CLIENT_CN=self.valid_dn)
        self.mixin.verify_mtls_identity(req, self.uuid)

    def test_verify_computer_identity_rejects_unsubscribed(self):
        class _DummyComputer:
            id = 1
            uuid = '201F1C33-F9DD-4197-9773-67CF86B63A5C'
            project_id = 1
            status = 'unsubscribed'

        req = self.factory.post('/api/v1/safe/computers/')
        with self.assertRaises(PermissionDenied):
            self.mixin.verify_computer_identity(req, _DummyComputer(), check_project=False)
        # Explicit opt-in still works
        self.mixin.verify_computer_identity(req, _DummyComputer(), check_project=False, allow_unsubscribed=True)


class TestSafeComputerCreateHardening(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'COMPUTER ID'})
        self.platform = Platform.objects.create(name='SafeLinux')
        self.proj_a = Project.objects.create(
            name='SafeProjA', pms='apt', architecture='amd64', platform=self.platform, auto_register_computers=True
        )
        self.proj_b = Project.objects.create(
            name='SafeProjB', pms='apt', architecture='amd64', platform=self.platform, auto_register_computers=True
        )
        self.computer = Computer.objects.create(
            name='safe-pc-1',
            uuid='11111111-1111-1111-1111-111111111111',
            project=self.proj_a,
        )
        self.computer.status = 'assigned'
        self.computer.save(update_fields=['status'])

    def _call_create(self, project, claims):
        view = SafeComputerViewSet()
        view.project = project
        req = self.factory.post('/api/v1/safe/computers/')
        req.data = {'msg': 'dummy', 'project': project.name}
        with (
            patch.object(view, 'get_claims', return_value=claims),
            patch.object(view, 'create_response', side_effect=lambda d: {'msg': d}),
        ):
            return view.create(req)

    def test_blocks_unauthenticated_cross_project_hijack(self):
        resp = self._call_create(
            self.proj_b,
            {
                'uuid': self.computer.uuid,
                'name': self.computer.name,
                'ip_address': '10.0.0.10',
                'username': '',
                'password': '',
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.computer.refresh_from_db()
        self.assertEqual(self.computer.project_id, self.proj_a.id)

    def test_blocks_unauthenticated_unsubscribed_reactivation(self):
        self.computer.status = 'unsubscribed'
        self.computer.save(update_fields=['status'])
        resp = self._call_create(
            self.proj_a,
            {
                'uuid': self.computer.uuid,
                'name': self.computer.name,
                'ip_address': '10.0.0.10',
                'username': '',
                'password': '',
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.computer.refresh_from_db()
        self.assertEqual(self.computer.status, 'unsubscribed')
