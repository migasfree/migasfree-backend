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

import importlib
import inspect
import pkgutil
import sys
from importlib import import_module

import migasfree.core.pms.plugins

from .apt import Apt
from .dnf import Dnf
from .pacman import Pacman
from .pms import Pms
from .wpt import Wpt
from .yum import Yum
from .zypper import Zypper


def iter_namespace(ns_pkg):
    return pkgutil.iter_modules(ns_pkg.__path__, ns_pkg.__name__ + '.')


def get_discovered_plugins():
    return {name: importlib.import_module(name) for finder, name, ispkg in iter_namespace(migasfree.core.pms.plugins)}


def get_available_pms():
    ret = [
        ('apt', 'apt'),
        ('dnf', 'dnf'),
        ('pacman', 'pacman'),
        ('wpt', 'wpt'),
        ('yum', 'yum'),
        ('zypper', 'zypper'),
    ]

    discovered_plugins = get_discovered_plugins()
    for item in discovered_plugins:
        pms = item.split('.')[-1]
        ret.append((pms, pms))

    return tuple(sorted(ret, key=lambda x: x[0]))


def get_available_mimetypes():
    ret = Apt().mimetype + Dnf().mimetype + Pacman().mimetype + Wpt().mimetype + Yum().mimetype + Zypper().mimetype

    discovered_plugins = get_discovered_plugins()
    for item in discovered_plugins:
        for class_ in inspect.getmembers(sys.modules[item], inspect.isclass):
            if issubclass(class_[1], Pms) and class_[1] is not Pms:
                ret += class_[1]().mimetype

    return set(ret)


def get_available_extensions():
    ret = (
        Apt().extensions
        + Dnf().extensions
        + Pacman().extensions
        + Wpt().extensions
        + Yum().extensions
        + Zypper().extensions
    )

    discovered_plugins = get_discovered_plugins()
    for item in discovered_plugins:
        for class_ in inspect.getmembers(sys.modules[item], inspect.isclass):
            if issubclass(class_[1], Pms) and class_[1] is not Pms:
                ret += class_[1]().extensions

    return set(ret)


def get_available_architectures():
    ret = (
        Apt().architectures
        + Dnf().architectures
        + Pacman().architectures
        + Wpt().architectures
        + Yum().architectures
        + Zypper().architectures
    )

    discovered_plugins = get_discovered_plugins()
    for item in discovered_plugins:
        for class_ in inspect.getmembers(sys.modules[item], inspect.isclass):
            if issubclass(class_[1], Pms) and class_[1] is not Pms:
                ret += class_[1]().architectures

    return sorted(set(ret), key=lambda x: -len(x))


def get_pms(name):
    if not name:
        return None

    available_pms = dict(get_available_pms())
    pms_module = available_pms.get(name)
    if not pms_module:
        return None

    if pms_module in ['apt', 'dnf', 'pacman', 'wpt', 'yum', 'zypper']:
        mod = import_module(f'migasfree.core.pms.{pms_module}')
    else:
        mod = import_module(f'migasfree.core.pms.plugins.{pms_module}')

    return getattr(mod, name.capitalize())()
