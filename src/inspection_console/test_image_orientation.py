"""Installation orientation persistence and motion coordinates; no real camera."""
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from xml.etree import ElementTree as ET
from image_orientation import ImageOrientation,rotation,tag
from manual_control import ManualControl,click_target
from teaching_io import TeachingIO
from annotation_capture import coarse_pose
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from server import Server
from store import Store


class Camera:
    def __init__(self):self.pose=dict(pan=200.,tilt=30.,zoom=1.5);self.moves=[]
    def status(self):return dict(azimuth=str(self.pose['pan']*10),elevation=str(self.pose['tilt']*10),absoluteZoom=str(self.pose['zoom']*10))
    def xml(self,path,body):
        d={n.tag.split('}')[-1]:n.text for n in ET.fromstring(body).iter()}
        self.pose=dict(pan=float(d['azimuth'])/10,tilt=float(d['elevation'])/10,zoom=float(d['absoluteZoom'])/10)
        self.moves.append(dict(self.pose))
    def stop(self):pass


@contextmanager
def lease():yield


class DirectionTests(unittest.TestCase):
    def test_persistent_default_and_validation(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'direction.json';a=ImageOrientation(p)
            self.assertEqual(a.get(),180)
            a.save(0);self.assertEqual(ImageOrientation(p).get(),0)
            a.save(180);self.assertEqual(a.get(),180)
            for invalid in (90,270,True,180.,'180',None):
                with self.assertRaises(ValueError):a.save(invalid)
            self.assertEqual(a.get(),180)
            p.write_text('{invalid',encoding='utf8')
            with self.assertRaises(ValueError):a.get()

    def test_click_and_arrows_use_same_orientation(self):
        for direction in (0,180):
            for command in ('left','right','up','down','center','zoom_in'):
                c=Camera();m=ManualControl(c,lease=lease);m.rotation=lambda:direction
                before=dict(c.pose);token=m.status()['view_token']
                try:
                    result=m.start(command,token,.7,.3,2.)
                    deadline=time.monotonic()+3
                    while m.result['status'] in ('accepted','moving') and time.monotonic()<deadline:time.sleep(.01)
                    self.assertEqual(m.result['status'],'completed',(direction,command,m.result))
                    if command=='center':
                        p=(.7,.3) if direction==180 else (.3,.7)
                        self.assertEqual(c.pose,click_target(before,p[0],p[1])[0])
                    else:
                        axis,delta={'left':('pan',2),'right':('pan',-2),'up':('tilt',2),'down':('tilt',-2),'zoom_in':('zoom',.1)}[command]
                        self.assertAlmostEqual(c.pose[axis]-before[axis],delta*(-1 if direction==0 and axis!='zoom' else 1))
                finally:m.close()

    def test_old_scene_blocks_before_any_motion(self):
        io=object.__new__(TeachingIO);io.camera=Camera();io.camera.image_rotation=lambda:0
        io.plan=None;io.references=dict(targets=[dict(references=[dict(orientation=tag(180))])])
        with self.assertRaisesRegex(ValueError,'重新扫描'):io.orientation_guard()
        self.assertEqual(io.camera.moves,[])
        io.references['targets'][0]['references'][0]['orientation']=tag(0)
        io.orientation_guard()
        io.references=None;io.plan=dict(target=dict(references=[dict(orientation=tag(180))]))
        with self.assertRaises(ValueError):io.orientation_guard()

    def test_coarse_geometry_changes_both_axes_without_rotating_old_boxes(self):
        p=dict(version=1,projection='angle_assisted_cylindrical',width=4096,height=1024,
            source_width=2560,source_height=1440,focal_pixels=1500.,yaw_image_sign=1,
            source_orientation=tag(180),calibration_validated=False)
        ref=dict(width=2560,height=1440,orientation=tag(180),source_pose=dict(pan=200,tilt=30,zoom=1),bbox=[1500,800,1600,900])
        a=coarse_pose(ref,p)
        ref=dict(ref,orientation=tag(0));p=dict(p,source_orientation=tag(0),yaw_image_sign=-1)
        b=coarse_pose(ref,p)
        self.assertAlmostEqual(a['pan']+b['pan'],400.,places=1)
        self.assertAlmostEqual(a['tilt']+b['tilt'],60.,places=1)


class DirectionHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'data')
        self.server=Server(('127.0.0.1',0),self.store)
        self.thread=threading.Thread(target=self.server.serve_forever);self.thread.daemon=True;self.thread.start()
        self.base='http://127.0.0.1:%d'%self.server.server_address[1]
    def tearDown(self):
        self.server.readings.close();self.server.shutdown();self.server.server_close();self.thread.join(2);self.tmp.cleanup()
    def post(self,rotation,token=None):
        body=json.dumps(dict(revision=self.store.snapshot()['revision'],rotation=rotation)).encode()
        req=Request(self.base+'/api/camera/orientation',data=body,headers={'Content-Type':'application/json','X-Control-Token':token or self.server.token,'Origin':self.base})
        with urlopen(req,timeout=3) as r:return json.loads(r.read().decode('utf8'))
    def test_change_is_persistent_and_does_not_rewrite_registry_or_images(self):
        before=self.store.snapshot();files=list(self.store.images.iterdir())
        self.assertEqual(self.post(0)['rotation'],0)
        self.assertEqual(self.server.orientation.get(),0)
        self.assertEqual(self.store.snapshot(),before)
        self.assertEqual(list(self.store.images.iterdir()),files)
        with urlopen(self.base+'/api/live/status') as r:self.assertEqual(json.loads(r.read().decode('utf8'))['rotation'],0)
    def test_invalid_and_unauthenticated_changes_are_rejected(self):
        for value in (90,True,'180'):
            with self.assertRaises(HTTPError) as caught:self.post(value)
            self.assertEqual(caught.exception.code,400);caught.exception.close()
        with self.assertRaises(HTTPError) as caught:self.post(0,'wrong')
        self.assertEqual(caught.exception.code,403);caught.exception.close()
        self.assertEqual(self.server.orientation.get(),180)
    def test_active_schedule_cannot_change_direction(self):
        self.store.change(None,'fixture',{},lambda s:s['schedule'].update(enabled=True))
        with self.assertRaises(HTTPError) as caught:self.post(0)
        self.assertEqual(caught.exception.code,409);caught.exception.close()
        self.assertEqual(self.server.orientation.get(),180)


if __name__=='__main__':unittest.main()
