"""Own and supervise only setup-launched services; never launch camera motion.

Long operations use a separate operation lock.  Status polling can continue
while a camera is offline or a service is shutting down.  Python 3.5 compatible.
"""
from contextlib import contextmanager
import ipaddress
import json
import math
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (build_opener, ProxyHandler, HTTPPasswordMgrWithDefaultRealm,
                            HTTPDigestAuthHandler, HTTPBasicAuthHandler, HTTPRedirectHandler)
import xml.etree.ElementTree as ET

if __package__:
    from .config_store import camera_origin, validate_config
else:
    from config_store import camera_origin, validate_config


def local_addresses():
    """Current interface addresses, without making a network request."""
    addresses = {'127.0.0.1'}
    if sys.platform.startswith('linux'):
        try:
            import fcntl
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                for unused, name in socket.if_nameindex():
                    try:
                        answer = fcntl.ioctl(probe.fileno(), 0x8915,
                                             struct.pack('256s', name.encode('utf-8')[:15]))
                        addresses.add(socket.inet_ntoa(answer[20:24]))
                    except OSError:
                        pass
        except (ImportError, AttributeError, OSError):
            pass
    try:
        for row in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET,
                                      socket.SOCK_STREAM):
            addresses.add(str(ipaddress.ip_address(row[4][0])))
    except (OSError, ValueError):
        pass
    return sorted(addresses)


