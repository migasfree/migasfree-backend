import io
import json
import os
import tarfile
import tempfile
from unittest.mock import MagicMock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from migasfree.api_v4.api.packages import upload_server_package, upload_server_set
from migasfree.core.models import Deployment, ExternalSource, Package, Platform, Project, Store
from migasfree.core.pms import tasks as pms_tasks
from migasfree.core.pms.wpt import Wpt
from migasfree.core.validators import MimetypeValidator
from migasfree.utils import safe_join, sanitize_filename, save_tempfile


class TestSafeJoinAndFilename(TestCase):
    def test_safe_join_valid_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, 'base')
            sibling = os.path.join(tmp, 'base_evil')
            os.makedirs(base)
            os.makedirs(sibling)

            self.assertEqual(safe_join(base, 'sub', 'file.deb'), os.path.join(os.path.realpath(base), 'sub', 'file.deb'))

            for bad in (('../base_evil/x',), ('/etc/passwd',), ('a\x00b',), ('..',), ('', '.')):
                with self.assertRaises(ValueError, msg=str(bad)):
                    safe_join(base, *bad)

            link = os.path.join(base, 'escape')
            os.symlink(sibling, link)
            with self.assertRaises(ValueError):
                safe_join(base, 'escape', 'pwn.deb')

    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename('pkg_1.0_amd64.deb'), 'pkg_1.0_amd64.deb')
        for bad in ('', '.', '..', '../evil', 'a/b.deb', 'a\\b.deb', 'bad\x00.deb'):
            with self.assertRaises(ValueError, msg=bad):
                sanitize_filename(bad)

    def test_save_tempfile_closes_fd(self):
        with tempfile.TemporaryDirectory() as tmp, patch('migasfree.utils.get_setting', return_value=tmp):
            f = SimpleUploadedFile('hello.txt', b'hello')
            path = save_tempfile(f)
            try:
                self.assertTrue(os.path.exists(path))
                with open(path, 'rb') as fp:
                    self.assertEqual(fp.read(), b'hello')
            finally:
                os.remove(path)


