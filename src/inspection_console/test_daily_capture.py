"""Shared-frame attribution, finite fallback and failure retry invariants."""
import copy
import threading
import unittest
from shared_views import shared_views,projected_box
from daily_capture import DailyCapture
from preset_patrol import result_for_registry,preset_plan,validate_preset
from registry_annotations import materialize,finish_queue,retry_failed
from test_capture_round import RoundFixture,FakeRoundIO
import test_registry_annotations as retry_fixtures
from annotation_service import AnnotationService
from capture_round import photo_reference


class SharedPlanningTests(unittest.TestCase):
    def stops(self):
        return [dict(id='M%d'%i,pose=dict(pan=p,tilt=0.,zoom=2.),reference=dict(
            source_pose=dict(pan=p,tilt=0.,zoom=2.),bbox=[1180,800,1380,1020],
            width=2560,height=1440,orientation='rotate180_from_raw')) for i,p in enumerate((189.,200.,210.5,241.))]

    def test_three_neighbors_share_middle_view_and_distant_one_is_separate(self):
        anchor=dict(pan=220.,tilt=0.,zoom=1.)
        views,cost=shared_views(self.stops(),dict(focal_pixels=1542.85,yaw_image_sign=1),anchor)
        self.assertEqual(sorted(len(v['members']) for v in views),[1,3])
        self.assertEqual(sorted(k for v in views for k in v['members']),['M0','M1','M2','M3'])
        self.assertTrue(all(v['geometry_is_proposal_only'] for v in views))

    def test_reduction_of_native_scale_prevents_sharing(self):
        rows=self.stops()[:2];rows[0]['pose']['zoom']=1.
        views,cost=shared_views(rows,dict(focal_pixels=1542.85,yaw_image_sign=1),rows[0]['pose'])
        # The low zoom host cannot consume a high zoom reference as accepted.
        self.assertTrue(all(not (v['pose']['zoom']==1. and len(v['members'])>1) for v in views))

    def test_same_pose_projection_preserves_both_orientation_boxes(self):
        for orientation in ('rotate0_from_raw','rotate180_from_raw'):
            ref=self.stops()[0]['reference'];ref['orientation']=orientation
            box=projected_box(ref,ref['source_pose'],dict(focal_pixels=1542.85,yaw_image_sign=1))
            for a,b in zip(box,ref['bbox']):self.assertAlmostEqual(a,b,places=3)

    def test_already_useful_current_view_is_proposed_without_forcing_recentering(self):
        anchor=dict(pan=201.,tilt=0.,zoom=2.)
        views,cost=shared_views(self.stops()[:3],dict(focal_pixels=1542.85,yaw_image_sign=1),anchor)
        self.assertEqual(len(views),1);self.assertEqual(views[0]['pose'],anchor)
        self.assertEqual(len(views[0]['members']),3)


class SharedIO(FakeRoundIO):
    def __init__(self,plan,raw):
        FakeRoundIO.__init__(self,plan,raw);self.bad_shared=set();self.reads=[]

    def locate_view(self,targets,frame,predictions):
        return {t['id']:dict(status='uncertain',reason='local_appearance_rejected') if t['id'] in self.bad_shared
                else dict(status='matched_reference',bbox=predictions[t['id']]) for t in targets}

    def assess(self,reference,frame):
        self.reads.append((frame['instrument_id'],frame['path']))
        return dict(accepted=True,current_metrics=dict(sharpness=100.),reasons=[])


