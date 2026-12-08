"""Finite patrol using automatically commissioned software presets.

Does not infer positions from old panoramas during regular visits. New scene
annotations invalidate the binding and require a new commissioning attempt.
"""
import copy
import math
from pathlib import Path
import threading

from annotation_capture import scene_binding
from capture_round import CaptureRound,round_plan
from references import digest,read_reference_image
from planner import timed_stops
from capture_profile import capture_profile,PROFILES
from ring_capture import close_pose
from scan_capture import ISAPIScanIO
from teaching_io import TeachingIO
from store import Store


def preset_plan(state,map_id,anchor,attempt_id,speed_profile='balanced_v1',patrol_mode='demo'):
    from shared_views import MODES,shared_views
    if patrol_mode not in MODES:raise ValueError('unsupported patrol mode')
    if speed_profile not in PROFILES:raise ValueError('unsupported capture speed profile')
    plan=round_plan(state,map_id,anchor)
    plan.pop('fingerprint')
    plan.update(kind='bounded_software_preset_patrol',attempt_id=attempt_id,
        scene_binding=scene_binding(state,map_id),budget_seconds=max(180,min(600,60+45*len(plan['stops']))),
        maximum_targets=12,source_presets_commissioned=True,
        quality_policy='relative_picture_checks_v1',maximum_quality_retries=1,
        readiness_scope='repeatable_image_capture_not_numeric_reading')
    plan['speed_profile']=speed_profile
    if speed_profile=='balanced_v1':
        ordered,estimate=timed_stops(plan['stops'],anchor)
        points=[anchor]+[s['pose'] for s in ordered]+[anchor]
        plan.update(stops=ordered,algorithm='estimated_time_nearest_neighbor_2opt_bounded_v1',
            angular_cost=round(sum(math.hypot(b['pan']-a['pan'],b['tilt']-a['tilt']) for a,b in zip(points,points[1:])),4),
            estimated_motion_seconds=estimate,estimated_cost_not_measured=True,cost_includes_zoom=True,
            cost_includes_return=True,transit_settle_policy='endpoint_only_v1',
            transition_policy='hold_zoom_then_target_at_endpoint_v1')
        # Two accepted new observations remain mandatory. Extra attempts are
        # bounded and only used when focus/exposure quality is rejected.
        plan['maximum_quality_retries']=2
    if (plan['blocked'] or not plan['stops'] or
            not all(s.get('visit_pose_verified') is True for s in plan['stops'])):
        raise ValueError('all enabled targets need independent commissioned software presets')
    if not next(m for m in state['maps'] if m['id']==map_id)['motion_verified']:
        raise ValueError('scene commissioning is incomplete')
    plan['patrol_mode']=patrol_mode
    if patrol_mode=='daily':
        scene=next(m for m in state['maps'] if m['id']==map_id)
        views,cost=shared_views(plan['stops'],scene['overview']['ring_projection'],anchor)
        by_id={t['id']:t for t in plan['stops']}
        plan.update(shared_views=views,stops=[by_id[key] for v in views for key in v['members']],
                    planned_views=len(views),estimated_shared_motion_seconds=cost,
                    shared_geometry_scope='proposal_requires_two_fresh_identity_and_quality_checks')
        from view_references import select_reference
        for view in views:
            for key in view['members']:
                selected=select_reference(state,plan,by_id[key],view['pose'])
                if selected:by_id[key]['view_reference']=selected
    from view_references import select_reference
    for target in plan['stops']:
        chosen=select_reference(state,plan,target,target['pose'])
        if chosen:target['pose_reference']=chosen
    plan['fingerprint']=digest(plan)
    return plan


def validate_preset(plan,state):
    # Planning is read-only. Do not copy every historical image/reading result
    # whenever a new atomic revision requires revalidation during motion.
    snapshot=dict(state,revision=plan['revision'])
    if plan!=preset_plan(snapshot,plan['map_id'],plan['anchor'],plan['attempt_id'],plan.get('speed_profile','balanced_v1'),plan.get('patrol_mode','demo')):
        raise ValueError('software preset or scene binding changed')
    return copy.deepcopy(plan)


