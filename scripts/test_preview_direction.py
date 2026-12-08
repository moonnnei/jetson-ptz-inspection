"""Direction changes restart inference only, preserve capture and mark result direction."""
import importlib.util
from pathlib import Path
import types
import unittest

spec=importlib.util.spec_from_file_location('start_preview',str(Path(__file__).with_name('start_meter_preview.py')))
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class DirectionPreviewTests(unittest.TestCase):
    def test_worker_replacement_and_metadata(self):
        created=[];closed=[]
        class Detector:
            def __init__(self,size,threads,rotation):self.rotation=rotation;created.append(rotation)
            def infer(self,jpeg):return dict(marker='box'),b'jpeg-'+str(self.rotation).encode()
            def close(self):closed.append(self.rotation)
        class App:
            def snapshot(self,include_image=False):return dict(source='same-stream')
        direction=types.SimpleNamespace(value=180);direction.get=lambda:direction.value
        runtime=types.SimpleNamespace(Detector=Detector,App=App)
        module.install_direction(runtime,direction);worker=runtime.Detector(640,2,180);app=runtime.App()
        self.assertEqual(worker.infer(b'raw')[0]['detection_rotation'],180)
        direction.value=0
        self.assertEqual(app.snapshot()['preview_rotation'],0)
        result,jpeg=worker.infer(b'raw')
        self.assertEqual(result['detection_rotation'],0);self.assertEqual(jpeg,b'jpeg-0')
        worker.infer(b'raw');self.assertEqual(created,[180,0]);self.assertEqual(closed,[180])
        worker.close();self.assertEqual(closed,[180,0])


if __name__=='__main__':unittest.main()
