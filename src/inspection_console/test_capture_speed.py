"""Bounded transit, configuration invalidation and equal-evidence speed checks."""
import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from xml.etree import ElementTree

from capture_round import CaptureRound
from planner import motion_seconds,nearest_stops,timed_stops
from store import Store
from teaching_io import TeachingIO
from capture_profile import capture_profile
import test_capture_round as fixture


class Token:
    def __init__(self):self.cancelled=False;self.waits=[];self.cancel_on_settle=False
    def is_set(self):return self.cancelled
    def set(self):self.cancelled=True
    def wait(self,seconds):
        self.waits.append(seconds)
        if self.cancel_on_settle and seconds==.8:self.set()
        return self.cancelled


class Camera:
    def __init__(self):self.current=dict(pan=100.,tilt=0.,zoom=1.);self.commands=[];self.stops=0
    def xml(self,path,body):
        root=ElementTree.fromstring(body)
        values={e.tag.rsplit('}',1)[-1]:float(e.text)/10. for e in root.iter() if len(e)==0}
        self.current=dict(pan=values['azimuth'],tilt=values['elevation'],zoom=values['absoluteZoom'])
        self.commands.append(copy.deepcopy(self.current))
    def stop(self):self.stops+=1


class SpeedIOTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.camera=Camera();self.io=TeachingIO(self.camera,self.root,self.root,None)
        self.io.plan=dict(pan_limits=[0,350],tilt_limits=[0,90],zoom_limits=[1,2],transit_settle_policy='endpoint_only_v1')
        self.io.position=lambda:dict(self.camera.current)
        def guard(token):
            if token.is_set():raise RuntimeError('cancelled')
        self.io.guard=guard
    def tearDown(self):self.tmp.cleanup()

    def test_transit_keeps_bounded_arrival_and_final_endpoint_keeps_full_settling(self):
        token=Token()
        self.io.move_transit(dict(pan=119.5,tilt=0,zoom=1),token)
        self.assertNotIn(.8,token.waits)
        self.assertEqual(self.io.motion_metrics['status_samples'],2)
        self.io.move(dict(pan=130,tilt=0,zoom=2),token)
        self.assertEqual(token.waits.count(.8),1)
        self.assertEqual(self.io.motion_metrics['status_samples'],5)
        self.assertEqual(self.io.motion_metrics['transit_commands'],1)
        self.assertEqual(self.camera.current,dict(pan=130,tilt=0,zoom=2))

    def test_legacy_plan_cannot_silently_skip_settling(self):
        self.io.plan.pop('transit_settle_policy');token=Token()
        self.io.move_transit(dict(pan=110,tilt=0,zoom=1),token)
        self.assertIn(.8,token.waits)
        self.assertEqual(self.io.motion_metrics['transit_commands'],0)

    def test_cancel_prevents_next_transit_and_out_of_bounds_never_sends(self):
        token=Token();token.set()
        with self.assertRaises(RuntimeError):self.io.move_transit(dict(pan=110,tilt=0,zoom=1),token)
        self.assertEqual(self.camera.commands,[])
        with self.assertRaises(ValueError):self.io.move_transit(dict(pan=140,tilt=0,zoom=1),Token())
        self.assertEqual(self.camera.commands,[])

    def test_cancellation_during_capture_settling_is_retained(self):
        token=Token();token.cancel_on_settle=True
        with self.assertRaises(RuntimeError):self.io.move(dict(pan=110,tilt=0,zoom=2),token)
        self.assertTrue(token.is_set());self.assertGreater(self.camera.stops,0)

    def test_state_cache_invalidates_on_revision_and_in_memory_plan_changes(self):
        plan={'expected':1};calls=[]
        def validate(p,state):
            calls.append(state['revision'])
            if p['expected']!=1:raise ValueError('plan changed')
        first=self.io.validated_state(plan,validate)
        self.io.validated_state(plan,validate)
        self.assertEqual(len(calls),1)
        self.io.store.change(first['revision'],'test_progress',{},lambda state:None)
        self.io.validated_state(plan,validate)
        self.assertEqual(len(calls),2)
        plan['expected']=2
        with self.assertRaises(ValueError):self.io.validated_state(plan,validate)
        self.assertEqual(len(calls),3)

    def test_profile_is_explicit_and_invalid_configuration_is_refused(self):
        self.assertEqual(capture_profile(self.root),'balanced_v1')
        path=self.root/'var/inspection-console/capture-speed.json'
        path.write_text(json.dumps(dict(schema_version=1,profile='legacy_v1')),encoding='utf8')
        self.assertEqual(capture_profile(self.root),'legacy_v1')
        path.write_text(json.dumps(dict(schema_version=True,profile='legacy_v1')),encoding='utf8')
        with self.assertRaises(ValueError):capture_profile(self.root)