class TestPackageAndValidatorPaths(TestCase):
    def test_package_path_and_handle_uploaded_file_block_escape(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MIGASFREE_PUBLIC_DIR=tmp):
            with self.assertRaises(ValueError):
                Package.path('proj', 'store', '../escape.deb')

            f = SimpleUploadedFile('ok.deb', b'data')
            outside = os.path.join(os.path.dirname(tmp), 'escaped_upload.deb')
            with self.assertRaises(ValueError):
                Package.handle_uploaded_file(f, outside)
            self.assertFalse(os.path.exists(outside))

            # Cross-store / cross-project escape inside MIGASFREE_PUBLIC_DIR must also fail
            store_a = os.path.join(tmp, 'proj_a', 'stores', 'store_a')
            store_b = os.path.join(tmp, 'proj_b', 'stores', 'store_b')
            os.makedirs(store_a)
            os.makedirs(store_b)
            target_b = os.path.join(store_b, 'evil.deb')
            with self.assertRaises(ValueError):
                Package.handle_uploaded_file(f, target_b, allowed_base=store_a)
            self.assertFalse(os.path.exists(target_b))

    def test_package_manager_create_rejects_traversal_fullname(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MIGASFREE_PUBLIC_DIR=tmp):
            platform = Platform.objects.create(name='PkgPathLinux')
            project = Project.objects.create(name='pkgproj', pms='apt', architecture='amd64', platform=platform)
            store = Store.objects.create(name='My Store', project=project)
            f = SimpleUploadedFile('ok.deb', b'data')
            with self.assertRaises(ValueError):
                Package.objects.create('../escape.deb', 'escape', '1.0', 'amd64', project, store, file_=f)

    def test_pms_symlink_and_payload_use_store_slug_and_safe_join(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                pms_tasks.symlink(tmp, '../stores/org', '../evil.deb')

            platform = Platform.objects.create(name='DeploySlugLinux')
            project = Project.objects.create(name='slugproj', pms='apt', architecture='amd64', platform=platform)
            store = Store.objects.create(name='Custom Store Name', project=project)
            deploy = Deployment.objects.create(name='dep1', project=project)
            pkg = Package.objects.create('demo_1.0_amd64.deb', 'demo', '1.0', 'amd64', project, store)
            deploy.available_packages.add(pkg)
            payload = deploy.get_repository_metadata_payload()
            self.assertEqual(payload['available_packages'][0]['store']['slug'], store.slug)

            with patch.object(pms_tasks, 'MIGASFREE_PUBLIC_DIR', tmp), self.assertRaises(ValueError):
                pms_tasks.remove_repository_metadata(
                    {'project': {'slug': project.slug, 'pms': 'apt'}, 'slug': '../../escape'}
                )

    def test_create_repository_metadata_preserves_live_repo_on_failure_and_cleans_redis(self):
        with tempfile.TemporaryDirectory() as tmp:
            live_dir = os.path.join(tmp, 'p', 'repos', 'dists', 'd')
            os.makedirs(live_dir)
            marker = os.path.join(live_dir, 'Release')
            with open(marker, 'w', encoding='utf-8') as f:
                f.write('live-release')

            mock_pms = MagicMock()
            mock_pms.relative_path = 'repos/dists'
            mock_pms.components = 'PKGS'
            mock_pms.create_repository.return_value = (1, '', 'sign failed')

            mock_redis = MagicMock()
            mock_redis.set.return_value = True

            payload = {
                'id': 42,
                'name': 'd',
                'slug': 'd',
                'project': {'name': 'p', 'slug': 'p', 'pms': 'apt', 'architecture': 'amd64'},
                'available_packages': [],
            }
            with (
                patch.object(pms_tasks, 'MIGASFREE_PUBLIC_DIR', tmp),
                patch.object(pms_tasks, 'get_pms', return_value=mock_pms),
                patch.object(pms_tasks.redis, 'from_url', return_value=mock_redis),
            ):
                ret, err, _dep, _proj = pms_tasks.create_repository_metadata.run(payload)

            self.assertEqual(ret, 1)
            self.assertEqual(err, 'sign failed')
            with open(marker, encoding='utf-8') as f:
                self.assertEqual(f.read(), 'live-release')
            mock_redis.delete.assert_called_with('migasfree:repos:42')
            mock_redis.srem.assert_called_with('migasfree:watch:repos', 42)
            mock_redis.close.assert_called_once()

    def test_mimetype_validator_uses_temp_file_and_rewinds(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MIGASFREE_TMP_DIR=tmp):
            # Traversal name must never write outside tmp
            f = SimpleUploadedFile('../../should_not_exist.txt', b'plain text content here')
            validator = MimetypeValidator(['text/plain'])
            validator(f)
            self.assertEqual(f.tell(), 0)
            self.assertEqual(os.listdir(tmp), [])


class TestGetSourceFileViewTraversal(TestCase):
    def test_exists_and_get_reject_traversal(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MIGASFREE_PUBLIC_DIR=tmp):
            res = self.client.get('/src/proj/external/src/../../etc/passwd')
            self.assertIn(res.status_code, (400, 404))
            res_head = self.client.head('/src/../../etc/passwd')
            self.assertIn(res_head.status_code, (400, 404))

    def test_get_confines_existing_file_to_source_root_before_delete_or_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            platform = Platform.objects.create(name='R3-C05-Linux')
            project = Project.objects.create(name='r3-c05-proj', pms='apt', architecture='amd64', platform=platform)
            source = ExternalSource.objects.create(
                name='r3-c05-src', project=project, base_url='http://example.invalid', expire=0, frozen=False
            )
            secret_file = os.path.join(tmp, 'secret.txt')
            with open(secret_file, 'wb') as fh:
                fh.write(b'do-not-read-or-delete')
            src_dir = os.path.join(tmp, project.slug, 'EXTERNAL', source.slug)
            os.makedirs(src_dir, exist_ok=True)
            link_path = os.path.join(src_dir, 'escape.txt')
            os.symlink(secret_file, link_path)

            with override_settings(MIGASFREE_PUBLIC_DIR=tmp, MIGASFREE_EXTERNAL_TRAILING_PATH='EXTERNAL'):
                res_dotdot = self.client.get(f'/src/{project.slug}/EXTERNAL/{source.slug}/../../../secret.txt')
                self.assertIn(res_dotdot.status_code, (400, 404))
                res_symlink = self.client.get(f'/src/{project.slug}/EXTERNAL/{source.slug}/escape.txt')
                self.assertEqual(res_symlink.status_code, 400)

            self.assertTrue(os.path.exists(secret_file))


class TestWptTarSafety(TestCase):
    def _build_tar(self, path, metadata_bytes, symlink_target=None):
        with tarfile.open(path, 'w:gz') as tar:
            if symlink_target is not None:
                info = tarfile.TarInfo('pms/metadata.json')
                info.type = tarfile.SYMTYPE
                info.linkname = symlink_target
                tar.addfile(info)
            else:
                info = tarfile.TarInfo('pms/metadata.json')
                info.size = len(metadata_bytes)
                tar.addfile(info, io.BytesIO(metadata_bytes))

    def test_reads_metadata_without_extracting_to_tmp(self):
        with tempfile.TemporaryDirectory() as tmp, patch('migasfree.core.pms.wpt.get_setting', return_value=tmp):
            archive = os.path.join(tmp, 'pkg.tar.gz')
            meta = json.dumps(
                {
                    'name': 'demo',
                    'version': '1.0',
                    'description': 'desc',
                    'maintainer': 'maint',
                    'specification': '1',
                }
            ).encode('utf-8')
            self._build_tar(archive, meta)

            wpt = Wpt()
            parsed = wpt.package_metadata(archive)
            self.assertEqual(parsed['name'], 'demo')
            self.assertEqual(parsed['architecture'], 'x64')
            self.assertFalse(os.path.exists(os.path.join(tmp, 'pms')))
            self.assertIn('Name: demo', wpt.package_info(archive))

    def test_rejects_symlink_metadata_member(self):
        with tempfile.TemporaryDirectory() as tmp, patch('migasfree.core.pms.wpt.get_setting', return_value=tmp):
            archive = os.path.join(tmp, 'evil.tar.gz')
            self._build_tar(archive, b'', symlink_target='/etc/passwd')

            with self.assertRaises(ValueError):
                Wpt().package_metadata(archive)

    def test_read_member_text_enforces_size_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = os.path.join(tmp, 'big.tar.gz')
            self._build_tar(archive, b'A' * 1024)
            with tarfile.open(archive, 'r:gz') as tar, self.assertRaises(ValueError):
                Wpt._read_member_text(tar, 'pms/metadata.json', max_bytes=100)


class TestApiV4PackageTraversal(TestCase):
    def setUp(self):
        platform = Platform.objects.create(name='V4Linux')
        self.project = Project.objects.create(name='v4proj', pms='apt', architecture='amd64', platform=platform)
        Store.objects.create(name='org', project=self.project)

    def test_upload_server_package_rejects_traversal_name(self):
        class TraversalFile:
            name = '../evil.deb'

            def chunks(self):
                yield b'x'

        class FakeReq:
            FILES = {'package': TraversalFile()}

        res = upload_server_package(FakeReq(), 'pc', 'uuid', None, {'project': 'v4proj', 'store': 'org'})
        self.assertIn('errmfs', res['upload_server_package.return'])

    def test_upload_server_set_rejects_traversal_subpath(self):
        class FakeReq:
            FILES = {'package': SimpleUploadedFile('ok.deb', b'x')}

        res = upload_server_set(
            FakeReq(),
            'pc',
            'uuid',
            None,
            {'project': 'v4proj', 'store': 'org', 'packageset': 'set1', 'path': '../../escape'},
        )
        self.assertIn('errmfs', res['upload_server_set.return'])

    def test_upload_server_package_rejects_disallowed_mimetype(self):
        class FakeReq:
            FILES = {'package': SimpleUploadedFile('fake_1.0_amd64.deb', b'<html><script>alert(1)</script></html>')}

        res = upload_server_package(FakeReq(), 'pc', 'uuid', None, {'project': 'v4proj', 'store': 'org'})
        self.assertIn('errmfs', res['upload_server_package.return'])
