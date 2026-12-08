"""Experimental readings retain photo identity and never own camera motion."""
import copy,hashlib,json,sys,threading,time
from urllib.error import HTTPError
from urllib.request import Request,build_opener,ProxyHandler
from test_console import RegistryFixture,FakeAdapter,png
from reading_store import ReadingRepository,digest,preset_binding
from reading_service import ReadingService
from scheduler import Scheduler
from server import Server
from store import Conflict,now

class ReadingFixture(RegistryFixture):
    def setUp(self):
        RegistryFixture.setUp(self);self.review(0,'confirm')
        self.asset=self.state()['instruments'][0]['id'];self.mid=self.state()['maps'][0]['id']
        self.sha=hashlib.sha256(png()).hexdigest();name=self.sha+'.png';(self.store.images/name).write_bytes(png())
        self.ref=dict(instrument_id=self.asset,status='captured',capture_id='reference',captured_at='2026-10-26T00:00:00+00:00',
            image=name,image_sha256=self.sha,crop_image=name,crop_sha256=self.sha,crop_source_sha256=self.sha,quality=dict(accepted=True))
        self.target=dict(self.ref,capture_id='evaluation',captured_at='2026-10-26T00:01:00+00:00')
        def setup(s):
            s['maps'][0]['motion_verified']=True
            s['instruments'][0].update(pose_status='verified',visit_pose=dict(pan=200,tilt=5,zoom=1))
            s['jobs']=[dict(id=key,map_id=self.mid,mode='software_preset_capture',status='completed',
                started_at=r['captured_at'],route=[self.asset],results=[copy.deepcopy(r)]) for key,r in [('ref',self.ref),('eval',self.target)]]
        self.store.change(None,'fixture',{},setup);self.repo=ReadingRepository(self.store)
    def profile(self,**overrides):
        args=dict(range_min=0,range_max=50,unit='A',zero_confirmed=True);args.update(overrides)
        return self.repo.configure_profile(self.state()['revision'],self.asset,'ref','reference',**args)['result']
    def queue(self):
        self.repo.configure(self.state()['revision'],True);self.repo.enqueue('eval','evaluation',manual=True);return self.repo.next()
    def answer(self,task,**overrides):
        result=dict(status='accepted',value=0,unit='A',reason='ok',crop_sha256=self.sha,profile_sha256=task['profile']['sha256'])
        result.update(overrides);return result
    def row(self):return self.state()['jobs'][1]['results'][0]

