"""Optional finite automatic registration, including queued human missed boxes.

No camera by default. The server explicitly enables this for a fixed site.
One queued item produces at most one bounded attempt; uncertainty is retained,
never converted into a request for a person to approve an image or type a pose.
"""
import copy
import json
from pathlib import Path
import threading
import time
from contextlib import ExitStack

from annotation_capture import AnnotatedCapture,annotation_plan
from annotation_history import import_annotation_capture
from classified_annotation_io import ClassifiedAnnotationIO
from references import read_reference_image
from registry_annotations import (queue_box,queue_rebuild,materialize,finish_queue,
    direction_difference,merge_commissioned_duplicate)
from region_detector import iou
from scan_capture import ISAPIScanIO
from store import Store,identifier
from capture_profile import capture_profile


class AnnotationService:
    def __init__(self,store,camera=None,project_root=None,console_root=None,detector=None):
        self.store,self.camera=store,camera
        self.root=Path(project_root) if project_root else None
        self.console=Path(console_root) if console_root else None
        self.detector=detector
        self.enabled=camera is not None
        self.lock=threading.RLock();self.thread=None;self.cancel=threading.Event()
        self.capture=None;self.outcome=None;self.stop_error=None
        self.batch=None

    def status(self,state=None):
        with self.lock:
            if state is None:state=self.store.snapshot()
            queue=state.get('annotation_queue',[])
            failed=[]
            for q in queue:
                if q['state'] not in ('uncertain','interrupted') or q.get('superseded_by') or q.get('rebuild_instrument_id'):continue
                asset=next((a for a in state['instruments'] if a['id']==q.get('instrument_id')),None)
                job=next((j for j in state['jobs'] if j['id']==q.get('job_id')),None)
                row=next((r for r in job.get('results',[]) if r['instrument_id']==q.get('instrument_id')),{}) if job else {}
                failed.append(dict(queue_id=q['id'],map_id=q['map_id'],instrument_id=q.get('instrument_id'),
                    candidate_id=q.get('candidate_id'),name=asset['name'] if asset else '待建档表盘',
                    reason=row.get('error') or q.get('error_type') or 'registration_not_verified',
                    image=row.get('image'),attempt_number=q.get('attempt_number',1)))
            return dict(available=self.enabled,automatic_model_recheck=self.detector is not None,
                active=self.thread is not None and self.thread.is_alive(),
                paused=state.get('annotation_paused',False),
                queued=sum(q['state']=='queued' for q in queue),
                uncertain=len(failed),failed_items=failed,
                duplicates=sum(q['state']=='duplicate' for q in queue),
                outcome=copy.deepcopy(self.outcome),stop_error=self.stop_error,
                batch=copy.deepcopy(self.batch),
                manual_operation_policy='missed_target_boxes_only')

    def queue(self,revision,frame_id,box):
        if not self.enabled:raise ValueError('automatic registration is not connected')
        state=self.store.snapshot();frame=Store.find(state,'frames',frame_id)
        scene=Store.find(state,'maps',frame['map_id'])
        if scene.get('review_before_commissioning'):
            return self.store.add_candidate(revision,frame_id,box)
        return queue_box(self.store,revision,frame_id,box)

    def discover(self,revision,map_id,candidate_ids=None):
        if not self.enabled or self.detector is None:raise ValueError('meter detector is not connected')
        state=self.store.snapshot()
        if state['revision']!=revision:raise ValueError('scene revision changed')
        selected=sorted([c for c in state['candidates'] if c['map_id']==map_id
            and c['state']=='pending' and c.get('confidence') is not None
            and c['confidence']>=.25 and not c['source'].startswith('human_')],
            key=lambda c:(-c['confidence'],c['id']))
        if candidate_ids is not None:
            if (not isinstance(candidate_ids,list) or not 1<=len(candidate_ids)<=40
                    or len(set(candidate_ids))!=len(candidate_ids)):
                raise ValueError('select 1-40 distinct model proposals')
            if not set(candidate_ids)<={c['id'] for c in selected}:
                raise ValueError('selected proposal is not pending in this scene')
            selected=[c for c in selected if c['id'] in candidate_ids]
        already={q.get('candidate_id') for q in state.get('annotation_queue',[]) if q['state'] not in ('cancelled','excluded')}
        selected=[c for c in selected if c['id'] not in already]
        deferred=max(0,len(selected)-40)
        selected=selected[:40]
        queued=[]
        for candidate in selected:
            result=queue_box(self.store,self.store.snapshot()['revision'],candidate['frame_id'],
                candidate['bbox'],'automatic',candidate['id'])
            queued.append(result['result']['queued_id'])
        return dict(queued=queued,manual_confirmation_required=False,
                    maximum_attempts=len(queued),per_attempt_seconds=180,deferred_proposals=deferred)

    def tick(self):
        if not self.enabled or self.stop_error:return
        with self.lock:
            if self.thread is not None and self.thread.is_alive():return
            state=self.store.snapshot()
            initialization=state.get('initialization') or {}
            if initialization.get('status') in ('scanning','detecting','mapping','importing'):return
            if state.get('annotation_paused'):return
            if state['schedule']['enabled'] or any(j['status']=='running' for j in state['jobs']):return
            queued=next((q for q in state.get('annotation_queue',[]) if q['state']=='queued'),None)
            if queued is None:
                scene=next((m for m in state['maps'] if m.get('automatic_registration_requested')
                            and m['status']!='invalidated'),None) if self.detector else None
                if scene is None:return
                def consume(s):
                    Store.find(s,'maps',scene['id'])['automatic_registration_requested']=False
                self.store.change(state['revision'],'automatic_discovery_requested',dict(map_id=scene['id']),consume)
                try:self.outcome=self.discover(self.store.snapshot()['revision'],scene['id'])
                except Exception as exc:self.outcome=dict(status='uncertain',error_type=type(exc).__name__)
                return
            self.cancel=threading.Event();self.capture=None
            self.thread=threading.Thread(target=self._run,args=(queued['id'],),name='automatic-annotation-registration')
            self.thread.daemon=True;self.thread.start()

    def _deduplicate(self,asset,io):
        state=self.store.snapshot()
        projection=Store.find(state,'maps',asset['map_id'])['overview']['ring_projection']
        duplicates=[]
        for other in state['instruments']:
            if (other['id']==asset['id'] or other['map_id']!=asset['map_id'] or
                    not other['enabled'] or other['pose_status']!='verified' or not other.get('commissioning')):continue
            difference=direction_difference(asset,other,projection)
            if difference>3.:continue
            a,b=other['commissioning'],asset['commissioning']
            directory=self.console/'var/inspection-console/images'
            for c in (a,b):
                read_reference_image(dict(image=c['image'],sha256=c['image_sha256'],width=2560,height=1440),directory)
            match=io.vision(dict(action='duplicate_reference',source=str(directory/a['image']),target=str(directory/b['image']),
                bbox=a['bbox'],source_pose=other['visit_pose'],target_pose=asset['visit_pose']))
            if match['status']=='matched_reference' and iou(match['bbox'],b['bbox'])>=.5:
                match.update(overlap_iou=iou(match['bbox'],b['bbox']),direction_difference_degrees=difference,
                    source_sha256=a['image_sha256'],target_sha256=b['image_sha256'])
                duplicates.append((other['id'],match))
        if len(duplicates)>1:raise ValueError('duplicate identity is ambiguous')
        if duplicates:
            keeper,evidence=duplicates[0]
            merge_commissioned_duplicate(self.store,self.store.snapshot()['revision'],asset['id'],keeper,evidence)
            return keeper
        return None

    def _run(self,queue_id):
        self.batch=None
        try:profile=capture_profile(self.console)
        except (ValueError,OSError):
            self.outcome=dict(status='uncertain',queue_id=queue_id,error_type='invalid_capture_profile')
            self.store.change(None,'annotation_profile_refused',{},lambda s:s.update(annotation_paused=True))
            return
        entry=next((q for q in self.store.snapshot().get('annotation_queue',[]) if q['id']==queue_id),{})
        if profile=='legacy_v1' or entry.get('rebuild_instrument_id'):
            return self._run_legacy(queue_id)
        from capture_review_views import motion_lease,check_other_services
        from annotation_batch import batch_queue,return_batch
        io=None;folder=None;started=time.monotonic();self.batch=None
        try:
            with motion_lease():
                try:
                    check_other_services()
                    anchor=ISAPIScanIO(self.camera).preflight()['anchor']
                    selected=batch_queue(self.store.snapshot(),queue_id,anchor)
                    context=dict(id=identifier('annotation-batch'),anchor=anchor)
                    folder=self.root/'var/annotation-batches'/context['id'];folder.mkdir(parents=True,exist_ok=False)
                    self.batch=dict(id=context['id'],status='running',total=len(selected['queue_ids']),
                                    completed=0,results=[],anchor=anchor,map_id=selected['map_id'],started_at=__import__('store').now())
                    io=ClassifiedAnnotationIO(self.camera,self.root,self.console,self.detector,check_other_services)
                    with ExitStack() as resources:
                        resources.enter_context(io.vision_session(self.cancel))
                        if self.detector is not None:resources.enter_context(self.detector.session())
                        for key in selected['queue_ids']:
                            if self.cancel.is_set() or io.hard_stop_failed or self.stop_error:break
                            if time.monotonic()-started>min(2400,180*len(selected['queue_ids'])+60):
                                self.cancel.set();break
                            state=self.store.snapshot()
                            q=next((q for q in state['annotation_queue'] if q['id']==key),None)
                            if q is None or q['state']!='queued':continue
                            self._run_item(key,io,context)
                            self.batch['results'].append(dict(queue_id=key,outcome=copy.deepcopy(self.outcome)))
                            self.batch['completed']+=1
                        if not self.cancel.is_set() and not io.hard_stop_failed and not self.stop_error:
                            self.batch['return']=return_batch(io,self.store,selected['map_id'],context,self.cancel)
                            complete=all(r['outcome'].get('status') in ('completed','duplicate') for r in self.batch['results'])
                            self.batch['status']='completed' if complete else 'completed_with_uncertain'
                        else:self.batch['status']='stopped'
                finally:
                    # Finish every camera operation while this same lease is held.
                    if io is not None:
                        try:
                            if self.cancel.is_set() or io.hard_stop_failed:io.halt()
                            else:io.stop()
                        except Exception:self.stop_error='batch_STOP_unconfirmed'
        except Exception as exc:
            if self.batch:self.batch.update(status='stopped' if self.cancel.is_set() else 'failed',error_type=type(exc).__name__)
            self.outcome=dict(status='uncertain',queue_id=queue_id,error_type=type(exc).__name__)
            # Preparation failures must not spin on the same head every tick.
            def failed(state):
                q=next((q for q in state.get('annotation_queue',[]) if q['id']==queue_id),None)
                if q and q['state']=='queued':q.update(state='uncertain',error_type=type(exc).__name__)
            self.store.change(None,'annotation_batch_prepare_failed',dict(queue_id=queue_id),failed)
        finally:
            if self.cancel.is_set() or self.stop_error:
                self.store.change(None,'annotation_batch_paused',{},lambda s:s.update(annotation_paused=True))
            if self.batch:
                self.batch.update(elapsed_seconds=time.monotonic()-started,
                    image_worker=copy.deepcopy(io.image_worker_metrics) if io else None,
                    movement=copy.deepcopy(io.motion_metrics) if io else None,stop_confirmed=not bool(self.stop_error))
                if self.stop_error:self.batch['status']='failed'
                if folder:(folder/'record.json').write_text(json.dumps(self.batch,ensure_ascii=False,indent=2),encoding='utf8')
            with self.lock:self.capture=None

    def _run_legacy(self,queue_id):
        from capture_review_views import motion_lease,check_other_services
        try:
            with motion_lease():
                check_other_services()
                io=ClassifiedAnnotationIO(self.camera,self.root,self.console,self.detector,check_other_services)
                with ExitStack() as resources:
                    resources.enter_context(io.vision_session(self.cancel))
                    if self.detector is not None:resources.enter_context(self.detector.session())
                    self._run_item(queue_id,io,None)
        except Exception as exc:
            self.outcome=dict(status='uncertain',queue_id=queue_id,error_type=type(exc).__name__)
            def failed(state):
                q=next((q for q in state.get('annotation_queue',[]) if q['id']==queue_id),None)
                if q and q['state']=='queued':q.update(state='uncertain',error_type=type(exc).__name__)
            self.store.change(None,'annotation_prepare_failed',dict(queue_id=queue_id),failed)
        finally:
            if self.cancel.is_set() or self.stop_error:
                self.store.change(None,'annotation_batch_paused',{},lambda s:s.update(annotation_paused=True))
            with self.lock:self.capture=None

    def _materialize_current(self,queue_id):
        # Initialization progress uses this same Store lock. Keep the snapshot
        # and its optimistic write together; no image work or motion is locked.
        with self.store.lock:
            state=self.store.snapshot()
            queued=copy.deepcopy(next(q for q in state['annotation_queue'] if q['id']==queue_id))
            result=materialize(self.store,state['revision'],queue_id)['result']
        return queued,result

    def _run_item(self,queue_id,io,batch):
        materialized=False
        try:
            queued,result=self._materialize_current(queue_id)
            if result.get('duplicate_of'):
                self.outcome=dict(status='duplicate',queue_id=queue_id,duplicate_of=result['duplicate_of'])
                return
            materialized=True
            target=result['instrument_id'];state=self.store.snapshot()
            anchor=io.position()
            profile='tracked_batch_v4' if batch else 'tracked_v3'
            plan=annotation_plan(state,queued['map_id'],anchor,target,identifier('annotation-attempt'),profile,batch)
            output=self.root/'var/auto-annotations'/queue_id
            used=self.root/'var/annotation-plans-used';used.mkdir(parents=True,exist_ok=True)
            with (used/plan['fingerprint']).open('x',encoding='utf8') as f:f.write(plan['attempt_id'])
            self.capture=AnnotatedCapture(io,output,plan,self.cancel)
            record=self.capture.run()
            rebuilding=bool(queued.get('rebuild_instrument_id'))
            imported=import_annotation_capture(self.store,output,self.store.snapshot()['revision'],
                                               rebuild_queue_id=queue_id if rebuilding else None)
            status='completed' if record['status']=='completed' else 'uncertain'
            keeper=None
            if status=='completed' and not rebuilding:
                asset=Store.find(self.store.snapshot(),'instruments',target)
                keeper=self._deduplicate(asset,io)
                if keeper:status='duplicate'
            if not rebuilding:
                finish_queue(self.store,self.store.snapshot()['revision'],queue_id,status,imported['result']['job_id'])
            self.outcome=dict(status=status,queue_id=queue_id,instrument_id=target,duplicate_of=keeper,
                elapsed_seconds=record['elapsed_seconds'],stop_confirmed=record['stop_confirmed'],batch_id=batch['id'] if batch else None,
                phase_timings=record.get('phase_timings',{}))
            if not record['stop_confirmed']:self.stop_error='STOP_unconfirmed'
        except Exception as exc:
            if self.capture is not None and self.capture.stop_failed:self.stop_error='STOP_unconfirmed'
            if materialized:
                try:finish_queue(self.store,self.store.snapshot()['revision'],queue_id,'uncertain')
                except Exception:pass
            else:
                # Do not spin on a failing queued item on every scheduler tick.
                def failed(s):
                    entry=next(q for q in s['annotation_queue'] if q['id']==queue_id)
                    if entry['state']=='queued':entry.update(state='uncertain',error_type=type(exc).__name__)
                try:self.store.change(None,'annotation_prepare_failed',dict(queue_id=queue_id),failed)
                except Exception:pass
            self.outcome=dict(status='uncertain',queue_id=queue_id,error_type=type(exc).__name__)

    def stop(self):
        self.store.change(None,'automatic_annotation_pause',{},lambda s:s.update(annotation_paused=True))
        self.cancel.set()
        if self.thread is not None and self.thread.is_alive() and self.capture:
            try:self.capture.stop()
            except Exception:self.stop_error='STOP_unconfirmed';raise
        return dict(cancel_requested=True)

    def resume(self,revision):
        if not self.enabled or self.stop_error:raise ValueError('automatic registration is unavailable')
        return self.store.change(revision,'automatic_annotation_resume',{},lambda s:s.update(annotation_paused=False))

    def retry(self,revision,map_id,queue_ids=None):
        if not self.enabled or self.stop_error:raise ValueError('automatic registration is unavailable')
        with self.lock:
            if self.thread is not None and self.thread.is_alive():raise ValueError('registration is active')
            from registry_annotations import retry_failed
            return retry_failed(self.store,revision,map_id,queue_ids)

    def rebuild(self,revision,instrument_id):
        if not self.enabled or self.stop_error:raise ValueError('自动建档当前不可用')
        with self.lock:
            if self.thread is not None and self.thread.is_alive():raise ValueError('自动建档正在执行')
            return queue_rebuild(self.store,revision,instrument_id)

    def recover(self):
        """Pause every pending motion source before the scheduler can tick."""
        if not self.enabled:return
        state=self.store.snapshot()
        pending=[q for q in state.get('annotation_queue',[]) if q['state'] in ('queued','commissioning')]
        discovery=any(m.get('automatic_registration_requested') and m['status']!='invalidated'
                      for m in state['maps'])
        if not pending and not discovery:return
        # Persist first: even a failing camera STOP must not expose another
        # queued box or an unconsumed discovery request to automatic replay.
        if not state.get('annotation_paused'):
            self.store.change(None,'automatic_annotation_restart_pause',{},
                              lambda s:s.update(annotation_paused=True))
        entries=[q for q in pending if q['state']=='commissioning']
        if not entries:return
        from capture_review_views import motion_lease
        try:
            with motion_lease():
                getattr(self.camera,'halt',self.camera.stop)()
                for entry in entries:
                    finish_queue(self.store,self.store.snapshot()['revision'],entry['id'],'uncertain')
        except Exception:
            self.stop_error='restart_STOP_or_recovery_unconfirmed'

    def close(self):
        self.cancel.set()
        if self.thread:
            self.thread.join(timeout=20)
            if self.thread.is_alive():raise RuntimeError('annotation_worker_shutdown_unconfirmed')
