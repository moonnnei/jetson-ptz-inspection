"""Strict, credential-free camera configuration for the boot setup page.

Python 3.5 and standard library only.  File paths are administrator-supplied,
never fields accepted from the browser.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
import threading


DEFAULT_CONFIG = dict(camera_host='192.168.1.64', http_port=80, rtsp_port=1554,
                      rtsp_path='/Streaming/channels/101', camera_user='admin')


def validate_config(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT_CONFIG):
        raise ValueError('invalid_configuration_fields')
    result = dict(value)
    host = result['camera_host']
    if not isinstance(host, str) or not host or len(host) > 253 or host != host.strip():
        raise ValueError('invalid_camera_host')
    try:
        ipaddress.ip_address(host)
    except ValueError:
        labels = host.rstrip('.').split('.')
        if (not labels or any(not re.match(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$', label)
                              for label in labels)
                or re.match(r'^[0-9.]+$', host)):
            raise ValueError('invalid_camera_host')
    for key in ('http_port', 'rtsp_port'):
        if type(result[key]) is not int or not 1 <= result[key] <= 65535:
            raise ValueError('invalid_' + key)
    path = result['rtsp_path']
    if (not isinstance(path, str) or len(path) > 256
            or not re.match(r'^/[A-Za-z0-9_./-]+$', path)
            or '//' in path or any(part in ('.', '..') for part in path.split('/'))):
        raise ValueError('invalid_rtsp_path')
    user = result['camera_user']
    if (not isinstance(user, str) or not user or len(user) > 64 or user != user.strip()
            or ':' in user or any(ord(char) < 32 or ord(char) == 127 for char in user)):
        raise ValueError('invalid_camera_user')
    return result


def camera_origin(config):
    host = config['camera_host']
    if ':' in host:
        host = '[' + host + ']'
    return 'http://%s:%d' % (host, config['http_port'])


class ConfigStore:
    def __init__(self, path, initial=None):
        self.path = Path(path)
        self.initial = validate_config(initial if initial is not None else DEFAULT_CONFIG)
        self.lock = threading.RLock()

    def load(self):
        with self.lock:
            if self.path.is_symlink():
                raise ValueError('configuration_symlink_rejected')
            if not self.path.exists():
                return dict(self.initial)
            if self.path.stat().st_size > 8192:
                raise ValueError('configuration_too_large')
            try:
                with self.path.open(encoding='utf-8') as source:
                    value = json.load(source)
            except (ValueError, UnicodeError):
                raise ValueError('invalid_configuration_file')
            return validate_config(value)

    def save(self, value):
        config = validate_config(value)
        with self.lock:
            if self.path.is_symlink():
                raise ValueError('configuration_symlink_rejected')
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix='.camera-', suffix='.tmp',
                                                     dir=str(self.path.parent))
            try:
                with os.fdopen(descriptor, 'wb') as output:
                    if hasattr(os, 'fchmod'):
                        os.fchmod(output.fileno(), 0o600)
                    output.write((json.dumps(config, ensure_ascii=False, sort_keys=True,
                                             indent=2) + '\n').encode('utf-8'))
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, str(self.path))
                os.chmod(str(self.path), 0o600)
                if hasattr(os, 'O_DIRECTORY'):
                    directory = os.open(str(self.path.parent), os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return dict(config)
