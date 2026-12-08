import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from config_store import ConfigStore, DEFAULT_CONFIG
from manager import Manager, ManagerError


class InputPipe:
    def __init__(self):
        self.payload = b''
        self.closed = False

    def write(self, payload):
        self.payload += payload

    def close(self):
        self.closed = True


class Child:
    next_pid = 100

    def __init__(self, timeout=False):
        self.pid = Child.next_pid
        Child.next_pid += 1
        self.stdin = InputPipe()
        self.returncode = None
        self.timeout = timeout
        self.terminated = False
        self.kill_called = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if not self.timeout:
            self.returncode = 0

    def wait(self, timeout=None):
        if self.timeout:
            raise subprocess.TimeoutExpired(['redacted'], timeout)
        return self.returncode

    def kill(self):
        self.kill_called = True
        self.returncode = -9


class Response(io.BytesIO):
    pass


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.runtime = dict(project_root=str(self.root / 'project'),
                            console_config_path=str(self.root / 'legacy.json'),
                            detector_root=str(self.root / 'detector'),
                            preview_script=str(self.root / 'project' / 'scripts' / 'start_meter_preview.py'),
                            data=str(self.root / 'console' / 'var' / 'inspection-console'),
                            console_root=str(self.root / 'console'), console_port=8775,
                            preview_port=8774, settings_path=str(self.root / 'camera.json'))
        self.store = ConfigStore(self.runtime['settings_path'])
        self.manager = Manager(self.runtime, self.store, local_addresses=lambda: ['127.0.0.1', '192.0.2.4'])
        self.busy = patch.object(self.manager, '_port_busy', return_value=False)
        self.busy.start()
        self.addCleanup(self.busy.stop)

    def test_legacy_connection_import_keeps_paths_credentials_and_files_untouched(self):
        path = Path(self.runtime['console_config_path'])
        raw = json.dumps(dict(camera_origin='http://camera-new.local:8080', camera_user='operator',
                              data='/do-not-adopt', password='do-not-import'))
        path.write_text(raw)
        manager = Manager(self.runtime, self.store)
        self.assertEqual(manager.store.load()['camera_host'], 'camera-new.local')
        self.assertEqual(manager.store.load()['http_port'], 8080)
        self.assertNotIn('password', manager.store.load())
        self.assertFalse(self.store.path.exists())
        self.assertEqual(path.read_text(), raw)
        self.assertEqual(manager.runtime['data'], self.runtime['data'])

    def test_external_service_is_never_killed_or_reconfigured(self):
        with patch.object(self.manager, '_port_busy', return_value=True), patch('manager.subprocess.Popen') as popen:
            self.assertEqual(self.manager.snapshot()['services']['console']['status'], 'in_use')
            for action in (lambda: self.manager.stop('all'),
                           lambda: self.manager.start('all', 'not-in-argv'),
                           lambda: self.manager.save_config(DEFAULT_CONFIG)):
                with self.assertRaises(ManagerError):
                    action()
            popen.assert_not_called()

    def test_corrupt_settings_keep_setup_readable_and_can_be_replaced(self):
        self.store.path.write_text('{broken', encoding='utf-8')
        state = self.manager.snapshot()
        self.assertEqual(state['config_error'], 'saved_configuration_invalid')
        self.assertEqual(state['config'], DEFAULT_CONFIG)
        self.manager.save_config(dict(DEFAULT_CONFIG, camera_host='192.0.2.64'))
        self.assertIsNone(self.manager.snapshot()['config_error'])
        self.assertEqual(self.store.load()['camera_host'], '192.0.2.64')

    def test_shutdown_ignores_external_instances_and_cancels_new_start(self):
        with patch.object(self.manager, '_port_busy', return_value=True), patch('manager.subprocess.Popen') as popen:
            result = self.manager.close()
            self.assertTrue(result['ok'])
            popen.assert_not_called()
        with self.assertRaises(ManagerError):
            self.manager.start('all', 'test-only')

    def test_legacy_focal_hint_is_preserved_without_changing_paths(self):
        path = Path(self.runtime['console_config_path'])
        path.write_text(json.dumps(dict(preview_focal_pixels=1800)), encoding='utf-8')
        args = self.manager._command('console', DEFAULT_CONFIG)
        self.assertEqual(args[args.index('--preview-focal-pixels') + 1], '1800')
        path.write_text(json.dumps(dict(preview_focal_pixels=float('nan'))), encoding='utf-8')
        self.assertNotIn('--preview-focal-pixels', self.manager._command('console', DEFAULT_CONFIG))

    def test_start_uses_stdin_credentials_fixed_arguments_and_health_checks(self):
        children = [Child(), Child()]
        calls = []
        def launch(args, **kwargs):
            calls.append((args, kwargs))
            return children[len(calls) - 1]
        with patch('manager.subprocess.Popen', side_effect=launch), patch.object(self.manager, '_health', return_value=True) as health:
            result = self.manager.start('all', 'secret-value')
        self.assertTrue(result['ok'])
        self.assertEqual(health.call_count, 2)
        self.assertEqual(result['started'], ['preview', 'console'])
        for args, kwargs in calls:
            self.assertNotIn('secret-value', ' '.join(args))
            self.assertEqual(kwargs['stdout'], subprocess.DEVNULL)
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
            self.assertNotIn('shell', kwargs)
            self.assertNotIn('--daemon', args)
        self.assertIn('--runtime-root', calls[0][0])
        self.assertIn('--camera-host', calls[0][0])
        self.assertIn('192.0.2.4', calls[1][0])
        for child in children:
            self.assertEqual(json.loads(child.stdin.payload.decode()), {'password': 'secret-value'})
            self.assertTrue(child.stdin.closed)
        public = json.dumps(self.manager.snapshot())
        self.assertNotIn('secret-value', public)
        self.assertFalse(self.store.path.exists())
        self.assertTrue(self.manager.snapshot()['password_available'])

    def test_config_change_while_owned_service_runs_is_rejected(self):
        with patch('manager.subprocess.Popen', return_value=Child()), patch.object(self.manager, '_wait_ready'):
            self.manager.start('console', 'secret')
        with self.assertRaises(ManagerError):
            self.manager.save_config(dict(DEFAULT_CONFIG, camera_host='different.local'))

    def test_start_failure_rolls_back_only_newly_started_services_without_leaking_exception(self):
        children = [Child(), Child()]
        with patch('manager.subprocess.Popen', side_effect=children), patch.object(
                self.manager, '_wait_ready', side_effect=[None, RuntimeError('raw-password-in-error')]):
            result = self.manager.start('all', 'secret')
        self.assertFalse(result['ok'])
        self.assertTrue(result['cleanup_confirmed'])
        self.assertTrue(all(child.terminated for child in children))
        self.assertNotIn('raw-password-in-error', json.dumps(result))
        self.assertNotIn('raw-password-in-error', json.dumps(self.manager.snapshot()))

    def test_failure_does_not_stop_a_preexisting_owned_service(self):
        old = Child()
        with patch('manager.subprocess.Popen', return_value=old), patch.object(self.manager, '_wait_ready'):
            self.manager.start('console', 'secret')
        new = Child()
        with patch('manager.subprocess.Popen', return_value=new), patch.object(
                self.manager, '_wait_ready', side_effect=ManagerError('service_start_timeout')):
            result = self.manager.start('all')
        self.assertFalse(result['ok'])
        self.assertFalse(old.terminated)
        self.assertTrue(new.terminated)
        self.assertEqual(self.manager.snapshot()['services']['console']['status'], 'running')

    def test_console_stop_timeout_retains_ownership_and_preview_without_kill(self):
        preview, console = Child(), Child(timeout=True)
        with patch('manager.subprocess.Popen', side_effect=[preview, console]), patch.object(self.manager, '_wait_ready'):
            self.manager.start('all', 'secret')
        result = self.manager.stop('all')
        self.assertFalse(result['ok'])
        self.assertEqual(result['status'], 'stop_unconfirmed')
        self.assertFalse(console.kill_called)
        self.assertFalse(preview.terminated)
        self.assertTrue(self.manager.snapshot()['services']['console']['owned'])
        self.assertEqual(self.manager.snapshot()['services']['console']['status'], 'stop_unconfirmed')

    def test_status_does_not_wait_for_long_operation_and_competing_write_is_rejected(self):
        entered, release = threading.Event(), threading.Event()
        def waiting(*unused):
            entered.set()
            release.wait(3)
        child = Child()
        with patch('manager.subprocess.Popen', return_value=child), patch.object(self.manager, '_wait_ready', side_effect=waiting):
            worker = threading.Thread(target=lambda: self.manager.start('console', 'secret'))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.manager.snapshot()['services']['console']['status'], 'starting')
                with self.assertRaises(ManagerError):
                    self.manager.save_config(DEFAULT_CONFIG)
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())

    def test_check_connection_only_reads_fixed_isapi_path_and_returns_sanitized_error(self):
        class Opener:
            def __init__(self):
                self.url = None
            def open(self, url, timeout):
                self.url = url
                raise HTTPError(url, 401, 'raw-secret', {}, None)
        opener = Opener()
        with patch('manager.build_opener', return_value=opener):
            result = self.manager.check_connection('secret')
        self.assertEqual(opener.url, 'http://192.168.1.64:80/ISAPI/System/deviceInfo')
        self.assertEqual(result['error'], 'camera_authentication_failed')
        self.assertNotIn('raw-secret', json.dumps(result))

    def test_health_rejects_process_without_valid_ready_http_payload(self):
        with patch('manager.build_opener') as factory:
            factory.return_value.open.side_effect = [
                Response(b'{"processed_frames":0,"error":null}'),
                Response(b'{"processed_frames":1,"error":null}'),
                Response(b'{"runtime":{"hardware_ready":false}}'),
                Response(b'{"runtime":{"hardware_ready":true}}')]
            self.assertFalse(self.manager._health('preview'))
            self.assertTrue(self.manager._health('preview'))
            self.assertFalse(self.manager._health('console'))
            self.assertTrue(self.manager._health('console'))

    def test_camera_document_entities_and_oversize_are_rejected(self):
        for raw in (b'<!DOCTYPE a><DeviceInfo/>', b'x' * 65537, b'<html>login</html>'):
            with patch('manager.build_opener') as factory:
                factory.return_value.open.return_value = Response(raw)
                result = self.manager.check_connection('secret')
                self.assertFalse(result['ok'])

    def test_saving_new_camera_discards_previous_password(self):
        self.manager._remember_password('secret')
        self.manager.save_config(dict(DEFAULT_CONFIG, camera_host='other.local'))
        self.assertFalse(self.manager.snapshot()['password_available'])
        with self.assertRaises(ManagerError):
            self.manager.start('console')

    def test_shutdown_order_is_console_before_preview(self):
        events = []
        preview, console = Child(), Child()
        preview.terminate = lambda: (events.append('preview'), setattr(preview, 'returncode', 0))
        console.terminate = lambda: (events.append('console'), setattr(console, 'returncode', 0))
        with patch('manager.subprocess.Popen', side_effect=[preview, console]), patch.object(self.manager, '_wait_ready'):
            self.manager.start('all', 'secret')
        result = self.manager.close()
        self.assertTrue(result['ok'])
        self.assertEqual(events, ['console', 'preview'])
        self.assertFalse(self.manager.snapshot()['password_available'])


if __name__ == '__main__':
    unittest.main()
