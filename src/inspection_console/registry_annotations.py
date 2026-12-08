"""Queued missed boxes and automatic proposals, without fabricated human review."""
import copy
import math

from annotation_capture import scene_binding
from references import reference_plan
from region_detector import iou
from store import Store,bbox,identifier,now


def image_binding(target):
    value=copy.deepcopy(target)
    value.pop('name',None);value.pop('blockers',None)
    for ref in value['references']:ref.pop('selection',None)
    return value


def rebind_unchanged_presets(state,map_id,before):
    """Rebind a collection index only; never invent another physical visit."""
    old=scene_binding(before,map_id)
    after=dict(state,revision=before['revision'])
    fresh=scene_binding(after,map_id)
    previous={t['instrument_id']:image_binding(t) for t in reference_plan(before,map_id,before['revision'])['targets']}
    current={t['instrument_id']:image_binding(t) for t in reference_plan(after,map_id,after['revision'])['targets']}
    rebound=[]
    unchanged=set()
    for asset in state['instruments']:
        c=asset.get('commissioning');key=asset['id']
        if (asset['map_id']==map_id and asset['enabled'] and c and c['scene_binding']==old
                and key in previous and previous[key]==current.get(key)):
            unchanged.add(key)
            c['scene_binding']=fresh
            if fresh!=old:
                c.setdefault('prior_collection_bindings',[]).append(old)
                rebound.append(key)
    # A display-name or unrelated collection-index edit does not change the
    # already photographed region. Rebind only those same unchanged targets.
    for entry in state.get('capture_view_references',[]):
        if (entry['map_id']==map_id and entry['scene_binding']==old
                and entry['instrument_id'] in unchanged):
            entry['scene_binding']=fresh
    active=[a for a in state['instruments'] if a['map_id']==map_id and a['enabled']]
    Store.find(state,'maps',map_id)['motion_verified']=bool(active) and all(
        a['pose_status']=='verified' and a.get('commissioning',{}).get('scene_binding')==fresh for a in active)
    return rebound


def queue_box(store,revision,frame_id,box,origin='human',candidate_id=None):
    if origin not in ('human','automatic'):raise ValueError('unknown annotation origin')
    key=identifier('annotation')
    def apply(state):
        frame=Store.find(state,'frames',frame_id)
        scene=Store.find(state,'maps',frame['map_id'])
        if scene['status']=='invalidated':raise ValueError('scene invalidated')
        queue=state.setdefault('annotation_queue',[])
        if sum(q['state']=='queued' for q in queue)>=40:raise ValueError('finite annotation queue is full')
        checked=bbox(box,frame['width'],frame['height'])
        if origin=='automatic':
            c=Store.find(state,'candidates',candidate_id)
            if c['state']!='pending' or c['frame_id']!=frame_id or c['bbox']!=checked:
                raise ValueError('automatic proposal changed')
            if c.get('confidence') is None or c['confidence']<.25 or c['source'].startswith('human_'):
                raise ValueError('automatic queue requires an actual model proposal')
        queue.append(dict(id=key,map_id=frame['map_id'],frame_id=frame_id,
            frame_sha256=frame['sha256'],bbox=checked,origin=origin,candidate_id=candidate_id,
            state='queued',created_at=now()))
        # Existing running capture keeps its immutable source binding. The new
        # box is materialized only at the next idle phase boundary.
        Store.pause(state,'annotation_queued_for_safe_boundary')
        return dict(queued_id=key,manual_confirmation_required=False)
    return store.change(revision,'annotation_queued',dict(frame_id=frame_id,bbox=box,origin=origin),apply)


