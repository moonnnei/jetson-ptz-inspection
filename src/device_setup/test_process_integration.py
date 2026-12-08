"""Real subprocess/HTTP readiness and shutdown, using camera-free backends."""
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from config_store import ConfigStore
from manager import Manager

CHILD = '''import json,signal,sys,threading
from http.server import HTTPServer,BaseHTTPRequestHandler
auth=json.load(sys.stdin)
assert set(auth)=={'password'} and auth['password']=='fixture-password'
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*unused):pass
    def do_GET(self):
        value={'processed_frames':1,'error':None} if sys.argv[1]=='preview' else {'runtime':{'hardware_ready':True}}
        raw=json.dumps(value).encode()
        self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
server=HTTPServer(('127.0.0.1',int(sys.argv[2])),Handler)
server.timeout=.1
stop=threading.Event()
signal.signal(signal.SIGTERM,lambda *unused:stop.set())
while not stop.is_set():server.handle_request()
server.server_close()
'''


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class ProcessIntegrationTests(unittest.TestCase):
    def test_real_children_accept_stdin_become_ready_and_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            preview_port, console_port = free_port(), free_port()
            while preview_port == console_port:
                console_port = free_port()
            runtime = dict(project_root=str(root), console_config_path=str(root/'legacy.json'),
                detector_root=str(root/'detector'), preview_script=str(root/'preview.py'),
                console_root=str(root), data=str(root/'var/inspection-console'),
                console_port=console_port, preview_port=preview_port)
            manager = Manager(runtime, ConfigStore(root/'settings.json'))
            def command(name, config):
                # Windows venv's redirector can create an extra interpreter;
                # exercise ownership against the actual native child process.
                interpreter = getattr(sys, '_base_executable', sys.executable)
                return [interpreter, '-c', CHILD, name, str(runtime[name+'_port'])]
            try:
                with patch.object(manager, '_command', side_effect=command):
                    self.assertTrue(manager.start('all', 'fixture-password')['ok'])
                state = manager.snapshot()
                self.assertTrue(all(row['owned'] and row['ready'] for row in state['services'].values()))
                self.assertNotIn('fixture-password', json.dumps(state))
                children = list(manager._processes.values())
                self.assertTrue(manager.stop('all')['ok'])
                self.assertTrue(all(child.poll() is not None for child in children))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and any(manager._port_busy(p) for p in (preview_port, console_port)):
                    time.sleep(.05)
                self.assertFalse(manager._port_busy(preview_port))
                self.assertFalse(manager._port_busy(console_port))
            finally:
                manager.close()


if __name__ == '__main__':
    unittest.main()
