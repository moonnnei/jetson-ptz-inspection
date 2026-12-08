"""History size must not consume a fresh click's admission window."""
import threading
import unittest
from unittest.mock import patch
from manual_control import ManualControl
from server import Server
from store import Conflict,Store
from test_console import RegistryFixture
from test_image_orientation import Camera,lease


class ClickAdmissionTests(unittest.TestCase):
    def manual(self):
        camera=Camera();manual=ManualControl(camera)
        # Keep these admission tests free of worker threads and camera writes.
        manual.thread=object()
        return camera,manual

    def test_internal_check_delay_and_pruning_do_not_expire_an_admitted_click(self):
        clock=[100.]
        with patch('manual_control.time.monotonic',side_effect=lambda:clock[0]):
            camera,manual=self.manual();token=manual.status()['view_token']
            def slow_check():
                clock[0]+=6.;manual.status()
            manual.check=slow_check
            result=manual.start('center',token,.55,.5)
            self.assertNotIn(token,manual.views)
            self.assertEqual(result['status'],'accepted')
            self.assertEqual(camera.moves,[])

    def test_expired_click_actual_pose_change_and_stop_epoch_are_still_rejected(self):
        for changed in ('expired','pose','stop'):
            clock=[100.]
            with patch('manual_control.time.monotonic',side_effect=lambda:clock[0]):
                camera,manual=self.manual();token=manual.status()['view_token']
                if changed=='expired':clock[0]+=manual.VIEW_MAX_AGE+.1
                elif changed=='pose':manual.check=lambda:camera.pose.update(pan=camera.pose['pan']+2.)
                else:manual.check=manual.stop
                with self.assertRaises(Conflict):manual.start('center',token,.55,.5)
                self.assertIsNone(manual.pending);self.assertEqual(camera.moves,[])

    def test_six_successive_clicks_work_in_both_installation_directions(self):
        for direction in (0,180):
            camera=Camera();manual=ManualControl(camera,lease=lease);manual.rotation=lambda:direction
            try:
                for x in (.55,.45,.55,.45,.55,.45):
                    token=manual.status()['view_token'];manual.start('center',token,x,.5)
                    import time
                    deadline=time.monotonic()+2
                    while manual.active() and time.monotonic()<deadline:time.sleep(.01)
                    self.assertFalse(manual.active());self.assertEqual(manual.result['status'],'completed')
                self.assertEqual(len(camera.moves),6)
            finally:manual.close()


class ActivityCacheTests(RegistryFixture):
    def test_unchanged_revision_does_not_reparse_history_and_returns_a_copy(self):
        with patch('store.json.loads',wraps=__import__('json').loads) as loads:
            first=self.store.activity();self.assertEqual(loads.call_count,1)
            first['schedule_enabled']=True
            self.assertFalse(self.store.activity()['schedule_enabled'])
            self.assertEqual(loads.call_count,1)

    def test_another_store_write_and_failed_transaction_cannot_leave_stale_flags(self):
        self.assertFalse(self.store.activity()['schedule_enabled'])
        other=Store(self.store.root)
        other.change(None,'test_enabled',{},lambda s:s['schedule'].update(enabled=True))
        self.assertTrue(self.store.activity()['schedule_enabled'])
        def fail(state):state['schedule']['enabled']=False;raise ValueError('rollback')
        with self.assertRaises(ValueError):other.change(None,'test_rollback',{},fail)
        self.assertTrue(self.store.activity()['schedule_enabled'])

    def test_idle_scheduler_and_manual_gate_use_small_flags_but_keep_automatic_lockout(self):
        server=Server(('127.0.0.1',0),self.store)
        try:
            with patch.object(self.store,'snapshot',side_effect=AssertionError('must not load history')):
                self.assertFalse(server.automatic_pending());server.manual_idle()
            self.store.change(None,'test_enabled',{},lambda s:s['schedule'].update(enabled=True))
            self.assertTrue(server.automatic_pending())
            with self.assertRaises(Conflict):server.manual_idle()
        finally:server.readings.close();server.server_close()


if __name__=='__main__':unittest.main()