def materialize(store,revision,queue_id):
    def apply(state):
        entry=next(q for q in state['annotation_queue'] if q['id']==queue_id)
        if entry['state']!='queued':raise ValueError('annotation already consumed')
        Store.editable(state,entry['map_id'])
        if state['schedule']['enabled']:raise ValueError('pause scheduling before commissioning')
        frame=Store.find(state,'frames',entry['frame_id'])
        if frame['sha256']!=entry['frame_sha256']:raise ValueError('queued source changed')
        if entry.get('rebuild_instrument_id'):
            asset=Store.find(state,'instruments',entry['rebuild_instrument_id'])
            candidate=Store.find(state,'candidates',entry['candidate_id'])
            if (asset['map_id']!=entry['map_id'] or asset['candidate_id']!=candidate['id']
                    or candidate.get('instrument_id')!=asset['id'] or candidate['frame_id']!=frame['id']
                    or candidate['bbox']!=entry['bbox'] or not asset['enabled']
                    or asset['pose_status']!='verified'):
                raise ValueError('重建档目标已变化，请刷新仪表清单')
            entry.update(state='commissioning',instrument_id=asset['id'])
            return dict(instrument_id=asset['id'],reused_identity=True,camera_motion_required=True)
        previous=copy.deepcopy(dict(state,revision=revision))
        if entry.get('retry_instrument_id'):
            asset=Store.find(state,'instruments',entry['retry_instrument_id'])
            candidate=Store.find(state,'candidates',entry['candidate_id'])
            if (asset['map_id']!=entry['map_id'] or candidate.get('instrument_id')!=asset['id']
                    or asset['candidate_id']!=candidate['id'] or candidate['state']=='rejected'
                    or asset['pose_status']=='verified' or candidate['bbox']!=entry['bbox']):
                raise ValueError('retry target changed or is already verified')
            asset.update(enabled=True,pose_status='unverified',visit_pose=None)
            candidate['state']='automatic_proposal' if entry['origin']=='automatic' else 'human_labeled'
            entry.update(state='commissioning',instrument_id=asset['id'])
            rebound=rebind_unchanged_presets(state,entry['map_id'],previous)
            return dict(instrument_id=asset['id'],reused_identity=True,
                        rebound_unchanged_presets=rebound,camera_motion_required=True)
        # Same-source overlap can safely reuse an already verified identity.
        for asset in state['instruments']:
            c=Store.find(state,'candidates',asset['candidate_id'])
            if (asset['map_id']==entry['map_id'] and asset['enabled'] and asset['pose_status']=='verified'
                    and c['frame_id']==entry['frame_id'] and iou(c['bbox'],entry['bbox'])>=.55):
                entry.update(state='duplicate',duplicate_of=asset['id'],finished_at=now())
                return dict(duplicate_of=asset['id'],camera_motion_required=False)
        if sum(a['enabled'] and a['map_id']==entry['map_id'] for a in state['instruments'])>=12:
            raise ValueError('finite prototype patrol capacity reached')
        candidate=Store.find(state,'candidates',entry['candidate_id']) if entry['candidate_id'] else None
        if candidate is None:
            candidate=dict(id=identifier('candidate'),map_id=entry['map_id'],frame_id=entry['frame_id'],
                bbox=entry['bbox'],confidence=None,source='human_missed_target_box',created_at=now(),
                instrument_id=None,merged_into=None)
            state['candidates'].append(candidate)
        if candidate and candidate.get('state')=='rejected':raise ValueError('proposal excluded during review')
        if candidate.get('instrument_id'):raise ValueError('proposal already bound to an instrument')
        key='M%04d'%state['next_instrument'];state['next_instrument']+=1
        candidate.update(state='human_labeled' if entry['origin']=='human' else 'automatic_proposal',
                         instrument_id=key,acceptance_source=entry['origin'])
        state['instruments'].append(dict(id=key,map_id=entry['map_id'],candidate_id=candidate['id'],
            name='仪表 '+key,enabled=True,pose_status='unverified',visit_pose=None,created_at=now(),
            reading=None,reading_status='not_integrated',acceptance_source=entry['origin']))
        entry.update(state='commissioning',instrument_id=key,candidate_id=candidate['id'])
        rebound=rebind_unchanged_presets(state,entry['map_id'],previous)
        return dict(instrument_id=key,rebound_unchanged_presets=rebound,camera_motion_required=True)
    return store.change(revision,'annotation_materialized',dict(queue_id=queue_id),apply)


