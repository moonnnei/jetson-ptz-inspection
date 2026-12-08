"""TX2-only IO for a finite meter pilot, not a periodic hardware adapter."""
import hashlib
import json
from pathlib import Path
import subprocess
import sqlite3
import sys
import time
from contextlib import contextmanager

from planner import pose
from references import read_reference_image, reference_plan, validate_current
from ring_capture import close_pose
from scan_capture import ISAPIScanIO
from store import image_size, now
from image_orientation import camera_tag


class TeachingIO(ISAPIScanIO):
    def __init__(self, camera, project_root, console_root, references):
        ISAPIScanIO.__init__(self,camera)
        self.root, self.console = Path(project_root), Path(console_root)
        self.references = references
        self.plan = None
        self.capture_root = None
        self.hard_stop_failed = False
        self._vision_worker = None
        self._vision_cancel = None
        self.image_worker_metrics = None
        self.motion_metrics = dict(commands=0,transit_commands=0,status_samples=0,
            guard_seconds=0.,command_seconds=0.,arrival_seconds=0.,settle_seconds=0.,stop_seconds=0.)
        from store import Store
        self.store = Store(self.console/'var/inspection-console')

    def state(self):
        return self.store.snapshot()

    def orientation_guard(self):
        expected=camera_tag(self.camera)
        refs=self.references or (self.plan or {}).get('confirmed_references') or {}
        sources=[s['reference'] for s in (self.plan or {}).get('stops',[]) if 'reference' in s]
        if not sources:sources=(self.plan or {}).get('target',{}).get('references',[])
        if not sources:sources=[r for t in refs.get('targets',[]) for r in t.get('references',[])]
        if any(r['orientation']!=expected for r in sources):
            raise ValueError('图像方向已更改，请重新扫描建图；历史场景仍保留')

    def validated_state(self,plan,validator):
        """Reuse validated registry data only while its atomic revision is unchanged."""
        if not hasattr(self,'store') or 'state' in self.__dict__:
            state=self.state();validator(plan,state);return state
        from references import digest
        key=digest(plan)
        prior=getattr(self,'_validated_registry',None)
        revision=prior[0] if prior is not None else -1
        db=sqlite3.connect(str(self.store.path),timeout=.3)
        try:
            current,payload=db.execute('SELECT revision,CASE WHEN revision=? THEN NULL ELSE payload END '
                'FROM registry WHERE id=1',(revision,)).fetchone()
        finally:db.close()
        if payload is None and prior is not None:
            state=prior[2]
            if prior[1]==key:return state
        else:
            state=json.loads(payload);state['revision']=current
        validator(plan,state)
        self._validated_registry=(current,key,state)
        return state

    def guard(self, cancel):
        self.orientation_guard()
        if cancel.is_set() or self.hard_stop_failed:
            raise RuntimeError('cancelled_or_STOP_unconfirmed')
        state = self.state()
        validate_current(self.references,state)
        if state['schedule']['enabled'] or any(j['status']=='running' for j in state['jobs']):
            raise RuntimeError('registry_became_active')

    def preflight(self, plan):
        if plan['kind']=='bounded_meter_adaptive_capture':
            from adaptive_capture import validate_adaptive
            self.plan=validate_adaptive(plan,self.references)
        elif plan['kind']=='bounded_meter_constrained_capture':
            from best_effort import validate_capture_plan
            self.plan=validate_capture_plan(plan,self.references)
        else:
            from teaching import validate_plan
            self.plan = validate_plan(plan,self.references)
        self.guard(__import__('threading').Event())
        report=ISAPIScanIO.preflight(self)
        if not close_pose(report['anchor'],plan['anchor']):
            raise ValueError('camera_pose_changed_since_plan')
        for target in self.references['targets']:
            read_reference_image(target['references'][0],self.console/'var/inspection-console/images')
        if subprocess.check_output(['python2','-c','import cv2;print(cv2.__version__)']).decode().strip()!='3.3.1':
            raise ValueError('review image-worker runtime before using this profile')
        return report

    def stop(self):
        try:
            ISAPIScanIO.stop(self)
        except Exception:
            self.hard_stop_failed=True
            raise

    def halt(self):
        try:
            ISAPIScanIO.halt(self)
        except Exception:
            self.hard_stop_failed=True
            raise

    def move(self,target,cancel):
        return self._move(target,cancel,.8,3)

    def move_transit(self,target,cancel):
        # Only intermediate points in the explicit profile skip photo settling.
        if self.plan.get('transit_settle_policy')!='endpoint_only_v1':
            return self.move(target,cancel)
        return self._move(target,cancel,0.,2)

    def _move(self,target,cancel,settle_seconds,stable_samples):
        target={k:round(v,1) for k,v in pose(target).items()}
        if not self.plan:raise ValueError('read-only preflight is required')
        for axis in ('pan','tilt','zoom'):
            lower,upper=self.plan[axis+'_limits']
            if not lower-.001<=target[axis]<=upper+.001:
                raise ValueError('target_outside_prepared_'+axis+'_limits')
        try:
            with self.command_lock:
                checked=time.monotonic()
                self.guard(cancel)
                self.motion_metrics['guard_seconds']+=time.monotonic()-checked
                current=self.position()
                if any(abs(target[k]-current[k])>20.11 for k in ('pan','tilt')):
                    raise ValueError('individual_absolute_step_exceeds_20_degrees')
                raw={k:int(round(v*10)) for k,v in target.items()}
                body=('<PTZData version="2.0" xmlns="http://www.hikvision.com/ver20/XMLSchema">'
                    '<AbsoluteHigh><elevation>{tilt}</elevation><azimuth>{pan}</azimuth>'
                    '<absoluteZoom>{zoom}</absoluteZoom></AbsoluteHigh></PTZData>').format(**raw).encode()
                sent=time.monotonic()
                self.camera.xml('/ISAPI/PTZCtrl/channels/1/absolute',body)
                self.motion_metrics['command_seconds']+=time.monotonic()-sent
                self.motion_metrics['commands']+=1
                self.motion_metrics['transit_commands']+=int(settle_seconds==0.)
            deadline,stable=time.monotonic()+7,0
            arrival=time.monotonic()
            while time.monotonic()<deadline:
                checked=time.monotonic()
                self.guard(cancel)
                self.motion_metrics['guard_seconds']+=time.monotonic()-checked
                stable=stable+1 if close_pose(self.position(),target) else 0
                self.motion_metrics['status_samples']+=1
                if stable>=stable_samples:
                    self.motion_metrics['arrival_seconds']+=time.monotonic()-arrival
                    stopped=time.monotonic()
                    self.stop()
                    self.motion_metrics['stop_seconds']+=time.monotonic()-stopped
                    settling=time.monotonic()
                    interrupted=cancel.wait(settle_seconds)
                    self.motion_metrics['settle_seconds']+=time.monotonic()-settling
                    if interrupted:raise RuntimeError('teaching_cancelled')
                    return
                cancel.wait(.15)
            raise RuntimeError('absolute_position_timeout')
        finally:
            stopped=time.monotonic()
            self.stop()
            self.motion_metrics['stop_seconds']+=time.monotonic()-stopped

    def vision(self, request):
        timeout=35. if request.get('action')=='locate_saved_pose' else 12.
        if self._vision_worker is not None:
            return self._vision_worker.request(request,timeout=timeout,cancel=self._vision_cancel)
        worker=self.root/'tools/scene_mapping/revisit_worker.py'
        raw=subprocess.check_output(['python2',str(worker)],
            input=json.dumps(request).encode(), timeout=timeout)
        return json.loads(raw.decode())

    @contextmanager
    def vision_session(self, cancel):
        """Reuse one image-only process during a patrol; motion stays in this IO."""
        from image_worker_client import PersistentImageWorker
        if self._vision_worker is not None:
            raise ValueError('image worker session already active')
        worker = PersistentImageWorker(['python2',
            str(self.root/'tools/scene_mapping/revisit_worker.py'), '--serve'],max_timeout=35.)
        self._vision_worker, self._vision_cancel = worker, cancel
        try:
            yield
        finally:
            try:
                worker.close()
            finally:
                self.image_worker_metrics = dict(worker.metrics)
                self._vision_worker, self._vision_cancel = None, None

    def capture(self,directory,index,cancel):
        self.guard(cancel)
        orientation=camera_tag(self.camera)
        before=self.position()
        started=time.monotonic()
        raw=self.snapshot()
        received=time.monotonic()
        captured=now()
        self.guard(cancel)
        after=self.position()
        if not close_pose(before,after):raise RuntimeError('camera_moved_during_capture')
        size,suffix=image_size(raw)
        if size!=(2560,1440) or suffix!='.jpg' or not raw.endswith(b'\xff\xd9'):
            raise ValueError('unexpected_or_incomplete_camera_snapshot')
        directory=Path(directory)
        self.capture_root=directory
        raw_name='frame-%03d-raw.jpg'%index
        name='frame-%03d.jpg'%index
        (directory/raw_name).write_bytes(raw)
        normalized=self.vision(dict(action='normalize',raw=str(directory/raw_name),
            output=str(directory/name),orientation=orientation))
        return dict(path=name,raw=raw_name,sha256=hashlib.sha256((directory/name).read_bytes()).hexdigest(),
            raw_sha256=hashlib.sha256(raw).hexdigest(),width=normalized['width'],height=normalized['height'],
            pose=after,captured_at=captured,received_monotonic=received,
            request_started_monotonic=started,request_seconds=received-started,
            orientation=orientation)

    def source_path(self, reference):
        if reference.get('local_capture'):
            path=self.capture_root/reference['image']
            if path.resolve().parent!=self.capture_root.resolve():raise ValueError('invalid local frame')
            if hashlib.sha256(path.read_bytes()).hexdigest()!=reference['sha256']:
                raise ValueError('local reference hash changed')
            return path
        # The human reference stays in the existing database's image directory.
        read_reference_image(reference,self.console/'var/inspection-console/images')
        return self.console/'var/inspection-console/images'/reference['image']

    def locate(self, reference, frame):
        return self.vision(dict(action='locate',source=str(self.source_path(reference)),
            target=str(self.capture_root/frame['path']),bbox=reference['bbox']))

    def measure(self,before,after):
        return self.vision(dict(action='measure',source=str(self.capture_root/before['path']),
            target=str(self.capture_root/after['path'])))

    def evidence(self,frame,directory,instrument_id):
        directory=Path(directory)
        crop,overlay=instrument_id+'-crop.jpg',instrument_id+'-overlay.jpg'
        metrics=self.vision(dict(action='evidence',source=str(directory/frame['path']),
            target=str(directory/frame['path']),bbox=frame['bbox'],
            crop=str(directory/crop),overlay=str(directory/overlay),instrument_id=instrument_id))
        return dict(instrument_id=instrument_id, image=frame['path'], image_sha256=frame['sha256'],
            crop=crop,crop_sha256=hashlib.sha256((directory/crop).read_bytes()).hexdigest(),
            overlay=overlay,overlay_sha256=hashlib.sha256((directory/overlay).read_bytes()).hexdigest(),
            bbox=frame['bbox'],pose=frame['pose'],center_error=frame['center_error'],
            captured_at=frame['captured_at'],metrics=metrics,reading=None,
            focus=self.camera.xml('/ISAPI/Image/channels/1/focusConfiguration'))