class ManagerError(RuntimeError):
    """Messages are fixed public error codes, never underlying exceptions."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ManagerError('camera_redirect_rejected')


class Manager:
    def __init__(self, runtime, store, local_addresses=None):
        self.runtime = dict(runtime)
        self.store = store
        self._addresses = local_addresses or globals()['local_addresses']
        self._state_lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._closing = threading.Event()
        self._password = None
        self._processes = {'console': None, 'preview': None}
        self._states = {name: dict(status='stopped', ready=False, error=None)
                        for name in self._processes}
        self._last_result = None
        self._validate_runtime()
        self._import_initial_config()

    def _validate_runtime(self):
        required = {'project_root', 'console_config_path', 'detector_root', 'preview_script',
                    'data', 'console_root', 'console_port', 'preview_port'}
        if not required <= set(self.runtime) or set(self.runtime) - required - {'settings_path'}:
            raise ValueError('invalid_runtime_fields')
        for key in required - {'console_port', 'preview_port'}:
            value = self.runtime[key]
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError('invalid_runtime_path')
        for key in ('console_port', 'preview_port'):
            value = self.runtime[key]
            if type(value) is not int or not 1024 <= value <= 65535:
                raise ValueError('invalid_runtime_port')
        if self.runtime['console_port'] == self.runtime['preview_port']:
            raise ValueError('runtime_ports_conflict')
        expected = os.path.join(self.runtime['console_root'], 'var', 'inspection-console')
        if os.path.realpath(expected) != os.path.realpath(self.runtime['data']):
            raise ValueError('runtime_data_mismatch')

    def _import_initial_config(self):
        """Read connection hints only; never rewrite the legacy config or data."""
        if self.store.path.exists():
            return
        legacy = Path(self.runtime['console_config_path'])
        if not legacy.is_file() or legacy.is_symlink() or legacy.stat().st_size > 16384:
            return
        try:
            with legacy.open(encoding='utf-8') as source:
                value = json.load(source)
            origin = urlsplit(value['camera_origin'])
            if (origin.scheme != 'http' or not origin.hostname or origin.username or origin.password
                    or origin.path not in ('', '/') or origin.query or origin.fragment):
                return
            initial = dict(self.store.initial, camera_host=origin.hostname,
                           http_port=origin.port or 80, camera_user=value['camera_user'])
            self.store.initial = validate_config(initial)
        except (KeyError, ValueError, TypeError, UnicodeError, OSError):
            # Malformed legacy hints do not prevent opening the setup page.
            return

    def _legacy_focal(self):
        """Keep the existing calibrated/profile hint without importing paths."""
        try:
            path = Path(self.runtime['console_config_path'])
            if path.is_symlink() or path.stat().st_size > 16384:
                return None
            with path.open(encoding='utf-8') as stream:
                value = json.load(stream).get('preview_focal_pixels')
            if type(value) in (int, float) and math.isfinite(value) and 100 <= value <= 10000:
                return value
        except (ValueError, TypeError, OSError):
            pass
        return None

    @contextmanager
    def _operation(self):
        if not self._operation_lock.acquire(False):
            raise ManagerError('operation_in_progress')
        try:
            yield
        finally:
            self._operation_lock.release()

    def _port_busy(self, port):
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=.15):
                return True
        except OSError:
            return False

    def _set_state(self, name, **values):
        with self._state_lock:
            self._states[name].update(values)

    def _result(self, **values):
        with self._state_lock:
            self._last_result = values
        return dict(values)

    def snapshot(self):
        with self._state_lock:
            services = {}
            for name, child in self._processes.items():
                state = dict(self._states[name])
                if child is not None and child.poll() is not None:
                    if state['status'] not in ('stopped', 'failed'):
                        state.update(status='failed', ready=False, error='service_exited')
                        self._states[name].update(state)
                    self._processes[name] = None
                    child = None
                state.update(owned=child is not None, pid=child.pid if child else None,
                             port=self.runtime[name + '_port'])
                services[name] = state
            last = dict(self._last_result) if self._last_result is not None else None
            available = self._password is not None
        for state in services.values():
            if not state['owned'] and self._port_busy(state['port']):
                state.update(status='in_use', ready=False, error='external_service_not_managed')
        try:
            config = self.store.load()
            config_error = None
        except (ValueError, OSError):
            config = dict(self.store.initial)
            config_error = 'saved_configuration_invalid'
        return dict(config=config, config_error=config_error, services=services,
                    password_available=available, last_result=last)

    def _remember_password(self, password):
        if password is not None:
            if (not isinstance(password, str) or not password or len(password) > 256
                    or any(char in password for char in ('\x00', '\r', '\n'))):
                raise ManagerError('invalid_camera_password')
            with self._state_lock:
                self._password = password
        with self._state_lock:
            if self._password is None:
                raise ManagerError('camera_password_required')
            return self._password

    def save_config(self, config):
        config = validate_config(config)
        with self._operation():
            for state in self.snapshot()['services'].values():
                if state['owned'] or state['status'] == 'in_use':
                    raise ManagerError('stop_services_before_configuration')
            saved = self.store.save(config)
            with self._state_lock:
                self._password = None
            self._result(ok=True, action='save_config')
            return saved

    def check_connection(self, password=None):
        with self._operation():
            credential = self._remember_password(password)
            config = self.store.load()
            origin = camera_origin(config)
            credentials = HTTPPasswordMgrWithDefaultRealm()
            credentials.add_password(None, origin, config['camera_user'], credential)
            opener = build_opener(ProxyHandler({}), _NoRedirect(),
                                   HTTPDigestAuthHandler(credentials), HTTPBasicAuthHandler(credentials))
            try:
                with opener.open(origin + '/ISAPI/System/deviceInfo', timeout=4) as response:
                    raw = response.read(65537)
                if len(raw) > 65536 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
                    raise ManagerError('invalid_camera_response')
                document = ET.fromstring(raw)
                if document.tag.rsplit('}', 1)[-1] != 'DeviceInfo':
                    raise ManagerError('invalid_camera_response')
                model = ''
                for element in document.iter():
                    if element.tag.rsplit('}', 1)[-1] == 'model':
                        model = ''.join(char for char in (element.text or '')[:128]
                                        if ord(char) >= 32 and ord(char) != 127)
                        break
                return self._result(ok=True, action='check_connection', status='connected', model=model)
            except HTTPError as error:
                code = 'camera_authentication_failed' if error.code in (401, 403) else 'camera_http_error'
            except ManagerError as error:
                code = str(error)
            except (OSError, URLError):
                code = 'camera_unreachable'
            except Exception:
                code = 'invalid_camera_response'
            return self._result(ok=False, action='check_connection', status='failed', error=code)

    def _command(self, name, config):
        project = self.runtime['project_root']
        if name == 'preview':
            return [sys.executable, self.runtime['preview_script'],
                    '--runtime-root', self.runtime['detector_root'],
                    '--camera-host', config['camera_host'], '--camera-user', config['camera_user'],
                    '--rtsp-port', str(config['rtsp_port']), '--rtsp-path', config['rtsp_path'],
                    '--port', str(self.runtime['preview_port']), '--size', '640',
                    '--threads', '2', '--rotation', '180']
        args = [sys.executable, os.path.join(project, 'src', 'inspection_console', 'server.py'),
                '--data', self.runtime['data'], '--host', '0.0.0.0',
                '--port', str(self.runtime['console_port']),
                '--first-capture-camera', camera_origin(config),
                '--first-capture-user', config['camera_user'],
                '--first-capture-console-root', self.runtime['console_root'],
                '--first-capture-project-root', project, '--first-capture-password-stdin',
                '--software-patrol', '--auto-annotations', '--scene-initialization',
                '--meter-detector-root', self.runtime['detector_root'],
                '--preview-port', str(self.runtime['preview_port'])]
        for address in self._addresses():
            args.extend(['--allowed-host', address])
        focal = self._legacy_focal()
        if focal is not None:
            args.extend(['--preview-focal-pixels', str(focal)])
        return args

    def _health(self, name):
        endpoint = '/api/state' if name == 'console' else '/api/status'
        try:
            opener = build_opener(ProxyHandler({}))
            with opener.open('http://127.0.0.1:%d%s' % (self.runtime[name + '_port'], endpoint),
                             timeout=1) as response:
                raw = response.read(4000001)
            if len(raw) > 4000000:
                return False
            value = json.loads(raw.decode('utf-8'))
            if name == 'preview':
                return (isinstance(value, dict) and value.get('processed_frames', 0) > 0
                        and not value.get('error'))
            return (isinstance(value, dict) and isinstance(value.get('runtime'), dict)
                    and value['runtime'].get('hardware_ready') is True)
        except Exception:
            return False

    def _wait_ready(self, name, child):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self._closing.is_set():
                raise ManagerError('service_manager_stopping')
            if child.poll() is not None:
                raise ManagerError('service_exited_during_start')
            if self._health(name):
                if child.poll() is not None:
                    raise ManagerError('service_exited_during_start')
                return
            time.sleep(.25)
        raise ManagerError('service_start_timeout')

    def _names(self, target, starting=False):
        if target not in ('all', 'console', 'preview'):
            raise ManagerError('invalid_service_target')
        if target != 'all':
            return [target]
        return ['preview', 'console'] if starting else ['console', 'preview']

    def start(self, target='all', password=None):
        names = self._names(target, starting=True)
        with self._operation():
            if self._closing.is_set():
                raise ManagerError('service_manager_stopping')
            states = self.snapshot()['services']
            todo = []
            for name in names:
                state = states[name]
                if state['status'] == 'in_use':
                    raise ManagerError('external_service_not_managed')
                if state['owned']:
                    if state['status'] != 'running':
                        raise ManagerError('service_state_uncertain')
                else:
                    todo.append(name)
            if not todo:
                return self._result(ok=True, action='start', started=[], status='already_running')
            credential = self._remember_password(password)
            config = self.store.load()
            created = []
            current = None
            try:
                for name in todo:
                    current = name
                    if self._port_busy(self.runtime[name + '_port']):
                        raise ManagerError('external_service_not_managed')
                    self._set_state(name, status='starting', ready=False, error=None)
                    child = subprocess.Popen(self._command(name, config), stdin=subprocess.PIPE,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                             start_new_session=True, close_fds=True)
                    with self._state_lock:
                        self._processes[name] = child
                    created.append(name)
                    child.stdin.write(json.dumps({'password': credential}).encode('utf-8'))
                    child.stdin.close()
                    self._wait_ready(name, child)
                    self._set_state(name, status='running', ready=True, error=None)
                return self._result(ok=True, action='start', started=created, status='running')
            except Exception as error:
                code = str(error) if isinstance(error, ManagerError) else 'service_start_failed'
                if current:
                    self._set_state(current, status='failed', ready=False, error=code)
                cleanup_ok = True
                for name in reversed(created):
                    if not self._stop_owned(name):
                        cleanup_ok = False
                        break
                if current and cleanup_ok:
                    self._set_state(current, status='failed', ready=False, error=code)
                return self._result(ok=False, action='start', status='failed', error=code,
                                    cleanup_confirmed=cleanup_ok)

    def _stop_owned(self, name):
        with self._state_lock:
            child = self._processes[name]
        if child is None:
            return True
        self._set_state(name, status='stopping', ready=False, error=None)
        if child.poll() is None:
            try:
                child.terminate()
                child.wait(timeout=35 if name == 'console' else 8)
            except subprocess.TimeoutExpired:
                self._set_state(name, status='stop_unconfirmed', ready=False,
                                error='service_stop_unconfirmed')
                return False
            except OSError:
                if child.poll() is None:
                    self._set_state(name, status='stop_unconfirmed', ready=False,
                                    error='service_stop_unconfirmed')
                    return False
        with self._state_lock:
            self._processes[name] = None
        self._set_state(name, status='stopped', ready=False, error=None)
        return True

    def stop(self, target='all'):
        names = self._names(target)
        with self._operation():
            states = self.snapshot()['services']
            if any(states[name]['status'] == 'in_use' for name in names):
                raise ManagerError('external_service_not_managed')
            stopped = []
            for name in names:
                if not self._stop_owned(name):
                    return self._result(ok=False, action='stop', status='stop_unconfirmed',
                                        error='service_stop_unconfirmed', stopped=stopped)
                stopped.append(name)
            return self._result(ok=True, action='stop', status='stopped', stopped=stopped)

    def request_shutdown(self):
        self._closing.set()

    def close(self):
        self.request_shutdown()
        if not self._operation_lock.acquire(timeout=75):
            return self._result(ok=False, action='close', error='service_stop_unconfirmed')
        try:
            stopped = []
            for name in ('console', 'preview'):
                # External listeners belong to another launcher, even at exit.
                if not self._stop_owned(name):
                    return self._result(ok=False, action='close',
                        error='service_stop_unconfirmed', stopped=stopped)
                stopped.append(name)
            return self._result(ok=True, action='close', stopped=stopped)
        finally:
            with self._state_lock:
                self._password = None
            self._operation_lock.release()
