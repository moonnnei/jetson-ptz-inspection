"""HTTP boundary and nonblocking lifecycle tests, without cameras."""
import importlib.util
import json
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location('device_setup_http', str(HERE / 'server.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FakeManager:
    runtime = {'console_port': 8775}

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.outcome = {'ok': True}

    def snapshot(self):
        return dict(config={}, services={}, password_available=False)

    def check_connection(self, password=None):
        self.entered.set()
        self.release.wait(2)
        self.calls.append(('check', password is not None))
        return self.outcome

    def start(self, target, password=None):
        self.calls.append(('start', target))
        return self.outcome

    def stop(self, target):
        self.calls.append(('stop', target))
        return self.outcome

    def save_config(self, payload):
        self.calls.append(('save', sorted(payload)))

    def close(self):
        self.calls.append(('close',))


class SetupHTTPTests(unittest.TestCase):
    def setUp(self):
        self.manager = FakeManager()
        self.addresses = ['127.0.0.1']
        self.server = module.Server(('127.0.0.1', 0), self.manager,
                                    addresses=lambda: self.addresses)
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.worker.daemon = True
        self.worker.start()
        self.url = 'http://127.0.0.1:%d' % self.server.server_port
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.manager.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.server.close_managed()
        self.worker.join(2)

    def request(self, path='/api/state', payload=None, headers=None):
        extra = {} if headers is None else dict(headers)
        if payload is not None:
            extra.setdefault('Content-Type', 'application/json')
            extra.setdefault('X-CSRF-Token', self.server.token)
        req = Request(self.url + path, data=None if payload is None else json.dumps(payload).encode(), headers=extra)
        try:
            response = self.opener.open(req, timeout=2)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            return response.code, raw, response.headers

    def test_boot_has_no_services_or_secret_and_strict_csp(self):
        code, raw, headers = self.request()
        self.assertEqual(code, 200)
        state = json.loads(raw.decode())
        self.assertFalse(state['password_available'])
        self.assertEqual(self.manager.calls, [])
        self.assertNotIn('unsafe-eval', headers['Content-Security-Policy'])
        self.assertEqual(headers['Cache-Control'], 'no-store')

    def test_host_and_origin_and_token_are_required(self):
        self.assertEqual(self.request(headers={'Host': 'evil.test'})[0], 403)
        self.assertEqual(self.request('/api/start', {'target': 'all'}, {'Origin': 'http://evil.test'})[0], 403)
        self.assertEqual(self.request('/api/start', {'target': 'all'}, {'X-CSRF-Token': 'bad'})[0], 403)
        self.assertEqual(self.manager.calls, [])

    def test_host_validation_follows_new_local_address(self):
        host = '192.168.8.12:%d' % self.server.server_port
        self.assertEqual(self.request(headers={'Host': host})[0], 403)
        self.addresses.append('192.168.8.12')
        self.assertEqual(self.request(headers={'Host': host})[0], 200)

    def test_unknown_actions_fields_and_path_rejected(self):
        self.assertEqual(self.request('/api/start', {'target': 'all', 'command': 'anything'})[0], 400)
        self.assertEqual(self.request('/api/start', {'target': 'shell'})[0], 400)
        self.assertEqual(self.request('/api/start', {'target': 'all', 'password': 1})[0], 400)
        self.assertEqual(self.request('/../config_store.py')[0], 404)
        self.assertEqual(self.manager.calls, [])

    def test_status_responds_during_check_and_other_operations_conflict(self):
        secret = 'test-only-secret'
        self.assertEqual(self.request('/api/check', {'password': secret})[0], 202)
        self.assertTrue(self.manager.entered.wait(1))
        before = time.monotonic()
        code, raw, unused = self.request()
        self.assertLess(time.monotonic() - before, 1)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw.decode())['operation']['active'])
        self.assertNotIn(secret.encode(), raw)
        self.assertEqual(self.request('/api/start', {'target': 'all'})[0], 409)
        self.assertEqual(self.request('/api/config', {})[0], 409)
        self.manager.release.set()
        self.server.worker.join(2)
        self.assertEqual(self.request('/api/start', {'target': 'all'})[0], 202)

    def test_check_failure_is_not_reported_as_success(self):
        self.manager.outcome = dict(ok=False, error='camera_authentication_failed')
        self.manager.release.set()
        self.request('/api/check', {'password': 'test-only'})
        self.server.worker.join(2)
        state = json.loads(self.request()[1].decode())
        self.assertEqual(state['operation']['status'], 'failed')
        self.assertEqual(state['operation']['error'], 'camera_authentication_failed')

    def test_content_type_and_oversized_body_rejected(self):
        self.assertEqual(self.request('/api/check', {}, {'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request('/api/check', {'password': 'x' * 17000})[0], 413)


class PreviewAdapterTests(unittest.TestCase):
    def test_camera_address_replaces_legacy_constant_and_keeps_decoder_options(self):
        path = HERE.parents[1] / 'scripts' / 'start_meter_preview.py'
        spec = importlib.util.spec_from_file_location('preview_adapter', str(path))
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)
        calls = []
        factory = adapter.capture_factory(lambda *a, **k: calls.append((a, k)),
            dict(camera_host='192.168.8.64', rtsp_port=1554,
                 rtsp_path='/Streaming/channels/101', camera_user='operator'))
        factory('rtsp://old-camera', 'old-user', 'test-only', decoder='hardware', fps=10)
        self.assertEqual(calls[0][0], ('rtsp://192.168.8.64:1554/Streaming/channels/101', 'operator', 'test-only'))
        self.assertEqual(calls[0][1], dict(decoder='hardware', fps=10))


if __name__ == '__main__':
    unittest.main()
