import json
import tempfile
import unittest
from pathlib import Path
from backend.auth import AuthStore, AuthError


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = 1000
        self.auth = AuthStore(self.temp.name, clock=lambda: self.now)

    def tearDown(self):
        self.temp.cleanup()

    def test_pair_once_and_hash_only_persistence(self):
        result = self.auth.pair(self.auth.code, '测试手机', 'peer')
        raw = Path(self.temp.name, 'devices.json').read_text()
        self.assertNotIn(result['token'], raw)
        self.assertEqual(self.auth.authenticate(result['token']), result['deviceID'])
        with self.assertRaises(AuthError):
            self.auth.pair(self.auth.code, '另一台', 'peer')
        self.assertEqual(Path(self.temp.name, 'devices.json').stat().st_mode & 0o777, 0o600)
        reloaded = AuthStore(self.temp.name)
        self.assertEqual(reloaded.authenticate(result['token']), result['deviceID'])

    def test_expiration_and_rotation(self):
        code = self.auth.code
        self.now += 301
        with self.assertRaises(AuthError):
            self.auth.pair(code, '手机')
        self.auth.rotate()
        self.assertNotEqual(code, self.auth.code)
        self.assertTrue(self.auth.available)

    def test_pin_rate_limit(self):
        for _ in range(5):
            with self.assertRaises(AuthError):
                self.auth.pair('错误', '手机', 'peer')
        with self.assertRaisesRegex(AuthError, '频繁'):
            self.auth.pair(self.auth.pin, '手机', 'peer')
        self.now += 61
        self.assertIn('token', self.auth.pair(self.auth.pin, '手机', 'peer'))

    def test_settings_and_revocation(self):
        result = self.auth.pair(self.auth.pin, '手机')
        identity = result['deviceID']
        value = {'buttons': [{'title': '复制', 'action': {'op': 'system.key', 'name': 'copy'}}]}
        self.auth.put_settings(identity, value)
        value['buttons'].clear()
        self.assertEqual(len(self.auth.get_settings(identity)['buttons']), 1)
        with self.assertRaises(AuthError):
            self.auth.put_settings(identity, [])
        with self.assertRaises(AuthError):
            self.auth.put_settings(identity, {'large': 'x' * (256 * 1024)})
        self.assertTrue(self.auth.revoke(identity))
        self.assertIsNone(self.auth.authenticate(result['token']))

    def test_malformed_owned_store_is_not_overwritten(self):
        path = Path(self.temp.name, 'devices.json')
        path.write_text('{"wrong":true}')
        with self.assertRaises(AuthError):
            AuthStore(self.temp.name)
        self.assertEqual(path.read_text(), '{"wrong":true}')


if __name__ == '__main__':
    unittest.main()
