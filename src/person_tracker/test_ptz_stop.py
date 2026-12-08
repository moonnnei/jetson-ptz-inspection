"""STOP observes motion instead of equating an HTTP acknowledgement to rest."""
import unittest

from ptz_stop import native_pose,stop_and_hold


class Clock:
    def __init__(self):self.value=0.
    def now(self):return self.value
    def sleep(self,value):self.value+=value


class Camera:
    def __init__(self,statuses=None):
        self.statuses=list(statuses or [(1900,0,15)])
        self.events=[]
    def stop(self):self.events.append('zero')
    def xml(self,path,body):self.events.append(('hold',path,body))
    def status(self):
        item=self.statuses.pop(0) if len(self.statuses)>1 else self.statuses[0]
        return dict(azimuth=str(item[0]),elevation=str(item[1]),absoluteZoom=str(item[2]))


class StopTests(unittest.TestCase):
    def run_stop(self,camera):
        self.clock=Clock()
        return stop_and_hold(camera,clock=self.clock.now,sleep=self.clock.sleep)

    def test_stability_window_is_observed_before_confirmation(self):
        camera=Camera();report=self.run_stop(camera)
        self.assertTrue(report['confirmed'])
        self.assertGreaterEqual(report['stable_seconds'],.8)
        self.assertGreaterEqual(len(report['readbacks']),9)
        self.assertEqual(camera.events[0],'zero')
        self.assertIn(b'<absoluteZoom>15</absoluteZoom>',camera.events[1][2])

    def test_stable_old_target_is_not_mistaken_for_cancelled_target(self):
        camera=Camera([(1900,0,15),(1900,0,20)])
        report=self.run_stop(camera)
        self.assertFalse(report['confirmed'])
        self.assertEqual(report['reason'],'three_axis_hold_not_observed')

    def test_pan_drift_resets_window_even_when_zoom_is_unchanged(self):
        camera=Camera([(1900,0,15),(1900,0,15),(1903,0,15),(1900,0,15)])
        report=self.run_stop(camera)
        self.assertTrue(report['confirmed'])
        self.assertGreaterEqual(report['elapsed_seconds'],1.)

    def test_zoom_drift_is_never_accepted(self):
        camera=Camera([(1900,0,15)]+[(1900,0,v) for v in (16,17,18,19,20)])
        self.assertFalse(self.run_stop(camera)['confirmed'])

    def test_stop_request_failure_prevents_absolute_hold(self):
        camera=Camera()
        def fail():raise OSError('network')
        camera.stop=fail
        report=self.run_stop(camera)
        self.assertFalse(report['confirmed'])
        self.assertEqual(camera.events,[])

    def test_invalid_status_prevents_absolute_hold(self):
        camera=Camera([(1900,0,200)])
        report=self.run_stop(camera)
        self.assertFalse(report['confirmed'])
        self.assertEqual(camera.events,['zero'])

    def test_hold_failure_does_not_confirm(self):
        camera=Camera()
        def fail(*args):raise OSError('network')
        camera.xml=fail
        self.assertFalse(self.run_stop(camera)['confirmed'])

    def test_nonfinite_and_changed_units_are_rejected(self):
        for values in [('nan','0','15'),('1900','0','1.5'),('1900.5','0','15')]:
            with self.assertRaises(ValueError):
                native_pose(dict(zip(('azimuth','elevation','absoluteZoom'),values)))


if __name__=='__main__':unittest.main()
