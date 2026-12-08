"""Destructive metadata changes: rollback, isolation, archival and HTTP guards."""
import copy,json,sqlite3,threading
from urllib.error import HTTPError
from scene_deletion import plan_delete,delete,read_archive
from store import Store,Conflict
from test_console import RegistryFixture
import test_console as fixtures


class SceneDeletionTests(RegistryFixture):
    def plan(self):
        s=self.state();return plan_delete(self.store,s['revision'],s['maps'][0]['id'])

    def erase(self,p):return delete(self.store,p['revision'],p['map_id'],p['map_id'],p['fingerprint'])

    def archives(self):
        with self.store.connection() as db:return db.execute('SELECT count(*) FROM deleted_scenes').fetchone()[0]

    def second_scene(self):
        self.store.import_manifest(dict(title='keep',frames=[dict(path=str(self.source))]))
        return self.state()['maps'][-1]['id']

    def test_preview_is_readonly_and_deduplicates_recent_history_count(self):
        mid=self.state()['maps'][0]['id']
        self.store.change(None,'fixture',{},lambda s:s['jobs'].append(dict(id='old',map_id=mid,status='completed',results=[])))
        before=self.state();p=self.plan()
        self.assertEqual(p['counts']['unique_jobs'],1)
        self.assertEqual(p['counts']['archived_jobs'],1)
        self.assertEqual(before,self.state());self.assertEqual(self.archives(),0)

    def test_delete_isolated_scene_preserves_shared_image_next_id_and_audit(self):
        self.review(0,'confirm');keep=self.second_scene();s=self.state();mid=s['maps'][0]['id']
        others={k:copy.deepcopy([x for x in s[k] if x.get('map_id',x.get('id'))==keep]) for k in ('maps','frames','candidates','instruments')}
        image=s['frames'][-1]['image'];p=self.plan();answer=self.erase(p);after=self.state()
        for k,rows in others.items():self.assertEqual([x for x in after[k] if x.get('map_id',x.get('id'))==keep],rows)
        self.assertEqual(len(after['maps']),1);self.assertEqual(after['next_instrument'],s['next_instrument'])
        self.assertTrue(self.store.image_path(image).exists());self.assertEqual(after['audit'][0]['action'],'scene_deleted')
        archive=read_archive(self.store,answer['result']['archive_id'])
        self.assertEqual(archive['data']['maps'][0]['id'],mid);self.assertEqual(len(archive['data']['instruments']),1)
        self.assertTrue(archive['images_retained']);self.assertEqual(answer['result']['images_deleted'],0)

    def test_selected_initialization_queue_and_schedule_are_archived_not_other_history(self):
        mid=self.state()['maps'][0]['id'];keep=self.second_scene()
        def seed(s):
            s.update(annotation_paused=True,initialization=dict(id='init',map_id=mid,status='completed'),
                initialization_history=[dict(id='oldinit',map_id=mid,status='completed'),dict(id='keepinit',map_id=keep,status='completed')],
                annotation_queue=[dict(id='q1',map_id=mid,state='queued'),dict(id='q2',map_id=keep,state='uncertain')])
            s['schedule'].update(map_id=mid)
            s['jobs'].extend([dict(id='old',map_id=mid,status='completed',results=[]),dict(id='keepjob',map_id=keep,status='completed',results=[])])
        self.store.change(None,'seed',{},seed)
        p=self.plan();self.assertTrue(p['schedule_binding_cleared']);result=self.erase(p);s=self.state()
        self.assertIsNone(s['initialization']);self.assertIsNone(s['schedule']['map_id']);self.assertFalse(s['schedule']['enabled'])
        self.assertEqual([q['id'] for q in s['annotation_queue']],['q2']);self.assertEqual([q['id'] for q in s['initialization_history']],['keepinit'])
        self.assertEqual([j['id'] for j in self.store.snapshot(True)['job_history']],['keepjob'])
        self.assertEqual(len(read_archive(self.store,result['result']['archive_id'])['data']['job_history']),1)

    def test_stale_preview_wrong_target_and_fingerprint_leave_everything_unchanged(self):
        p=self.plan();before=self.state()
        for confirm,finger,exc in [('different',p['fingerprint'],ValueError),(p['map_id'],'bad',Conflict)]:
            with self.assertRaises(exc):delete(self.store,p['revision'],p['map_id'],confirm,finger)
        self.assertEqual(before,self.state());self.assertEqual(self.archives(),0)
        self.review(0,'reject');before=self.state()
        with self.assertRaises(Conflict):self.erase(p)
        self.assertEqual(before,self.state());self.assertEqual(self.archives(),0)

    def test_active_work_rejected_before_preview(self):
        initial=copy.deepcopy(self.state());mid=initial['maps'][0]['id']
        for changes in (dict(schedule=dict(initial['schedule'],enabled=True)),
                dict(jobs=[dict(id='job',map_id=mid,status='running')]),
                dict(initialization=dict(id='init',map_id=mid,status='scanning')),
                dict(annotation_queue=[dict(id='q',map_id=mid,state='commissioning')])):
            self.store.change(None,'active',{},lambda s:s.update(changes));before=self.state()
            with self.assertRaises(Conflict):self.plan()
            self.assertEqual(before,self.state())
            self.store.change(None,'reset',{},lambda s:s.update({k:v for k,v in initial.items() if k not in ('revision','audit','job_history_count')}))

    def test_cross_scene_reference_aborts_without_archive(self):
        removed=self.state()['candidates'][0]['id'];keep=self.second_scene()
        self.store.change(None,'cross',{},lambda s:s['maps'][-1].update(external_reference=removed))
        before=self.state();p=self.plan()
        with self.assertRaises(ValueError):self.erase(p)
        self.assertEqual(before,self.state());self.assertEqual(self.archives(),0)

    def test_audit_write_failure_rolls_back_archive_and_registry(self):
        p=self.plan();before=self.state()
        with self.store.connection() as db:db.execute("CREATE TRIGGER reject_delete_audit BEFORE INSERT ON audit WHEN NEW.action='scene_deleted' BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.erase(p)
        self.assertEqual(before,self.state());self.assertEqual(self.archives(),0)

    def test_delete_frees_twenty_scene_capacity_and_archive_survives_restart(self):
        for i in range(19):self.second_scene()
        with self.assertRaises(ValueError):self.second_scene()
        result=self.erase(self.plan());self.store=Store(self.store.root)
        self.assertEqual(read_archive(self.store,result['result']['archive_id'])['map_id'],result['result']['map_id'])
        self.second_scene();self.assertEqual(len(self.state()['maps']),20)

    def test_concurrent_delete_only_one_commits(self):
        p=self.plan();results=[]
        def run():
            try:self.erase(p);results.append('ok')
            except Conflict:results.append('conflict')
        threads=[threading.Thread(target=run) for unused in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(3)
        self.assertEqual(sorted(results),['conflict','ok']);self.assertEqual(self.archives(),1)


class SceneDeletionHTTPTests(RegistryFixture):
    setUp=fixtures.HTTPTests.setUp
    tearDown=fixtures.HTTPTests.tearDown
    post=fixtures.HTTPTests.post

    def body(self):return dict(revision=self.state()['revision'],map_id=self.state()['maps'][0]['id'])

    def test_preview_requires_token_and_delete_requires_bound_confirmation(self):
        before=self.state();body=self.body()
        with self.assertRaises(HTTPError) as err:self.post('/api/maps/delete-preview',body,token=False)
        self.assertEqual(err.exception.code,403);err.exception.close()
        with self.post('/api/maps/delete-preview',body) as r:p=json.loads(r.read().decode())
        self.assertEqual(before,self.state())
        with self.assertRaises(HTTPError) as err:self.post('/api/maps/delete',dict(body,confirm_map_id='wrong',fingerprint=p['fingerprint']))
        self.assertEqual(err.exception.code,400);err.exception.close()
        with self.post('/api/maps/delete',dict(body,confirm_map_id=p['map_id'],fingerprint=p['fingerprint'])) as r:answer=json.loads(r.read().decode())
        with self.opener.open(self.base+'/api/maps/deleted/'+answer['result']['archive_id']) as r:
            self.assertIn('attachment',r.headers['Content-Disposition']);archive=json.loads(r.read().decode())
        self.assertEqual(archive['map_id'],body['map_id']);self.assertEqual(self.state()['maps'],[])

    def test_manual_motion_and_automatic_runtime_block_deletion(self):
        original=self.server.manual.active
        self.server.manual.active=lambda:True
        with self.assertRaises(HTTPError) as err:self.post('/api/maps/delete-preview',self.body())
        self.assertEqual(err.exception.code,409);err.exception.close();self.server.manual.active=original
        self.server.engine.stop_error='STOP unconfirmed'
        with self.assertRaises(HTTPError) as err:self.post('/api/maps/delete-preview',self.body())
        self.assertEqual(err.exception.code,409);err.exception.close()

    def test_js_and_dialog_are_served_without_inline_handlers(self):
        with self.opener.open(self.base+'/scene_delete.js') as r:self.assertIn(b'delete-preview',r.read())
        with self.opener.open(self.base+'/') as r:page=r.read()
        self.assertIn(b'scene-delete-dialog',page);self.assertNotIn(b'onclick=',page)
