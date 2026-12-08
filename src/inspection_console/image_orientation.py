"""Persistent installation direction, independent of historical image pixels.

The commissioned S6 motion/projection profile supports upright/inverted mounts.
Sideways (90/270) mounting needs a different pan/tilt projection profile.
"""
import json
import os
from pathlib import Path
import tempfile
import threading

ORIENTATIONS=('rotate0_from_raw','rotate180_from_raw')


def rotation(value):
    if type(value) is not int or value not in (0,180):
        raise ValueError('当前云台建图配置支持0°或180°，不支持侧装90°/270°')
    return value


def tag(value):
    return 'rotate%d_from_raw'%rotation(value)


def camera_rotation(camera):
    return rotation(getattr(camera,'image_rotation',lambda:180)())


def camera_tag(camera):
    return tag(camera_rotation(camera))


class ImageOrientation:
    def __init__(self,path):
        self.path=Path(path);self.lock=threading.RLock()

    def get(self):
        with self.lock:
            if not self.path.exists():return 180
            if self.path.is_symlink() or self.path.stat().st_size>1024:
                raise ValueError('invalid image direction file')
            with self.path.open(encoding='utf-8') as stream:value=json.load(stream)
            if set(value)!={'rotation'}:raise ValueError('invalid image direction fields')
            return rotation(value['rotation'])

    def save(self,value):
        value=rotation(value)
        with self.lock:
            if self.path.is_symlink():raise ValueError('image direction symlink rejected')
            self.path.parent.mkdir(parents=True,exist_ok=True)
            fd,temp=tempfile.mkstemp(prefix='.image-direction-',dir=str(self.path.parent))
            try:
                with os.fdopen(fd,'w') as stream:
                    json.dump(dict(rotation=value),stream);stream.flush();os.fsync(stream.fileno())
                os.replace(temp,str(self.path))
            finally:
                if os.path.exists(temp):os.unlink(temp)
        return value
