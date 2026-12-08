"""Bound reading profiles/tasks; standard library, no camera or image imports."""
import copy,hashlib,json,math,re
from store import Store,Conflict,identifier,now,boolean,text
from automatic_reading import AUTO_ENGINE,PHASE_DIRECTIONS,POWER_FACTOR_UNIT,request_profile,validate_result

ENGINE='classical_6l2_zero_v1'
GAUGE_ENGINE='gauge_profile_v2'
STATES=('accepted','estimated','unreadable','uncalibrated','error','not_run','cancelled')
READING_POLICY='image_best_effort_v1'

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('utf8')).hexdigest()
def settings(state):return state.get('reading_config',dict(enabled=False,enabled_at=None,timeout_seconds=12.))
def preset_binding(asset):
    return digest(dict(pose=asset.get('visit_pose'),image=(asset.get('commissioning') or {}).get('image_sha256')))
def crop_binding(result):
    image=result.get('image_sha256');crop=result.get('crop_sha256')
    if (result.get('status')!='captured' or not result.get('capture_id') or
        not isinstance(image,str) or not isinstance(crop,str) or len(image)!=64 or len(crop)!=64
        or result.get('crop_image')!=crop+'.jpg' and result.get('crop_image')!=crop+'.png'
        or result.get('crop_source_sha256')!=image or (result.get('quality') or {}).get('accepted') is False):
        raise ValueError('a successful fresh native crop is required')
    return {k:result[k] for k in ('capture_id','captured_at','image_sha256','crop_image','crop_sha256')}

