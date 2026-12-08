"""Cancellation selects observed absolute STOP without slowing normal arrivals."""
import threading
import unittest

from capture_round import CaptureRound
from scan_capture import BoundedCapture,ISAPIScanIO
from teaching import Teaching
from teaching_io import TeachingIO
from manual_control import ManualControl


class IO:
    def __init__(self):self.events=[];self.fail=False
    def stop(self):self.events.append('zero')
    def halt(self):
        self.events.append('hold')
        if self.fail:raise RuntimeError('hold not observed')


class AbsoluteStopTests(unittest.TestCase):
    def actor(self,kind):
        actor=kind.__new__(kind)
        actor.io=IO();actor.cancel=threading.Event();actor.stop_failed=False
        actor.stop_error=None;actor.lock=threading.RLock()
        return actor

    def test_capture_teaching_and_scan_use_hold_only_after_cancel(self):
        for kind in (CaptureRound,Teaching,BoundedCapture):
            actor=self.actor(kind)
            actor.stop();actor.cancel.set();actor.stop()
            self.assertEqual(actor.io.events,['zero','hold'])

    def test_hold_failure_blocks_capture_and_teaching(self):
        for kind in (CaptureRound,Teaching):
            actor=self.actor(kind);actor.cancel.set();actor.io.fail=True
            with self.assertRaises(RuntimeError):actor.stop()
            self.assertTrue(actor.stop_failed)

    def test_hold_failure_is_retained_by_scan(self):
        actor=self.actor(BoundedCapture);actor.cancel.set();actor.io.fail=True
        with self.assertRaises(RuntimeError):actor.stop()
        self.assertEqual(actor.stop_error,'STOP_unconfirmed')

    def test_s6_io_forwards_hold_and_keeps_failure_flag(self):
        camera=IO();io=ISAPIScanIO(camera)
        io.halt();self.assertEqual(camera.events,['hold'])
        camera.fail=True
        with self.assertRaises(RuntimeError):io.halt()
        self.assertTrue(io.stop_error)

    def test_teaching_io_remembers_unconfirmed_absolute_stop(self):
        camera=IO();io=TeachingIO.__new__(TeachingIO)
        ISAPIScanIO.__init__(io,camera);io.hard_stop_failed=False;camera.fail=True
        with self.assertRaises(RuntimeError):io.halt()
        self.assertTrue(io.hard_stop_failed)

    def test_web_stop_clears_pending_and_uses_observed_hold(self):
        camera=IO();manual=ManualControl(camera)
        manual.owns_motion=True;manual.pending={'id':'queued'}
        result=manual.stop()
        self.assertTrue(result['stop_requested'])
        self.assertIsNone(manual.pending)
        self.assertTrue(manual.cancel.is_set())
        self.assertEqual(camera.events,['hold'])

    def test_legacy_mock_without_hold_remains_supported(self):
        class Legacy:
            count=0
            def stop(self):self.count+=1
        actor=self.actor(CaptureRound);actor.io=Legacy();actor.cancel.set()
        actor.stop();self.assertEqual(actor.io.count,1)


if __name__=='__main__':unittest.main()
