import json
import os
import shutil
import tempfile

from django.test import TestCase, override_settings
from django.utils.translation import gettext

from migasfree import secure

# Create a temporary directory for keys
TEMP_KEYS_DIR = tempfile.mkdtemp()


@override_settings(MIGASFREE_KEYS_DIR=TEMP_KEYS_DIR)
class SecureTestCase(TestCase):
    @classmethod
    def tearDownClass(cls):
        if os.path.exists(TEMP_KEYS_DIR):
            shutil.rmtree(TEMP_KEYS_DIR)
        super().tearDownClass()

    def setUp(self):
        # Clear cache to avoid side effects
        secure.clear_jwk_cache()
        # Ensure dir exists
        if not os.path.exists(TEMP_KEYS_DIR):
            os.makedirs(TEMP_KEYS_DIR)

    def test_generate_rsa_keys(self):
        name = 'test-keys'
        secure.generate_rsa_keys(name)
        self.assertTrue(os.path.exists(os.path.join(TEMP_KEYS_DIR, f'{name}.pri')))
        self.assertTrue(os.path.exists(os.path.join(TEMP_KEYS_DIR, f'{name}.pub')))

    def test_sign_and_verify(self):
        name = 'test-sign'
        secure.generate_rsa_keys(name)
        data = {'hello': 'world'}

        # Sign
        token = secure.sign(data, f'{name}.pri')
        self.assertIsInstance(token, str)

        # Verify
        payload = secure.verify(token, f'{name}.pub')
        self.assertEqual(payload, json.dumps(data).encode('utf-8'))

    def test_encrypt_and_decrypt(self):
        name = 'test-enc'
        secure.generate_rsa_keys(name)
        data = {'secret': 'data'}

        # Encrypt (encrypts for public key holder)
        token = secure.encrypt(data, f'{name}.pub')
        self.assertIsInstance(token, str)

        # Decrypt (decrypts with private key)
        decrypted = secure.decrypt(token, f'{name}.pri')
        # decrypt returns string (decoded utf-8)
        self.assertEqual(json.loads(decrypted), data)

    def test_wrap_and_unwrap(self):
        sender = 'sender'
        recipient = 'recipient'
        secure.generate_rsa_keys(sender)
        secure.generate_rsa_keys(recipient)

        data = {'transferred': 'data'}

        # Wrap: Sign with Sender Private, Encrypt with Recipient Public
        token = secure.wrap(data, f'{sender}.pri', f'{recipient}.pub')

        # Unwrap: Decrypt with Recipient Private, Verify with Sender Public
        unwrapped_data = secure.unwrap(token, f'{recipient}.pri', f'{sender}.pub')

        self.assertEqual(unwrapped_data, data)

    def test_unwrap_invalid_signature(self):
        sender = 'sender'
        attacker = 'attacker'
        recipient = 'recipient'
        secure.generate_rsa_keys(sender)
        secure.generate_rsa_keys(attacker)
        secure.generate_rsa_keys(recipient)

        data = {'fake': 'data'}

        # Signed by attacker, but claim to be sender
        token = secure.wrap(data, f'{attacker}.pri', f'{recipient}.pub')

        # Recipient tries to unwrap expecting sender signature
        result = secure.unwrap(token, f'{recipient}.pri', f'{sender}.pub')

        self.assertEqual(result, gettext('Invalid Signature'))

    def test_unwrap_rejects_mismatched_signed_payload(self):
        """Ensure forged jwt['data'] paired with a valid JWS over different data is rejected."""
        sender = 'sender-forged'
        recipient = 'recipient-forged'
        secure.generate_rsa_keys(sender)
        secure.generate_rsa_keys(recipient)

        valid_sign = secure.sign({'id': 1, 'safe': True}, f'{sender}.pri')
        forged_claims = {
            'data': {'id': 999, 'admin': True},
            'sign': valid_sign,
        }
        forged_token = secure.encrypt(forged_claims, f'{recipient}.pub')

        result = secure.unwrap(forged_token, f'{recipient}.pri', f'{sender}.pub')
        self.assertEqual(result, gettext('Invalid Signature'))

    def test_unwrap_handles_malformed_inputs(self):
        """Ensure empty or structurally invalid decrypted payloads return Invalid Data instead of raising."""
        sender = 'sender-malformed'
        recipient = 'recipient-malformed'
        secure.generate_rsa_keys(sender)
        secure.generate_rsa_keys(recipient)

        self.assertEqual(secure.unwrap('', f'{recipient}.pri', f'{sender}.pub'), gettext('Invalid Data'))
        self.assertEqual(secure.unwrap(None, f'{recipient}.pri', f'{sender}.pub'), gettext('Invalid Data'))

        missing_keys_token = secure.encrypt({'only_data': 1}, f'{recipient}.pub')
        self.assertEqual(
            secure.unwrap(missing_keys_token, f'{recipient}.pri', f'{sender}.pub'),
            gettext('Invalid Data'),
        )

    def test_wrap_and_unwrap_non_dict_payload(self):
        """Ensure list/string payloads signed via str(claims) still round-trip cleanly."""
        sender = 'sender-list'
        recipient = 'recipient-list'
        secure.generate_rsa_keys(sender)
        secure.generate_rsa_keys(recipient)

        for payload in (['PR1-val1', 'PR2-val2'], 'EOT OK'):
            token = secure.wrap(payload, f'{sender}.pri', f'{recipient}.pub')
            self.assertEqual(secure.unwrap(token, f'{recipient}.pri', f'{sender}.pub'), payload)

    def test_safe_connection_mixin_rejects_forged_claims_and_cross_project(self):
        """Ensure SafeConnectionMixin.get_claims and verify_computer_identity fail closed."""
        from types import SimpleNamespace

        from django.core.exceptions import PermissionDenied

        from migasfree.core.mixins import SafeConnectionMixin

        secure.generate_rsa_keys('migasfree-server')
        secure.generate_rsa_keys('proj-a')

        mixin = SafeConnectionMixin()
        mixin.decrypt_key = 'migasfree-server.pri'
        mixin.verify_key = 'proj-a.pub'
        mixin.project = SimpleNamespace(id=10, slug='proj-a', name='proj-a')

        with self.assertRaises(PermissionDenied):
            mixin.get_claims({'project': 'proj-a'})

        forged_msg = secure.encrypt(
            {'data': {'id': 2}, 'sign': secure.sign({'id': 1}, 'proj-a.pri')},
            'migasfree-server.pub',
        )
        with self.assertRaises(PermissionDenied):
            mixin.get_claims({'project': 'proj-a', 'msg': forged_msg})

        req = SimpleNamespace(META={})
        other_project_computer = SimpleNamespace(uuid='11111111-1111-1111-1111-111111111111', project_id=20)
        with self.assertRaises(PermissionDenied):
            mixin.verify_computer_identity(req, other_project_computer)