class PresetIO(TeachingIO):
    def __init__(self,camera,project_root,console_root,plan,job_id=None,interlocks=None):
        TeachingIO.__init__(self,camera,project_root,console_root,None)
        self.plan=plan
        self.job_id=job_id
        self.interlocks=interlocks

    def guard(self,cancel):
        self.orientation_guard()
        if cancel.is_set() or self.hard_stop_failed:raise RuntimeError('cancelled_or_STOP_unconfirmed')
        state=self.validated_state(self.plan,validate_preset)
        running=[j['id'] for j in state['jobs'] if j['status']=='running']
        if (self.job_id is None and (running or state['schedule']['enabled'])
                or self.job_id is not None and running!=[self.job_id]):
            raise RuntimeError('patrol_job_ownership_changed')
        if self.interlocks:self.interlocks()

    def preflight(self,plan):
        self.plan=validate_preset(plan,self.state())
        self.guard(threading.Event())
        report=ISAPIScanIO.preflight(self)
        if not close_pose(report['anchor'],plan['anchor']):raise ValueError('patrol_anchor_changed')
        for target in plan['stops']:
            read_reference_image(target['reference'],self.console/'var/inspection-console/images')
        return report

    def locate(self,reference,frame):
        from view_references import same_pose
        target=next((t for t in self.plan['stops'] if t['reference']==reference),None)
        if target and target.get('view_reference') and same_pose(target['view_reference']['source_pose'],frame['pose']):
            return self.locate_view([target],frame,{target['id']:reference['bbox']})[target['id']]
        def check(ref):
            return self.vision(dict(action='locate_saved_pose',source=str(self.source_path(ref)),
                target=str(self.capture_root/frame['path']),bbox=ref['bbox'],
                source_pose=ref['source_pose'],target_pose=frame['pose']))
        cached=target.get('pose_reference') if target else None
        if cached and same_pose(cached['source_pose'],frame['pose']):
            try:answer=check(cached)
            except (OSError,ValueError):answer=dict(status='uncertain',reason='cached_reference_unavailable')
            if answer['status']=='matched_reference':return dict(answer,reference_source='cached')
            result=check(reference)
            return dict(result,reference_source='original',cached_reference_rejected_reason=answer.get('reason'))
        return dict(check(reference),reference_source='original')

    def locate_view(self,targets,frame,predictions):
        from view_references import same_pose
        references=[]
        for target in targets:
            original=target['reference']
            fallback=dict(id=target['id'],source=str(self.source_path(original)),bbox=original['bbox'],
                source_pose=original['source_pose'],sha256=original['sha256'],
                predicted_bbox=predictions[target['id']],reference_source='original')
            chosen=target.get('view_reference')
            if chosen and same_pose(chosen['source_pose'],frame['pose']):
                try:path=self.source_path(chosen)
                except (OSError,ValueError):chosen=None
            else:chosen=None
            if chosen:
                references.append(dict(id=target['id'],source=str(path),bbox=chosen['bbox'],
                    source_pose=chosen['source_pose'],sha256=chosen['sha256'],predicted_bbox=chosen['bbox'],
                    reference_source='cached',fallback=fallback))
            else:references.append(fallback)
        result=self.vision(dict(action='locate_shared_view',target=str(self.capture_root/frame['path']),
            target_pose=frame['pose'],references=references))
        return result['results']

    def assess(self,reference,frame):
        from image_quality import assess
        metrics=self.vision(dict(action='capture_quality',source=str(self.source_path(reference)),
            target=str(self.capture_root/frame['path']),reference_bbox=reference['bbox'],bbox=frame['bbox']))
        return assess(metrics['reference'],metrics['current'],frame['bbox'],frame['width'],frame['height'],frame['center_error'])

    def quality_retry(self,cancel):
        self.guard(cancel)
        wait=1.2 if self.plan.get('speed_profile')=='balanced_v1' else .8
        if cancel.wait(wait):raise RuntimeError('quality_retry_cancelled')

    def evidence(self,frame,directory,instrument_id):
        # Identity regions can be deliberately partial human annotations. Keep
        # their verification unchanged, but retain nearby pixels for viewing
        # and trial reading. This is context, not a proven full-face boundary.
        x,y,r,b=frame['bbox'];w,h=r-x,b-y
        box=[max(0,int(math.floor(x-.4*w))),max(0,int(math.floor(y-.4*h))),
             min(frame['width'],int(math.ceil(r+.4*w))),
             min(frame['height'],int(math.ceil(b+.4*h)))]
        contextual=copy.deepcopy(frame);contextual['bbox']=box
        result=TeachingIO.evidence(self,contextual,directory,instrument_id)
        result.update(identity_bbox=copy.deepcopy(frame['bbox']),crop_bbox=box,
                      crop_policy='identity_region_with_40pct_context_v1',
                      full_face_visibility_verified=False)
        return result

    def review_changed(self):
        try:self.guard(threading.Event());return False
        except Exception:return True

    def move(self,target,cancel):
        self.guard(cancel)
        if close_pose(self.position(),target):self.stop();return
        return TeachingIO.move(self,target,cancel)


