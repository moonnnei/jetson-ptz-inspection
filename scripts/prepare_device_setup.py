"""Build a local setup runtime from an existing password-free console config.

Run as the inspection service user. This preserves the old config, database,
images and models, and refuses ambiguous relative data paths.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def prepare(legacy_path, state_directory, project_root=ROOT):
    legacy = Path(legacy_path)
    state = Path(state_directory)
    project = Path(project_root)
    if not legacy.is_absolute() or legacy.is_symlink() or not legacy.is_file():
        raise ValueError('existing absolute console config required')
    if legacy.stat().st_size > 16384:
        raise ValueError('legacy configuration too large')
    if not state.is_absolute() or not project.is_absolute() or state.is_symlink():
        raise ValueError('absolute project and independent state directory required')
    with legacy.open(encoding='utf-8') as stream:
        config = json.load(stream)
    paths = {}
    for key in ('detector_root', 'data', 'console_root'):
        value = config.get(key)
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError('legacy ' + key + ' must explicitly use an absolute path')
        path = Path(value)
        if not path.is_dir():
            raise ValueError('legacy ' + key + ' directory does not exist')
        paths[key] = str(path)
    if os.path.realpath(paths['data']) != os.path.realpath(os.path.join(paths['console_root'], 'var', 'inspection-console')):
        raise ValueError('legacy database and image paths do not agree')
    for file in (project/'src/device_setup/server.py', project/'scripts/start_meter_preview.py',
                 Path(paths['detector_root'])/'meter_server.py'):
        if not file.is_file():
            raise ValueError('setup code or existing video runtime missing')
    console_port, preview_port = config.get('port', 8775), config.get('preview_port', 8774)
    if any(type(p) is not int or not 1024 <= p <= 65535 for p in (console_port, preview_port)):
        raise ValueError('invalid existing service port')
    if len({console_port, preview_port, 8780}) != 3:
        raise ValueError('existing service port conflicts with setup page')
    target = state/'device-runtime.json'
    settings = state/'device-settings.json'
    if (os.path.realpath(str(target)) == os.path.realpath(str(legacy))
            or os.path.realpath(str(settings)) == os.path.realpath(str(legacy))):
        raise ValueError('new files must not replace legacy configuration')
    runtime = dict(paths, project_root=str(project), console_config_path=str(legacy),
        preview_script=str(project/'scripts/start_meter_preview.py'), console_port=console_port,
        preview_port=preview_port, settings_path=str(settings))
    text = json.dumps(runtime, ensure_ascii=False, indent=2) + '\n'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError('runtime link rejected')
    if target.exists():
        if target.read_text(encoding='utf-8') != text:
            raise ValueError('different runtime exists; preserve it and use a new state directory')
        return target
    fd, temporary = tempfile.mkstemp(prefix='.runtime-', dir=str(state))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(text.encode('utf-8')); stream.flush(); os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.link(temporary, str(target))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--legacy-config', required=True)
    parser.add_argument('--state-dir', default=str(Path.home()/'.local/share/jetson-inspection-setup'))
    args = parser.parse_args()
    try:
        path = prepare(args.legacy_config, args.state_dir)
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(1, str(exc) + '\n')
    print('Prepared password-free runtime: ' + str(path))
    print('Preview unit: /usr/bin/python3 %s --runtime-config %s' % (
        shlex.quote(str(ROOT/'scripts/install_device_setup.py')), shlex.quote(str(path))))
    print('Install: sudo /usr/bin/python3 %s --runtime-config %s --apply' % (
        shlex.quote(str(ROOT/'scripts/install_device_setup.py')), shlex.quote(str(path))))


if __name__ == '__main__':
    main()