def queue_rebuild(store,revision,instrument_id):
    """Revisit one registered instrument while its current preset remains valid."""
    def apply(state):
        asset=Store.find(state,'instruments',instrument_id)
        scene=Store.editable(state,asset['map_id'])
        if state['schedule']['enabled']:
            raise ValueError('请先暂停周期巡检')
        queue=state.setdefault('annotation_queue',[])
        if any(q['state'] in ('queued','commissioning') for q in queue):
            raise ValueError('请先完成或停止现有建档任务')
        if not asset['enabled'] or asset['pose_status']!='verified' or not asset.get('commissioning'):
            raise ValueError('请在仪表清单选择已启用且回访已验证的仪表')
        candidate=Store.find(state,'candidates',asset['candidate_id'])
        frame=Store.find(state,'frames',candidate['frame_id'])
        if (candidate.get('instrument_id')!=instrument_id or candidate['map_id']!=asset['map_id']
                or frame['map_id']!=asset['map_id'] or candidate['state'] in ('rejected','merged','auto_duplicate')
                or not (scene.get('overview') or {}).get('ring_projection')):
            raise ValueError('仪表缺少可用于自动建档的场景参考图')
        key=identifier('annotation')
        queue.append(dict(id=key,map_id=asset['map_id'],frame_id=frame['id'],
            frame_sha256=frame['sha256'],bbox=copy.deepcopy(candidate['bbox']),
            candidate_id=candidate['id'],origin=asset.get('acceptance_source','human'),
            rebuild_instrument_id=instrument_id,state='queued',created_at=now()))
        state['annotation_paused']=False
        Store.pause(state,'single_instrument_rebuild_requested')
        return dict(queued_id=key,instrument_id=instrument_id)
    return store.change(revision,'annotation_rebuild_queued',dict(instrument_id=instrument_id),apply)


def retry_failed(store,revision,map_id,queue_ids=None):
    """Create fresh finite attempts, preserving identity and earlier failures."""
    def apply(state):
        Store.editable(state,map_id)
        if state['schedule']['enabled']:raise ValueError('pause periodic capture before retrying')
        queue=state.get('annotation_queue',[])
        if any(q['state'] in ('queued','commissioning') for q in queue):
            raise ValueError('finish or stop the existing registration queue first')
        failed=[q for q in queue if q['map_id']==map_id and q['state'] in ('uncertain','interrupted')
                and not q.get('superseded_by') and not q.get('rebuild_instrument_id')]
        if queue_ids is not None:
            if (not isinstance(queue_ids,list) or not 1<=len(queue_ids)<=40
                    or len(set(queue_ids))!=len(queue_ids)
                    or not set(queue_ids)<={q['id'] for q in failed}):
                raise ValueError('select current failed attempts in this scene')
            failed=[q for q in failed if q['id'] in queue_ids]
        if not failed or len(failed)>40:raise ValueError('no finite failed targets to retry')
        fresh=[]
        for old in failed:
            frame=Store.find(state,'frames',old['frame_id'])
            if frame['sha256']!=old['frame_sha256']:raise ValueError('failed reference changed')
            candidate=Store.find(state,'candidates',old['candidate_id']) if old.get('candidate_id') else None
            if candidate and candidate['state'] in ('rejected','merged','auto_duplicate'):
                raise ValueError('excluded or merged targets cannot be retried')
            instrument=old.get('instrument_id')
            if instrument:
                asset=Store.find(state,'instruments',instrument)
                if asset['pose_status']=='verified':raise ValueError('target is already verified')
                if not candidate or candidate.get('instrument_id')!=instrument:
                    raise ValueError('failed target identity changed')
            key=identifier('annotation')
            entry=dict(id=key,map_id=map_id,frame_id=old['frame_id'],frame_sha256=frame['sha256'],
                       bbox=copy.deepcopy(candidate['bbox'] if candidate else old['bbox']),
                       candidate_id=old.get('candidate_id'),origin=old['origin'],state='queued',
                       created_at=now(),retry_of=old['id'],attempt_number=old.get('attempt_number',1)+1)
            if instrument:entry['retry_instrument_id']=instrument
            old['superseded_by']=key
            fresh.append(entry)
        queue.extend(fresh)
        state['annotation_paused']=False
        Store.pause(state,'failed_registration_retry_requested')
        return dict(queued=[q['id'] for q in fresh],preserved_failed_attempts=True)
    return store.change(revision,'annotation_retry',dict(map_id=map_id,queue_ids=queue_ids),apply)