def result_for_registry(store,root,result):
    """Save a new photograph; the scheduler owns job mutation and completion."""
    item=copy.deepcopy(result)
    saved=store.save_image(Path(root)/item['image'],item['image_sha256'])
    item['image']=saved['image']
    evidence=item.get('evidence') or {}
    if evidence.get('crop') and evidence.get('crop_sha256'):
        source=Path(root)/evidence['crop']
        if source.is_symlink() or source.resolve().parent!=Path(root).resolve():
            raise ValueError('crop leaves capture directory')
        cropped=store.save_image(source,evidence['crop_sha256'])
        item.update(crop_image=cropped['image'],crop_sha256=cropped['sha256'],
                    crop_source_sha256=item['image_sha256'],
                    crop_bbox=copy.deepcopy(evidence.get('crop_bbox',item.get('bbox'))),
                    crop_policy=evidence.get('crop_policy','identity_region_v1'))
    passed=item['status']=='captured_reference_checked'
    item.update(status='captured' if passed else 'uncertain',
        source_preset_verified=True,visit_pose_verified=passed,
        image_status='software_preset_fresh_reference_checked' if passed else 'software_preset_uncertain_diagnostic',reading=None)
    if item['status']=='captured':
        item['capture_id']=item['image_sha256'][:24]+'-'+item['captured_at']
        if item.get('shared_view_id'):
            item['capture_id']+='-'+item['instrument_id']
            item.update(visit_pose_verified=False,image_status='shared_view_fresh_reference_checked')
    return item


def publish_progress(store,root,key,result):
    """Expose a per-target preview; it is never an accepted scheduler result."""
    item=result_for_registry(store,root,result)
    item['pending_round_completion']=True
    def apply(state):
        job=Store.find(state,'jobs',key)
        if job['status']!='running':return
        if item['instrument_id'] not in job['route']:raise ValueError('unexpected progress target')
        rows=job.setdefault('progress_results',[])
        if any(r['instrument_id']==item['instrument_id'] for r in rows):raise ValueError('duplicate progress target')
        rows.append(item)
    store.change(None,'inspection_image_preview',dict(id=key,instrument_id=item['instrument_id']),apply)


def publish_route(store,key,plan):
    """The recorded route must match the adapter's optimized execution order."""
    ordered=[stop['id'] for stop in plan['stops']]
    def apply(state):
        job=Store.find(state,'jobs',key)
        if (job['status']!='running' or job['mode']!='software_preset_capture'
                or job['map_id']!=plan['map_id'] or len(ordered)!=len(set(ordered))
                or len(job['route'])!=len(ordered) or set(job['route'])!=set(ordered)):
            raise ValueError('execution route differs from the scheduler target set')
        job.update(route=ordered,route_algorithm=plan['algorithm'],
                   route_source='software_preset_execution_plan',
                   estimated_cost_not_measured=plan.get('estimated_cost_not_measured',False))
    return store.change(None,'inspection_execution_route',dict(id=key,algorithm=plan['algorithm']),apply)


