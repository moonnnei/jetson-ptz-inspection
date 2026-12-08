"""Corrections are per photograph; async inference cannot overwrite them."""
import math
from test_meter_reading import ReadingFixture
from store import Conflict
import json,threading
from urllib.request import build_opener,ProxyHandler,Request
from server import Server


class CorrectionTests(ReadingFixture):
    def test_policy_upgrade_does_not_replay_history_without_manual_request(self):
        self.profile();task=self.queue();self.repo.finish(task,self.answer(task,status='unreadable',value=None))
        self.store.change(None,'fixture',{},lambda s:s['reading_config'].update(enabled_at='2026-10-25T00:00:00+00:00'))
        with self.store.connection() as db:db.execute('UPDATE reading_tasks SET fingerprint=? WHERE id=?',('legacy-fingerprint',task['id']))
        self.assertIsNone(self.repo.enqueue('eval','evaluation'))
        self.assertIsNotNone(self.repo.enqueue('eval','evaluation',manual=True))

    def test_http_correction_updates_the_selected_capture(self):
        server=Server(('127.0.0.1',0),self.store);thread=threading.Thread(target=server.serve_forever);thread.daemon=True;thread.start()
        try:
            base='http://127.0.0.1:%d'%server.server_address[1]
            body=dict(revision=self.state()['revision'],job_id='eval',capture_id='evaluation',value=0,unit='A')
            req=Request(base+'/api/reading/correct',data=json.dumps(body).encode(),headers={'Content-Type':'application/json','X-Control-Token':server.token,'Origin':base})
            with build_opener(ProxyHandler({})).open(req,timeout=3) as response:answer=json.loads(response.read().decode())
            self.assertEqual(answer['result']['value'],0);self.assertEqual(self.row()['reading_correction']['value'],0)
        finally:server.readings.close();server.shutdown();server.server_close();thread.join(2)

    def test_manual_zero_and_reset_preserve_automatic_value_and_history(self):
        self.profile();task=self.queue()
        self.repo.correct(self.state()['revision'],'eval','evaluation',0,'A')
        self.repo.finish(task,self.answer(task,value=5))
        row=self.row();self.assertEqual(row['reading'],5);self.assertEqual(row['reading_correction']['value'],0)
        history=next(j for j in self.store.snapshot(True)['job_history'] if j['id']=='eval')['results'][0]
        self.assertEqual(history['reading_correction'],row['reading_correction'])
        self.repo.correct(self.state()['revision'],'eval','evaluation',reset=True)
        self.assertIsNone(self.row()['reading_correction']);self.assertEqual(self.row()['reading'],5)
        self.assertTrue(any(x['action']=='reading_corrected' for x in self.state()['audit']))

    def test_correction_does_not_require_a_reading_profile_and_supports_archived_photo(self):
        self.store.change(None,'evict',{},lambda s:s.update(jobs=s['jobs'][:1]))
        self.repo.correct(self.state()['revision'],'eval','evaluation',12.5,'V')
        row=next(j for j in self.store.snapshot(True)['job_history'] if j['id']=='eval')['results'][0]
        self.assertEqual(row['reading_correction']['value'],12.5)
        self.assertNotIn('reading_profile',self.state()['instruments'][0])

    def test_invalid_value_capture_and_stale_revision_rejected(self):
        for invalid in (float('nan'),float('inf'),True,'0'):
            with self.assertRaises(ValueError):self.repo.correct(self.state()['revision'],'eval','evaluation',invalid,'A')
        with self.assertRaises(ValueError):self.repo.correct(self.state()['revision'],'eval','wrong-capture',0,'A')
        with self.assertRaises(Conflict):self.repo.correct(-1,'eval','evaluation',0,'A')

    def test_estimate_is_persisted_as_a_number_with_source_metadata(self):
        self.profile();task=self.queue()
        self.repo.finish(task,self.answer(task,status='estimated',value=2,precision_step=1,
            degradation=dict(method='reference_relative_pointer_axis'),original_result=dict(status='unreadable')))
        row=self.row();self.assertEqual(row['reading_status'],'estimated');self.assertEqual(row['reading'],2)
        self.assertFalse(row['reading_verified']);self.assertEqual(row['reading_detail']['original_result']['status'],'unreadable')

    def test_historical_sidecar_retains_original_failed_task_and_capture(self):
        self.profile();task=self.queue();self.repo.finish(task,self.answer(task,status='unreadable',value=None,reason='pivot_invalid'))
        answer=self.answer(task,status='estimated',value=0,degradation=dict(method='reference_relative_pointer_axis'))
        self.repo.attach_historical_estimate(self.state()['revision'],task['id'],answer)
        row=self.row();self.assertEqual(row['reading_status'],'unreadable');self.assertIsNone(row['reading'])
        self.assertEqual(row['reading_estimate']['value'],0);self.assertEqual(row['reading_detail']['reason'],'pivot_invalid')
        self.repo.correct(self.state()['revision'],'eval','evaluation',1,'A')
        self.assertEqual(self.row()['reading_correction']['value'],1)

    def test_estimate_without_provenance_or_wrong_unit_is_rejected(self):
        self.profile();task=self.queue();self.repo.finish(task,self.answer(task,status='estimated',value=0))
        self.assertEqual(self.row()['reading_status'],'error')
