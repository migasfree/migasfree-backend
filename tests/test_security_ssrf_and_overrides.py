import asyncio
import io
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings
from rest_framework import serializers, status
from rest_framework.test import APITestCase

from migasfree.api_v4.views.client_api import api_v4, is_register_rate_limited
from migasfree.celery_app import app as celery_app
from migasfree.client.models import Computer, Error, Notification
from migasfree.core.models import BasicProperty, Deployment, ExternalSource, Platform, Project, UserProfile
from migasfree.core.serializers.deployment import DeploymentWriteSerializer, ExternalSourceWriteSerializer
from migasfree.core.services.files import (
    SourceFileService,
    _safe_urlopen,
    add_notification_get_source_file,
    external_downloads,
)
from migasfree.core.tasks import remove_orphan_files_from_external_deployments
from migasfree.mgi.models import Build, Config, Flavour, Release
from migasfree.mgi.serializers import BuildSerializer
from migasfree.utils import get_client_ip, is_safe_url


def _addrinfo_for(ip_str):
    family = socket.AF_INET6 if ':' in ip_str else socket.AF_INET
    sockaddr = (ip_str, 0, 0, 0) if family == socket.AF_INET6 else (ip_str, 0)
    return [(family, socket.SOCK_STREAM, 6, '', sockaddr)]


class TestIsSafeUrlHardening(TestCase):
    def test_blocks_ipv4_and_ipv6_internal_addresses(self):
        blocked_ips = [
            '127.0.0.1',
            '10.0.0.1',
            '172.16.0.1',
            '192.168.1.1',
            '169.254.169.254',
            '224.0.0.1',
            '100.64.0.1',
            '0.0.0.0',
            '240.0.0.1',
            '::1',
            '::ffff:127.0.0.1',
            '::ffff:169.254.169.254',
            'fc00::1',
            'fe80::1',
            '::',
        ]
        for ip_str in blocked_ips:
            with (
                self.subTest(ip=ip_str),
                patch('migasfree.utils.socket.getaddrinfo', return_value=_addrinfo_for(ip_str)),
            ):
                self.assertFalse(is_safe_url('http://example.test/repo'))

    def test_blocks_dual_stack_if_any_record_is_unsafe(self):
        records = _addrinfo_for('93.184.216.34') + _addrinfo_for('::1')
        with patch('migasfree.utils.socket.getaddrinfo', return_value=records):
            self.assertFalse(is_safe_url('https://example.test/repo'))

    def test_allows_public_ipv4_and_ipv6(self):
        for ip_str in ('93.184.216.34', '2606:2800:220:1:248:1893:25c8:1946'):
            with (
                self.subTest(ip=ip_str),
                patch('migasfree.utils.socket.getaddrinfo', return_value=_addrinfo_for(ip_str)),
            ):
                self.assertTrue(is_safe_url('https://example.test/repo'))