class TimeRouteTests(unittest.TestCase):
    def test_closed_route_does_not_omit_targets_or_wrap_encoder_boundaries(self):
        start=dict(pan=190.5,tilt=0,zoom=1)
        stops=[dict(id=str(i),pose=dict(pan=p,tilt=0,zoom=2)) for i,p in enumerate([242.7,185.6,211.8,198.2,168.5,166.4])]
        route,score=timed_stops(stops,start)
        self.assertEqual(sorted(r['id'] for r in route),sorted(r['id'] for r in stops))
        self.assertEqual(timed_stops(stops,start),(route,score))
        old,unused=nearest_stops(stops,start)
        points=[start]+[r['pose'] for r in old]+[start]
        self.assertLessEqual(score,sum(motion_seconds(a,b) for a,b in zip(points,points[1:]))+1e-5)
        self.assertGreater(motion_seconds(dict(start,pan=350),dict(start,pan=0)),motion_seconds(dict(start,pan=350),dict(start,pan=330)))


class FastEvidenceTests(fixture.RoundFixture):
    def test_quality_retry_never_counts_rejected_images_as_accepted(self):
        self.plan.update(transit_settle_policy='endpoint_only_v1',transition_policy='hold_zoom_then_target_at_endpoint_v1',
                         quality_policy='test_quality',maximum_quality_retries=2)
        io=fixture.FakeRoundIO(self.plan,self.raw);seen={}
        def assess(ref,frame):
            key=frame['instrument_id'];seen[key]=seen.get(key,0)+1
            return dict(accepted=seen[key]>2,current_metrics=dict(sharpness=100.))
        io.assess=assess;io.quality_retry=lambda cancel:None
        result=self.run_round(io)
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertEqual(len(result['captures']),8)
        self.assertTrue(all(r['matching_fresh_observations']==2 for r in result['results']))

    def test_repeated_bad_quality_is_bounded_and_never_accepted(self):
        self.plan.update(quality_policy='test_quality',maximum_quality_retries=2)
        io=fixture.FakeRoundIO(self.plan,self.raw)
        io.assess=lambda ref,frame:dict(accepted=False,current_metrics=dict(sharpness=0.))
        io.quality_retry=lambda cancel:None
        result=self.run_round(io)
        self.assertEqual(result['status'],'completed_with_errors')
        self.assertEqual(len(result['captures']),8)
        self.assertTrue(all(r['status']=='uncertain' for r in result['results']))

    def test_fast_path_preserves_two_new_checked_images_and_final_return(self):
        self.plan.update(transit_settle_policy='endpoint_only_v1',transition_policy='hold_zoom_then_target_at_endpoint_v1')
        io=fixture.FakeRoundIO(self.plan,self.raw)
        transits=[]
        def transit(target,cancel):transits.append(dict(target));io.move(target,cancel)
        io.move_transit=transit
        result=self.run_round(io)
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertEqual(len(result['captures']),4)
        self.assertTrue(all(r['matching_fresh_observations']==2 for r in result['results']))
        self.assertEqual(io.position(),self.anchor)
        self.assertTrue(transits)
        phases=[e.get('phase') for e in result['events'] if e['event']=='move']
        self.assertNotIn('wide_before_transit',phases)
        self.assertNotIn('restore_capture_zoom',phases)
        self.assertIn('final_return_wide',phases)

    def test_fast_path_cancellation_never_sends_a_later_waypoint(self):
        self.plan.update(transit_settle_policy='endpoint_only_v1',transition_policy='hold_zoom_then_target_at_endpoint_v1')
        token=threading.Event();io=fixture.FakeRoundIO(self.plan,self.raw)
        def transit(target,cancel):io.move(target,cancel);cancel.set()
        io.move_transit=transit
        result=self.run_round(io,token)
        self.assertEqual(result['status'],'stopped')
        self.assertEqual(len(io.moves),1)
        self.assertEqual(result['captures'],[])


if __name__=='__main__':unittest.main()
