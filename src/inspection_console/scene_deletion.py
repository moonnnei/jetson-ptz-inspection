"""Transactional scene metadata deletion with an immutable recovery archive.

Content-addressed images and the audit log are retained. No filesystem removal,
camera command, identifier reset, or implicit schedule start occurs here.
"""
import copy
import hashlib
import json

KINDS=('maps','frames','candidates','instruments','jobs','annotation_queue','initialization_history','capture_view_references')


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def collect(state,history,map_id):
    removed={k:[copy.deepcopy(x) for x in state.get(k,[]) if
        (x.get('id') if k=='maps' else x.get('map_id'))==map_id] for k in KINDS}
    removed['job_history']=[copy.deepcopy(j) for j in history if j.get('map_id')==map_id]
    removed['initialization']=copy.deepcopy(state.get('initialization')) if (
        state.get('initialization') or {}).get('map_id')==map_id else None
    removed['schedule']=copy.deepcopy(state['schedule']) if state['schedule'].get('map_id')==map_id else None
    return removed


def preview(state,history,map_id,revision):
    selected=collect(state,history,map_id)
    if len(selected['maps'])!=1:raise ValueError('unknown maps id')
    scene=selected['maps'][0]
    counts={k:len(selected[k]) for k in KINDS}
    counts['archived_jobs']=len(selected['job_history'])
    counts['unique_jobs']=len({j['id'] for k in ('jobs','job_history') for j in selected[k]})
    result=dict(map_id=map_id,title=scene['title'],created_at=scene['created_at'],revision=revision,
        counts=counts,images_deleted=0,images_retained=True,audit_retained=True,
        schedule_binding_cleared=selected['schedule'] is not None,
        content_sha256=hashlib.sha256(canonical(selected).encode('utf8')).hexdigest())
    result['fingerprint']=hashlib.sha256(canonical(result).encode('utf8')).hexdigest()
    return result


def remove(state,map_id,deleted):
    for k in KINDS:
        if k in state:state[k]=[x for x in state[k] if (x.get('id') if k=='maps' else x.get('map_id'))!=map_id]
    if deleted['initialization'] is not None:state['initialization']=None
    if deleted['schedule'] is not None:
        state['schedule'].update(map_id=None,enabled=False,state='scene_deleted',next_due_at=None)
    ids={x['id'] for k in KINDS for x in deleted[k]}
    def check(value):
        if isinstance(value,dict):
            for v in value.values():check(v)
        elif isinstance(value,list):
            for v in value:check(v)
        elif isinstance(value,str) and value in ids:
            raise ValueError('a retained record references this scene; deletion was not applied')
    check(state)


def history_rows(db):
    return [json.loads(row[0]) for row in db.execute('SELECT payload FROM job_history ORDER BY id')]


def idle(state):
    from store import Conflict
    if (state['schedule']['enabled'] or any(j['status']=='running' for j in state['jobs'])
            or (state.get('initialization') or {}).get('status') in ('scanning','detecting','mapping','importing','commissioning')
            or any(q['state']=='commissioning' for q in state.get('annotation_queue',[]))
            or any(q['state']=='queued' for q in state.get('annotation_queue',[])) and not state.get('annotation_paused')):
        raise Conflict('pause active camera work before deleting a scene')


def plan_delete(store,revision,map_id):
    from store import Conflict
    with store.lock,store.connection() as db:
        rev,payload=db.execute('SELECT revision,payload FROM registry WHERE id=1').fetchone()
        if type(revision) is not int or revision!=rev:raise Conflict('scene revision changed; preview again')
        state=json.loads(payload);idle(state)
        return preview(state,history_rows(db),map_id,rev)


def delete(store,revision,map_id,confirmation,fingerprint):
    from store import Conflict,identifier,now
    if confirmation!=map_id:raise ValueError('confirm the selected scene id')
    with store.lock,store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        rev,payload=db.execute('SELECT revision,payload FROM registry WHERE id=1').fetchone()
        if type(revision) is not int or revision!=rev:raise Conflict('scene changed; preview deletion again')
        state=json.loads(payload);idle(state);history=history_rows(db)
        plan=preview(state,history,map_id,rev)
        if fingerprint!=plan['fingerprint']:raise Conflict('deletion preview changed')
        removed=collect(state,history,map_id);remove(state,map_id,removed)
        archive_id=identifier('deleted-scene');at=now()
        archive=dict(schema_version=1,kind='deleted_scene_metadata_backup',archive_id=archive_id,
            map_id=map_id,deleted_at=at,revision_before=rev,next_instrument_preserved=state['next_instrument'],
            images_retained=True,image_storage='existing_content_addressed_images',data=removed)
        archived=canonical(archive);sha=hashlib.sha256(archived.encode('utf8')).hexdigest()
        db.execute('INSERT INTO deleted_scenes VALUES (?,?,?,?,?,?)',
            (archive_id,map_id,plan['title'],at,sha,archived))
        for j in removed['job_history']:db.execute('DELETE FROM job_history WHERE job_id=?',(j['id'],))
        rev+=1
        db.execute('UPDATE registry SET revision=?,payload=? WHERE id=1',(rev,canonical(state)))
        detail=dict(map_id=map_id,title=plan['title'],archive_id=archive_id,archive_sha256=sha,
            counts=plan['counts'],images_deleted=0,images_retained=True)
        db.execute('INSERT INTO audit(timestamp,revision,action,detail) VALUES(?,?,?,?)',
            (at,rev,'scene_deleted',canonical(detail)))
        return dict(revision=rev,result=detail)


def read_archive(store,archive_id):
    with store.lock,store.connection() as db:
        row=db.execute('SELECT sha256,payload FROM deleted_scenes WHERE archive_id=?',(archive_id,)).fetchone()
        if not row:raise ValueError('unknown scene deletion archive')
        if hashlib.sha256(row[1].encode('utf8')).hexdigest()!=row[0]:raise ValueError('scene deletion archive checksum mismatch')
        return json.loads(row[1])
