"""Read-only, photo-bound ZIP exports. No camera/model calls or registry writes."""
import csv,hashlib,io,json,math,re,zipfile
from datetime import datetime,timezone
from pathlib import Path

IMAGE=re.compile(r'^[a-f0-9]{64}\.(jpg|png)$')
PATROL=('software_preset_capture','bounded_uncommissioned_capture_round')
MAX_IMAGES=200
MAX_BYTES=128*1024*1024
PHASE_LABELS={'leading':'超前','lagging':'滞后','unity':'等于 1'}
def image_key(value):return isinstance(value,str) and bool(IMAGE.match(value))

def safe_name(value):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',str(value)).strip(' .')[:65] or 'meter'

def finite(value):return type(value) in (int,float) and math.isfinite(value)

def successful(job,row):
    return bool(row and row.get('status') in ('captured','captured_reference_checked') and
        image_key(row.get('image')) and row.get('captured_at') and
        (row.get('quality') or {}).get('accepted') is not False and
        not re.search(r'diagnostic|not_accepted',row.get('image_status') or '') and
        'STOP' not in str(job.get('error','')).upper() and
        (not row.get('image_sha256') or row['image'].startswith(row['image_sha256']+'.')))

def reading(row):
    detail=row.get('reading_detail') or {};value=row.get('reading') if row.get('reading_status') in ('accepted','estimated') else None;unit=detail.get('unit','')
    estimate=row.get('reading_estimate') or {}
    if (row.get('reading_status')=='unreadable' and row.get('crop_sha256') and
            estimate.get('crop_sha256')==row['crop_sha256'] and finite(estimate.get('value'))):
        value,unit=estimate['value'],estimate.get('unit',unit)
    # Contradictory bindings may never be paired with this photograph.
    if ((detail.get('crop_sha256') and detail['crop_sha256']!=row.get('crop_sha256')) or
        (detail.get('capture_id') and detail['capture_id']!=row.get('capture_id'))):value=None
    if not finite(value):value=None
    automatic,automatic_unit=value,unit
    automatic_phase=PHASE_LABELS.get(detail.get('phase_direction'),'') if automatic is not None else ''
    correction=row.get('reading_correction') or {}
    corrected=bool(row.get('capture_id') and row.get('crop_sha256') and correction.get('capture_id')==row.get('capture_id') and
        correction.get('crop_sha256')==row.get('crop_sha256') and finite(correction.get('value')) and
        isinstance(correction.get('unit'),str) and correction['unit'])
    phase=automatic_phase
    if corrected:
        value,unit=correction['value'],correction['unit']
        phase=PHASE_LABELS.get(correction.get('phase_direction'),'')
    return value,unit,automatic,automatic_unit,corrected,phase,automatic_phase

def image_choices(row):
    full=row['image'];full_sha=full.split('.')[0];crop=row.get('crop_image','');detail=row.get('reading_detail') or {}
    native=bool(image_key(crop) and crop.split('.')[0]==row.get('crop_sha256') and row.get('crop_source_sha256')==full_sha)
    face=detail.get('face_image','')
    if (native and image_key(face) and face.split('.')[0]==detail.get('face_sha256') and
            detail.get('face_source_crop_sha256')==row['crop_sha256'] and detail.get('face_pixels_resampled') is False):
        yield face,'face_crop'
    if native:yield crop,'context_crop'
    yield full,'full_frame'

def read_image(store,name):
    if not IMAGE.match(name):raise ValueError('invalid image binding')
    path=store.images/name
    if path.is_symlink() or path.resolve().parent!=store.images.resolve():raise ValueError('invalid image path')
    if path.stat().st_size>12*1024*1024:raise ValueError('image exceeds export budget')
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=name.split('.')[0]:raise ValueError('image hash mismatch')
    return raw

def jobs(store,state,map_id):
    recent=sorted(state['jobs'],key=lambda j:(j.get('started_at',''),j['id']),reverse=True)
    seen={j['id'] for j in recent}
    for job in recent:
        if job['map_id']==map_id and job.get('mode') in PATROL:yield job
    with store.connection() as db:
        # Stream archived records instead of loading an unbounded history in RAM.
        for payload, in db.execute('SELECT payload FROM job_history ORDER BY rowid DESC'):
            job=json.loads(payload)
            if job['id'] not in seen and job['map_id']==map_id and job.get('mode') in PATROL:yield job

