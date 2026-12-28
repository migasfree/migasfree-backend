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

import copy
import fcntl
import hashlib
import ipaddress
import json
import logging
import os
import select
import shlex
import socket
import subprocess
import tempfile
from datetime import timedelta
from urllib.parse import urlparse

logger = logging.getLogger('migasfree')


def is_safe_url(url):
    """
    Validates that a URL is safe to access (no internal/reserved IPv4 or IPv6 addresses).
    Returns True if safe, False otherwise.
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            return False

        hostname = parsed.hostname
        if not hostname:
            return False

        try:
            addr_info = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        except OSError:
            return False  # Failed to resolve

        if not addr_info:
            return False

        for entry in addr_info:
            ip_str = entry[4][0]
            ip_addr = ipaddress.ip_address(ip_str)
            candidates = (ip_addr, ip_addr.ipv4_mapped) if getattr(ip_addr, 'ipv4_mapped', None) else (ip_addr,)
            for candidate in candidates:
                if not candidate.is_global or candidate.is_multicast:
                    return False

        return True

    except Exception:
        return False


def get_setting(name):
    ret = os.environ.get(name, None)
    if not ret:
        try:
            from django.conf import settings

            ret = getattr(settings, name, None)
        except (ImportError, AttributeError):
            pass

    return ret


def get_secret(name):
    file_ = os.path.join(get_setting('MIGASFREE_SECRET_DIR'), name)
    if os.path.exists(file_):
        return read_file(file_).decode().strip()

    return ''


def cmp(a, b):
    return (a > b) - (a < b)


DEFAULT_EXECUTE_TIMEOUT_SECONDS = 300


def execute(cmd, verbose=False, interactive=False, shell=False, cwd=None, env=None, timeout=None):
    """
    (int, string, string) execute(
        string cmd,
        bool verbose=False,
        bool interactive=True,
        bool shell=False,
        string cwd=None,
        dict env=None,
        int timeout=None
    )
    """

    _output_buffer = ''

    if verbose:
        logger.debug('Executing command: %s', cmd)

    executable = '/bin/bash' if shell else None

    if not shell and isinstance(cmd, str):
        cmd = shlex.split(cmd)

    if interactive:
        _process = subprocess.Popen(cmd, shell=shell, executable=executable, cwd=cwd, env=env)
    else:
        _process = subprocess.Popen(
            cmd, shell=shell, executable=executable, stderr=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd, env=env
        )

        if verbose:
            fcntl.fcntl(
                _process.stdout.fileno(),
                fcntl.F_SETFL,
                fcntl.fcntl(_process.stdout.fileno(), fcntl.F_GETFL) | os.O_NONBLOCK,
            )

            while _process.poll() is None:
                readx = select.select([_process.stdout.fileno()], [], [])[0]
                if readx:
                    chunk = _process.stdout.read()
                    if chunk and chunk != '\n':
                        logger.debug('%s', chunk)
                    _output_buffer = f'{_output_buffer}{chunk}'

    try:
        _output, _error = _process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _process.kill()
        _output, _error = _process.communicate()
        return 124, _output.decode('utf-8', errors='replace') if isinstance(_output, bytes) else (_output or ''), (
            f'Command timed out after {timeout}s'
        )

    if not interactive and _output_buffer:
        _output = _output_buffer

    if isinstance(_output, bytes) and not isinstance(_output, str):
        _output = str(_output, encoding='utf8')
    if isinstance(_error, bytes) and not isinstance(_error, str):
        _error = str(_error, encoding='utf8')

    return _process.returncode, _output, _error


def write_file(filename, content):
    """
    bool write_file(string filename, string content)
    """

    try:
        with open(filename, 'wb') as file:
            try:
                file.write(content.encode('utf-8'))
            except AttributeError:
                file.write(content)

            file.flush()
            os.fsync(file.fileno())

        return True
    except OSError:
        return False


def read_file(filename):
    with open(filename, 'rb') as _file:
        ret = _file.read()

    return ret


def get_client_ip(request):
    if not hasattr(request, 'META') or not isinstance(request.META, dict):
        return None

    remote_addr = request.META.get('REMOTE_ADDR')
    num_proxies = get_setting('MIGASFREE_NUM_PROXIES')
    if num_proxies is None:
        num_proxies = 1

    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if num_proxies > 0 and x_forwarded_for:
        parts = [p.strip() for p in x_forwarded_for.split(',') if p.strip()]
        if len(parts) >= num_proxies:
            candidate = parts[-num_proxies]
            try:
                ipaddress.ip_address(candidate)
                return candidate
            except ValueError:
                pass

    return remote_addr


def get_proxied_ip_address(request):
    ip = request.META.get('REMOTE_ADDR')
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')

    if x_forwarded_for:
        forwarded_ip = x_forwarded_for.split(',')[0].strip()
        if ip != forwarded_ip:
            ip = f'{ip}/{forwarded_ip}'

    return ip


def uuid_validate(uuid):
    if len(uuid) == 32:
        uuid = f'{uuid[0:8]}-{uuid[8:12]}-{uuid[12:16]}-{uuid[16:20]}-{uuid[20:32]}'

    if uuid in get_setting('MIGASFREE_INVALID_UUID'):
        return ''

    return uuid


def uuid_change_format(uuid):
    """
    change to big-endian or little-endian format
    """
    if not uuid:
        return ''

    if len(uuid) == 36:
        return f'{uuid[6:8]}{uuid[4:6]}{uuid[2:4]}{uuid[0:2]}-{uuid[11:13]}{uuid[9:11]}-{uuid[16:18]}{uuid[14:16]}-{uuid[19:23]}-{uuid[24:36]}'

    return uuid


def time_horizon(date, delay):
    """
    No weekends
    """
    weekday = date.weekday()  # [0 (Monday), 6 (Sunday)]
    delta = delay + ((delay + weekday) // 5 * 2)

    return date + timedelta(days=delta)


def swap_m2m(source, target, field):
    source_m2m = list(getattr(source, field).values_list('pk', flat=True))
    target_m2m = list(getattr(target, field).values_list('pk', flat=True))

    getattr(source, field).set(target_m2m)
    getattr(target, field).set(source_m2m)


def remove_empty_elements_from_dict(dic):
    return {k: remove_empty_elements_from_dict(v) if isinstance(v, dict) else v for k, v in dic.items() if v and k}


def replace_keys(data, aliases):
    return [{aliases.get(key, key): value for key, value in item.items()} for item in data]


def remove_duplicates_preserving_order(seq):
    """
    Removes duplicates from a sequence while preserving the original order of the elements.

    Args:
        seq (list): A sequence of elements.

    Returns:
        list: A new list with the duplicates removed while preserving the original order of the elements.
    """
    seen = set()
    seen_add = seen.add

    return [x for x in seq if not (x in seen or seen_add(x))]


def escape_format_string(text):
    return text.replace('{', '{{').replace('}', '}}')


def to_list(text):
    """
    Converts text with new lines and spaces to list (space delimiter)
    """
    return text.replace('\r', ' ').replace('\n', ' ').split() if text else []


def merge_dicts(*dicts):
    """
    Merge dictionaries with lists as values
    """
    ret = {}
    for dictionary in dicts:
        for key, value in dictionary.items():
            if key in ret and isinstance(ret[key], list):
                ret[key].extend(value)
            else:
                ret[key] = value

    return ret


def list_difference(l1, l2):
    """uses l1 as reference, returns list of items not in l2"""
    return list(set(l1).difference(l2))


def list_common(l1, l2):
    """uses l1 as reference, returns list of items in l2 (api_v4)"""
    return list(set(l1).intersection(l2))


def sort_depends(data):
    # if something fails, ask @agacias
    ret = []
    data_copy = copy.deepcopy(data)

    def sort():
        for item, dependencies in list(data_copy.items()):
            if not dependencies and data_copy:
                ret.append(item)
                del data_copy[item]
                for _, other_dependencies in list(data_copy.items()):
                    if item in other_dependencies:
                        other_dependencies.remove(item)

                sort()

        if data_copy:
            raise ValueError('Circular dependencies detected.', data_copy)

        return ret

    return sort()


def safe_join(base_dir, *parts):
    """Join path components and ensure the resolved path stays inside base_dir."""
    base_real = os.path.realpath(base_dir)
    if not parts:
        raise ValueError('At least one path component is required')

    for part in parts:
        if not isinstance(part, str) or '\x00' in part or os.path.isabs(part):
            raise ValueError(f'Unsafe path component: {part!r}')

    target_real = os.path.realpath(os.path.join(base_real, *parts))
    if os.path.commonpath([base_real, target_real]) != base_real or target_real == base_real:
        raise ValueError('Path escapes allowed base directory')

    return target_real


def sanitize_filename(name):
    """Validate that name is a plain filename without directory separators or traversal."""
    if (
        not isinstance(name, str)
        or not name
        or '\x00' in name
        or name in ('.', '..')
        or '/' in name
        or '\\' in name
        or os.path.basename(name) != name
    ):
        raise ValueError(f'Invalid filename: {name!r}')

    return name


def save_tempfile(file_):
    # prefix must ends always in slash
    prefix = os.path.join(get_setting('MIGASFREE_TMP_DIR'), '')
    fd, tempfn = tempfile.mkstemp(prefix=prefix)
    os.close(fd)
    try:
        with open(tempfn, 'wb') as temp_file:
            for chunk in file_.chunks():
                temp_file.write(chunk)
    except OSError as exc:
        if os.path.exists(tempfn):
            os.remove(tempfn)
        raise Exception(f'Problem with the input file {file_.name}') from exc

    return tempfn


def decode_dict(value):
    """
    https://www.geeksforgeeks.org/python-convert-bytestring-keyvalue-pair-of-dictionary-to-string/
    """
    return {y.decode(): value.get(y).decode() for y in value}


def decode_set(value):
    return {i.decode() for i in value}


def to_heatmap(results, range_name='day'):
    """
    :param results: [{"day": datetime, "count": int}, ...]
    :param range_name
    :return: [["YYYY-MM-DD", int], ...]
    """

    return [[item[range_name].strftime('%Y-%m-%d'), item['count']] for item in results]


def hash_args(args, kwargs):
    return hashlib.md5(json.dumps((args, kwargs)).encode()).hexdigest()


def normalize_line_breaks(text):
    return text.replace('\r\n', '\n') if text else text
