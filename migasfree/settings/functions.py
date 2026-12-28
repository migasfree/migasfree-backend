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

import os
import random
import string


def secret_key(path):
    if not os.path.exists(path):
        os.makedirs(path)

    filename = os.path.join(path, 'secret_key.txt')
    if os.path.exists(filename):
        with open(filename, encoding='utf-8') as _file:
            key = _file.read().strip()
    else:
        key = ''.join(
            [
                random.SystemRandom().choice(f'{string.ascii_letters}{string.digits}{string.punctuation}')
                for i in range(50)
            ]
        )

        fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as outfile:
            outfile.write(key)
        os.chmod(filename, 0o600)

    return key
