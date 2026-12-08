"""The boot installer must preserve legacy data and avoid command expansion."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import install_device_setup as installer


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.project = self.root / 'project'
        (self.project / 'src' / 'device_setup').mkdir(parents=True)
        (self.project / 'src' / 'device_setup' / 'server.py').write_text('# fixture\n')
        (self.project / 'scripts').mkdir()
        (self.project / 'scripts' / 'start_inspection.py').write_text('# fixture\n')
        self.console = self.root / 'console'
        self.data = self.console / 'var' / 'inspection-console'
        self.data.mkdir(parents=True)
        self.legacy = self.console / 'console.local.json'
        self.legacy.write_text('{}')
        self.detector = self.root / 'detector'
        self.detector.mkdir()
        self.preview = self.detector / 'meter_server.py'
        self.preview.write_text('# fixture\n')
        self.runtime = self.root / 'runtime.json'
        self.config = dict(project_root=str(self.project), console_config_path=str(self.legacy),
                           detector_root=str(self.detector), preview_script=str(self.preview),
                           data=str(self.data), console_root=str(self.console), console_port=8775,
                           preview_port=8774, settings_path=str(self.console / 'device-settings.json'))
        self.save()

    def tearDown(self):
        self.temporary.cleanup()

    def save(self):
        self.runtime.write_text(json.dumps(self.config), encoding='utf-8')

    def unit(self):
        config = installer.validate_runtime(self.runtime, 8780)
        return installer.unit_text(config, self.runtime, sys.executable, 'nvidia', 8780)

    def test_valid_unit_needs_no_camera_credentials_and_only_starts_setup(self):
        text = self.unit()
        self.assertIn('device_setup', text)
        self.assertIn('--runtime-config', text)
        self.assertIn('After=network.target', text)
        self.assertIn('KillMode=mixed', text)
        self.assertIn('TimeoutStopSec=120', text)
        self.assertIn('WorkingDirectory=' + str(self.project), text)
        self.assertNotIn('WorkingDirectory="', text)
        for absent in ('password', '--arm', 'network-online', 'PrivateTmp', 'meter_server.py'):
            self.assertNotIn(absent, text)

    def test_extra_secret_keys_and_port_conflicts_are_rejected(self):
        self.config['password'] = 'not-to-be-persisted'
        self.save()
        with self.assertRaises(ValueError):
            installer.validate_runtime(self.runtime, 8780)
        del self.config['password']
        self.config['preview_port'] = 8775
        self.save()
        with self.assertRaises(ValueError):
            installer.validate_runtime(self.runtime, 8780)

    def test_image_store_mismatch_and_overwrite_paths_are_rejected(self):
        self.config['settings_path'] = str(self.legacy)
        self.save()
        with self.assertRaises(ValueError):
            installer.validate_runtime(self.runtime, 8780)
        self.config['settings_path'] = str(self.console / 'new-settings.json')
        self.config['data'] = str(self.detector)
        self.save()
        with self.assertRaises(ValueError):
            installer.validate_runtime(self.runtime, 8780)

    def test_missing_backend_is_not_reported_ready(self):
        self.preview.unlink()
        with self.assertRaises(ValueError):
            installer.validate_runtime(self.runtime, 8780)

    def test_systemd_expansion_is_escaped_and_newlines_rejected(self):
        self.assertEqual(installer.systemd_quote('/srv/a%f/$X/"b', True),
                         '"/srv/a%%f/$$X/\\"b"')
        self.assertEqual(installer.systemd_quote('/srv/$X'), '"/srv/$X"')
        with self.assertRaises(ValueError):
            installer.systemd_quote('/srv/a\nExecStart=bad')
        with self.assertRaises(ValueError):
            installer.absolute_path(str(self.root / '..' / 'other'), 'fixture')
        for user in ('root', 'nvidia\nExecStart=bad', 'nvidia;id'):
            with self.assertRaises(ValueError):
                installer.unit_text(self.config, self.runtime, sys.executable, user, 8780)

    def test_existing_different_unit_is_never_overwritten(self):
        path = self.root / installer.UNIT_NAME
        path.write_text('old unit\n')
        calls = []
        with self.assertRaises(ValueError):
            installer.install_unit(self.unit(), path, runner=calls.append)
        self.assertEqual(path.read_text(), 'old unit\n')
        self.assertEqual(calls, [])
        self.assertEqual(self.legacy.read_text(), '{}')

    def test_install_and_repeat_are_idempotent_and_do_not_launch_motion(self):
        path = self.root / installer.UNIT_NAME
        calls = []
        text = self.unit()
        installer.install_unit(text, path, runner=calls.append)
        installer.install_unit(text, path, runner=calls.append)
        self.assertEqual(path.read_text(encoding='utf-8'), text)
        self.assertEqual(calls[:3], [['systemctl', 'daemon-reload'],
                                    ['systemctl', 'enable', '--now', installer.UNIT_NAME],
                                    ['systemctl', 'is-active', '--quiet', installer.UNIT_NAME]])
        self.assertEqual(calls[3:], calls[:3])
        self.assertFalse((self.console / 'device-settings.json').exists())

    def test_activation_failure_is_reported_and_inspectable(self):
        path = self.root / installer.UNIT_NAME
        def failing(args):
            raise subprocess.CalledProcessError(1, args)
        with self.assertRaises(RuntimeError):
            installer.install_unit(self.unit(), path, runner=failing)
        self.assertTrue(path.exists())
        self.assertEqual(self.legacy.read_text(), '{}')


if __name__ == '__main__':
    unittest.main()
