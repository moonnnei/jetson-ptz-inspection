"""Cross-pose appearance checks for proposed shared views; OpenCV 3/Python 2."""
from __future__ import division
import os
import cv2
import numpy as np
from geometry import align,prepare
from relocalize import locate,reject_overlaps
from fixed_revisit import locate_saved_pose,checked_pose,competing_peak

_cache={}


def match_one(ref,target,observed,features,read):
        source_pose=checked_pose(ref['source_pose']);name=ref['source']
        if name not in _cache:
            if len(_cache)>=12:_cache.clear()
            source=read(name);_cache[name]=(source,None)
        source,source_features=_cache[name]
        result=dict(status='uncertain',reason='shared_pose_outside_budget',bbox=None)
        ratio=observed['zoom']/source_pose['zoom']
        if (abs(observed['pan']-source_pose['pan'])>25 or abs(observed['tilt']-source_pose['tilt'])>12
                or not .85<=ratio<=1.15):return result
        if all(abs(observed[a]-source_pose[a])<=v for a,v in (('pan',.3),('tilt',.3),('zoom',.05))):
            result=locate_saved_pose(source,target,ref['bbox'],source_pose,observed)
        else:
            if source_features is None:
                source_features=prepare(source);_cache[name]=(source,source_features)
            if not features:features.append(prepare(target))
            registration=align(source,target,source_features,features[0],area_limits=(.2,5.))
            if registration.get('accepted') and not .7<=registration['area_ratio']/(ratio*ratio)<=1.3:
                registration=dict(accepted=False,reason='shared_optical_scale_inconsistent')
            result=locate(source,target,ref['bbox'],registration)
            if result['status']=='matched_reference':
                competition=competing_peak(source,target,ref['bbox'],np.asarray(registration['matrix']),result['quadrilateral'])
                result['competition']=competition
                if not competition['accepted']:result.update(status='uncertain',reason=competition['reason'],bbox=None)
        if result['status']=='matched_reference':
            a=result['bbox'];p=ref['predicted_bbox']
            dx=abs((a[0]+a[2]-p[0]-p[2])/2.);dy=abs((a[1]+a[3]-p[1]-p[3])/2.)
            if dx>max(80.,(p[2]-p[0])*.6) or dy>max(80.,(p[3]-p[1])*.6):
                result.update(status='uncertain',reason='shared_angular_prediction_disagrees',bbox=None)
        result.update(strategy='shared_view_scene_and_local_appearance_v1',motion_authorized=False,
                      reference_source=ref.get('reference_source','original'),
                      verification_reference_sha256=ref.get('sha256'))
        return result


def locate_many(request,read):
    refs=request['references']
    if not isinstance(refs,list) or not 1<=len(refs)<=12:raise ValueError('finite shared reference list required')
    target=read(request['target']);observed=checked_pose(request['target_pose'])
    features=[];results=[];ids=[]
    for ref in refs:
        key=ref['id']
        if not isinstance(key,(str,type(u''))) or key in ids:raise ValueError('duplicate shared target')
        ids.append(key)
        result=match_one(ref,target,observed,features,read)
        if result['status']!='matched_reference' and ref.get('fallback'):
            first=result.get('reason')
            result=match_one(ref['fallback'],target,observed,features,read)
            result['view_reference_fallback_reason']=first
        results.append(result)
    reject_overlaps(results)
    return dict(results=dict(zip(ids,results)))
