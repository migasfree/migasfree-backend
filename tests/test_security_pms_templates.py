from types import SimpleNamespace
from unittest.mock import patch

import pytest

from migasfree.core.models import Deployment
from migasfree.core.pms.apk import Apk
from migasfree.core.pms.apt import Apt
from migasfree.core.pms.pacman import Pacman
from migasfree.core.pms.wpt import Wpt
from migasfree.core.pms.yum import Yum


def _make_deploy(source=Deployment.SOURCE_EXTERNAL, **kwargs):
    project = SimpleNamespace(slug=kwargs.pop('project_slug', 'debian-12'))
    defaults = {
        'source': source,
        'project': project,
        'slug': 'my-deploy',
        'options': '',
        'suite': 'bookworm',
        'components': 'main',
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class TestAptHardening:
    def test_create_repository_rejects_invalid_architecture(self):
        apt = Apt()
        with pytest.raises(ValueError, match='Invalid architecture'):
            apt.create_repository('/tmp/repo', '../../etc')

        with pytest.raises(ValueError, match='Invalid architecture'):
            apt.create_repository('/tmp/repo', 'amd64\nOrigin: evil')

    def test_source_template_rejects_newline_injection(self):
        apt = Apt()
        for field, value in (
            ('options', '[arch=amd64]\ndeb http://evil.test/ suite main'),
            ('suite', 'bookworm\ndeb http://evil.test/ suite main'),
            ('components', 'main\ndeb http://evil.test/ suite main'),
            ('project_slug', 'proj\ninjected'),
            ('slug', 'dep\ninjected'),
        ):
            deploy = _make_deploy(**{field: value})
            with pytest.raises(ValueError, match='control character'):
                apt.source_template(deploy)

    def test_source_template_accepts_valid_external_deploy(self):
        apt = Apt()
        deploy = _make_deploy(options='[arch=amd64]', suite='bookworm', components='main contrib')
        tpl = apt.source_template(deploy)
        assert tpl.startswith('deb [arch=amd64] ')
        assert tpl.endswith('bookworm main contrib\n')


class TestYumHardening:
    def test_internal_template_preserves_metadata_only_signing(self):
        yum = Yum()
        deploy = _make_deploy(source=Deployment.SOURCE_INTERNAL)
        tpl = yum.source_template(deploy)
        assert 'repo_gpgcheck=1' in tpl
        assert 'gpgcheck=0' in tpl

    def test_external_template_rejects_ini_injection(self):
        yum = Yum()
        for field, value in (
            ('options', 'enabled=1\n[evil]'),
            ('options', '[evil]'),
            ('options', 'not_a_key_value'),
            ('suite', 'el9\n[evil]'),
            ('components', 'baseos\n[evil]'),
            ('slug', 'my-dep]'),
            ('project_slug', 'proj\n[evil]'),
        ):
            deploy = _make_deploy(**{field: value})
            with pytest.raises(ValueError):
                yum.source_template(deploy)

    def test_external_template_accepts_valid_key_value_options(self):
        yum = Yum()
        deploy = _make_deploy(options='enabled=1 gpgcheck=1', suite='el9', components='baseos')
        tpl = yum.source_template(deploy)
        assert 'enabled=1\ngpgcheck=1' in tpl


class TestPacmanHardening:
    def test_internal_template_preserves_current_siglevel(self):
        pacman = Pacman()
        deploy = _make_deploy(source=Deployment.SOURCE_INTERNAL)
        tpl = pacman.source_template(deploy)
        assert 'SigLevel = Optional TrustAll PackageTrustAll' in tpl

    def test_source_template_rejects_control_chars_and_brackets(self):
        pacman = Pacman()
        for field, value in (
            ('slug', 'repo]\n[evil'),
            ('project_slug', 'proj\nServer = http://evil.test'),
        ):
            deploy = _make_deploy(**{field: value})
            with pytest.raises(ValueError):
                pacman.source_template(deploy)

    def test_create_repository_uses_option_terminator(self, tmp_path):
        pacman = Pacman()
        comp_dir = tmp_path / pacman.components
        comp_dir.mkdir(parents=True, exist_ok=True)
        (comp_dir / '-evil-1.0.pkg.tar.zst').write_bytes(b'x')
        with patch('migasfree.core.pms.pacman.execute', return_value=(0, '', '')) as mock_exec:
            pacman.create_repository(str(tmp_path), 'x86_64')
        cmd = mock_exec.call_args.args[0]
        assert '--' in cmd
        assert cmd.index('--') < cmd.index('-evil-1.0.pkg.tar.zst')


class TestWptHardening:
    def test_source_template_rejects_control_chars(self):
        wpt = Wpt()
        for field, value in (
            ('project_slug', 'proj\ninjected'),
            ('slug', 'dep\rinjected'),
            ('suite', 'stable\x00evil'),
            ('components', 'main\nevil'),
        ):
            deploy = _make_deploy(**{field: value})
            with pytest.raises(ValueError, match='control character'):
                wpt.source_template(deploy)


class TestApkHardening:
    def test_create_repository_rejects_invalid_architecture(self, tmp_path):
        apk = Apk()
        repo_dir = tmp_path / 'dists' / 'my-repo'
        with pytest.raises(ValueError, match='Invalid architecture'):
            apk.create_repository(str(repo_dir), '../../etc')

        with pytest.raises(ValueError, match='Invalid architecture'):
            apk.create_repository(str(repo_dir), 'x86_64\nevil')
        assert not (repo_dir / apk.components / 'x86_64').exists()

    def test_create_repository_uses_option_terminator(self, tmp_path):
        apk = Apk()
        repo_dir = tmp_path / 'dists' / 'my-repo'
        comp_dir = repo_dir / apk.components
        comp_dir.mkdir(parents=True, exist_ok=True)
        (comp_dir / '-evil-1.0.apk').write_bytes(b'x')
        with patch('migasfree.core.pms.apk.execute', return_value=(0, '', '')) as mock_exec:
            ret, _, _ = apk.create_repository(str(repo_dir), 'x86_64')
        assert ret == 0
        cmd = mock_exec.call_args.args[0]
        assert '--' in cmd
        assert cmd.index('--') < cmd.index('dists/my-repo/PKGS/-evil-1.0.apk')

    def test_source_template_rejects_control_chars(self):
        apk = Apk()
        for field, value in (
            ('project_slug', 'proj\ninjected'),
            ('slug', 'dep\rinjected'),
            ('components', 'main\x00evil'),
        ):
            deploy = _make_deploy(**{field: value})
            with pytest.raises(ValueError, match='control character'):
                apk.source_template(deploy)