class TestSafeUrlopenAndSourceFileService(TestCase):
    def setUp(self):
        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(
            name='SSRF Project', pms='apt', architecture='amd64', platform=self.platform
        )
        self.source = ExternalSource.objects.create(
            name='Ext Source',
            project=self.project,
            base_url='https://example.test/repo',
            source='E',
        )

    def test_safe_urlopen_blocks_redirect_to_internal_ip(self):
        redirect_err = HTTPError(
            url='https://example.test/a',
            code=302,
            msg='Found',
            hdrs={'Location': 'http://127.0.0.1/secret'},
            fp=io.BytesIO(b''),
        )
        mock_opener = MagicMock()
        mock_opener.open.side_effect = redirect_err

        def fake_is_safe(url):
            return 'example.test' in url

        with (
            patch('migasfree.core.services.files.build_opener', return_value=mock_opener),
            patch('migasfree.core.services.files.is_safe_url', side_effect=fake_is_safe),
            self.assertRaises(URLError),
        ):
            _safe_urlopen('https://example.test/a')

    def test_safe_urlopen_enforces_max_redirects(self):
        def make_redirect(_url, timeout=None):
            return (_ for _ in ()).throw(
                HTTPError(
                    url='https://example.test/loop',
                    code=302,
                    msg='Found',
                    hdrs={'Location': 'https://example.test/loop'},
                    fp=io.BytesIO(b''),
                )
            )

        mock_opener = MagicMock()
        mock_opener.open.side_effect = make_redirect

        with (
            patch('migasfree.core.services.files.build_opener', return_value=mock_opener),
            patch('migasfree.core.services.files.is_safe_url', return_value=True),
            self.assertRaisesRegex(URLError, 'Too many redirects'),
        ):
            _safe_urlopen('https://example.test/loop', max_redirects=2)

        self.assertEqual(mock_opener.open.call_count, 3)

    def test_handle_file_not_exists_rejects_dotdot_and_unsafe_url_without_makedirs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, 'nested', 'file.deb')
            with patch('migasfree.core.services.files.os.makedirs') as mock_makedirs:
                resp = SourceFileService.handle_file_not_exists(
                    self.source, 'pool/../secret', target, 'pool/../secret', '198.51.100.10'
                )
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                mock_makedirs.assert_not_called()

            with (
                patch('migasfree.core.services.files.is_safe_url', return_value=False),
                patch('migasfree.core.services.files.os.makedirs') as mock_makedirs,
            ):
                resp = SourceFileService.handle_file_not_exists(
                    self.source, 'pool/file.deb', target, 'pool/file.deb', '198.51.100.10'
                )
                self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
                mock_makedirs.assert_not_called()

    def test_handle_file_not_exists_forces_octet_stream_and_nosniff(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, 'nested', 'file.bin')
            fake_remote = MagicMock()
            fake_remote.getcode.return_value = 200
            fake_remote.info.return_value = {'Content-Length': '5', 'Content-Type': 'text/html'}
            fake_remote.read.side_effect = [b'hello', b'']

            with (
                patch('migasfree.core.services.files.is_safe_url', return_value=True),
                patch('migasfree.core.services.files._safe_urlopen', return_value=fake_remote),
            ):
                resp = SourceFileService.handle_file_not_exists(
                    self.source, 'pool/file.bin', target, 'pool/file.bin', '198.51.100.10'
                )
                self.assertEqual(resp.status_code, status.HTTP_200_OK)
                self.assertEqual(resp['Content-Type'], 'application/octet-stream')
                self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')

                async def _consume(aiter):
                    chunks = []
                    async for chunk in aiter:
                        chunks.append(chunk)
                    return b''.join(chunks)

                self.assertEqual(asyncio.run(_consume(resp.streaming_content)), b'hello')

    def test_handle_file_exists_returns_readable_bytes(self):
        factory = RequestFactory()
        with tempfile.TemporaryDirectory() as tmpdir:
            file_local = os.path.join(tmpdir, 'sample.bin')
            with open(file_local, 'wb') as fp:
                fp.write(b'abcdef0123')

            resp = SourceFileService.handle_file_exists(file_local, factory.get('/'))
            self.assertEqual(resp.status_code, status.HTTP_200_OK)
            self.assertEqual(resp['Content-Disposition'], 'attachment; filename="sample.bin"')
            self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')
            self.assertEqual(
                b''.join(resp.streaming_content) if hasattr(resp, 'streaming_content') else resp.content,
                b'abcdef0123',
            )

            range_resp = SourceFileService.handle_file_exists(file_local, factory.get('/', HTTP_RANGE='bytes=2-5'))
            self.assertEqual(range_resp.status_code, status.HTTP_206_PARTIAL_CONTENT)
            self.assertEqual(range_resp['X-Content-Type-Options'], 'nosniff')
            self.assertEqual(b''.join(range_resp.streaming_content), b'cdef')

    @override_settings(MAX_FILE_SIZE=8)
    def test_read_remote_chunks_enforces_max_file_size_and_cleans_temp(self):
        fake_remote = MagicMock()
        fake_remote.read.side_effect = [b'12345', b'67890']
        created_paths = []
        real_ntf = tempfile.NamedTemporaryFile

        def tracking_ntf(*args, **kwargs):
            tmp = real_ntf(*args, **kwargs)
            created_paths.append(tmp.name)
            return tmp

        async def _consume(dest):
            async for _chunk in SourceFileService.read_remote_chunks(dest, fake_remote, chunk_size=5):
                pass

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch('migasfree.core.services.files.tempfile.NamedTemporaryFile', side_effect=tracking_ntf),
            self.assertRaisesRegex(ValueError, 'maximum allowed size'),
        ):
            asyncio.run(_consume(os.path.join(tmpdir, 'dest.bin')))

        self.assertEqual(len(created_paths), 1)
        self.assertFalse(os.path.exists(created_paths[0]))
        fake_remote.close.assert_called_once()

    @override_settings(MAX_FILE_SIZE=8)
    def test_external_downloads_enforces_max_file_size_and_cleans_temp(self):
        fake_remote = MagicMock()
        fake_remote.__enter__.return_value = fake_remote
        fake_remote.read.side_effect = [b'12345', b'67890']

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, 'pkg.deb')
            with (
                patch('migasfree.core.services.files.is_safe_url', return_value=True),
                patch('migasfree.core.services.files._safe_urlopen', return_value=fake_remote),
                self.assertRaisesRegex(ValueError, 'maximum allowed size'),
            ):
                external_downloads('http://example.invalid/pkg.deb', dest)

            self.assertFalse(os.path.exists(dest))
            self.assertEqual(os.listdir(tmpdir), [])

    @override_settings(MAX_FILE_SIZE=10)
    def test_handle_file_not_exists_closes_remote_and_checks_size(self):
        source = MagicMock(id=99, name='ext', base_url='http://example.invalid')
        source.project.name = 'proj'

        fake_remote = MagicMock()
        fake_remote.getcode.return_value = status.HTTP_200_OK
        fake_remote.info.return_value = {'Content-Length': '999'}

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch('migasfree.core.services.files.is_safe_url', return_value=True),
            patch('migasfree.core.services.files._safe_urlopen', return_value=fake_remote),
        ):
            resp = SourceFileService.handle_file_not_exists(
                source, 'Release', os.path.join(tmpdir, 'Release'), '/src/proj/EXTERNAL/ext/Release', '10.0.0.1'
            )

        self.assertEqual(resp.status_code, status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        fake_remote.close.assert_called_once()

    def test_add_notification_get_source_file_rate_limits_duplicates(self):
        cache.clear()
        source = MagicMock(id=77, name='ext')
        source.project.name = 'proj'

        before = Notification.objects.count()
        add_notification_get_source_file('HTTP Error: 404', source, '/src/a', 'http://example.invalid/a', '10.0.0.1')
        add_notification_get_source_file('HTTP Error: 404', source, '/src/a', 'http://example.invalid/a', '10.0.0.1')
        self.assertEqual(Notification.objects.count(), before + 1)


class TestGetClientIpProxyHardening(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    @override_settings(MIGASFREE_NUM_PROXIES=0)
    def test_zero_proxies_ignores_xff(self):
        req = self.factory.get('/', REMOTE_ADDR='198.51.100.5', HTTP_X_FORWARDED_FOR='203.0.113.9')
        self.assertEqual(get_client_ip(req), '198.51.100.5')

    @override_settings(MIGASFREE_NUM_PROXIES=1)
    def test_one_proxy_ignores_spoofed_left_ip(self):
        req = self.factory.get('/', REMOTE_ADDR='10.0.0.1', HTTP_X_FORWARDED_FOR='203.0.113.99, 198.51.100.20')
        self.assertEqual(get_client_ip(req), '198.51.100.20')

    @override_settings(MIGASFREE_NUM_PROXIES=2)
    def test_two_proxies_picks_second_from_right(self):
        req = self.factory.get('/', REMOTE_ADDR='10.0.0.1', HTTP_X_FORWARDED_FOR='1.2.3.4, 198.51.100.20, 10.0.0.2')
        self.assertEqual(get_client_ip(req), '198.51.100.20')

    @override_settings(MIGASFREE_NUM_PROXIES=1)
    def test_invalid_xff_falls_back_to_remote_addr(self):
        req = self.factory.get('/', REMOTE_ADDR='198.51.100.5', HTTP_X_FORWARDED_FOR='not-an-ip')
        self.assertEqual(get_client_ip(req), '198.51.100.5')


class TestApiV4RateLimitAndSignature(TestCase):
    def setUp(self):
        cache.clear()
        self.platform = Platform.objects.create(name='Linux')
        self.project = Project.objects.create(
            name='V4 Project', pms='apt', architecture='amd64', platform=self.platform
        )
        self.factory = RequestFactory()

    @override_settings(API_V4_REGISTER_RATE_LIMIT_MAX=2, API_V4_REGISTER_RATE_LIMIT_WINDOW=60)
    def test_register_rate_limit_uses_atomic_add_and_incr(self):
        with (
            patch('migasfree.api_v4.views.client_api.cache.add', side_effect=[True, False, False]) as mock_add,
            patch('migasfree.api_v4.views.client_api.cache.incr', side_effect=[2, 3]) as mock_incr,
        ):
            self.assertFalse(is_register_rate_limited('198.51.100.1', 'register_computer'))
            self.assertFalse(is_register_rate_limited('198.51.100.1', 'register_computer'))
            self.assertTrue(is_register_rate_limited('198.51.100.1', 'register_computer'))
            self.assertEqual(mock_add.call_count, 3)
            self.assertEqual(mock_incr.call_count, 2)

    def test_invalid_signature_does_not_create_unsubscribed_error_or_available_notification(self):
        from migasfree.api_v4.secure import errmfs

        BasicProperty.objects.get_or_create(prefix='CID', defaults={'name': 'COMPUTER ID'})
        unsubscribed = Computer.objects.create(name='pc-unsub', uuid='uuid-unsub', project=self.project)
        unsubscribed.status = 'unsubscribed'
        unsubscribed.save(update_fields=['status'])

        available = Computer.objects.create(name='pc-avail', uuid='uuid-avail', project=self.project)
        available.status = 'available'
        available.save(update_fields=['status'])

        for comp in (unsubscribed, available):
            err_before = Error.objects.count()
            notif_before = Notification.objects.count()
            fake_msg = MagicMock()
            fake_msg.name = f'{comp.name}.{comp.uuid}.upload_computer_info'
            fake_msg.chunks.return_value = [b'{}']
            req = self.factory.post('/api/', data={'message': fake_msg})
            with (
                patch('migasfree.api_v4.views.client_api.unwrap', return_value=errmfs.error(errmfs.INVALID_SIGNATURE)),
                patch('migasfree.api_v4.views.client_api.wrap_command_result', return_value='ok'),
                patch('migasfree.api_v4.views.client_api.save_request_file'),
            ):
                api_v4(req)

            self.assertEqual(Notification.objects.count(), notif_before)
            new_errors = list(Error.objects.order_by('id')[err_before:])
            self.assertEqual(len(new_errors), 1)
            self.assertIn(errmfs.error_info(errmfs.INVALID_SIGNATURE), new_errors[0].description)


class TestProductionSettingsOverrideChecks(TestCase):
    def _run_override_loader(self, override_path):
        script = f"""
import os, stat, sys
from pathlib import Path
_overrides_file = Path({str(override_path)!r})
SENTINEL = 'original'
if _overrides_file.exists():
    _open_flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        _fd = os.open(str(_overrides_file), _open_flags)
    except OSError as _exc:
        sys.stderr.write(f'ERROR: Refusing to open settings override file: {{_overrides_file}} ({{_exc}})\\n')
    else:
        try:
            _file_stat = os.fstat(_fd)
            _mode = _file_stat.st_mode
            _uid = _file_stat.st_uid
            _is_regular = stat.S_ISREG(_mode)
            _is_trusted_owner = _uid in (0, os.geteuid())
            _is_writable_by_others = bool(_mode & (stat.S_IWGRP | stat.S_IWOTH))
            if not _is_regular or not _is_trusted_owner or _is_writable_by_others:
                sys.stderr.write('ERROR: Insecure ownership or permissions\\n')
            else:
                with os.fdopen(_fd, 'r', encoding='utf-8') as _fp:
                    _fd = -1
                    _source = _fp.read()
                _mod_namespace = {{'__file__': str(_overrides_file), '__name__': 'settings_override'}}
                exec(compile(_source, str(_overrides_file), 'exec'), _mod_namespace)
                for _key, _value in _mod_namespace.items():
                    if _key.isupper():
                        globals()[_key] = _value
        finally:
            if _fd >= 0:
                os.close(_fd)
print(SENTINEL)
"""
        return subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, check=True)

    def test_loads_valid_private_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / 'override.py'
            path.write_text("SENTINEL = 'loaded'\n", encoding='utf-8')
            os.chmod(path, 0o600)
            result = self._run_override_loader(path)
            self.assertEqual(result.stdout.strip(), 'loaded')

    def test_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / 'real.py'
            target.write_text("SENTINEL = 'loaded'\n", encoding='utf-8')
            os.chmod(target, 0o600)
            link = Path(tmpdir) / 'override.py'
            link.symlink_to(target)
            result = self._run_override_loader(link)
            self.assertEqual(result.stdout.strip(), 'original')
            self.assertIn('Refusing to open settings override file', result.stderr)

    def test_rejects_group_or_world_writable_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / 'override.py'
            path.write_text("SENTINEL = 'loaded'\n", encoding='utf-8')
            os.chmod(path, 0o664)
            result = self._run_override_loader(path)
            self.assertEqual(result.stdout.strip(), 'original')
            self.assertIn('Insecure ownership or permissions', result.stderr)

    def test_production_py_contains_o_nofollow_and_fstat_checks(self):
        prod_src = (Path(__file__).resolve().parent.parent / 'migasfree' / 'settings' / 'production.py').read_text(
            encoding='utf-8'
        )
        self.assertIn('O_NOFOLLOW', prod_src)
        self.assertIn('os.fstat(_fd)', prod_src)
        self.assertIn('stat.S_IWGRP | stat.S_IWOTH', prod_src)
        self.assertIn('_uid in (0, os.geteuid())', prod_src)
        self.assertIn('SESSION_COOKIE_SECURE = True', prod_src)
        self.assertIn('CSRF_COOKIE_SECURE = True', prod_src)
        self.assertIn('CSRF_COOKIE_HTTPONLY = True', prod_src)
        self.assertIn("os.environ.get('SECURE_HSTS_SECONDS', '0')", prod_src)
        self.assertNotIn("'PASSWORD': 'migasfree_backend'", prod_src)


class TestMgiAndPlatformManagerHardening(APITestCase):
    def setUp(self):
        self.user = UserProfile.objects.create(
            username='admin_p1b', email='admin_p1b@test.com', password='test', is_superuser=True
        )
        self.client.force_authenticate(user=self.user)
        self.platform = Platform.objects.create(name='debian')
        self.project = Project.objects.create(
            name='MGI P1B', pms='apt', architecture='amd64', platform=self.platform
        )
        self.config = Config.objects.create(project=self.project, build_type='docker', image_format='raw')
        self.flavour = Flavour.objects.create(config=self.config, name='Base')
        self.release = Release.objects.create(config=self.config, name='r1')
        self.build = Build.objects.create(
            release=self.release, flavour=self.flavour, status='queued', task_id='../admin/secret'
        )

    def test_build_serializer_marks_task_id_read_only(self):
        self.assertIn('task_id', BuildSerializer.Meta.read_only_fields)

    @patch('requests.get')
    def test_mgi_build_status_and_logs_quote_task_id_and_hide_error_details(self, mock_get):
        mock_resp = mock_get.return_value
        mock_resp.ok = False
        mock_resp.status_code = 502
        mock_resp.text = 'internal traceback secret'

        for endpoint in ('status', 'logs'):
            resp = self.client.get(f'/api/v1/token/mgi/build/{self.build.id}/{endpoint}/')
            self.assertEqual(resp.status_code, 502)
            self.assertNotIn('details', resp.json())
            self.assertNotIn('internal traceback', str(resp.json()))
            called_url = mock_get.call_args.args[0]
            self.assertIn('..%2Fadmin%2Fsecret', called_url)

    @patch('requests.get')
    def test_mgi_build_status_exception_hides_raw_message(self, mock_get):
        mock_get.side_effect = RuntimeError('secret internal host 10.0.0.9')
        resp = self.client.get(f'/api/v1/token/mgi/build/{self.build.id}/status/')
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.json()['error'], 'Could not connect to manager')

    @patch('requests.get')
    def test_project_templates_import_quotes_template_id_and_hides_exception(self, mock_get):
        mock_get.side_effect = RuntimeError('internal connection string')
        resp = self.client.post(
            '/api/v1/token/projects/templates/import/',
            {'template_id': '../other/path', 'project_name': 'NewProj'},
            format='json',
        )
        self.assertEqual(resp.status_code, 400)
        called_url = mock_get.call_args.args[0]
        self.assertIn('..%2Fother%2Fpath', called_url)
        self.assertNotIn('internal connection string', str(resp.json()))

    @patch('requests.get')
    def test_project_templates_list_hides_manager_error_and_exception(self, mock_get):
        mock_resp = mock_get.return_value
        mock_resp.ok = False
        mock_resp.status_code = 502
        mock_resp.text = 'internal manager secret'
        resp = self.client.get('/api/v1/token/projects/templates/')
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn('details', resp.json())
        self.assertNotIn('internal manager secret', str(resp.json()))

        mock_get.side_effect = RuntimeError('secret db url')
        resp_exc = self.client.get('/api/v1/token/projects/templates/')
        self.assertEqual(resp_exc.status_code, 500)
        self.assertEqual(resp_exc.json()['error'], 'Could not connect to manager')