class SoftwarePresetAdapter:
    mode='software_preset_capture'

    def __init__(self,store,camera,project_root,console_root):
        self.store,self.camera=store,camera
        self.root,self.console=Path(project_root),Path(console_root)
        self.lock=threading.RLock()
        self.active=None
        self.stop_failed=False
        self.last_summary=None

    def ready(self):
        return self.camera is not None and not self.stop_failed

    def round_budget(self,target_count):
        return max(180,min(600,60+45*target_count))

    def summary(self,job_id):
        with self.lock:
            return copy.deepcopy(self.last_summary['metrics']) if self.last_summary and self.last_summary['job_id']==job_id else None

    def position(self):
        from capture_review_views import motion_lease
        with motion_lease():
            return ISAPIScanIO(self.camera).position()

    def stop(self):
        with self.lock:active=self.active
        if active is None:
            if self.stop_failed:raise RuntimeError('STOP_unconfirmed')
            return
        active.cancel.set()
        try:active.stop()
        except Exception:self.stop_failed=True;raise

    def run_round(self,key,targets,cancel):
        from capture_review_views import motion_lease,check_other_services
        from store import identifier
        state=self.store.snapshot()
        map_id=targets[0]['map_id']
        root=self.root/'var/software-patrol'/key
        with self.lock:self.last_summary=None
        with motion_lease():
            check_other_services()
            anchor=ISAPIScanIO(self.camera).preflight()['anchor']
            job=Store.find(state,'jobs',key)
            plan=preset_plan(state,map_id,anchor,identifier('patrol-attempt'),capture_profile(self.console),job.get('capture_mode','daily'))
            if set(t['id'] for t in plan['stops'])!=set(t['id'] for t in targets):
                raise ValueError('scheduler and preset target lists differ')
            publish_route(self.store,key,plan)
            io=PresetIO(self.camera,self.root,self.console,plan,key,check_other_services)
            from daily_capture import DailyCapture
            runner=DailyCapture if plan['patrol_mode']=='daily' else CaptureRound
            run=runner(io,root,plan,cancel,on_result=lambda r:publish_progress(self.store,root,key,r))
            with self.lock:self.active=run
            try:
                with io.vision_session(cancel):
                    record=run.run()
            finally:
                with self.lock:self.active=None
            checks=[e for e in record['events'] if e['event']=='image_quality_check']
            metrics=dict(fresh_capture_requests=len(record['captures']),quality_checks=len(checks),
                quality_rejections=sum(not e['result']['accepted'] for e in checks),
                quality_passes=sum(e['result']['accepted'] for e in checks),
                capture_elapsed_seconds=record['elapsed_seconds'],stop_confirmed=record['stop_confirmed'],
                returned_pose=record.get('restored_pose'),phase_timings=record.get('phase_timings',{}),
                image_worker=io.image_worker_metrics,movement=io.motion_metrics,capture_speed_profile=plan['speed_profile'],
                capture_mode=plan['patrol_mode'],planned_views=plan.get('planned_views',len(targets)),
                shared_captured=sum(bool(r.get('shared_view_id')) for r in record['results']),
                shared_fallbacks=sum(e['event']=='shared_view_fallback' for e in record['events']),
                shared_view_retries=sum(e['event']=='shared_view_retry' for e in record['events']),
                cached_reference_captures=sum(r.get('reference_basis')=='cached' for r in record['results']))
            with self.lock:self.last_summary=dict(job_id=key,metrics=metrics)
            if not record['stop_confirmed']:
                self.stop_failed=True;raise RuntimeError('STOP_unconfirmed')
            if record['status'] not in ('completed','completed_with_errors'):
                raise RuntimeError('finite_preset_patrol_'+record['status'])
            rows=[result_for_registry(self.store,root,r) for r in record['results']]
            if record['status']=='completed':
                from view_references import entries_for,install_entries
                install_entries(self.store,plan,entries_for(plan,rows,key,record['stop_confirmed']))
        # Release the motion lease only after the round returned and stopped.
        for row in rows:yield row
