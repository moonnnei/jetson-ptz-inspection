"""Finite queue ordering and a single observed batch return; no hidden retries."""
import math
import time
from annotation_capture import annotation_plan,coarse_pose
from planner import pose,timed_stops
from ring_capture import close_pose
from store import Store


def batch_queue(state,first_id,anchor):
    first=next(q for q in state.get('annotation_queue',[]) if q['id']==first_id and q['state']=='queued')
    scene=Store.find(state,'maps',first['map_id'])
    projection=scene['overview']['ring_projection']
    pending=[]
    for q in state['annotation_queue']:
        if q['state']!='queued' or q['map_id']!=first['map_id']:continue
        frame=Store.find(state,'frames',q['frame_id'])
        ref=dict(source_pose=frame['pose'],bbox=q['bbox'],width=frame['width'],height=frame['height'],orientation=frame['orientation'])
        pending.append(dict(id=q['id'],pose=coarse_pose(ref,projection)))
        if len(pending)>=12:break
    ordered,estimate=timed_stops(pending,anchor)
    return dict(map_id=first['map_id'],queue_ids=[q['id'] for q in ordered],estimated_cost=estimate,
                maximum_targets=12,ordering='coarse_pose_estimated_time_v1')


def return_batch(io,store,map_id,batch,cancel):
    """Return under a newly validated plan after imports changed collection state."""
    if cancel.is_set() or io.hard_stop_failed:raise RuntimeError('batch_return_cancelled_or_STOP_unconfirmed')
    state=store.snapshot()
    asset=next(a for a in state['instruments'] if a['map_id']==map_id and a['enabled'])
    current=pose(io.position());target=pose(batch['anchor'])
    plan=annotation_plan(state,map_id,current,asset['id'],batch['id']+'-return',
                         'tracked_batch_v4',batch)
    io.preflight(plan)
    count=max(1,int(math.ceil(max(abs(target[k]-current[k]) for k in ('pan','tilt'))/19.5)))
    events=[];started=time.monotonic()
    for i in range(1,count+1):
        if cancel.is_set() or time.monotonic()-started>60:raise RuntimeError('batch_return_cancelled_or_timed_out')
        point=dict(target,**{k:round(current[k]+(target[k]-current[k])*i/count,1) for k in ('pan','tilt')})
        if i<count:point['zoom']=current['zoom']
        if close_pose(io.position(),point):continue
        action=getattr(io,'move_transit',io.move) if i<count else io.move
        action(point,cancel)
        events.append(dict(target=point,actual=io.position(),transit=i<count))
    if cancel.is_set() or not close_pose(io.position(),target):raise RuntimeError('batch_return_not_confirmed')
    io.stop()
    return dict(restored_pose=io.position(),elapsed_seconds=time.monotonic()-started,events=events)