class ReadingRepository:
    def __init__(self,store):
        self.store=store
        with store.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS reading_tasks (id TEXT PRIMARY KEY,fingerprint TEXT UNIQUE NOT NULL,'
                       'status TEXT NOT NULL,map_id TEXT NOT NULL,job_id TEXT NOT NULL,payload TEXT NOT NULL)')
    def configure(self,revision,enabled,engine=None):
        enabled=boolean(enabled)
        if engine not in (None,ENGINE,AUTO_ENGINE):raise ValueError('unsupported reading engine')
        def apply(s):
            old=settings(s)
            chosen=engine or old.get('engine',ENGINE)
            retain=old.get('enabled') and enabled and old.get('engine',ENGINE)==chosen
            s['reading_config']=dict(enabled=enabled,enabled_at=old.get('enabled_at') if retain else now(),timeout_seconds=90. if chosen==AUTO_ENGINE else 12.,engine=chosen)
            return s['reading_config']
        return self.store.change(revision,'reading_configure',dict(enabled=enabled),apply)

    def correct(self,revision,job_id,capture_id,value=None,unit=None,reset=False,phase_direction=None):
        reset=boolean(reset)
        if not reset:
            if type(value) not in (int,float) or not math.isfinite(value) or abs(value)>1e12:
                raise ValueError('请输入有限数值')
            unit=text(unit,12)
            if unit.replace(' ','').lower() in ('cosφ','cosϕ'):
                unit=POWER_FACTOR_UNIT
                if (phase_direction not in PHASE_DIRECTIONS or not 0<=value<=1 or
                        (value==1)!=(phase_direction=='unity')):
                    raise ValueError('请核对功率因数和超前、滞后或 1.0 的状态')
            elif phase_direction is not None:
                raise ValueError('相位方向仅适用于功率因数')
        with self.store.lock,self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE');current,payload=db.execute('SELECT revision,payload FROM registry WHERE id=1').fetchone()
            if type(revision) is not int or revision!=current:raise Conflict('数据已更新，请重试')
            state=json.loads(payload);job=self.job(state,db,job_id)
            if not job or job['status']=='running':raise ValueError('请选择已结束的采集记录')
            row=next((r for r in job['results'] if r.get('capture_id')==capture_id),None)
            binding=crop_binding(row or {})
            if not reset and (row.get('reading_detail') or {}).get('gauge_kind')=='power_factor' and unit!=POWER_FACTOR_UNIT:
                raise ValueError('功率因数使用 cos φ')
            correction=dict(source='manual',value=None if reset else value,unit=None if reset else unit,
                action='reset' if reset else 'set',recorded_at=now(),capture_id=capture_id,
                crop_sha256=binding['crop_sha256'],previous=copy.deepcopy(row.get('reading_correction')),
                automatic_value=row.get('reading'),automatic_status=row.get('reading_status'))
            if not reset and phase_direction is not None:
                correction['phase_direction']=phase_direction
            # The audit trail stores old values; the display override stays small.
            row['reading_correction']=None if reset else {k:v for k,v in correction.items() if k!='previous'}
            self.save(db,state,current,job,'reading_corrected',dict(job_id=job_id,**correction))
            return dict(revision=current+1,result=row['reading_correction'])

    def attach_historical_estimate(self,revision,task_id,result):
        """Add a sidecar estimate to a failed capture, retaining original task/output."""
        if result.get('status')!='estimated' or not (result.get('degradation') or {}).get('method'):
            raise ValueError('an image-evidenced estimate is required')
        with self.store.lock,self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE');current,payload=db.execute('SELECT revision,payload FROM registry WHERE id=1').fetchone()
            if revision!=current:raise Conflict('registry changed')
            saved=db.execute('SELECT payload FROM reading_tasks WHERE id=?',(task_id,)).fetchone()
            if not saved:raise ValueError('original task is required')
            task=json.loads(saved[0]);profile=task['profile'];target=task['target'];state=json.loads(payload)
            if task['status']!='unreadable':raise ValueError('only failed completed readings may receive a sidecar')
            job=self.job(state,db,task['job_id'])
            row=next((r for r in job['results'] if r.get('capture_id')==target['capture_id']),None) if job else None
            if not row or row.get('reading_task_id')!=task_id or row.get('reading_status')!='unreadable':raise Conflict('original capture superseded')
            if crop_binding(row)!=target:raise ValueError('capture binding changed')
            value=result.get('value')
            if (type(value) not in (int,float) or not math.isfinite(value) or
                not profile['range_min']<=value<=profile['range_max'] or result.get('unit')!=profile['unit'] or
                result.get('profile_sha256')!=profile['sha256'] or result.get('crop_sha256')!=target['crop_sha256']):
                raise ValueError('estimate binding or value invalid')
            sidecar=copy.deepcopy(result);sidecar.update(source_task_id=task_id,read_at=now(),reading_verified=False)
            row['reading_estimate']=sidecar
            self.save(db,state,current,job,'historical_reading_estimated',dict(task_id=task_id,value=value,unit=profile['unit']))
            return dict(revision=current+1,result=sidecar)
    def configure_profile(self,revision,instrument_id,job_id,capture_id,range_min,range_max,unit,zero_confirmed,enabled=True,range_source='operator',gauge_profile=None):
        zero_confirmed,enabled=boolean(zero_confirmed),boolean(enabled)
        if gauge_profile is not None:
            gauge_profile=copy.deepcopy(gauge_profile)
            if not isinstance(gauge_profile,dict) or gauge_profile.get('schema')!='gauge-profile/2':raise ValueError('invalid gauge profile schema')
            checked=dict(gauge_profile);expected=checked.pop('sha256',None)
            if digest(checked)!=expected:raise ValueError('gauge profile hash mismatch')
            scale=gauge_profile.get('scale',{});display=gauge_profile.get('display',{})
            factor=(display.get('multiplier') or {}).get('factor',1.)
            if type(factor) not in (int,float) or not math.isfinite(factor) or factor<=0:raise ValueError('invalid gauge multiplier')
            if scale.get('range_min') is None or scale.get('range_max') is None:raise ValueError('gauge range required')
            if (range_min,range_max,unit)!=(scale['range_min']*factor,scale['range_max']*factor,display.get('unit')):raise ValueError('gauge metadata mismatch')
        if range_source not in ('operator','printed_scale_visual','unknown'):raise ValueError('unknown range source')
        if range_min is None or range_max is None:
            if range_min is not None or range_max is not None or unit is not None:raise ValueError('supply both range endpoints and unit')
        else:
            if any(type(v) not in (int,float) or not math.isfinite(v) for v in (range_min,range_max)) or (gauge_profile is None and range_min!=0) or not range_min<range_max<=1e9:
                raise ValueError('this reader supports a finite linear scale starting at zero')
            unit=text(unit,12)
        with self.store.lock:
            state=self.store.snapshot(include_history=True)
            if state['revision']!=revision:raise Conflict('reading profile changed; refresh')
            asset=Store.find(state,'instruments',instrument_id);Store.editable(state,asset['map_id'])
            if not asset['enabled'] or asset['pose_status']!='verified':raise ValueError('a verified enabled instrument is required')
            job=next((j for j in state['jobs']+state.get('job_history',[]) if j['id']==job_id),None)
            if not job or job['map_id']!=asset['map_id'] or job['status']=='running':raise ValueError('choose a completed capture of this scene')
            result=next((r for r in job['results'] if r['instrument_id']==instrument_id and r.get('capture_id')==capture_id),None)
            ref=crop_binding(result or {})
            path=self.store.image_path(ref['crop_image'])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=ref['crop_sha256']:raise ValueError('reference crop hash differs')
            if gauge_profile is not None and (gauge_profile.get('source') or {}).get('image_sha256')!=ref['crop_sha256']:
                raise ValueError('gauge reference must be the selected capture')
            profile=dict(schema_version=1,id=identifier('reading-profile'),engine=GAUGE_ENGINE if gauge_profile is not None else ENGINE,
                map_id=asset['map_id'],instrument_id=instrument_id,enabled=enabled,
                range_min=range_min,range_max=range_max,unit=unit,range_source=range_source,
                zero_confirmed=zero_confirmed,reference=dict(ref,job_id=job_id),
                preset_binding=preset_binding(asset),created_at=now(),accuracy_validated=False)
            if gauge_profile is not None:profile['gauge_profile']=gauge_profile
            profile['sha256']=digest(profile)
            def apply(s):Store.find(s,'instruments',instrument_id)['reading_profile']=profile;return profile
            return self.store.change(revision,'reading_profile_configured',dict(instrument_id=instrument_id,zero_confirmed=zero_confirmed),apply)
    @staticmethod
    def job(state,db,key):
        current=next((j for j in state['jobs'] if j['id']==key),None)
        if current:return current
        row=db.execute('SELECT payload FROM job_history WHERE job_id=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None
    @staticmethod
    def save(db,state,revision,job,action,detail):
        # A completed history row must receive the same asynchronous result.
        db.execute('UPDATE job_history SET payload=? WHERE job_id=?',(json.dumps(job,ensure_ascii=False,allow_nan=False),job['id']))
        revision+=1
        db.execute('UPDATE registry SET revision=?,payload=? WHERE id=1',(revision,json.dumps(state,ensure_ascii=False,allow_nan=False)))
        db.execute('INSERT INTO audit(timestamp,revision,action,detail) VALUES(?,?,?,?)',(now(),revision,action,json.dumps(detail)))
    def enqueue(self,job_id,capture_id,manual=False):
        with self.store.lock,self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE');revision,payload=db.execute('SELECT revision,payload FROM registry WHERE id=1').fetchone();state=json.loads(payload)
            config=settings(state)
            if not config['enabled']:return None
            job=self.job(state,db,job_id)
            if not job or job.get('mode')!='software_preset_capture':return None
            result=next((r for r in job['results'] if r.get('capture_id')==capture_id),None)
            if not result:return None
            target=crop_binding(result)
            # A policy upgrade must not replay all old photos during startup.
            # Explicit user retries may create one task under the new policy.
            if not manual and result.get('reading_task_id'):return None
            if not manual and target['captured_at']<config['enabled_at']:return None
            asset=next((a for a in state['instruments'] if a['id']==result['instrument_id'] and a['map_id']==job['map_id']),None)
            profile=copy.deepcopy((asset or {}).get('reading_profile'))
            automatic=config.get('engine')==AUTO_ENGINE
            if automatic and asset:profile=request_profile(asset,target,preset_binding(asset),digest)
            if not asset or not asset['enabled'] or not profile or not profile['enabled']:return None
            scene=Store.find(state,'maps',job['map_id'])
            if scene['status']=='invalidated':return None
            if not automatic and target['capture_id']==profile['reference']['capture_id']:return None
            if not automatic and target['captured_at']<profile['reference']['captured_at']:return None
            task=dict(id=identifier('reading'),engine=profile.get('engine',ENGINE),map_id=job['map_id'],job_id=job_id,
                instrument_id=asset['id'],profile=profile,target=target,status='queued',queued_at=now())
            task['fingerprint']=digest(dict(engine=task['engine'],job_id=job_id,target=target,profile_sha256=profile['sha256'],policy=READING_POLICY))
            if db.execute('SELECT id FROM reading_tasks WHERE fingerprint=?',(task['fingerprint'],)).fetchone():return None
            if db.execute("SELECT COUNT(*) FROM reading_tasks WHERE status IN ('queued','running')").fetchone()[0]>=64:return None
            db.execute('INSERT INTO reading_tasks VALUES(?,?,?,?,?,?)',(task['id'],task['fingerprint'],'queued',task['map_id'],job_id,json.dumps(task,ensure_ascii=False)))
            result.update(reading=None,reading_verified=False,reading_status='pending',reading_task_id=task['id'],
                reading_detail=dict(status='pending',reason='queued',task_id=task['id'],crop_sha256=target['crop_sha256'],profile_sha256=profile['sha256']))
            self.save(db,state,revision,job,'reading_queued',dict(task_id=task['id'],job_id=job_id,instrument_id=asset['id']))
            return task['id']
    def next(self):
        with self.store.lock,self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT id,payload FROM reading_tasks WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
            if not row:return None
            task=json.loads(row[1]);task.update(status='running',started_at=now())
            db.execute('UPDATE reading_tasks SET status=?,payload=? WHERE id=?',('running',json.dumps(task),row[0]));return task
    def finish(self,task,result):
        result=copy.deepcopy(result);status=result.get('status')
        if status not in STATES:result=dict(status='error',value=None,reason='invalid_worker_status')
        if result['status'] in ('accepted','estimated'):
            v=result.get('value');p=task['profile']
            if p.get('engine')==AUTO_ENGINE:
                if not validate_result(task,result,digest):result=dict(status='error',value=None,reason='invalid_automatic_reading_evidence')
            elif (type(v) not in (int,float) or not math.isfinite(v) or p['range_min'] is None or
                not p['range_min']<=v<=p['range_max'] or (p.get('engine')!=GAUGE_ENGINE and not p['zero_confirmed']) or
                result.get('crop_sha256')!=task['target']['crop_sha256'] or result.get('profile_sha256')!=p['sha256'] or result.get('unit')!=p['unit']):
                result=dict(status='error',value=None,reason='invalid_worker_binding_or_value')
            if result['status']=='estimated' and not (result.get('degradation') or {}).get('method'):
                result=dict(status='error',value=None,reason='missing_estimation_provenance')
        if result['status'] not in ('accepted','estimated'):result['value']=None
        reason=str(result.get('reason') or 'unspecified')[:200]
        result.update(reason=reason,reading_verified=False,engine=task['profile'].get('engine',ENGINE),task_id=task['id'],
            map_id=task['map_id'],instrument_id=task['instrument_id'],job_id=task['job_id'],
            capture_id=task['target']['capture_id'],crop_sha256=task['target']['crop_sha256'],
            image_sha256=task['target']['image_sha256'],captured_at=task['target']['captured_at'],
            reference_capture_id=task['profile']['reference']['capture_id'],profile_sha256=task['profile']['sha256'],read_at=now())
        name=result.get('diagnostic_image')
        if name:
            try:
                if not isinstance(name,str) or not re.fullmatch(r'[a-f0-9]{64}\.png',name):raise ValueError('bad diagnostic key')
                path=self.store.images/name
                if path.is_symlink() or path.resolve().parent!=self.store.images.resolve():raise ValueError('bad diagnostic path')
                if hashlib.sha256(path.read_bytes()).hexdigest()!=name.split('.')[0]:raise ValueError('bad diagnostic')
            except (ValueError,OSError):result.pop('diagnostic_image',None)
        face=result.get('face_image')
        if face:
            try:
                if not isinstance(face,str) or not re.fullmatch(r'[a-f0-9]{64}\.png',face):raise ValueError('bad face key')
                path=self.store.images/face
                if path.is_symlink() or path.resolve().parent!=self.store.images.resolve():raise ValueError('bad face path')
                if (hashlib.sha256(path.read_bytes()).hexdigest()!=face.split('.')[0] or
                    result.get('face_sha256')!=face.split('.')[0] or
                    result.get('face_source_crop_sha256')!=task['target']['crop_sha256'] or
                    result.get('face_pixels_resampled') is not False):raise ValueError('bad face binding')
            except (ValueError,OSError):result.pop('face_image',None)
        with self.store.lock,self.store.connection() as db:
            db.execute('BEGIN IMMEDIATE');revision,payload=db.execute('SELECT revision,payload FROM registry WHERE id=1').fetchone();state=json.loads(payload)
            existing=db.execute('SELECT status FROM reading_tasks WHERE id=?',(task['id'],)).fetchone()
            if not existing or existing[0] not in ('running','queued'):return False
            job=self.job(state,db,task['job_id']);asset=next((a for a in state['instruments'] if a['id']==task['instrument_id'] and a['map_id']==task['map_id']),None)
            row=next((r for r in job['results'] if r.get('capture_id')==task['target']['capture_id']),None) if job else None
            automatic=task['profile'].get('engine')==AUTO_ENGINE
            valid=bool(asset and asset['enabled'] and
                       (settings(state).get('engine')==AUTO_ENGINE if automatic else (asset.get('reading_profile') or {}).get('sha256')==task['profile']['sha256'])
                       and preset_binding(asset)==task['profile']['preset_binding'])
            if not valid:result.update(status='cancelled',value=None,reason='profile_or_preset_changed')
            if row is None or row.get('reading_task_id')!=task['id']:
                result.update(status='cancelled',value=None,reason='capture_removed_or_superseded')
            if valid and automatic and result['status'] in ('accepted','estimated'):
                asset['automatic_reading_profile']=dict(engine=AUTO_ENGINE,preset_binding=task['profile']['preset_binding'],
                    metadata=copy.deepcopy(result['auto_metadata']),reference=copy.deepcopy(result['auto_reference']),created_at=now())
            finished=dict(task,status=result['status'],finished_at=now(),result=result)
            db.execute('UPDATE reading_tasks SET status=?,payload=? WHERE id=?',(result['status'],json.dumps(finished,ensure_ascii=False,allow_nan=False),task['id']))
            if row is None or row.get('reading_task_id')!=task['id']:return False
            row.update(reading=result['value'] if result['status'] in ('accepted','estimated') else None,reading_status=result['status'],reading_verified=False,reading_detail=result)
            self.save(db,state,revision,job,'reading_finished',dict(task_id=task['id'],status=result['status']))
            return True
    def counts(self):
        with self.store.connection() as db:return {r[0]:r[1] for r in db.execute('SELECT status,COUNT(*) FROM reading_tasks GROUP BY status')}
    def recover(self):
        with self.store.connection() as db:
            tasks=[json.loads(r[0]) for r in db.execute("SELECT payload FROM reading_tasks WHERE status='running'")]
        for task in tasks:self.finish(task,dict(status='error',value=None,reason='reading_worker_interrupted'))
