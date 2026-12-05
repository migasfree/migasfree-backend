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

import functools
import json
import logging
import os
import subprocess

from django.conf import settings
from django.utils.translation import gettext
from jwcrypto import jwe, jwk, jws
from jwcrypto.common import JWException, json_encode

from migasfree import __contact__

from .utils import read_file, write_file

ALG_SIGN = 'RS256'
ALG_ENC = 'RSA-OAEP-256'
ENC_CONTENT = 'A256CBC-HS512'
TYPE_JWE = 'JWE'

logger = logging.getLogger('migasfree')


@functools.lru_cache(maxsize=16)
def load_jwk(filename):
    """
    Loads a JWK from a PEM file with caching.

    Results are cached in memory to avoid repeated file reads and PEM parsing.
    Use clear_jwk_cache() to invalidate the cache when keys are regenerated.

    Args:
        filename (str): Key filename (relative to MIGASFREE_KEYS_DIR)

    Returns:
        jwk.JWK: loaded JWK object
    """
    return jwk.JWK.from_pem(read_file(os.path.join(settings.MIGASFREE_KEYS_DIR, filename)))


def clear_jwk_cache():
    """
    Clears the JWK cache.

    Call this after regenerating keys to ensure fresh keys are loaded.
    """
    load_jwk.cache_clear()


def sign(claims, priv_key):
    """
    string sign(dict claims, string priv_key)
    """
    priv_jwk = load_jwk(priv_key)

    # Normalize to JSON string
    payload = json.dumps(claims) if isinstance(claims, dict) else claims
    payload_bytes = str(payload).encode('utf-8')

    jws_token = jws.JWS(payload_bytes)
    jws_token.add_signature(priv_jwk, header=json_encode({'alg': ALG_SIGN, 'kid': priv_jwk.thumbprint()}))

    return jws_token.serialize()


def verify(jwt, pub_key):
    """
    bytes verify(string jwt, string pub_key)
    """
    pub_jwk = load_jwk(pub_key)

    jws_token = jws.JWS()
    jws_token.deserialize(jwt)
    jws_token.verify(pub_jwk, alg=ALG_SIGN)

    return jws_token.payload


def encrypt(claims, pub_key):
    """
    string encrypt(dict claims, string pub_key)
    """
    pub_jwk = load_jwk(pub_key)

    protected_header = {
        'alg': ALG_ENC,
        'enc': ENC_CONTENT,
        'typ': TYPE_JWE,
        'kid': pub_jwk.thumbprint(),
    }
    jwe_token = jwe.JWE(json.dumps(claims).encode('utf-8'), recipient=pub_jwk, protected=protected_header)

    return jwe_token.serialize()


def decrypt(jwt, priv_key):
    """
    string decrypt(string jwt, string priv_key)
    """
    priv_jwk = load_jwk(priv_key)

    jwe_token = jwe.JWE(algs=[ALG_ENC, ENC_CONTENT])
    jwe_token.deserialize(jwt, key=priv_jwk)
    payload = jwe_token.payload

    return payload.decode('utf-8') if isinstance(payload, bytes) else str(payload)


_NO_JSON = object()


def _verify_payload_matches(jws_payload, claimed_data):
    """Ensure the cryptographically verified JWS payload matches jwt['data']."""
    if isinstance(jws_payload, bytes):
        payload_bytes = jws_payload
        payload_str = jws_payload.decode('utf-8')
    else:
        payload_str = str(jws_payload)
        payload_bytes = payload_str.encode('utf-8')

    try:
        parsed = json.loads(payload_str)
    except ValueError:
        parsed = _NO_JSON

    if parsed is not _NO_JSON and parsed == claimed_data:
        return True

    # sign() uses str(claims) for non-dict payloads (e.g., list, str)
    return not isinstance(claimed_data, dict) and payload_bytes == str(claimed_data).encode('utf-8')


def wrap(data, sign_key, encrypt_key):
    """
    string wrap(dict data, string sign_key, string encrypt_key)
    """
    claims = {'data': data, 'sign': sign(data, sign_key)}

    return encrypt(claims, encrypt_key)