class ReadingRepositoryTests(ReadingFixture):
    def test_default_disabled_profile_preserves_capture_pose(self):
        self.assertIsNone(self.repo.enqueue('eval','evaluation',manual=True));before=preset_binding(self.state()['instruments'][0])
        profile=self.profile();self.assertEqual(before,preset_binding(self.state()['instruments'][0]))
        checked=dict(profile);sha=checked.pop('sha256');self.assertEqual(digest(checked),sha);self.assertFalse(profile['accuracy_validated'])
    def test_profile_requires_native_success_and_matching_reference_identity(self):
        for change in (dict(crop_source_sha256='f'*64),dict(status='uncertain'),dict(crop_image='../../file.png')):
            self.store.change(None,'bad_fixture',{},lambda s:s['jobs'][0]['results'][0].update(change))
            with self.assertRaises(ValueError):self.profile()
            self.store.change(None,'restore_fixture',{},lambda s:s['jobs'][0].update(results=[copy.deepcopy(self.ref)]))
        with self.assertRaises(ValueError):self.repo.configure_profile(self.state()['revision'],self.asset,'eval','reference',0,50,'A',True)
    def test_only_linear_finite_explicit_scale_is_accepted(self):
        for args in (dict(range_min=10),dict(range_max=float('inf')),dict(range_max=-1),dict(range_min=None),dict(unit='x'*13)):
            with self.assertRaises(ValueError):self.profile(**args)
        p=self.profile(range_min=None,range_max=None,unit=None,zero_confirmed=False);self.assertIsNone(p['range_max'])
    def test_reference_image_and_older_history_are_not_validation(self):
        self.profile();self.repo.configure(self.state()['revision'],True)
        self.assertIsNone(self.repo.enqueue('ref','reference',manual=True))
        self.assertIsNone(self.repo.enqueue('eval','evaluation'))
        self.assertIsNotNone(self.repo.enqueue('eval','evaluation',manual=True))
        self.assertIsNone(self.repo.enqueue('eval','evaluation',manual=True))
    def test_true_zero_and_unit_persist_in_recent_and_archived_same_photo(self):
        self.profile();task=self.queue();self.assertTrue(self.repo.finish(task,self.answer(task,reading_verified=True)))
        row=self.row();self.assertEqual(row['reading'],0);self.assertEqual(row['reading_status'],'accepted');self.assertFalse(row['reading_verified'])
        self.assertEqual(row['reading_detail']['capture_id'],'evaluation');self.assertEqual(row['reading_detail']['unit'],'A')
        archived=next(j for j in self.store.snapshot(True)['job_history'] if j['id']=='eval')['results'][0]
        self.assertEqual(archived,row)
    def test_nonfinite_wrong_binding_wrong_unit_and_out_of_range_are_no_number(self):
        self.profile()
        for change in (dict(value=float('nan')),dict(value=51),dict(value=True),dict(unit='V'),dict(profile_sha256='0'*64),dict(crop_sha256='0'*64)):
            # Each profile creates a distinct task fingerprint without falsifying captures.
            self.profile();task=self.queue();self.repo.finish(task,self.answer(task,**change))
            self.assertIsNone(self.row()['reading']);self.assertEqual(self.row()['reading_status'],'error')
    def test_no_number_without_zero_or_known_range(self):
        for args in (dict(zero_confirmed=False),dict(range_min=None,range_max=None,unit=None)):
            self.profile(**args);task=self.queue();self.repo.finish(task,self.answer(task));self.assertIsNone(self.row()['reading'])
    def test_late_result_cannot_attach_after_profile_or_preset_changes(self):
        self.profile();task=self.queue();self.profile(range_max=100)
        self.repo.finish(task,self.answer(task));self.assertEqual(self.row()['reading_status'],'cancelled')
        self.profile();task=self.queue();self.store.change(None,'move_preset',{},lambda s:s['instruments'][0]['visit_pose'].update(pan=210))
        self.repo.finish(task,self.answer(task));self.assertIsNone(self.row()['reading'])
    def test_superseded_task_cannot_overwrite_another_result(self):
        self.profile();task=self.queue();self.store.change(None,'supersede',{},lambda s:s['jobs'][1]['results'][0].update(reading_task_id='new-task',reading=42))
        self.assertFalse(self.repo.finish(task,self.answer(task)));self.assertEqual(self.row()['reading'],42)
    def test_finished_job_leaving_recent_window_still_receives_reading(self):
        self.profile();task=self.queue();self.store.change(None,'evict_recent',{},lambda s:s.update(jobs=s['jobs'][:1]))
        self.repo.finish(task,self.answer(task));archived=next(j for j in self.store.snapshot(True)['job_history'] if j['id']=='eval')
        self.assertEqual(archived['results'][0]['reading'],0)
    def test_interrupted_task_becomes_error_on_recovery(self):
        self.profile();self.queue();ReadingRepository(self.store).recover();self.assertEqual(self.row()['reading_status'],'error');self.assertIsNone(self.row()['reading'])
    def test_diagnostic_only_reachable_after_hash_checked_result_registration(self):
        self.profile();task=self.queue();raw=png(60,70);sha=hashlib.sha256(raw).hexdigest();name=sha+'.png';(self.store.images/name).write_bytes(raw)
        with self.assertRaises(ValueError):self.store.image_path(name)
        self.repo.finish(task,self.answer(task,diagnostic_image=name));self.assertEqual(self.store.image_path(name).read_bytes(),raw)
        self.profile();task=self.queue();self.repo.finish(task,self.answer(task,diagnostic_image='../../secret.png'))
        self.assertNotIn('diagnostic_image',self.row()['reading_detail'])