class DailyRoundTests(RoundFixture):
    def setUp(self):
        RoundFixture.setUp(self)
        rows=self.plan['stops']
        for i,t in enumerate(rows):
            t['pose']=dict(pan=80.+i,tilt=5.,zoom=2.)
            t['reference']['source_pose']=dict(t['pose'])
            t['reference']['bbox']=[500.+i*600,500.,700.+i*600,750.]
        self.plan.update(quality_policy='relative_picture_checks_v1',patrol_mode='daily',
            shared_views=[dict(id='shared-test',pose=dict(rows[0]['pose']),members=[r['id'] for r in rows],
              projected_boxes={r['id']:r['reference']['bbox'] for r in rows})])

    def run_daily(self,io=None,cancel=None):
        self.io=io or SharedIO(self.plan,self.raw);self.folder=self.root/'daily'
        return DailyCapture(self.io,self.folder,self.plan,cancel).run()

    def test_two_new_requests_yield_two_independent_target_results_and_unique_capture_ids(self):
        result=self.run_daily()
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertEqual(len(result['captures']),2)
        self.assertEqual(len(result['results']),2)
        rows=[result_for_registry(self.store,self.folder,r) for r in result['results']]
        self.assertEqual(len({r['capture_id'] for r in rows}),2)
        self.assertEqual(len({r['source_frame_id'] for r in rows}),1)
        self.assertTrue(all(r['status']=='captured' and not r['visit_pose_verified'] for r in rows))
        self.assertTrue(all(r['matching_fresh_observations']==2 for r in rows))

    def test_only_unmatched_member_gets_a_separate_fresh_capture(self):
        io=SharedIO(self.plan,self.raw);bad=self.plan['stops'][1]['id'];io.bad_shared.add(bad)
        result=self.run_daily(io)
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertEqual(len(result['captures']),4)
        self.assertEqual(sum(bool(r.get('shared_view_id')) for r in result['results']),1)
        self.assertEqual([e['instrument_id'] for e in result['events'] if e['event']=='shared_view_fallback'],[bad])
        self.assertEqual(len({r['instrument_id'] for r in result['results']}),2)

    def test_transport_failure_stops_without_fallback_or_next_target(self):
        io=SharedIO(self.plan,self.raw);io.fail_capture=True;result=self.run_daily(io)
        self.assertEqual(result['status'],'failed');self.assertEqual(result['results'],[])
        self.assertFalse(any(e['event']=='shared_view_fallback' for e in result['events']))

    def test_cancel_does_not_capture_or_move(self):
        cancel=threading.Event();cancel.set();result=self.run_daily(cancel=cancel)
        self.assertEqual(result['status'],'stopped');self.assertEqual(self.io.moves,[])
        self.assertEqual(result['captures'],[])

    def test_transient_shared_blur_gets_third_photo_instead_of_three_individual_moves(self):
        self.plan['maximum_quality_retries']=2
        io=SharedIO(self.plan,self.raw);assess=io.assess
        def temporary(reference,frame):
            r=assess(reference,frame)
            if frame['path']=='frame-001.jpg':r.update(accepted=False,reasons=['blur_worse_than_reference'])
            return r
        io.assess=temporary
        result=self.run_daily(io)
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertEqual(len(result['captures']),3)
        self.assertTrue(all(r.get('shared_view_id') for r in result['results']))
        self.assertEqual(sum(e['event']=='shared_view_retry' for e in result['events']),1)
        self.assertFalse(any(e['event']=='shared_view_fallback' for e in result['events']))

    def test_persistent_shared_blur_is_finite_and_falls_back(self):
        self.plan['maximum_quality_retries']=2
        io=SharedIO(self.plan,self.raw);assess=io.assess
        def temporary(reference,frame):
            r=assess(reference,frame)
            if frame.get('view_id'):r.update(accepted=False,reasons=['blur_worse_than_reference'])
            return r
        io.assess=temporary;result=self.run_daily(io)
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertEqual(len(result['captures']),6)
        self.assertEqual(sum(e['event']=='shared_view_fallback' for e in result['events']),2)

    def test_stop_during_shared_retry_does_not_take_another_picture(self):
        self.plan['maximum_quality_retries']=2
        io=SharedIO(self.plan,self.raw);assess=io.assess;cancel=threading.Event()
        def temporary(reference,frame):
            r=assess(reference,frame)
            if frame['path']=='frame-001.jpg':r.update(accepted=False)
            return r
        io.assess=temporary;io.quality_retry=lambda event:event.set()
        result=self.run_daily(io,cancel)
        self.assertEqual(result['status'],'stopped');self.assertEqual(len(result['captures']),2)
        self.assertFalse(any(e['event']=='shared_view_fallback' for e in result['events']))

    def test_transient_identity_dropout_after_a_pass_can_recover_with_two_new_passes(self):
        self.plan['maximum_quality_retries']=2
        io=SharedIO(self.plan,self.raw);locate=io.locate_view
        def temporary(targets,frame,predictions):
            if frame['path']=='frame-002.jpg':
                return {t['id']:dict(status='uncertain',reason='local_appearance_rejected') for t in targets}
            return locate(targets,frame,predictions)
        io.locate_view=temporary;result=self.run_daily(io)
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertEqual(len(result['captures']),4)
        self.assertTrue(all(r.get('shared_view_id') and r['matching_fresh_observations']==2 for r in result['results']))