def select_rows(store,state,map_id,job_id):
    assets={a['id']:a for a in state['instruments'] if a['map_id']==map_id}
    iterator=jobs(store,state,map_id)
    try:
        if job_id:
            current=next((j for j in state['jobs'] if j['id']==job_id),None)
            if current is None:
                with store.connection() as db:
                    saved=db.execute('SELECT payload FROM job_history WHERE job_id=?',(job_id,)).fetchone()
                current=json.loads(saved[0]) if saved else None
            if not current or current['map_id']!=map_id or current.get('mode') not in PATROL:raise ValueError('未找到所选轮次')
            if current['status']=='running':raise ValueError('历史轮次仍在采集中，请使用当前看板导出')
        else:current=next(iterator,None)
        schedule=state['schedule'];upcoming=bool(not job_id and schedule.get('enabled') and
            schedule.get('map_id')==map_id and schedule.get('batch_id') and
            (current or {}).get('schedule_batch_id')!=schedule['batch_id'])
        target=None if upcoming else current
        ids=set((target or {}).get('route',[])+[r['instrument_id'] for r in (target or {}).get('results',[])])
        if not target:ids=[a['id'] for a in assets.values() if a.get('enabled')]
        order={a['id']:i for i,a in enumerate(state['instruments'])}
        ids=sorted(ids,key=lambda key:(order.get(key,10**9),key))
        if len(ids)>MAX_IMAGES:raise ValueError('一次最多导出200块仪表')
        selected={};current_rows={r['instrument_id']:r for r in (target or {}).get('results',[])}
        if target:
            for key,row in current_rows.items():
                if successful(target,row):selected[key]=(target,row,'selected_round' if job_id else 'current')
        if not job_id and any(key not in selected for key in ids):
            candidates=iter([current]) if upcoming and current else iter(())
            def older():
                for job in candidates:yield job
                for job in iterator:yield job
            for old in older():
                if all(key in selected for key in ids):break
                if target and old['id']==target['id']:continue
                for row in old.get('results',[]):
                    key=row['instrument_id']
                    if key in ids and key not in selected and successful(old,row):selected[key]=(old,row,'previous')
                if all(key in selected for key in ids):break
        return [(key,assets.get(key,{}).get('name',key),selected.get(key),current_rows.get(key)) for key in ids]
    finally:iterator.close()

def csv_text(value):
    if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@','\t','\r')):return "'"+value
    return value

def export_results(store,map_id,job_id=None):
    state=store.snapshot()
    if not any(m['id']==map_id for m in state['maps']):raise ValueError('未找到所选场景')
    selected=select_rows(store,state,map_id,job_id);entries=[];total=0;images=0;buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_STORED) as archive:
        for index,(key,name,source,failed) in enumerate(selected,1):
            entry=dict(instrument_id=key,name=name,image_file='',image_sha256='',captured_at='',
                source_job_id=job_id or '',source_kind='missing',capture_id='',value=None,unit='',
                automatic_value=None,automatic_unit='',manually_corrected=False,phase_direction='',automatic_phase_direction='',
                capture_status=(failed or {}).get('status','not_captured'),reading_status='',image_kind='')
            if source:
                job,row,kind=source;value,unit,automatic,automatic_unit,corrected,phase,automatic_phase=reading(row)
                entry.update(source_job_id=job['id'],source_kind=kind,capture_id=row.get('capture_id',''),
                    captured_at=row['captured_at'],value=value,unit=unit,automatic_value=automatic,
                    automatic_unit=automatic_unit,manually_corrected=corrected,capture_status=row['status'],
                    phase_direction=phase,automatic_phase_direction=automatic_phase,
                    reading_status=row.get('reading_status','not_run'),full_image_sha256=row['image'].split('.')[0])
                for image,image_kind in image_choices(row):
                    try:raw=read_image(store,image)
                    except (OSError,ValueError):continue
                    if total+len(raw)>MAX_BYTES:raise ValueError('导出内容超过128MiB，请按轮次导出')
                    filename='images/%03d_%s_%s_%s.%s'%(index,safe_name(key),safe_name(name),
                        re.sub(r'[^0-9]','',row['captured_at'])[:20],image.split('.')[-1])
                    archive.writestr(filename,raw);total+=len(raw);images+=1
                    entry.update(image_file=filename,image_sha256=hashlib.sha256(raw).hexdigest(),image_kind=image_kind)
                    break
                if not entry['image_file']:entry.update(value=None,unit='',phase_direction='',export_error='saved_image_missing_or_invalid')
            entries.append(entry)
        if not images:raise ValueError('当前选择没有可导出的已保存图片')
        columns=[('instrument_id','仪表编号'),('name','仪表名称'),('image_file','图片文件'),('captured_at','拍摄时间ISO8601'),
            ('source_job_id','来源任务'),('source_kind','当前或历史来源'),('value','读数'),('unit','单位'),
            ('automatic_value','原试读数'),('automatic_unit','原单位'),('manually_corrected','人工修正'),
            ('capture_status','采集状态'),('reading_status','读数状态'),('image_kind','图片类型'),('image_sha256','图片SHA256'),('export_error','导出说明'),
            ('phase_direction','功率因数方向'),('automatic_phase_direction','原功率因数方向')]
        csv_buffer=io.StringIO(newline='');writer=csv.writer(csv_buffer);writer.writerow([label for key,label in columns])
        for entry in entries:writer.writerow([csv_text(entry.get(key,'')) for key,label in columns])
        archive.writestr('readings.csv',csv_buffer.getvalue().encode('utf-8-sig'))
        manifest=dict(schema='inspection-results-export/1',map_id=map_id,job_id=job_id,revision=state['revision'],
            generated_at=datetime.now(timezone.utc).isoformat(),images=images,entries=entries,readonly=True,camera_motion=False)
        archive.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2,allow_nan=False).encode('utf8'))
        archive.writestr('README.txt',('图片文件与readings.csv逐行对应；manifest.json保存来源和哈希。\n'
            '导出读取已保存结果，不重算读数、不控制相机。0是数值，空白表示尚无读数。\n'
            '人工修正优先用于读数列，算法原值仍保留。历史补位图片使用其原任务和原拍摄时间。\n'
            '采集中待确认预览不作为合格新图导出；当前看板可回退上一张合格图。\n'
            '优先原生盘面，其次上下文裁剪；旧数据无原生裁剪时导出完整图并标记full_frame。\n'
            '图片字节不改写，不叠字，不超分；试读输出不等于已完成测量精度验收。\n').encode('utf8'))
    return buffer.getvalue()
