# Copyright (c) 2026 Jose Antonio Chavarría <jachavar@gmail.com>
# Copyright (c) 2026 Alberto Gacías <alberto@migasfree.org>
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
import logging
import os
import re
import ssl
import tempfile
from mimetypes import guess_type
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from django.conf import settings
from django.core.cache import cache
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.utils.html import escape
from django.utils.translation import gettext as _
from rest_framework import status

from ...client.models import Notification
from ...utils import is_safe_url

logger = logging.getLogger('migasfree')


class RangeFileWrapper:
    # from https://gist.github.com/dcwatson/cb5d8157a8fa5a4a046e

    def __init__(self, file_object, blk_size=8192, offset=0, length=None):
        self.file_object = file_object
        self.file_object.seek(offset, os.SEEK_SET)
        self.remaining = length
        self.blk_size = blk_size

    def close(self):
        if hasattr(self.file_object, 'close'):
            self.file_object.close()

    def __iter__(self):
        return self

    def __next__(self):
        if self.remaining is None:
            # If remaining is None, we're reading the entire file
            data = self.file_object.read(self.blk_size)
            if data:
                return data

            raise StopIteration()

        if self.remaining <= 0:
            raise StopIteration()

        data = self.file_object.read(min(self.remaining, self.blk_size))
        if not data:
            raise StopIteration()

        self.remaining -= len(data)

        return data


DEFAULT_CHUNK_SIZE = 8192
SOURCE_NOTIFICATION_COOLDOWN_SECONDS = 300
REMOTE_FETCH_TIMEOUT = 30
MAX_REDIRECTS = 3


def add_notification_get_source_file(error, deployment, resource, remote, from_):
    digest = hashlib.sha256(f'{deployment.id}:{resource}:{error}'.encode()).hexdigest()
    cache_key = f'migasfree:src_notify:{digest}'
    try:
        if not cache.add(cache_key, 1, timeout=SOURCE_NOTIFICATION_COOLDOWN_SECONDS):
            return
    except Exception as exc:
        logger.debug('Notification rate-limit cache unavailable: %s', exc)

    Notification.objects.create(
        _('Deployment (external source): [%s], resource: [%s], remote file: [%s], from [%s]. Error: %s')
        % (f'{deployment.name}@{deployment.project.name}', resource, remote, from_, error)
    )


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _safe_urlopen(url, timeout=REMOTE_FETCH_TIMEOUT, max_redirects=MAX_REDIRECTS, method='GET'):
    current_url = url
    opener = build_opener(_NoRedirectHandler, HTTPSHandler(context=ssl.create_default_context()))

    for _attempt in range(max_redirects + 1):
        if not is_safe_url(current_url):
            raise URLError(f'Unsafe URL blocked: {current_url}')

        try:
            return opener.open(Request(current_url, method=method), timeout=timeout)
        except HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get('Location')
                if not location:
                    raise
                exc.close()
                current_url = urljoin(current_url, location)
                continue
            raise

    raise URLError('Too many redirects')


def external_downloads(url, local_file):
    if not is_safe_url(url):
        raise ValueError(f'Unsafe URL blocked: {url}')

    dest_dir = os.path.dirname(os.path.abspath(local_file))
    os.makedirs(dest_dir, exist_ok=True)
    max_size = getattr(settings, 'MAX_FILE_SIZE', 0)
    total_read = 0
    tmp_path = None
    try:
        with (
            _safe_urlopen(url) as remote,
            tempfile.NamedTemporaryFile(mode='wb', dir=dest_dir, delete=False) as out,
        ):
            tmp_path = out.name
            while True:
                data = remote.read(DEFAULT_CHUNK_SIZE)
                if not data:
                    break
                total_read += len(data)
                if max_size and total_read > max_size:
                    raise ValueError('Remote file exceeds maximum allowed size')
                out.write(data)
        os.replace(tmp_path, local_file)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


