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

import json
import logging
import re

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from rest_framework.utils.encoders import JSONEncoder

from .. import secure
from .models import Project

logger = logging.getLogger('migasfree')

_SENSITIVE_LOG_SUBSTRINGS = ('password', 'secret', 'token', 'private_key', 'authorization', 'api_key', 'ticket')
_SENSITIVE_LOG_EXACT = frozenset({'key', 'pass', 'pwd', 'pri', 'privkey'})


def _is_sensitive_key(key):
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    return lowered in _SENSITIVE_LOG_EXACT or any(part in lowered for part in _SENSITIVE_LOG_SUBSTRINGS)


def _redact_sensitive_data(data):
    if isinstance(data, dict):
        return {k: ('***REDACTED***' if _is_sensitive_key(k) else _redact_sensitive_data(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [_redact_sensitive_data(item) for item in data]
    if isinstance(data, tuple):
        return tuple(_redact_sensitive_data(item) for item in data)
    return data


class SafeConnectionMixin:
    project = None
    decrypt_key = settings.MIGASFREE_PRIVATE_KEY
    sign_key = settings.MIGASFREE_PRIVATE_KEY

    verify_key = None
    encrypt_key = None

    def verify_mtls_identity(self, request, computer_uuid):
        """
        Verify mTLS client certificate identity if X-SSL-Client-CN header is present.

        The header format is a DN: /O=org/OU=unit/CN=UUID_CID
        (e.g., "/O=inv.org/OU=COMPUTERS/CN=201F1C33-F9DD-4197-9773-67CF86B63A5C_123")

        This verification ensures that the computer making the request matches
        the certificate's identity, preventing certificate theft/misuse.

        Args:
            request: The HTTP request object
            computer_uuid: The computer's UUID

        Raises:
            PermissionDenied: If the certificate identity doesn't match the request
        """
        client_dn = request.META.get('HTTP_X_SSL_CLIENT_CN')
        client_verify = request.META.get('HTTP_X_SSL_CLIENT_VERIFY')

        if client_verify not in (None, ''):
            normalized_verify = str(client_verify).strip().upper()
            allowed_verify = ('0', 'SUCCESS') if client_dn else ('0', 'SUCCESS', 'NONE')
            if normalized_verify not in allowed_verify:
                logger.warning('mTLS certificate verification failed: X-SSL-Client-Verify=%s', client_verify)
                raise PermissionDenied(_('mTLS certificate verification failed'))

        if not client_dn:
            # No mTLS certificate presented, skip verification
            logger.debug('No X-SSL-Client-CN header, skipping mTLS verification')
            return

        logger.debug('X-SSL-Client-CN header: %s', client_dn)

        # Parse the DN format: /O=org/OU=unit/CN=UUID_CertID
        try:
            cn_match = re.search(r'/CN=([^/]+)', client_dn)
            if not cn_match:
                raise ValueError('CN not found in DN')

            cn_value = cn_match.group(1)

            # Parse the CN format: UUID_CID
            parts = cn_value.rsplit('_', 1)
            if len(parts) != 2:
                raise ValueError('Invalid CN format')

            cert_uuid, _cert_cid = parts
        except (ValueError, TypeError) as e:
            logger.warning('Invalid X-SSL-Client-CN format: %s (%s)', client_dn, e)
            raise PermissionDenied(_('Invalid mTLS certificate CN format')) from e

        if not computer_uuid or cert_uuid.upper() != computer_uuid.upper():
            logger.warning('mTLS certificate UUID mismatch: cert_uuid=%s, computer_uuid=%s', cert_uuid, computer_uuid)
            raise PermissionDenied(_('mTLS certificate does not match the requesting computer'))

        logger.debug('mTLS identity verified: uuid=%s', cert_uuid)

    def verify_computer_identity(self, request, computer, check_project=True, allow_unsubscribed=False):
        """
        Verify mTLS certificate identity, project membership, and active subscription status.
        """
        self.verify_mtls_identity(request, computer.uuid)
        if check_project and self.project and computer.project_id != self.project.id:
            logger.warning(
                'Computer project mismatch: computer_project=%s, request_project=%s',
                computer.project_id,
                self.project.id,
            )
            raise PermissionDenied(_('Unexpected Computer Project'))
        if not allow_unsubscribed and computer.status == 'unsubscribed':
            logger.warning('Unsubscribed computer attempted safe request: computer_id=%s', computer.id)
            raise PermissionDenied(_('Unsubscribed computer'))

    def get_claims(self, data):
        """
        Decrypt and verify data
        data = {
            'msg': jwt,
            'project': project_name
        }
        """
        if not isinstance(data, dict):
            raise PermissionDenied(_('Invalid Data'))

        msg = data.get('msg')
        if not msg:
            raise PermissionDenied(_('Invalid Data'))

        if not self.verify_key:
            self.project = get_object_or_404(Project, name=data.get('project'))
            self.verify_key = f'{self.project.slug}.pub'

        claims = secure.unwrap(msg, decrypt_key=self.decrypt_key, verify_key=self.verify_key)
        if claims in (gettext('Invalid Data'), gettext('Invalid Signature')) or not isinstance(claims, dict):
            raise PermissionDenied(claims if isinstance(claims, str) else _('Invalid Data'))

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug('get_claims: %s', _redact_sensitive_data(claims))

        return claims

    def create_response(self, data):
        """
        Sign and encrypt data
        Returns: {
            'msg': jwt
        }
        """
        if not self.project and not self.encrypt_key:
            raise ObjectDoesNotExist(_('No key to sign message'))

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug('create_response: %s', _redact_sensitive_data(data))
        if not self.encrypt_key:
            self.encrypt_key = f'{self.project.slug}.pub'

        # Force serialization of any lazy objects (like translations) using DRF's JSONEncoder
        # before passing them to the JWE wrapping library which uses the standard JSON encoder.
        clean_data = json.loads(json.dumps(data, cls=JSONEncoder))

        msg = secure.wrap(clean_data, sign_key=self.sign_key, encrypt_key=self.encrypt_key)

        return {'msg': msg}