class RetryTests(unittest.TestCase):
    setUp=retry_fixtures.AnnotationQueueTests.setUp
    tearDown=retry_fixtures.AnnotationQueueTests.tearDown
    commission_all=retry_fixtures.AnnotationQueueTests.commission_all
    queue_new=retry_fixtures.AnnotationQueueTests.queue_new
    def make_failed(self):
        self.commission_all();key=self.queue_new(True)
        target=materialize(self.store,self.store.snapshot()['revision'],key)['result']['instrument_id']
        finish_queue(self.store,self.store.snapshot()['revision'],key,'uncertain')
        return key,target

    def test_retry_keeps_original_id_and_name_without_rebuilding_verified_targets(self):
        key,target=self.make_failed();s=self.store.snapshot();count=len(s['instruments']);next_id=s['next_instrument']
        before={a['id']:copy.deepcopy(a['commissioning']) for a in s['instruments'] if a['pose_status']=='verified'}
        retry=retry_failed(self.store,s['revision'],self.map_id,[key])['result']['queued'][0]
        s=self.store.snapshot();old=next(q for q in s['annotation_queue'] if q['id']==key)
        self.assertEqual(old['state'],'uncertain');self.assertEqual(old['superseded_by'],retry)
        result=materialize(self.store,s['revision'],retry)['result'];self.assertEqual(result['instrument_id'],target)
        s=self.store.snapshot();self.assertEqual(len(s['instruments']),count);self.assertEqual(s['next_instrument'],next_id)
        for a in s['instruments']:
            if a['id'] in before:
                self.assertIsNone(photo_reference(s,a)[1]);self.assertEqual(a['commissioning']['image_sha256'],before[a['id']]['image_sha256'])

    def test_second_click_is_refused_and_does_not_duplicate_queue(self):
        key,target=self.make_failed();retry_failed(self.store,self.store.snapshot()['revision'],self.map_id,[key])
        n=len(self.store.snapshot()['annotation_queue'])
        with self.assertRaises(ValueError):retry_failed(self.store,self.store.snapshot()['revision'],self.map_id,[key])
        self.assertEqual(len(self.store.snapshot()['annotation_queue']),n)

    def test_rejected_target_cannot_be_retried(self):
        key,target=self.make_failed();s=self.store.snapshot();candidate=next(a for a in s['instruments'] if a['id']==target)['candidate_id']
        self.store.review(s['revision'],candidate,'reject')
        with self.assertRaises(ValueError):retry_failed(self.store,self.store.snapshot()['revision'],self.map_id,[key])

    def test_status_counts_current_failures_not_the_superseded_history(self):
        key,target=self.make_failed();service=AnnotationService(self.store,camera=object())
        self.assertEqual(service.status()['uncertain'],1)
        service.retry(self.store.snapshot()['revision'],self.map_id,[key])
        self.assertEqual(service.status()['uncertain'],0)

    def test_mode_and_shared_geometry_are_bound_to_prepared_plan(self):
        s=self.commission_all();plan=preset_plan(s,self.map_id,self.anchor,'mode-test',patrol_mode='daily')
        self.assertEqual(validate_preset(plan,s),plan)
        broken=copy.deepcopy(plan);broken['shared_views'][0]['pose']['pan']+=1
        with self.assertRaises(ValueError):validate_preset(broken,s)


if __name__=='__main__':unittest.main()