class TestR2M02SsrfAndUrlJoin(TestCase):
    def test_external_source_write_serializer_rejects_unsafe_url(self):
        serializer = ExternalSourceWriteSerializer()
        with self.assertRaises(serializers.ValidationError):
            serializer.validate_base_url('http://127.0.0.1/internal')
        self.assertEqual(
            serializer.validate_base_url('https://deb.debian.org/debian'),
            'https://deb.debian.org/debian',
        )

    def test_handle_file_not_exists_rejects_leading_slash_and_double_slash(self):
        class _DummySource:
            base_url = 'https://deb.debian.org/debian'

        for bad_resource in ('/etc/passwd', 'dists//stable/Release'):
            resp = SourceFileService.handle_file_not_exists(_DummySource(), bad_resource, '/tmp/x', '/tmp', '1.2.3.4')
            self.assertEqual(resp.status_code, 400)

    @patch('migasfree.core.tasks._safe_urlopen')
    @patch('migasfree.core.tasks.is_safe_url', return_value=True)
    def test_remove_orphan_files_uses_safe_urlopen_head(self, _mock_safe, mock_urlopen):
        platform = Platform.objects.create(name='SsrfTaskLinux')
        project = Project.objects.create(name='ssrftask', pms='apt', architecture='amd64', platform=platform)
        deploy = Deployment.objects.create(
            name='ext1',
            project=project,
            source=Deployment.SOURCE_EXTERNAL,
            base_url='https://deb.debian.org/debian',
            frozen=False,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = os.path.join(tmpdir, deploy.slug)
            os.makedirs(repo_dir)
            sample_file = os.path.join(repo_dir, 'test.deb')
            with open(sample_file, 'wb') as f:
                f.write(b'ok')

            mock_resp = mock_urlopen.return_value.__enter__.return_value
            mock_resp.status = 200
            mock_resp.getheaders.return_value = [('Content-Length', '2')]

            with patch.object(Deployment, 'path', return_value=repo_dir):
                remove_orphan_files_from_external_deployments()

            mock_urlopen.assert_called_once()
            self.assertEqual(mock_urlopen.call_args.kwargs.get('method'), 'HEAD')

    def test_celery_app_preserves_full_beat_schedule(self):
        expected_tasks = set(settings.CELERY_BEAT_SCHEDULE.keys())
        self.assertEqual(set(celery_app.conf.beat_schedule.keys()), expected_tasks)
        self.assertIn('alerts', expected_tasks)
        self.assertIn('purge_orphan_attributes', expected_tasks)
        self.assertIn('process_notification_queue', expected_tasks)

    def test_deployment_write_serializer_and_clean_reject_unsafe_base_url(self):
        platform = Platform.objects.create(name='R3H01Linux')
        project = Project.objects.create(name='r3h01proj', pms='apt', architecture='amd64', platform=platform)
        serializer = DeploymentWriteSerializer(
            data={
                'name': 'evil-ext',
                'project': project.id,
                'source': Deployment.SOURCE_EXTERNAL,
                'base_url': 'http://127.0.0.1:8080/internal',
            }
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('base_url', serializer.errors)

        deploy = Deployment(
            name='evil-ext',
            project=project,
            source=Deployment.SOURCE_EXTERNAL,
            base_url='http://169.254.169.254/latest/meta-data/',
        )
        with self.assertRaises(ValidationError):
            deploy.clean()
