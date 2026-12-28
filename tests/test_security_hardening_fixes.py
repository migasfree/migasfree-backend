import os
import tempfile
from unittest.mock import MagicMock, patch

from celery.exceptions import TimeoutError as CeleryTimeoutError
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIRequestFactory, force_authenticate

from migasfree.client.models import Computer
from migasfree.client.views.token.computers import ComputerViewSet
from migasfree.client.views.token.messages import MessageViewSet
from migasfree.core.admin.domain import DomainAdmin
from migasfree.core.models import (
    BasicProperty,
    Domain,
    ExternalSource,
    PackageSet,
    Platform,
    Project,
    Store,
    UserProfile,
)
from migasfree.core.views.public import GetSourceFileView
from migasfree.core.views.safe import PMS_TASK_TIMEOUT_SECONDS, SafePackageViewSet
from migasfree.core.views.token.packages import PackageSetViewSet
from migasfree.core.views.token.users import UserProfileViewSet
from migasfree.hardware.views import SafeHardwareViewSet


class TestLowHardeningFixes(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'Computer ID'})
        self.platform = Platform.objects.create(name='Linux')
        self.project_a = Project.objects.create(
            name='ProjA',
            pms='apt',
            architecture='amd64',
            platform=self.platform,
        )
        self.project_b = Project.objects.create(
            name='ProjB',
            pms='apt',
            architecture='amd64',
            platform=self.platform,
        )
        self.store_a = Store.objects.create(name='StoreA', project=self.project_a)
        self.store_b = Store.objects.create(name='StoreB', project=self.project_b)
        self.superuser = UserProfile.objects.create_superuser(username='admin_hardening', password='pw')
        self.staff_user = UserProfile.objects.create_user(
            username='staff_hardening',
            password='pw',
            is_staff=True,
        )
        self.computer = Computer.objects.create(
            name='pc-hardening',
            uuid='11111111-1111-1111-1111-111111111111',
            project=self.project_a,
            ip_address='127.0.0.1',
            forwarded_ip_address='127.0.0.1',
        )

    def test_public_source_uses_get_client_ip_and_suppresses_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = ExternalSource.objects.create(
                name='ext-src',
                project=self.project_a,
                base_url='http://example.invalid',
                expire=1,
                frozen=False,
            )
            rel_dir = os.path.join(tmp, self.project_a.slug, 'EXTERNAL', source.slug)
            os.makedirs(rel_dir)
            meta_file = os.path.join(rel_dir, 'Release')
            with open(meta_file, 'wb') as fh:
                fh.write(b'old')
            os.utime(meta_file, (0, 0))

            request = self.factory.get(
                f'/src/{self.project_a.slug}/EXTERNAL/{source.slug}/Release',
                REMOTE_ADDR='10.0.0.5',
                HTTP_X_FORWARDED_FOR='203.0.113.9, 10.0.0.5',
            )
            with (
                override_settings(
                    MIGASFREE_PUBLIC_DIR=tmp,
                    MIGASFREE_NUM_PROXIES=1,
                    MIGASFREE_EXTERNAL_TRAILING_PATH='EXTERNAL',
                ),
                patch('migasfree.core.views.public.os.remove', side_effect=FileNotFoundError) as mock_remove,
                patch('migasfree.core.views.public.SourceFileService.handle_file_exists') as mock_exists,
                patch('migasfree.core.views.public.SourceFileService.handle_file_not_exists') as mock_missing,
            ):
                mock_exists.return_value = HttpResponse(status=status.HTTP_200_OK)
                mock_missing.return_value = HttpResponse(status=status.HTTP_200_OK)
                os.truncate(meta_file, 0)
                os.utime(meta_file, (0, 0))
                response = GetSourceFileView.as_view()(request)

            self.assertEqual(response.status_code, status.HTTP_200_OK)
            mock_remove.assert_called_once()
            mock_missing.assert_called_once()
            self.assertEqual(mock_missing.call_args[0][4], '10.0.0.5')

    def test_safe_package_get_package_data_timeout_and_cleanup(self):
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = tmp.name
            tmp.write(b'fake-pkg')

        uploaded = SimpleUploadedFile('no-standard-name.bin', b'fake-pkg')
        async_result = MagicMock()
        async_result.get.side_effect = CeleryTimeoutError('timeout')
        view = SafePackageViewSet()

        with (
            patch('migasfree.core.views.safe.Package.normalized_name', return_value=(None, None, None)),
            patch('migasfree.core.views.safe.save_tempfile', return_value=tmp_path),
            patch('migasfree.core.views.safe.tasks.package_metadata.apply_async', return_value=async_result),
            self.assertRaises(CeleryTimeoutError),
        ):
            view.get_package_data(uploaded, self.project_a)

        async_result.get.assert_called_once_with(timeout=PMS_TASK_TIMEOUT_SECONDS)
        self.assertFalse(os.path.exists(tmp_path))

    def test_safe_package_create_returns_504_on_timeout(self):
        uploaded = SimpleUploadedFile('weird.deb', b'fake-pkg')
        request = self.factory.post('/api/v1/safe/packages/', {'file': uploaded}, format='multipart')
        view = SafePackageViewSet.as_view({'post': 'create'})

        with (
            patch.object(
                SafePackageViewSet,
                'get_claims',
                return_value={
                    'project': self.project_a.name,
                    'store': self.store_a.name,
                    'is_package': True,
                },
            ),
            patch.object(SafePackageViewSet, 'create_response', side_effect=lambda msg: {'msg': msg}),
            patch('migasfree.core.views.safe.MimetypeValidator.__call__'),
            patch('migasfree.core.views.safe.Package.handle_uploaded_file'),
            patch.object(SafePackageViewSet, 'get_package_data', side_effect=CeleryTimeoutError('timeout')),
        ):
            response = view(request)

        self.assertEqual(response.status_code, status.HTTP_504_GATEWAY_TIMEOUT)

    def test_safe_hardware_rejects_invalid_payload_before_delete(self):
        view = SafeHardwareViewSet.as_view({'post': 'hardware'})
        invalid_payloads = ([], {}, None, 'invalid', [[]])
        for payload in invalid_payloads:
            request = self.factory.post('/api/v1/safe/hardware/', {}, format='json')
            with (
                patch.object(
                    SafeHardwareViewSet,
                    'get_claims',
                    return_value={'id': self.computer.id, 'hardware': payload},
                ),
                patch.object(SafeHardwareViewSet, 'verify_computer_identity'),
                patch.object(SafeHardwareViewSet, 'create_response', side_effect=lambda msg: {'msg': msg}),
                patch('migasfree.hardware.views.Node.objects.filter') as mock_filter,
                patch('migasfree.hardware.views.tasks.save_computer_hardware.delay') as mock_delay,
            ):
                response = view(request)

            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, msg=str(payload))
            mock_filter.assert_not_called()
            mock_delay.assert_not_called()

    def test_domain_admin_get_queryset_does_not_write_scope(self):
        domain_admin = DomainAdmin(Domain, AdminSite())
        request = self.factory.get('/admin/core/domain/')
        request.user = self.superuser
        with patch.object(UserProfile, 'update_scope') as mock_update:
            list(domain_admin.get_queryset(request))
        mock_update.assert_not_called()

    def test_missing_domain_admin_group_fails_softly(self):
        Group.objects.filter(name='Domain Admin').delete()
        self.assertFalse(self.staff_user.is_domain_admin())

        request = self.factory.get('/api/v1/token/users/domain-admins/')
        force_authenticate(request, user=self.superuser)
        response = UserProfileViewSet.as_view({'get': 'domain_admins'})(request)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, [])

    def test_packageset_create_rejects_mismatched_store_and_invalid_ids(self):
        view = PackageSetViewSet.as_view({'post': 'create'})

        bad_id_request = self.factory.post(
            '/api/v1/token/package-sets/',
            {
                'name': 'ps-bad',
                'project': 'not-an-int',
                'store': str(self.store_a.id),
                'files': [SimpleUploadedFile('a.deb', b'content')],
            },
            format='multipart',
        )
        force_authenticate(bad_id_request, user=self.superuser)
        bad_id_resp = view(bad_id_request)
        self.assertEqual(bad_id_resp.status_code, status.HTTP_400_BAD_REQUEST)

        mismatch_request = self.factory.post(
            '/api/v1/token/package-sets/',
            {
                'name': 'ps-mismatch',
                'project': str(self.project_a.id),
                'store': str(self.store_b.id),
                'files': [SimpleUploadedFile('a.deb', b'content')],
            },
            format='multipart',
        )
        force_authenticate(mismatch_request, user=self.superuser)
        mismatch_resp = view(mismatch_request)
        self.assertEqual(mismatch_resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_packageset_copy_rejects_non_integer_project(self):
        pset = PackageSet.objects.create(name='ps-copy', project=self.project_a, store=self.store_a)
        request = self.factory.post(
            f'/api/v1/token/package-sets/{pset.id}/copy/',
            {'project': 'abc'},
            format='json',
        )
        force_authenticate(request, user=self.superuser)
        response = PackageSetViewSet.as_view({'post': 'copy'})(request, pk=pset.id)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_message_destroy_rejects_non_integer_pk(self):
        request = self.factory.delete('/api/v1/token/messages/not-a-number/')
        force_authenticate(request, user=self.superuser)
        response = MessageViewSet.as_view({'delete': 'destroy'})(request, pk='not-a-number')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_computer_software_delete_requires_superuser(self):
        view_inv = ComputerViewSet.as_view({'delete': 'software_inventory'})
        view_hist = ComputerViewSet.as_view({'delete': 'software_history'})

        for view, path in (
            (view_inv, f'/api/v1/token/computers/{self.computer.id}/software/inventory/'),
            (view_hist, f'/api/v1/token/computers/{self.computer.id}/software/history/'),
        ):
            request = self.factory.delete(path)
            force_authenticate(request, user=self.staff_user)
            with patch.object(ComputerViewSet, 'get_object', return_value=self.computer):
                response = view(request, pk=self.computer.id)
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, msg=path)