def unwrap(data, decrypt_key, verify_key):
    """
    dict unwrap(string data, string decrypt_key, string verify_key)
    """
    if not data:
        return gettext('Invalid Data')

    try:
        jwt = json.loads(decrypt(data, decrypt_key))
        if not isinstance(jwt, dict) or 'sign' not in jwt or 'data' not in jwt:
            return gettext('Invalid Data')
    except (JWException, ValueError, TypeError, KeyError) as e:
        logger.debug('exception: %s', str(e))
        logger.debug('data: %s', data)
        logger.debug('decrypt key: %s', decrypt_key)
        return gettext('Invalid Data')

    try:
        jws_token = verify(jwt['sign'], verify_key)
    except (JWException, ValueError, TypeError) as e:
        logger.debug('exception: %s', str(e))
        logger.debug('sign: %s', jwt.get('sign'))
        logger.debug('verify key: %s', verify_key)
        return gettext('Invalid Signature')

    if not jws_token:
        return gettext('Invalid Signature')

    try:
        matched = _verify_payload_matches(jws_token, jwt['data'])
    except ValueError:
        return gettext('Invalid Signature')

    if not matched:
        return gettext('Invalid Signature')

    return jwt['data']


def check_keys_path():
    if not os.path.lexists(settings.MIGASFREE_KEYS_DIR):
        os.makedirs(settings.MIGASFREE_KEYS_DIR)


def generate_rsa_keys(name='migasfree-server'):
    check_keys_path()

    private_pem = os.path.join(settings.MIGASFREE_KEYS_DIR, f'{name}.pri')
    public_pem = os.path.join(settings.MIGASFREE_KEYS_DIR, f'{name}.pub')

    key = jwk.JWK.generate(kty='RSA', size=2048)
    write_file(public_pem, key.export_to_pem())
    write_file(private_pem, key.export_to_pem(private_key=True, password=None))

    # read only keys
    os.chmod(private_pem, 0o400)
    os.chmod(public_pem, 0o400)

    # Invalidate cache to ensure fresh keys are loaded
    clear_jwk_cache()


def create_server_keys():
    generate_rsa_keys('migasfree-server')
    generate_rsa_keys('migasfree-packager')
    gpg_get_key('migasfree-repository')


def gpg_get_key(name):
    """
    Returns GPG keys (if not exists it is created)
    """

    gpg_home = os.path.join(settings.MIGASFREE_KEYS_DIR, '.gnupg')
    gpg_conf = os.path.join(gpg_home, 'gpg.conf')
    gpg_agent_conf = os.path.join(gpg_home, 'gpg-agent.conf')
    public_key = os.path.join(gpg_home, f'{name}.gpg')
    private_key = os.path.join(gpg_home, f'{name}.sec')

    if not os.path.exists(gpg_home):
        os.makedirs(gpg_home, 0o700)
        # creates configuration file
        write_file(gpg_conf, 'cert-digest-algo SHA256\ndigest-algo SHA256\nuse-agent\npinentry-mode loopback')
        os.chmod(gpg_conf, 0o600)
        write_file(gpg_agent_conf, 'allow-loopback-pinentry')
        os.chmod(gpg_agent_conf, 0o600)

    if not os.path.exists(public_key):
        os.environ['GNUPGHOME'] = gpg_home

        key_params = f"""
Key-Type: RSA
Key-Length: 4096
Name-Real: {name}
Name-Email: {__contact__}
Expire-Date: 0
"""

        command = ['gpg', '--batch', '--generate-key', '--pinentry-mode', 'loopback', '--passphrase', '']
        subprocess.run(command, input=key_params, text=True, capture_output=True, check=True)

        command = ['gpg', '--list-keys', name]
        output = subprocess.check_output(command, text=True)
        fingerprint = output.split('\n')[1].split('/')[-1].strip()

        # sign the key's UserID with SHA256
        subprocess.run(
            [
                'gpg',
                '--batch',
                '--cert-digest-algo',
                'SHA256',
                '--pinentry-mode',
                'loopback',
                '--passphrase',
                '',
                '--sign-key',
                fingerprint,
            ],
            check=True,
        )

        # export and save public key
        result = subprocess.run(
            ['gpg', '--armor', '--export', fingerprint],
            capture_output=True,
            check=True,
        )
        write_file(public_key, result.stdout)
        os.chmod(public_key, 0o600)

        # export and save private key
        result = subprocess.run(
            ['gpg', '--armor', '--export-secret-key', fingerprint],
            capture_output=True,
            check=True,
        )
        write_file(private_key, result.stdout)
        os.chmod(private_key, 0o600)

    return read_file(public_key)
