"""Batch continuation retains independent proofs; queue ownership stays finite."""
import copy
import json
import threading
import types
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from annotation_batch import batch_queue,return_batch
from annotation_capture import AnnotatedCapture,annotation_plan,validate_annotation
from annotation_history import import_annotation_capture
from annotation_service import AnnotationService
from ring_capture import close_pose
from store import Store
from registry_annotations import queue_box,queue_rebuild,materialize
import test_annotation_capture as fixtures


class BatchProofTests(unittest.TestCase):
    setUp=fixtures.AnnotationCaptureTests.setUp
    tearDown=fixtures.AnnotationCaptureTests.tearDown

    def prepare(self):
        state=self.store.snapshot();key=state['instruments'][0]['id']
        batch=dict(id='annotation-batch-test',anchor=self.anchor)
        plan=annotation_plan(state,self.map_id,self.anchor,key,'batch-test','tracked_batch_v4',batch)
        io=fixtures.SeedIO(plan,self.raw)
        return state,plan,io

    def test_nearby_departure_and_two_fresh_checks_survive_deferred_return(self):
        state,plan,io=self.prepare();folder=self.root/'batch-item'
        self.assertEqual(validate_annotation(plan,state),plan)
        result=AnnotatedCapture(io,folder,plan).run()
        self.assertEqual(result['status'],'completed',result.get('error'))
        self.assertTrue(result['return_deferred_to_batch'])
        self.assertEqual(result['batch_id'],plan['batch']['id'])
        self.assertTrue(close_pose(io.position(),result['visit_pose']))
        self.assertEqual(len([f for f in result['captures'] if f['purpose'].startswith('independent_revisit_')]),2)
        self.assertGreaterEqual(max(abs(result['independent_departure_pose'][k]-result['visit_pose'][k]) for k in ('pan','tilt')),2.)
        imported=import_annotation_capture(self.store,folder,state['revision'])
        self.assertTrue(imported['result']['preset_commissioned'])

    def test_deferred_return_cannot_be_forged_or_added_to_legacy_plan(self):
        state,plan,io=self.prepare();folder=self.root/'batch-item'
        result=AnnotatedCapture(io,folder,plan).run()
        result['batch_id']='annotation-batch-another'
        (folder/'record.json').write_text(json.dumps(result),encoding='utf8')
        with self.assertRaises(ValueError):import_annotation_capture(self.store,folder,state['revision'])
        altered=copy.deepcopy(plan);altered['batch']['anchor']['pan']+=1
        with self.assertRaises(ValueError):validate_annotation(altered,state)
        with self.assertRaises(ValueError):annotation_plan(state,self.map_id,self.anchor,plan['target']['instrument_id'],'bad','tracked_v3',plan['batch'])

    def test_revisit_rejection_never_creates_batch_preset(self):
        state,plan,io=self.prepare();io.revisit_rejected=True
        result=AnnotatedCapture(io,self.root/'batch-item',plan).run()
        self.assertEqual(result['status'],'failed')
        self.assertFalse(result['preset_commissioned'])

    def queue_state(self):
        state=self.store.snapshot();rows=[]
        for i,c in enumerate(state['candidates']):
            rows.append(dict(id='q%d'%i,map_id=self.map_id,frame_id=c['frame_id'],bbox=c['bbox'],state='queued'))
        state['annotation_queue']=rows
        return state,rows

    def test_queue_order_uses_every_pending_target_once_and_excludes_finished(self):
        state,rows=self.queue_state()
        plan=batch_queue(state,rows[0]['id'],self.anchor)
        self.assertEqual(set(plan['queue_ids']),{q['id'] for q in rows})
        self.assertEqual(len(plan['queue_ids']),len(rows))
        state['annotation_queue'][-1]['state']='completed'
        self.assertNotIn(rows[-1]['id'],batch_queue(state,rows[0]['id'],self.anchor)['queue_ids'])

    def test_single_final_return_is_bounded_and_cancel_prevents_any_command(self):
        state,plan,io=self.prepare()
        io.preflight=lambda p:setattr(io,'plan',p)
        io.hard_stop_failed=False
        io.current=dict(pan=self.anchor['pan']+45,tilt=self.anchor['tilt'],zoom=2)
        target=dict(plan['batch'],anchor=self.anchor)
        returned=return_batch(io,self.store,self.map_id,target,threading.Event())
        self.assertTrue(close_pose(returned['restored_pose'],self.anchor))
        self.assertTrue(all(max(abs(e['target'][k]-a[k]) for k in ('pan','tilt'))<=20.11
            for a,e in zip([dict(pan=self.anchor['pan']+45,tilt=self.anchor['tilt'],zoom=2)]+[x['actual'] for x in returned['events']],returned['events'])))
        token=threading.Event();token.set();moves=len(io.moves)
        with self.assertRaises(RuntimeError):return_batch(io,self.store,self.map_id,target,token)
        self.assertEqual(len(io.moves),moves)


