"""One-hop view templates derived only from directly verified new photographs."""
import copy
import json
import re
from pathlib import Path
from references import digest,read_reference_image
from store import Store,identifier


def same_pose(a,b):
    return all(abs(a[k]-b[k])<=v for k,v in (('pan',.15),('tilt',.15),('zoom',.04)))


def select_reference(state,plan,target,point):
    found=[]
    for entry in state.get('capture_view_references',[]):
        proof=entry.get('proof') or {}
        if (entry.get('map_id')!=plan['map_id'] or entry.get('instrument_id')!=target['id']
                or entry.get('scene_binding')!=plan['scene_binding']
                or entry.get('original_proof')!=target['capture_result_fingerprint']
                or entry.get('proof_sha256')!=digest(proof) or proof.get('reference_basis')!='original'
                or proof.get('matching_fresh_observations')!=2 or proof.get('status')!='captured'
                or proof.get('stop_confirmed') is not True):continue
        ref=entry['reference']
        if ref['orientation']!=target['reference']['orientation'] or not same_pose(ref['source_pose'],point):continue
        if ref['sha256']!=proof['image_sha256'] or ref['bbox']!=proof['bbox'] or ref['source_pose']!=proof['pose']:continue
        found.append(entry)
    if not found:return None
    chosen=max(found,key=lambda e:e['proof']['captured_at'])
    return dict(copy.deepcopy(chosen['reference']),source_kind='verified_view_reference',
                cache_entry_id=chosen['id'],reference_depth=1)


def entries_for(plan,rows,job_id,stop_confirmed):
    if not stop_confirmed:return []
    targets={t['id']:t for t in plan['stops']};entries=[]
    for row in rows:
        if (row.get('status')!='captured' or row.get('reference_basis')!='original'
                or row.get('matching_fresh_observations')!=2
                or (row.get('quality') or {}).get('accepted') is not True):continue
        target=targets[row['instrument_id']]
        proof={k:copy.deepcopy(row[k]) for k in ('status','image_sha256','bbox','pose','captured_at',
                   'matching_fresh_observations','reference_basis','capture_id')}
        proof.update(job_id=job_id,stop_confirmed=True)
        reference=dict(image=row['image'],sha256=row['image_sha256'],bbox=copy.deepcopy(row['bbox']),
                       source_pose=copy.deepcopy(row['pose']),width=2560,height=1440,
                       orientation=target['reference']['orientation'])
        entries.append(dict(id=identifier('view-reference'),map_id=plan['map_id'],instrument_id=target['id'],
            scene_binding=plan['scene_binding'],original_proof=target['capture_result_fingerprint'],
            reference=reference,proof=proof,proof_sha256=digest(proof)))
    return entries


def install_entries(store,plan,entries):
    if not entries:return None
    def apply(state):
        from annotation_capture import scene_binding
        if scene_binding(dict(state,revision=plan['revision']),plan['map_id'])!=plan['scene_binding']:raise ValueError('view reference scene changed')
        current=state.setdefault('capture_view_references',[])
        for new in entries:
            current[:]=[e for e in current if not(e['map_id']==new['map_id'] and e['instrument_id']==new['instrument_id']
                        and same_pose(e['reference']['source_pose'],new['reference']['source_pose']))]
            current.append(new)
        own=[e for e in current if e['map_id']==plan['map_id']]
        keep={e['id'] for e in own[-24:]}
        current[:]=[e for e in current if e['map_id']!=plan['map_id'] or e['id'] in keep]
        return dict(learned=len(entries),single_hop=True)
    return store.change(None,'verified_view_references_saved',dict(map_id=plan['map_id']),apply)


def bootstrap(store,project_root,map_id,anchor):
    """Migrate old direct-match records; neither failed rounds nor cache chains."""
    from preset_patrol import preset_plan
    state=store.snapshot()
    if state['schedule']['enabled'] or any(j['status']=='running' for j in state['jobs']):raise ValueError('pause capture before bootstrap')
    plan=preset_plan(state,map_id,anchor,'view-reference-bootstrap',patrol_mode='demo')
    targets={t['id']:t for t in plan['stops']};entries=[]
    root=Path(project_root)/'var/software-patrol'
    for job in state['jobs']:
        if (job['map_id']!=map_id or job.get('mode')!='software_preset_capture' or job['status']!='completed'
                or not job.get('metrics',{}).get('stop_confirmed') or not re.fullmatch(r'job-[a-f0-9]{16}',job['id'])):continue
        path=root/job['id']/'record.json'
        if not path.exists() or path.is_symlink() or path.stat().st_size>5000000:continue
        record=json.loads(path.read_text(encoding='utf8'));old=record['plan']
        if record['status']!='completed' or not record.get('stop_confirmed') or old.get('scene_binding')!=plan['scene_binding']:continue
        prior={t['id']:t for t in old['stops']};rows=[]
        for row in job['results']:
            key=row['instrument_id'];before=prior.get(key)
            if not before or key not in targets or before['capture_result_fingerprint']!=targets[key]['capture_result_fingerprint']:continue
            raw=next((r for r in record['results'] if r['instrument_id']==key),{})
            if (raw.get('image_sha256')!=row.get('image_sha256') or raw.get('matching_fresh_observations')!=2
                    or raw.get('bbox')!=row.get('bbox') or raw.get('pose')!=row.get('pose')):continue
            basis=raw.get('reference_basis') or ('original' if not before.get('view_reference') else 'cached')
            if basis!='original':continue
            rows.append(dict(row,reference_basis='original'))
        entries.extend(entries_for(plan,rows,job['id'],True))
    # Keep only the newest directly verified photo at each target/pose.
    selected=[]
    for entry in sorted(entries,key=lambda e:e['proof']['captured_at']):
        selected[:]=[e for e in selected if not(e['instrument_id']==entry['instrument_id'] and
                     same_pose(e['reference']['source_pose'],entry['reference']['source_pose']))]
        selected.append(entry)
    for entry in selected:read_reference_image(entry['reference'],store.images)
    return install_entries(store,plan,selected)
