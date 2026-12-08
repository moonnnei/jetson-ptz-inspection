import copy,csv,hashlib,io,json,threading,unittest,zipfile
from urllib.request import build_opener,ProxyHandler
from urllib.error import HTTPError
from result_export import export_results,reading
from server import Server
from test_console import RegistryFixture,png

class ExportFixture(RegistryFixture):
    def setUp(self):
        super().setUp();self.review(0,'confirm');self.review(1,'confirm')
        state=self.state();self.scene=state['maps'][0]['id'];self.ids=[a['id'] for a in state['instruments']]
        self.full=state['frames'][0]['image'];self.crop=self.put(png(60,40));self.face=self.put(png(30,25))
        self.previous=dict(id='r1',map_id=self.scene,mode='software_preset_capture',status='completed',
            started_at='2026-10-29T01:00:00Z',route=self.ids,results=[self.result(self.ids[0],1),self.result(self.ids[1],0)])
        self.current=dict(id='r2',map_id=self.scene,mode='software_preset_capture',status='running',
            started_at='2026-10-29T02:00:00Z',route=list(reversed(self.ids)),results=[self.result(self.ids[0],5)])
        self.store.change(None,'fixture',{},lambda s:s['jobs'].extend([self.previous,self.current]))
    def put(self,raw):
        name=hashlib.sha256(raw).hexdigest()+'.png';(self.store.images/name).write_bytes(raw);return name
    def result(self,key,value):
        return dict(instrument_id=key,status='captured',image=self.full,image_sha256=self.full.split('.')[0],
            crop_image=self.crop,crop_sha256=self.crop.split('.')[0],crop_source_sha256=self.full.split('.')[0],
            capture_id=key+'-capture',captured_at='2026-10-29T01:01:00Z',reading=value,reading_status='accepted',
            reading_detail=dict(unit='A',face_image=self.face,face_sha256=self.face.split('.')[0],
                face_source_crop_sha256=self.crop.split('.')[0],face_pixels_resampled=False),quality=dict(accepted=True))
    def contents(self,job=None):
        archive=zipfile.ZipFile(io.BytesIO(export_results(self.store,self.scene,job)))
        return archive,json.loads(archive.read('manifest.json').decode('utf8'))