class SourceFileService:
    @staticmethod
    async def read_remote_chunks(local_file, remote, chunk_size=DEFAULT_CHUNK_SIZE):
        if not remote:
            raise ValueError('Invalid remote file')

        if chunk_size <= 0:
            raise ValueError('Chunk size must be greater than zero')

        max_size = getattr(settings, 'MAX_FILE_SIZE', 0)
        dest_dir = os.path.dirname(os.path.abspath(local_file))
        os.makedirs(dest_dir, exist_ok=True)
        total_read = 0
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode='wb', dir=dest_dir, delete=False) as tmp_file:
                tmp_path = tmp_file.name
                while True:
                    data = remote.read(chunk_size)
                    if not data:
                        break

                    total_read += len(data)
                    if max_size and total_read > max_size:
                        raise ValueError('Remote file exceeds maximum allowed size')

                    yield data
                    tmp_file.write(data)
                    tmp_file.flush()

            os.replace(tmp_path, local_file)
            tmp_path = None
        except Exception as e:
            logger.error('Error reading remote file: %s', str(e))
            raise
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
            if hasattr(remote, 'close'):
                remote.close()

    @staticmethod
    def is_valid_resource(resource):
        return bool(
            resource
            and re.match(r'^[a-zA-Z0-9_\-\+~/.]+$', resource)
            and not resource.startswith('/')
            and '//' not in resource
            and '..' not in resource.split('/')
        )

    @staticmethod
    def handle_file_not_exists(source, resource, file_local, path, client_ip):
        if not SourceFileService.is_valid_resource(resource):
            logger.error('Invalid resource path: %s', resource)
            return HttpResponse(f'Invalid resource path: {escape(resource)}', status=status.HTTP_400_BAD_REQUEST)

        url = urljoin(f'{source.base_url}/', resource)
        base_parsed = urlparse(source.base_url)
        target_parsed = urlparse(url)
        if (target_parsed.scheme, target_parsed.netloc) != (base_parsed.scheme, base_parsed.netloc):
            error_msg = f'Origin mismatch detected: {escape(url)}'
            logger.error(error_msg)
            add_notification_get_source_file(error_msg, source, path, url, client_ip)
            return HttpResponse('Forbidden: Unsafe URL', status=status.HTTP_403_FORBIDDEN)

        logger.debug('get url %s', url)

        if not is_safe_url(url):
            error_msg = f'Unsafe URL detected: {escape(url)}'
            logger.error(error_msg)
            add_notification_get_source_file(error_msg, source, path, url, client_ip)
            return HttpResponse('Forbidden: Unsafe URL', status=status.HTTP_403_FORBIDDEN)

        remote_file = None
        stream_started = False
        try:
            remote_file = _safe_urlopen(url)

            remote_file_status = remote_file.getcode()
            if remote_file_status != status.HTTP_200_OK:
                add_notification_get_source_file(f'HTTP Error: {remote_file_status}', source, path, url, client_ip)
                return HttpResponse(f'HTTP Error: {remote_file_status} {escape(url)}', status=remote_file_status)

            remote_file_size = remote_file.info().get('Content-Length')
            if remote_file_size is None:
                add_notification_get_source_file('Error: Failed to get file size', source, path, url, client_ip)
                return HttpResponse(
                    f'Error: Failed to get file size {escape(url)}', status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

            max_size = getattr(settings, 'MAX_FILE_SIZE', 0)
            if max_size:
                try:
                    content_length = int(remote_file_size)
                except ValueError:
                    return HttpResponse(
                        'Error: Invalid Content-Length header', status=status.HTTP_502_BAD_GATEWAY
                    )
                if content_length > max_size:
                    return HttpResponse(
                        'Remote file exceeds maximum allowed size', status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
                    )

            os.makedirs(os.path.dirname(file_local), exist_ok=True)

            response = StreamingHttpResponse(
                SourceFileService.read_remote_chunks(file_local, remote_file),
                content_type='application/octet-stream',
            )
            response['X-Content-Type-Options'] = 'nosniff'
            stream_started = True

            return response
        except HTTPError as e:
            add_notification_get_source_file(f'HTTP Error: {e.code}', source, path, url, client_ip)
            return HttpResponse(f'HTTP Error: {e.code} {escape(url)}', status=e.code)
        except URLError as e:
            add_notification_get_source_file(f'URL Error: {e.reason}', source, path, url, client_ip)
            return HttpResponse(f'URL Error: {escape(e.reason)} {escape(url)}', status=status.HTTP_502_BAD_GATEWAY)
        except Exception as e:
            error_message = f'Error: {e!s} {escape(url)}'
            logger.error(error_message)
            add_notification_get_source_file(f'Error: {e!s}', source, path, url, client_ip)
            return HttpResponse('An internal error has occurred', status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        finally:
            if not stream_started and remote_file is not None and hasattr(remote_file, 'close'):
                remote_file.close()

    @staticmethod
    def handle_file_exists(file_local, request):
        if not os.path.isfile(file_local):
            return HttpResponse(status=status.HTTP_204_NO_CONTENT)

        size = os.path.getsize(file_local)

        range_header = request.META.get('HTTP_RANGE', '').strip()
        range_re = re.compile(r'bytes\s*=\s*(\d+)\s*-\s*(\d*)', re.I)

        range_match = range_re.match(range_header)
        if range_match and os.path.exists(os.path.dirname(file_local)):
            content_type, _ = guess_type(file_local)
            content_type = content_type or 'application/octet-stream'

            first_byte, last_byte = range_match.groups()
            first_byte = int(first_byte) if first_byte else 0

            if first_byte >= size:
                return HttpResponse(status=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE)

            last_byte = int(last_byte) if last_byte else size - 1
            if last_byte >= size:
                last_byte = size - 1

            length = last_byte - first_byte + 1

            logger.debug('get local file streaming %s', file_local)

            f = open(file_local, 'rb')  # noqa: SIM115 - closed by RangeFileWrapper.close()
            response = StreamingHttpResponse(
                RangeFileWrapper(f, offset=first_byte, length=length),
                status=status.HTTP_206_PARTIAL_CONTENT,
                content_type=content_type,
            )
            response['Content-Disposition'] = f'attachment; filename="{os.path.basename(file_local)}"'
            response['Content-Length'] = str(length)
            response['Content-Range'] = f'bytes {first_byte}-{last_byte}/{size}'
            response['Accept-Ranges'] = 'bytes'
            response['X-Content-Type-Options'] = 'nosniff'

            return response

        logger.debug('get local file wrapper %s', file_local)

        f = open(file_local, 'rb')  # noqa: SIM115 - closed by FileResponse
        response = FileResponse(f, content_type='application/octet-stream')
        response['Content-Disposition'] = f'attachment; filename="{os.path.basename(file_local)}"'
        response['Content-Length'] = size
        response['Accept-Ranges'] = 'bytes'
        response['X-Content-Type-Options'] = 'nosniff'

        return response