def finish_queue(store,revision,queue_id,status,job_id=None):
    if status not in ('completed','uncertain','duplicate'):raise ValueError('invalid finite annotation outcome')
    def apply(state):
        entry=next(q for q in state['annotation_queue'] if q['id']==queue_id)
        if entry['state']!='commissioning':raise ValueError('annotation is not being commissioned')
        previous=copy.deepcopy(dict(state,revision=revision))
        entry.update(state=status,finished_at=now(),job_id=job_id)
        if status=='uncertain' and not entry.get('rebuild_instrument_id'):
            asset=Store.find(state,'instruments',entry['instrument_id'])
            asset.update(pose_status='uncertain',visit_pose=None)
            candidate=Store.find(state,'candidates',asset['candidate_id'])
            if entry['origin']=='automatic':
                asset['enabled']=False
                candidate['state']='auto_uncertain'
            rebind_unchanged_presets(state,entry['map_id'],previous)
        return dict(queue_id=queue_id,status=status)
    return store.change(revision,'annotation_finished',dict(queue_id=queue_id,status=status),apply)


def merge_commissioned_duplicate(store,revision,duplicate_id,keeper_id,evidence):
    """Called only with a positive image match and overlapping fresh target ROI."""
    if (evidence.get('status')!='matched_reference' or evidence.get('overlap_iou',0)<.5
            or evidence.get('direction_difference_degrees',100)>3.):
        raise ValueError('duplicate identity evidence is insufficient')
    def apply(state):
        duplicate=Store.find(state,'instruments',duplicate_id);keeper=Store.find(state,'instruments',keeper_id)
        Store.editable(state,duplicate['map_id'])
        if duplicate_id==keeper_id or duplicate['map_id']!=keeper['map_id']:
            raise ValueError('duplicate must be another instrument in the same scene')
        if not all(a['enabled'] and a['pose_status']=='verified' and a.get('commissioning') for a in (duplicate,keeper)):
            raise ValueError('both images need independently commissioned capture positions')
        projection=Store.find(state,'maps',duplicate['map_id'])['overview']['ring_projection']
        measured=direction_difference(duplicate,keeper,projection)
        if measured>3. or abs(measured-evidence['direction_difference_degrees'])>1e-5:
            raise ValueError('duplicate directions differ from the stored capture geometry')
        if (evidence.get('source_sha256')!=keeper['commissioning']['image_sha256']
                or evidence.get('target_sha256')!=duplicate['commissioning']['image_sha256']):
            raise ValueError('duplicate check does not bind the commissioned photos')
        previous=copy.deepcopy(dict(state,revision=revision))
        duplicate.update(enabled=False,pose_status='automatic_duplicate',duplicate_of=keeper_id)
        candidate=Store.find(state,'candidates',duplicate['candidate_id'])
        candidate.update(state='auto_duplicate',duplicate_of=keeper['candidate_id'],
                         duplicate_evidence=copy.deepcopy(evidence))
        rebind_unchanged_presets(state,duplicate['map_id'],previous)
        return dict(duplicate_id=duplicate_id,duplicate_of=keeper_id,source_images_preserved=True)
    return store.change(revision,'automatic_duplicate_merged',dict(duplicate_id=duplicate_id,keeper_id=keeper_id),apply)


def direction(asset,projection):
    p=asset['visit_pose'];box=asset['commissioning']['bbox']
    dx=(box[0]+box[2])/2.-projection['source_width']/2.
    dy=(box[1]+box[3])/2.-projection['source_height']/2.
    f=projection['focal_pixels']*p['zoom']
    return [p['pan']-projection['yaw_image_sign']*math.degrees(math.atan(dx/f)),
            p['tilt']-math.degrees(math.atan(dy/math.hypot(f,dx)))]


def direction_difference(a,b,projection):
    aa,bb=direction(a,projection),direction(b,projection)
    return max(abs((aa[0]-bb[0]+180)%360-180),abs(aa[1]-bb[1]))
