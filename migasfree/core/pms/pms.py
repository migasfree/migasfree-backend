# Copyright (c) 2015-2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2015-2026 Alberto Gacías <alberto@migasfree.org>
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

from ...utils import get_setting


class Pms:
    """
    PMS: Package Management System
    Interface class
    Abstract methods
    """

    name = ''  # Package Management System name
    relative_path = ''
    mimetype = []
    components = 'PKGS'
    extensions = []
    architectures = []

    def __init__(self):
        self.keys_path = get_setting('MIGASFREE_KEYS_DIR')
        self.media_url = get_setting('MEDIA_URL')

    def __str__(self):
        """
        string __str__(void)
        """

        return self.name

    @staticmethod
    def _validate_template_value(value, field_name, forbid_brackets=False):
        if value is None:
            return ''
        text = str(value)
        if any(ch in text for ch in ('\r', '\n', '\x00')):
            raise ValueError(f'Invalid control character in repository template field: {field_name}')
        if forbid_brackets and ('[' in text or ']' in text):
            raise ValueError(f'Invalid bracket character in repository template field: {field_name}')
        return text

    def create_repository(self, path, arch):
        """
        (int, string, string) create_repository(
            string path, string arch
        )
        """

        raise NotImplementedError

    def package_info(self, package):
        """
        string package_info(string package)
        """

        raise NotImplementedError

    def package_metadata(self, package):
        """
        dict package_metadata(string package)
        """

        raise NotImplementedError

    def source_template(self, deploy):
        """
        string source_template(Deployment deploy)
        """

        raise NotImplementedError
