from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase

from migasfree.core.mixins import SafeConnectionMixin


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
