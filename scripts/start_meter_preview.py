"""Configure an existing meter runtime without modifying its models or source.

The installed meter_server owns capture/NCNN/raw-preview behavior. This adapter
supplies its RTSP capture dependency with the selected connection parameters.
Credentials remain on stdin; only non-secret connection settings are arguments.
"""
import argparse
import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src' / 'device_setup'))
sys.path.insert(0, str(ROOT / 'src' / 'inspection_console'))
from config_store import validate_config
from image_orientation import ImageOrientation


def install_direction(module, direction):
    """Change only the worker-owned detector, never the RTSP stream or camera."""
    original=module.Detector
    class DirectedDetector:
        def __init__(self,size,threads=2,rotation=180):
            self.size,self.threads=size,threads
            self.rotation=direction.get()
            self.worker=original(size,threads,self.rotation)
        def infer(self,jpeg):
            wanted=direction.get()
            if wanted!=self.rotation:
                self.worker.close()
                replacement=original(self.size,self.threads,wanted)
                self.worker=replacement;self.rotation=wanted
            result,image=self.worker.infer(jpeg)
            result['detection_rotation']=self.rotation
            return result,image
        def close(self):self.worker.close()
    module.Detector=DirectedDetector
    snapshot=module.App.snapshot
    def directed_snapshot(app,include_image=False):
        data=snapshot(app,include_image)
        data['preview_rotation']=direction.get()
        return data
    module.App.snapshot=directed_snapshot


def capture_factory(original, config):
    host = config['camera_host']
    if ':' in host:
        host = '[' + host + ']'
    url = 'rtsp://%s:%d%s' % (host, config['rtsp_port'], config['rtsp_path'])

    def capture(old_url, old_user, password, *args, **kwargs):
        return original(url, config['camera_user'], password, *args, **kwargs)
    return capture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-root', required=True)
    parser.add_argument('--camera-host', required=True)
    parser.add_argument('--camera-user', default='admin')
    parser.add_argument('--rtsp-port', type=int, default=1554)
    parser.add_argument('--rtsp-path', default='/Streaming/channels/101')
    parser.add_argument('--port', type=int, default=8774)
    parser.add_argument('--size', type=int, choices=(320, 640), default=640)
    parser.add_argument('--threads', type=int, choices=(1, 2, 3, 4), default=2)
    parser.add_argument('--rotation', type=int, choices=(0, 180), default=180)
    args = parser.parse_args()
    config = validate_config(dict(camera_host=args.camera_host, camera_user=args.camera_user,
        rtsp_port=args.rtsp_port, rtsp_path=args.rtsp_path, http_port=80))
    runtime = Path(args.runtime_root).resolve()
    source = runtime / 'meter_server.py'
    if not source.is_file() or not 1024 <= args.port <= 65535:
        parser.error('valid existing meter runtime and port required')
    sys.path.insert(0, str(runtime))
    spec = importlib.util.spec_from_file_location('configured_meter_runtime', str(source))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.RTSPCapture = capture_factory(module.RTSPCapture, config)
    install_direction(module,ImageOrientation(ROOT/'var/image-direction.json'))
    sys.argv = [str(source), '--port', str(args.port), '--size', str(args.size),
                '--threads', str(args.threads), '--rotation', str(args.rotation)]
    module.main()


if __name__ == '__main__':
    main()
