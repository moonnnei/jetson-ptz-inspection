"""Small operator rollback switch, sampled once per finite job, never per move."""
import json
from pathlib import Path

PROFILES=('balanced_v1','legacy_v1')

def capture_profile(console_root):
    path=Path(console_root)/'var/inspection-console/capture-speed.json'
    if path.is_symlink():raise ValueError('invalid capture profile file')
    if not path.exists():return 'balanced_v1'
    if path.stat().st_size>1024:raise ValueError('invalid capture profile file')
    value=json.loads(path.read_text(encoding='utf8'))
    if (not isinstance(value,dict) or set(value)!={'schema_version','profile'} or
            type(value['schema_version']) is not int or value['schema_version']!=1 or value['profile'] not in PROFILES):
        raise ValueError('unsupported capture profile')
    return value['profile']