class SingleInstrumentRebuildTests(unittest.TestCase):
    setUp=BatchProofTests.setUp
    tearDown=BatchProofTests.tearDown

    def run_rebuild(self, reject_revisit):
        before=self.store.snapshot()
        target=before['instruments'][0]['id']
        plan=annotation_plan(before,self.map_id,self.anchor,target,'original')
        directory=self.root/'original'
        original=AnnotatedCapture(fixtures.SeedIO(plan,self.raw),directory,plan).run()
        self.assertEqual(original['status'],'completed',original.get('error'))
        import_annotation_capture(self.store,directory,before['revision'])
        before=self.store.snapshot()
        service=AnnotationService(self.store,object(),self.root,self.root)
        queued=service.rebuild(before['revision'],target)['result']['queued_id']
        pending=self.store.snapshot()
        self.assertEqual(pending['instruments'],before['instruments'])
        with self.assertRaises(ValueError):
            queue_rebuild(self.store,pending['revision'],target)
        io=fixtures.SeedIO(plan,self.raw)
        io.revisit_rejected=reject_revisit
        with patch.object(service,'_deduplicate',side_effect=AssertionError('rebuild must keep its identity')):
            service._run_item(queued,io,None)
        after=self.store.snapshot()
        self.assertEqual(after['next_instrument'],before['next_instrument'])
        self.assertEqual(after['candidates'],before['candidates'])
        self.assertEqual(after['instruments'][1:],before['instruments'][1:])
        self.assertEqual(after['jobs'][:-1],before['jobs'])
        entry=Store.find(after,'annotation_queue',queued)
        self.assertEqual(entry['job_id'],after['jobs'][-1]['id'])
        self.assertEqual(entry['state'],'uncertain' if reject_revisit else 'completed',after['jobs'][-1].get('error'))
        if reject_revisit:
            self.assertEqual(after['instruments'],before['instruments'])
        else:
            rebuilt=Store.find(after,'instruments',target)
            self.assertEqual(rebuilt['pose_status'],'verified')
            self.assertEqual(rebuilt['commissioning']['job_id'],entry['job_id'])
            self.assertNotEqual(rebuilt['commissioning']['job_id'],before['instruments'][0]['commissioning']['job_id'])

    def test_single_rebuild_replaces_only_the_verified_target(self):
        self.run_rebuild(False)

    def test_rejected_revisit_keeps_the_previous_preset(self):
        self.run_rebuild(True)


class BatchServiceTests(unittest.TestCase):
    setUp=BatchProofTests.setUp
    tearDown=BatchProofTests.tearDown
    queue_state=BatchProofTests.queue_state
    def test_service_owns_one_lease_and_worker_for_all_items_then_one_return(self):
        self.run_service(False)
    def test_stop_between_items_does_not_move_next_or_return(self):
        self.run_service(True)
    def test_partial_outcomes_are_not_reported_as_a_successful_full_batch(self):
        self.run_service(False,True)
    def test_progress_writer_cannot_invalidate_materialization_between_snapshot_and_write(self):
        state=self.store.snapshot();frame=state['frames'][0]
        key=queue_box(self.store,state['revision'],frame['id'],[1000,600,1100,700])['result']['queued_id']
        service=AnnotationService(self.store,object(),self.root,self.root)
        attempted=threading.Event();finished=threading.Event();threads=[]
        def progress():
            attempted.set()
            self.store.change(None,'initialization_progress',{},lambda s:s.update(test_progress=1))
            finished.set()
        def competing(store,revision,queue_id):
            worker=threading.Thread(target=progress);worker.daemon=True;threads.append(worker);worker.start()
            self.assertTrue(attempted.wait(1))
            self.assertFalse(finished.wait(.05))
            return materialize(store,revision,queue_id)
        before=len(self.store.snapshot()['instruments'])
        with patch('annotation_service.materialize',side_effect=competing):
            queued,result=service._materialize_current(key)
        for worker in threads:worker.join(2)
        self.assertTrue(finished.is_set());self.assertEqual(queued['id'],key)
        after=self.store.snapshot();self.assertEqual(len(after['instruments']),before+1)
        entry=next(q for q in after['annotation_queue'] if q['id']==key)
        self.assertEqual(entry['instrument_id'],result['instrument_id'])
        self.assertEqual(entry['state'],'commissioning')
    def run_service(self,cancel_first,fail_one=False):
        state,rows=self.queue_state()
        self.store.change(state['revision'],'queued_fixture',{},lambda s:s.update(annotation_queue=rows))
        service=AnnotationService(self.store,object(),self.root,self.root)
        events=[]
        @contextmanager
        def lease():
            events.append('lease_enter')
            try:yield
            finally:events.append('lease_exit')
        class IO:
            hard_stop_failed=False
            image_worker_metrics={'process_starts':1}
            motion_metrics={}
            @contextmanager
            def vision_session(inner,cancel):
                events.append('worker_enter')
                try:yield
                finally:events.append('worker_exit')
            def stop(inner):events.append('stop')
            def halt(inner):events.append('halt')
        io=IO()
        def item(key,shared,batch):
            self.assertIs(shared,io);events.append(key)
            service.outcome=dict(status='uncertain' if fail_one else 'completed')
            if cancel_first:service.cancel.set()
        service._run_item=item
        module=types.ModuleType('capture_review_views');module.motion_lease=lease;module.check_other_services=lambda:None
        scan=types.SimpleNamespace(preflight=lambda:dict(anchor=self.anchor))
        def returned(*args):events.append('return');return dict(restored_pose=self.anchor)
        with patch.dict('sys.modules',{'capture_review_views':module}),patch('annotation_service.ISAPIScanIO',return_value=scan),patch('annotation_service.ClassifiedAnnotationIO',return_value=io),patch('annotation_batch.return_batch',side_effect=returned):
            service._run(rows[0]['id'])
        self.assertEqual(events.count('lease_enter'),1)
        self.assertEqual(events.count('worker_enter'),1)
        self.assertEqual(events.count('return'),0 if cancel_first else 1)
        self.assertEqual(len([e for e in events if e.startswith('q')]),1 if cancel_first else len(rows))
        self.assertLess(events.index('halt' if cancel_first else 'stop'),events.index('lease_exit'))
        if cancel_first:self.assertTrue(self.store.snapshot()['annotation_paused'])
        else:self.assertEqual(service.batch['status'],'completed_with_uncertain' if fail_one else 'completed')


if __name__=='__main__':unittest.main()