class ReadingServiceTests(ReadingFixture):
    def test_worker_crash_is_bounded_and_next_task_uses_new_process(self):
        self.profile();self.repo.configure(self.state()['revision'],True)
        self.repo.enqueue('eval','evaluation',manual=True)
        other=dict(self.target,capture_id='evaluation2',captured_at='2026-10-26T00:02:00+00:00')
        self.store.change(None,'another_photo',{},lambda s:s['jobs'].append(dict(id='eval2',map_id=self.mid,mode='software_preset_capture',status='completed',started_at=other['captured_at'],route=[self.asset],results=[other])))
        self.repo.enqueue('eval2','evaluation2',manual=True);calls=[]
        class Worker:
            def __init__(inner,command):calls.append('start')
            def request(inner,request,timeout,cancel):
                if calls.count('start')==1:raise RuntimeError('simulated_worker_crash')
                return dict(status='unreadable',value=None,reason='insufficient_detail')
            def close(inner):pass
        service=ReadingService(self.store,['fixture'],Worker)
        try:
            service.start();deadline=time.monotonic()+4
            while service.completed<2 and time.monotonic()<deadline:time.sleep(.02)
            self.assertEqual(service.completed,2);self.assertEqual(service.starts,2)
            self.assertEqual(self.row()['reading_status'],'error');self.assertFalse(service.status()['camera_motion'])
            self.assertEqual(self.state()['jobs'][-1]['results'][0]['reading_status'],'unreadable')
        finally:service.close()
    def test_optional_notification_failure_never_fails_camera_round(self):
        adapter=FakeAdapter()
        def fail(*args):raise RuntimeError('consumer failed')
        engine=Scheduler(self.store,adapter,on_result=fail);engine.run_once(self.state()['revision'],self.mid);engine.worker.join(3)
        self.assertFalse(engine.worker.is_alive());self.assertEqual(self.state()['jobs'][-1]['status'],'completed')
        self.assertEqual(len(adapter.visits),1)
    def test_http_off_by_default_token_checked_and_profiles_bound(self):
        service=ReadingService(self.store,['fixture']);server=Server(('127.0.0.1',0),self.store,readings=service)
        thread=threading.Thread(target=server.serve_forever);thread.daemon=True;thread.start()
        base='http://127.0.0.1:%d'%server.server_address[1];opener=build_opener(ProxyHandler({}))
        def get(path):
            with opener.open(base+path,timeout=3) as r:return json.loads(r.read().decode())
        def post(path,body,token=None):
            req=Request(base+path,json.dumps(body).encode(),{'Content-Type':'application/json','X-Control-Token':token or server.token,'Origin':base})
            with opener.open(req,timeout=3) as r:return json.loads(r.read().decode())
        try:
            state=get('/api/state');self.assertTrue(state['capabilities']['reading']);self.assertFalse(get('/api/reading/status')['enabled'])
            body=dict(revision=state['revision'],instrument_id=self.asset,job_id='ref',capture_id='reference',range_min=0,range_max=50,unit='A',zero_confirmed=True)
            with self.assertRaises(HTTPError) as e:post('/api/reading/profile',body,'wrong-token')
            self.assertEqual(e.exception.code,403);e.exception.close();answer=post('/api/reading/profile',body)
            self.assertTrue(answer['result']['zero_confirmed']);self.assertIsNone(get('/api/state')['jobs'][0]['results'][0].get('reading'))
            with self.assertRaises(HTTPError) as e:post('/api/reading/run',dict(revision=answer['revision'],job_id='eval'))
            self.assertEqual(e.exception.code,400);e.exception.close()
        finally:server.shutdown();server.server_close();thread.join(2);service.close()

if __name__=='__main__':
    import unittest
    unittest.main()