class ResultExportTests(ExportFixture):
    def test_current_pairs_zero_and_previous_with_original_photo_time(self):
        before=self.state();archive,m=self.contents();self.assertEqual(self.state(),before)
        a,b=m['entries'];self.assertEqual([a['source_kind'],b['source_kind']],['current','previous'])
        self.assertEqual(b['value'],0);self.assertEqual(b['source_job_id'],'r1')
        self.assertEqual(b['captured_at'],self.previous['results'][1]['captured_at'])
        self.assertEqual(a['image_kind'],'face_crop');self.assertEqual(archive.read(a['image_file']),png(30,25))
        rows=list(csv.reader(io.StringIO(archive.read('readings.csv').decode('utf-8-sig'))))
        self.assertEqual(rows[2][6],'0');self.assertFalse(m['camera_motion'])
    def test_manual_correction_requires_same_capture_and_hash(self):
        source=self.result(self.ids[0],5)
        source['reading_estimate']=dict(value=99,unit='A',crop_sha256=source['crop_sha256'])
        self.assertEqual(reading(source)[0],5,'accepted value must override an obsolete fallback')
        source['reading_status']='unreadable';self.assertEqual(reading(source)[0],99)
        source['reading_status']='pending';self.assertIsNone(reading(source)[0])
        def apply(s):
            r=s['jobs'][-1]['results'][0]
            r['reading_correction']=dict(value=0,unit='A',capture_id=r['capture_id'],crop_sha256=r['crop_sha256'])
        self.store.change(None,'fixture',{},apply)
        a=self.contents()[1]['entries'][0];self.assertEqual(a['value'],0);self.assertEqual(a['automatic_value'],5)
        self.assertTrue(a['manually_corrected'])
        self.store.change(None,'fixture',{},lambda s:s['jobs'][-1]['results'][0]['reading_correction'].update(capture_id='wrong'))
        self.assertEqual(self.contents()[1]['entries'][0]['value'],5)
    def test_export_power_factor_reports_corrected_and_original_directions(self):
        def apply(s):
            row=s['jobs'][-1]['results'][0]
            row['reading']=.9
            row['reading_detail'].update(unit='cos φ',phase_direction='leading')
            row['reading_correction']=dict(value=.91,unit='cos φ',phase_direction='lagging',
                capture_id=row['capture_id'],crop_sha256=row['crop_sha256'])
        self.store.change(None,'fixture',{},apply)
        archive,manifest=self.contents()
        item=manifest['entries'][0]
        self.assertEqual((item['value'],item['phase_direction'],item['automatic_phase_direction']),(.91,'滞后','超前'))
        csv_rows=list(csv.DictReader(io.StringIO(archive.read('readings.csv').decode('utf-8-sig'))))
        self.assertEqual((csv_rows[0]['功率因数方向'],csv_rows[0]['原功率因数方向']),('滞后','超前'))
    def test_history_does_not_fill_failed_capture_from_previous_round(self):
        self.store.change(None,'fixture',{},lambda s:s['jobs'][-1].update(status='completed_with_errors',results=[
            self.result(self.ids[0],5),dict(self.result(self.ids[1],999),status='failed')]))
        archive,m=self.contents('r2');self.assertEqual(m['images'],1)
        self.assertEqual(m['entries'][1]['image_file'],'');self.assertIsNone(m['entries'][1]['value'])
    def test_path_and_formula_injection_and_bad_image_hash(self):
        self.store.change(None,'fixture',{},lambda s:s['instruments'][0].update(name='=SUM(1,2)/危险\\文件'))
        archive,m=self.contents();self.assertTrue(all('..' not in k and '\\' not in k for k in archive.namelist()))
        row=list(csv.reader(io.StringIO(archive.read('readings.csv').decode('utf-8-sig'))))[1]
        self.assertTrue(row[1].startswith("'="))
        (self.store.images/self.face).write_bytes(b'changed')
        self.assertEqual(self.contents()[1]['entries'][0]['image_kind'],'context_crop')
    def test_archived_history_is_streamed_and_specific_round_can_be_exported(self):
        with self.store.connection() as db:
            db.execute('INSERT INTO job_history(job_id,payload) VALUES(?,?)',('r0',json.dumps(dict(self.previous,id='r0'))))
        self.assertEqual(self.contents('r0')[1]['images'],2)
        with self.assertRaises(ValueError):export_results(self.store,self.scene,'missing')
        with self.assertRaises(ValueError):export_results(self.store,'missing')
    def test_running_history_rejected_and_upcoming_uses_old_saved_results(self):
        with self.assertRaises(ValueError):self.contents('r2')
        self.store.change(None,'fixture',{},lambda s:s['schedule'].update(enabled=True,map_id=self.scene,batch_id='future'))
        self.assertEqual([r['source_kind'] for r in self.contents()[1]['entries']],['previous','previous'])

class ExportHTTPTests(ExportFixture):
    def test_readonly_route_and_query_validation(self):
        server=Server(('127.0.0.1',0),self.store);thread=threading.Thread(target=server.serve_forever);thread.daemon=True;thread.start()
        opener=build_opener(ProxyHandler({}));base='http://127.0.0.1:%s'%server.server_address[1]
        try:
            before=self.state()
            response=opener.open(base+'/api/results/export?map_id='+self.scene,timeout=4)
            self.assertEqual(response.headers['Content-Type'],'application/zip')
            self.assertIn('attachment',response.headers['Content-Disposition']);self.assertTrue(zipfile.is_zipfile(io.BytesIO(response.read())))
            self.assertEqual(self.state(),before)
            for query in ('','?map_id=','?map_id=x&map_id=y','?map_id=x&file=../../a','?map_id=x'):
                with self.assertRaises(HTTPError) as cm:opener.open(base+'/api/results/export'+query,timeout=4)
                self.assertEqual(cm.exception.code,400)
        finally:server.shutdown();server.server_close();thread.join(2)

if __name__=='__main__':unittest.main()
