# Copyright (c) 2024-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2024-2026 Alberto Gacías <alberto@migasfree.org>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import hashlib
import json
import os
import tarfile

from ...utils import get_setting
from .pms import Pms

MAX_TAR_MEMBER_BYTES = 5 * 1024 * 1024
GPG_SIGN_TIMEOUT_SECONDS = 60


class Wpt(Pms):
    """
    PMS for Windows Package Tool (Microsoft Windows)
    """

    def __init__(self):
        super().__init__()

        self.name = 'wpt'
        self.relative_path = get_setting('MIGASFREE_REPOSITORY_TRAILING_PATH')
        self.keys_path = get_setting('MIGASFREE_KEYS_DIR')
        self.mimetype = ['application/gzip', 'application/x-gzip']
        self.extensions = ['tar.gz']
        self.architectures = ['x64']

    def create_repository(self, path, arch):
        """
        (int, string, string) create_repository(
            string path, string arch
        )
        """

        repository_info = {}

        for package_file in os.listdir(os.path.join(path, self.components)):
            package_path = os.path.join(path, self.components, package_file)

            if os.path.isfile(package_path) and tarfile.is_tarfile(package_path):
                digest = hashlib.sha256()
                with open(package_path, 'rb') as f:
                    for chunk in iter(lambda: f.read(65536), b''):
                        digest.update(chunk)
                hash_ = digest.hexdigest()

                metadata = self.package_metadata(package_path)

                if metadata['name'] not in repository_info:
                    repository_info[metadata['name']] = {}

                repository_info[metadata['name']][metadata['version']] = {
                    'metadata': metadata,
                    'filename': f'{self.components}/{package_file}',
                    'hash': hash_,
                }

        packages_file = os.path.join(path, 'packages.json')
        with open(packages_file, 'w') as f:
            json.dump(repository_info, f, indent=2)

        # Sign packages.json with GPG
        gpg_home = os.path.join(self.keys_path, '.gnupg')
        sig_file = os.path.join(path, 'packages.json.sig')

        try:
            import subprocess

            subprocess.run(
                [
                    'gpg',
                    '--no-tty',
                    '--local-user',
                    'migasfree-repository',
                    '--homedir',
                    gpg_home,
                    '--detach-sign',
                    '--armor',
                    '--output',
                    sig_file,
                    packages_file,
                ],
                check=True,
                capture_output=True,
                timeout=GPG_SIGN_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return 1, repository_info, f'Timed out signing repository after {GPG_SIGN_TIMEOUT_SECONDS}s'
        except subprocess.CalledProcessError as e:
            return 1, repository_info, f'Failed to sign repository: {e.stderr.decode()}'
        except FileNotFoundError:
            return 1, repository_info, 'GPG not available'

        return 0, repository_info, ''

    @staticmethod
    def _read_member_text(tar, member_name, max_bytes=MAX_TAR_MEMBER_BYTES):
        try:
            member = tar.getmember(member_name)
        except KeyError:
            return None

        if not member.isfile():
            raise ValueError(f'Tar member is not a regular file: {member_name}')

        extracted = tar.extractfile(member)
        if extracted is None:
            return None

        data = extracted.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f'Tar member exceeds maximum allowed size: {member_name}')

        return data.decode('utf-8', errors='replace')

    def package_info(self, package):
        """
        string package_info(string package)
        """

        output = ''

        with tarfile.open(package, 'r:gz') as tar:
            names = set(tar.getnames())

            metadata_content = self._read_member_text(tar, 'pms/metadata.json')
            if metadata_content is not None:
                metadata = json.loads(metadata_content)

                output += '## Info (pms/metadata.json)\n'
                output += '~~~\n'
                output += f'Name: {metadata["name"]}\n'
                output += f'Version: {metadata["version"]}\n'
                output += f'Description: {metadata["description"]}\n'
                output += f'Maintainer: {metadata["maintainer"]}\n'
                output += f'Specification: {metadata["specification"]}\n'
                if 'homepage' in metadata:
                    output += f'Homepage: {metadata["homepage"]}\n'
                if 'dependencies' in metadata:
                    output += f'Dependencies: {metadata["dependencies"]}\n'
                output += '~~~\n'

            readme_contents = self._read_member_text(tar, 'pms/readme.md')
            if readme_contents is not None:
                output += '## Readme (pms/readme.md)\n'
                output += '~~~\n'
                output += f'{readme_contents}\n'
                output += '~~~\n'

            changelog_contents = self._read_member_text(tar, 'pms/changelog.md')
            if changelog_contents is not None:
                output += '## Readme (pms/changelog.md)\n'
                output += '~~~\n'
                output += f'{changelog_contents}\n'
                output += '~~~\n'

            script_names = ['preinst', 'install', 'postinst', 'prerm', 'remove', 'postrm']
            script_extensions = ['.ps1', '.cmd', '.py']

            for script_name in script_names:
                for script_extension in script_extensions:
                    script_path = f'pms/{script_name}{script_extension}'
                    script_contents = self._read_member_text(tar, script_path)
                    if script_contents is not None:
                        output += f'## Script {script_path}\n'
                        output += '~~~\n'
                        output += f'{script_contents}\n'
                        output += '~~~\n'

            if 'data/' in names:
                output += '## Files\n'
                output += '~~~\n'
                for member in tar.getmembers():
                    if member.name.startswith('data/'):
                        output += f'{member.name}\n'

                output += '~~~\n'

        return output

    def package_metadata(self, package):
        """
        dict package_metadata(string package)
        """

        with tarfile.open(package, 'r:gz') as tar:
            metadata_content = self._read_member_text(tar, 'pms/metadata.json')
            if metadata_content is None:
                raise KeyError('pms/metadata.json not found in package archive')

        metadata = json.loads(metadata_content)
        metadata['architecture'] = 'x64'

        return metadata

    def source_template(self, deploy):
        """
        string source_template(Deployment deploy)
        """

        from ..models import Deployment

        if deploy.source == Deployment.SOURCE_INTERNAL:
            return '{{protocol}}://{{server}}{media_url}{project}/{trailing_path}/{name} {components}\n'.format(
                media_url=self.media_url,
                project=self._validate_template_value(deploy.project.slug, 'project'),
                trailing_path=get_setting('MIGASFREE_REPOSITORY_TRAILING_PATH'),
                name=self._validate_template_value(deploy.slug, 'name'),
                components=self._validate_template_value(self.components, 'components'),
            )

        if deploy.source == Deployment.SOURCE_EXTERNAL:
            return '{{protocol}}://{{server}}/src/{project}/{trailing_path}/{name} {suite} {components}\n'.format(
                project=self._validate_template_value(deploy.project.slug, 'project'),
                trailing_path=get_setting('MIGASFREE_EXTERNAL_TRAILING_PATH'),
                name=self._validate_template_value(deploy.slug, 'name'),
                suite=self._validate_template_value(deploy.suite, 'suite'),
                components=self._validate_template_value(deploy.components, 'components'),
            )

        return ''
