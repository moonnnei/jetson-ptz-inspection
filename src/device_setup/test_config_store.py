import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from config_store import ConfigStore, DEFAULT_CONFIG, camera_origin, validate_config


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'setup' / 'camera.json'
        self.store = ConfigStore(self.path)

    def test_default_is_not_written_until_saved_and_load_is_independent(self):
        first = self.store.load()
        first['camera_host'] = 'changed.example'
        self.assertFalse(self.path.exists())
        self.assertEqual(self.store.load(), DEFAULT_CONFIG)

    def test_credentials_commands_and_partial_config_are_rejected(self):
        for value in (dict(DEFAULT_CONFIG, password='do-not-store'),
                      dict(DEFAULT_CONFIG, command='arbitrary-command'), {'camera_host': 'camera.local'}):
            with self.assertRaises(ValueError):
                self.store.save(value)
        self.assertFalse(self.path.exists())

    def test_host_port_path_and_username_are_strict(self):
        invalid = [('camera_host', 'http://camera.local'), ('camera_host', 'user:secret@host'),
                   ('camera_host', 'camera.local;anything'), ('camera_host', '999.1.2.3'),
                   ('http_port', True), ('rtsp_port', 65536), ('rtsp_port', '554'),
                   ('rtsp_path', '//different-host/a'), ('rtsp_path', '/a/../private'),
                   ('rtsp_path', '/a?password=hidden'), ('camera_user', 'admin\nHeader: value')]
        for field, value in invalid:
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError):
                    validate_config(dict(DEFAULT_CONFIG, **{field: value}))

    def test_atomic_replace_preserves_previous_file_on_failure(self):
        self.store.save(DEFAULT_CONFIG)
        before = self.path.read_bytes()
        with patch('config_store.os.replace', side_effect=OSError('injected disk error')):
            with self.assertRaises(OSError):
                self.store.save(dict(DEFAULT_CONFIG, camera_host='new-camera.local'))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob('.camera-*.tmp')), [])

    def test_saved_file_roundtrip_and_private_permissions(self):
        value = dict(DEFAULT_CONFIG, camera_host='camera.local', http_port=8080)
        self.store.save(value)
        self.assertEqual(self.store.load(), value)
        self.assertNotIn('password', json.loads(self.path.read_text()))
        if os.name == 'posix':
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_oversized_or_credential_bearing_existing_file_is_rejected(self):
        self.path.parent.mkdir()
        self.path.write_text('x' * 8193)
        with self.assertRaises(ValueError):
            self.store.load()
        self.path.write_text(json.dumps(dict(DEFAULT_CONFIG, password='forbidden')))
        with self.assertRaises(ValueError):
            self.store.load()

    def test_ipv6_origin_has_brackets_and_no_credentials(self):
        value = validate_config(dict(DEFAULT_CONFIG, camera_host='2001:db8::1', http_port=8080))
        self.assertEqual(camera_origin(value), 'http://[2001:db8::1]:8080')


if __name__ == '__main__':
    unittest.main()
