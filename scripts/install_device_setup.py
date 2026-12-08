"""Validate and install the camera-independent boot configuration page.

By default this only prints a proposed systemd unit. --apply requires Linux
root and never replaces a different existing unit or any inspection data.
Compatible with Python 3.5 and the TX2 Ubuntu 16.04 systemd installation.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


UNIT_NAME = 'jetson-device-setup.service'
PATH_FIELDS = ('project_root', 'console_config_path', 'detector_root',
               'preview_script', 'data', 'console_root', 'settings_path')
RUNTIME_KEYS = set(PATH_FIELDS) | {'console_port', 'preview_port'}


def absolute_path(value, label):
    if (not isinstance(value, str) or not value or
            any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(label + ' must be a nonempty path without control characters')
    result = Path(value)
    if not result.is_absolute():
        raise ValueError(label + ' must be an absolute path')
    if '..' in result.parts:
        raise ValueError(label + ' must not contain parent-directory components')
    return result


def validate_runtime(config_path, port):
    path = absolute_path(str(config_path), 'runtime config')
    if not path.is_file():
        raise ValueError('runtime config does not exist')
    with path.open(encoding='utf-8') as handle:
        config = json.load(handle)
    if not isinstance(config, dict) or set(config) != RUNTIME_KEYS:
        raise ValueError('runtime config keys must match the password-free schema')
    paths = {name: absolute_path(config[name], name) for name in PATH_FIELDS}
    for name in ('project_root', 'detector_root', 'data', 'console_root'):
        if not paths[name].is_dir():
            raise ValueError(name + ' directory does not exist')
    for name in ('console_config_path', 'preview_script'):
        if not paths[name].is_file():
            raise ValueError(name + ' file does not exist')
    source = paths['project_root'] / 'src' / 'device_setup' / 'server.py'
    if not source.is_file():
        raise ValueError('device setup server.py is missing from project_root')
    if not (paths['project_root'] / 'scripts' / 'start_inspection.py').is_file():
        raise ValueError('inspection startup script is missing from project_root')
    if os.path.realpath(str(paths['data'])) != os.path.realpath(
            str(paths['console_root'] / 'var' / 'inspection-console')):
        raise ValueError('data must equal console_root/var/inspection-console')
    settings = paths['settings_path']
    if settings.is_symlink() or settings.is_dir() or not settings.parent.is_dir():
        raise ValueError('settings_path must be a regular file location in an existing directory')
    reserved = {os.path.realpath(str(path)),
                os.path.realpath(str(paths['console_config_path'])),
                os.path.realpath(str(paths['data'] / 'registry.sqlite3'))}
    if os.path.realpath(str(settings)) in reserved:
        raise ValueError('settings_path must not overwrite runtime, legacy config or registry')
    ports = [port, config['console_port'], config['preview_port']]
    if any(type(number) is not int or not 1024 <= number <= 65535 for number in ports):
        raise ValueError('ports must be integers in 1024..65535')
    if len(set(ports)) != 3:
        raise ValueError('setup, console and preview ports must be different')
    return config


def systemd_quote(value, executable_argument=False):
    """Quote one unit value; ExecStart also expands $ and % without a shell."""
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError('unit values may not contain control characters')
    value = value.replace('%', '%%')
    if executable_argument:
        value = value.replace('$', '$$')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def unit_text(config, config_path, python_path, user, port):
    if not re.match(r'^[a-z_][a-z0-9_-]{0,31}$', user) or user == 'root':
        raise ValueError('service user must be a non-root Linux account name')
    interpreter = absolute_path(str(python_path), 'python interpreter')
    if not interpreter.is_file():
        raise ValueError('python interpreter does not exist')
    root = absolute_path(config['project_root'], 'project_root')
    args = [str(interpreter), str(root / 'src' / 'device_setup' / 'server.py'),
            '--runtime-config', str(absolute_path(str(config_path), 'runtime config')),
            '--host', '0.0.0.0', '--port', str(port)]
    return '\n'.join([
        '[Unit]',
        'Description=Jetson inspection device setup page',
        'After=network.target',
        '',
        '[Service]',
        'Type=simple',
        'User=' + user,
        # systemd 229 does not unquote this scalar path directive.
        # It does expand % specifiers; unlike ExecStart this is not a list.
        'WorkingDirectory=' + str(root).replace('%', '%%'),
        'ExecStart=' + ' '.join(systemd_quote(arg, True) for arg in args),
        'Environment=PYTHONUNBUFFERED=1',
        'UMask=0077',
        'NoNewPrivileges=true',
        'Restart=on-failure',
        'RestartSec=3',
        'KillMode=mixed',
        'TimeoutStopSec=120',
        '',
        '[Install]',
        'WantedBy=multi-user.target',
        ''
    ])


def install_unit(text, unit_path, runner=subprocess.check_call):
    """Apply exactly this unit. A failed systemctl leaves an inspectable file."""
    target = Path(unit_path)
    if target.is_symlink():
        raise ValueError('refusing to replace a linked systemd unit')
    if target.exists():
        if not target.is_file() or target.read_text(encoding='utf-8') != text:
            raise ValueError('a different unit already exists; preserve and review it before updating')
    else:
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix='.jetson-device-setup-', dir=str(target.parent))
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o644)
            # A hard link publishes the complete file without replacing a unit
            # another installer may have created after the initial check.
            os.link(temporary, str(target))
        finally:
            if temporary is not None and os.path.exists(temporary):
                os.unlink(temporary)
    try:
        runner(['systemctl', 'daemon-reload'])
        runner(['systemctl', 'enable', '--now', UNIT_NAME])
        runner(['systemctl', 'is-active', '--quiet', UNIT_NAME])
    except subprocess.CalledProcessError:
        raise RuntimeError('systemd activation failed; the unit was retained for status/journal inspection')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-config', required=True, help='Absolute path to local runtime JSON')
    parser.add_argument('--user', default='nvidia', help='Existing non-root service account')
    parser.add_argument('--python', default='/usr/bin/python3', help='Absolute Python 3 interpreter path')
    parser.add_argument('--port', type=int, default=8780)
    parser.add_argument('--apply', action='store_true', help='Install and enable the validated unit (Linux root)')
    options = parser.parse_args(argv)
    try:
        config = validate_runtime(options.runtime_config, options.port)
        text = unit_text(config, options.runtime_config, options.python, options.user, options.port)
        if not options.apply:
            print(text, end='')
            return 0
        if not sys.platform.startswith('linux') or not hasattr(os, 'geteuid') or os.geteuid() != 0:
            raise ValueError('--apply requires a Linux root terminal')
        import pwd
        try:
            account = pwd.getpwnam(options.user)
        except KeyError:
            raise ValueError('service account does not exist')
        if account.pw_uid == 0:
            raise ValueError('service account must not have UID 0')
        install_unit(text, Path('/etc/systemd/system') / UNIT_NAME)
        print('Device setup page enabled. This installer does not start camera services or patrol.')
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, 'Device setup installation failed: ' + str(exc) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
