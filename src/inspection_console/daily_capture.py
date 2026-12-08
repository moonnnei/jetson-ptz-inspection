"""One fresh frame pair can satisfy several independently checked meters."""
import copy
import time
from capture_round import CaptureRound
from teaching import centered
from store import bbox


class DailyCapture(CaptureRound):
    def visits(self):
        targets={t['id']:t for t in self.plan['stops']}
        for view in self.plan['shared_views']:
            if len(view['members'])==1 and view['pose']==targets[view['members'][0]]['pose']:
                target=targets[view['members'][0]];started=time.monotonic()
                self.event('target_started',instrument_id=target['id'])
                yield target,self.visit(target),time.monotonic()-started
                continue
            started=time.monotonic();self.event('shared_view_started',view_id=view['id'],members=view['members'])
            accepted=self.visit_view(view,targets)
            shared_elapsed=time.monotonic()-started
            for key in view['members']:
                target=targets[key]
                if key in accepted:
                    accepted[key]['elapsed_scope']='shared_view_not_additive_across_members'
                    yield target,accepted[key],shared_elapsed
                else:
                    self.check();self.event('shared_view_fallback',view_id=view['id'],instrument_id=key)
                    retry_started=time.monotonic()
                    result=self.visit(target)
                    result.update(shared_view_fallback=True,attempted_shared_view=view['id'])
                    yield target,result,time.monotonic()-retry_started

    def visit_view(self,view,targets):
        self.state['active_target']=', '.join(view['members']);self.persist()
        self.travel(view['pose'],'shared_view_transit')
        passed={key:[] for key in view['members']}
        blocked=set()
        ever_passed=set()
        # Two independent fresh requests for the view, not two per instrument.
        required=self.plan['frames_per_target']
        maximum=required+self.plan.get('maximum_quality_retries',0)
        for attempt in range(maximum):
            pending=[key for key in view['members'] if len(passed[key])<required and key not in blocked]
            if not pending:break
            if attempt>=required:
                # A partially recovered group gets a bounded same-view retry;
                # repeated failure with no usable observation falls back instead.
                if not any(key in ever_passed for key in pending):break
                self.event('shared_view_retry',view_id=view['id'],attempt=attempt+1,members=pending)
                wait=getattr(self.io,'quality_retry',None)
                if wait:self.measured('focus_retry_wait',wait,self.cancel)
            self.check()
            frame=self.measured('capture_and_normalize',self.io.capture,self.root,len(self.state['captures'])+1,self.cancel)
            self.check()
            if frame['received_monotonic']<self.started or time.monotonic()-frame['received_monotonic']>15:
                raise RuntimeError('stale_shared_capture')
            if any(f['path']==frame['path'] for f in self.state['captures']):raise RuntimeError('duplicate_shared_capture')
            if any(abs(frame['pose'][k]-view['pose'][k])>v for k,v in (('pan',.3),('tilt',.3),('zoom',.05))):
                raise RuntimeError('shared_pose_not_reached')
            frame.update(purpose='shared_view_fresh_reference_check',view_id=view['id'],instrument_ids=pending)
            self.state['captures'].append(frame);self.persist()
            rows=self.measured('identity_match',self.io.locate_view,[targets[k] for k in pending],frame,view['projected_boxes'])
            self.check()
            if set(rows)!=set(pending):raise RuntimeError('shared_worker_omitted_targets')
            frame['target_checks']={}
            for key in pending:
                match=rows[key];check=dict(match=match)
                frame['target_checks'][key]=check
                self.event('appearance_check',instrument_id=key,frame=frame['path'],view_id=view['id'],result=match)
                if match['status']!='matched_reference':
                    passed[key]=[]
                    if match.get('reason') in ('multiple_ids_share_local_region','repeated_appearance_ambiguous','competing_meter_appearance'):
                        blocked.add(key)
                    continue
                region=bbox(match['bbox'],frame['width'],frame['height'])
                ok,error=centered(region,frame['width'],frame['height'],[.035,.04])
                observation=copy.deepcopy(frame)
                observation.pop('target_checks',None)
                observation.update(instrument_id=key,bbox=region,centered=ok,center_error=error,match=match)
                assessment=self.measured('quality_check',self.io.assess,targets[key]['reference'],observation);self.check()
                check['quality']=assessment
                self.event('image_quality_check',instrument_id=key,frame=frame['path'],view_id=view['id'],result=assessment)
                ref=targets[key]['reference'];minimum=.85*min(ref['bbox'][2]-ref['bbox'][0],ref['bbox'][3]-ref['bbox'][1])
                if assessment['accepted'] and min(region[2]-region[0],region[3]-region[1])>=max(128.,minimum):
                    observation['quality_assessment']=assessment;passed[key].append(observation);ever_passed.add(key)
            self.persist()
        # Never let the same physical image region satisfy two instrument IDs.
        results={}
        for key,observations in passed.items():
            if len(observations)!=self.plan['frames_per_target']:continue
            last=max(observations,key=lambda f:f['quality_assessment']['current_metrics']['sharpness'])
            evidence=self.measured('evidence_and_crop',self.io.evidence,last,self.root,key);self.check()
            results[key]=dict(instrument_id=key,status='captured_reference_checked',image=last['path'],
                image_sha256=last['sha256'],pose=last['pose'],bbox=last['bbox'],captured_at=last['captured_at'],
                center_error=last['center_error'],optical_zoom=last['pose']['zoom'],evidence=evidence,
                matching_fresh_observations=len(observations),quality=last['quality_assessment'],reading=None,
                visit_pose_verified=False,shared_view_id=view['id'],shared_view_members=view['members'],
                source_frame_id=last['sha256']+'-'+last['captured_at'],target_preset_pose=targets[key]['pose'],
                image_status='shared_view_two_fresh_reference_checks',acquisition_strategy='daily_shared_view_v1')
            results[key]['reference_basis']='cached' if any(f['match'].get('reference_source')=='cached' for f in observations) else 'original'
        return results
