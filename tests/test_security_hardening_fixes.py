import os
import tempfile
from unittest.mock import MagicMock, patch

from celery.exceptions import TimeoutError as CeleryTimeoutError
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, SuspiciousFileOperation, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIRequestFactory, force_authenticate

from migasfree.api_v4.api.packages import upload_server_package
from migasfree.client.models import Computer
from migasfree.client.views.safe.computer import SafeComputerViewSet
from migasfree.client.views.safe.transmission import SafeSynchronizationView
from migasfree.client.views.token.computers import ComputerViewSet
from migasfree.client.views.token.messages import MessageViewSet
from migasfree.core.admin.domain import DomainAdmin
from migasfree.core.admin.user import UserProfileAdmin
from migasfree.core.models import (
    BasicProperty,
    Deployment,
    Domain,
    ExternalSource,
    PackageSet,
    Platform,
    Project,
    Store,
    UserProfile,
)
from migasfree.core.models.deployment import pre_delete_deployment
from migasfree.core.models.project import delete_project
from migasfree.core.models.store import delete_store
from migasfree.core.views.public import GetSourceFileView
from migasfree.core.views.safe import PMS_TASK_TIMEOUT_SECONDS, SafePackageViewSet
from migasfree.core.views.token.packages import PackageSetViewSet
from migasfree.core.views.token.users import UserProfileViewSet
from migasfree.hardware.models import Node
from migasfree.hardware.tasks import MAX_HARDWARE_DEPTH, _collect_hardware_nodes, save_computer_hardware
from migasfree.hardware.views import SafeHardwareViewSet
from migasfree.stats.tasks import add_finished_schedule_deployments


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

    def test_add_finished_schedule_deployments_handles_empty_timeline(self):
        dep = MagicMock()
        dep.schedule_timeline.return_value = None
        con = MagicMock()
        with (
            patch('migasfree.stats.tasks.get_redis_connection', return_value=con),
            patch.object(Deployment.objects, 'filter', return_value=[dep]),
        ):
            add_finished_schedule_deployments()

        self.assertEqual(con.hset.call_args.kwargs['mapping']['result'], 0)

    def test_user_profile_admin_activate_action_and_preferences_security(self):
        admin_obj = UserProfileAdmin(UserProfile, AdminSite())
        perm = Permission.objects.get(content_type__app_label='core', codename='change_userprofile')
        self.staff_user.user_permissions.add(perm)

        request = self.factory.get('/admin/core/userprofile/')
        request.user = self.staff_user
        self.assertNotIn('activate_users', admin_obj.get_actions(request))

        staff_form = admin_obj.get_form(request, obj=self.staff_user, change=True)
        self.assertIn('domain_preference', staff_form.base_fields)
        self.assertIn('scope_preference', staff_form.base_fields)
        self.assertTrue(staff_form.base_fields['domain_preference'].disabled)
        self.assertTrue(staff_form.base_fields['scope_preference'].disabled)
        self.assertEqual(list(admin_obj.get_queryset(request)), [self.staff_user])

        request.user = self.superuser
        self.assertIn('activate_users', admin_obj.get_actions(request))
        admin_form = admin_obj.get_form(request, obj=self.staff_user, change=True)
        self.assertFalse(admin_form.base_fields['domain_preference'].disabled)
        self.assertFalse(admin_form.base_fields['scope_preference'].disabled)

    def test_api_v4_upload_server_package_does_not_double_write_on_create(self):
        uploaded = SimpleUploadedFile('pkg_1.0_amd64.deb', b'fake-deb')
        request = self.factory.post('/api/', {'package': uploaded}, format='multipart')

        with (
            patch('migasfree.api_v4.api.packages.MimetypeValidator.__call__'),
            patch('migasfree.api_v4.api.packages._get_or_create_package', return_value=(MagicMock(), True)),
            patch('migasfree.api_v4.api.packages.Package.handle_uploaded_file') as mock_handle,
        ):
            upload_server_package(
                request,
                'pkg',
                self.computer.uuid,
                self.computer,
                {'project': self.project_a.name, 'store': self.store_a.name},
            )

        mock_handle.assert_not_called()

    def test_safe_sync_view_handles_none_sync_user(self):
        self.computer.sync_user = None
        self.computer.save(update_fields=['sync_user'])
        request = self.factory.post('/api/v1/safe/synchronizations/', {}, format='json')
        view = SafeSynchronizationView.as_view()

        with (
            patch.object(
                SafeSynchronizationView,
                'get_claims',
                return_value={
                    'id': self.computer.id,
                    'start_date': '2026-01-01T00:00:00Z',
                    'consumer': 'test',
                    'pms_status_ok': True,
                },
            ),
            patch.object(SafeSynchronizationView, 'verify_computer_identity'),
            patch.object(SafeSynchronizationView, 'create_response', side_effect=lambda msg: {'msg': msg}),
            patch('migasfree.client.views.safe.transmission.add_computer_message'),
            patch.object(SafeSynchronizationView, 'project', self.project_a),
        ):
            response = view(request)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_safe_attributes_rejects_non_dict_sync_attributes_without_clearing(self):
        request = self.factory.post('/api/v1/safe/computers/attributes/', {}, format='json')
        view = SafeComputerViewSet.as_view({'post': 'attributes'})

        with (
            patch.object(
                SafeComputerViewSet,
                'get_claims',
                return_value={
                    'id': self.computer.id,
                    'name': self.computer.name,
                    'ip_address': '127.0.0.1',
                    'uuid': self.computer.uuid,
                    'sync_user': 'testuser',
                    'sync_fullname': 'Test User',
                    'sync_attributes': None,
                },
            ),
            patch.object(SafeComputerViewSet, 'verify_computer_identity'),
            patch.object(SafeComputerViewSet, 'create_response', side_effect=lambda msg: {'msg': msg}),
            patch('migasfree.client.views.safe.computer.add_computer_message') as mock_msg,
            patch('migasfree.client.views.safe.computer.is_computer_changed') as mock_changed,
            patch('migasfree.client.views.safe.computer.get_user_or_create') as mock_user,
            patch.object(self.computer.sync_attributes, 'clear') as mock_clear,
            patch.object(SafeComputerViewSet, 'project', self.project_a),
        ):
            response = view(request)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        mock_msg.assert_not_called()
        mock_changed.assert_not_called()
        mock_user.assert_not_called()
        mock_clear.assert_not_called()

    def test_safe_attributes_verifies_new_uuid_mtls_before_mutating(self):
        request = self.factory.post('/api/v1/safe/computers/attributes/', {}, format='json')
        view = SafeComputerViewSet.as_view({'post': 'attributes'})

        with (
            patch.object(
                SafeComputerViewSet,
                'get_claims',
                return_value={
                    'id': self.computer.id,
                    'name': self.computer.name,
                    'ip_address': '127.0.0.1',
                    'uuid': '99999999-9999-9999-9999-999999999999',
                    'sync_user': 'testuser',
                    'sync_fullname': 'Test User',
                    'sync_attributes': {},
                },
            ),
            patch.object(SafeComputerViewSet, 'verify_computer_identity'),
            patch.object(SafeComputerViewSet, 'verify_mtls_identity', side_effect=PermissionDenied('bad cert')),
            patch.object(SafeComputerViewSet, 'create_response', side_effect=lambda msg: {'msg': msg}),
            patch('migasfree.client.views.safe.computer.add_computer_message') as mock_msg,
            patch('migasfree.client.views.safe.computer.is_computer_changed') as mock_changed,
            patch('migasfree.client.views.safe.computer.get_user_or_create') as mock_user,
            patch.object(self.computer.sync_attributes, 'clear') as mock_clear,
            patch.object(SafeComputerViewSet, 'project', self.project_a),
        ):
            response = view(request)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        mock_msg.assert_not_called()
        mock_changed.assert_not_called()
        mock_user.assert_not_called()
        mock_clear.assert_not_called()

    def test_hardware_depth_limit_preserves_existing_nodes(self):
        existing = Node(computer=self.computer, level=1, name='root')
        existing.save()
        deep = {'id': 'n0'}
        cur = deep
        for i in range(1, MAX_HARDWARE_DEPTH + 2):
            nxt = {'id': f'n{i}'}
            cur['children'] = [nxt]
            cur = nxt

        with self.assertRaisesRegex(ValueError, 'depth exceeds maximum'):
            _collect_hardware_nodes(self.computer, deep)

        with self.assertRaisesRegex(ValueError, 'depth exceeds maximum'):
            save_computer_hardware(self.computer.id, deep)

        self.assertTrue(Node.objects.filter(pk=existing.pk).exists())

    def test_empty_slug_rejected_on_project_store_and_deployment(self):
        project = Project(name='!!!', pms='apt', architecture='amd64', platform=self.platform)
        with self.assertRaises(ValidationError):
            project.clean()
        with self.assertRaises(ValidationError):
            project.save()

        store = Store(name='---', project=self.project_a)
        with self.assertRaises(ValidationError):
            store.clean()
        with self.assertRaises(ValidationError):
            store.save()

        deployment = Deployment(name='@@@', project=self.project_a)
        with self.assertRaises(ValidationError):
            deployment.clean()
        with self.assertRaises(ValidationError):
            deployment.save()

    def test_pre_delete_ignores_empty_slug_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            sentinel = os.path.join(tmp, 'keep.txt')
            with open(sentinel, 'w') as fh:
                fh.write('keep')

            stores_root = os.path.join(tmp, self.project_a.slug, 'stores')
            os.makedirs(stores_root)
            store_sentinel = os.path.join(stores_root, 'keep_store.txt')
            with open(store_sentinel, 'w') as fh:
                fh.write('keep')

            ext_root = os.path.join(tmp, self.project_a.slug, 'EXTERNAL')
            os.makedirs(ext_root)
            ext_sentinel = os.path.join(ext_root, 'keep_ext.txt')
            with open(ext_sentinel, 'w') as fh:
                fh.write('keep')

            with override_settings(
                MIGASFREE_PUBLIC_DIR=tmp,
                MIGASFREE_STORE_TRAILING_PATH='stores',
                MIGASFREE_EXTERNAL_TRAILING_PATH='EXTERNAL',
            ):
                delete_project(Project, Project(name='!!!', slug=''))
                delete_store(Store, Store(name='---', slug='', project=self.project_a))
                dep = ExternalSource(name='@@@', slug='', project=self.project_a)
                with patch.object(dep, 'clear_cache'):
                    pre_delete_deployment(Deployment, dep)

                self.assertTrue(os.path.exists(sentinel))
                self.assertTrue(os.path.exists(store_sentinel))
                self.assertTrue(os.path.exists(ext_sentinel))

                with self.assertRaises(SuspiciousFileOperation):
                    delete_project(Project, Project(name='bad', slug='../escape'))
