# -*- coding: utf-8 -*-
"""Image-evidenced low-resolution estimates; preserve strict results separately."""
from __future__ import division
import math
import cv2
import numpy as np
import classical_core as core

POLICY='image_best_effort_v1'


def finite(v):return isinstance(v,(int,float,np.floating,np.integer)) and not isinstance(v,bool) and np.isfinite(v)


def quantized(raw,lo,hi,method,strict,extra=None):
    if not all(finite(x) for x in (raw,lo,hi)) or hi<=lo:return strict
    # Resolution is a display/estimation step, NOT a measured error bound.
    step=(hi-lo)/50.
    clipped=max(lo,min(hi,float(raw)))
    value=lo+math.floor((clipped-lo)/step+.5)*step
    result=dict(strict)
    result.update(status='estimated',value=round(max(lo,min(hi,value)),9),reading_verified=False,
        reason='best_effort_estimate',precision_step=step,
        degradation=dict(policy=POLICY,method=method,raw_value=float(raw),
            range_projected=not lo<=raw<=hi,step_is_error_bound=False,
            original_status=strict.get('status'),original_reason=strict.get('reason')),
        original_result={k:strict.get(k) for k in ('status','value','reason','angle_deg','ratio','raw_ratio','confidence')})
    if extra:result['degradation'].update(extra)
    return result


def estimate(image,reference,p,profile,strict):
    if strict.get('status')!='unreadable':return strict
    lo,hi=profile['range_min'],profile['range_max']
    if not all(finite(x) for x in (lo,hi)) or hi<=lo:return strict
    gray=core.to_gray(image);ref=core.to_gray(reference)
    if min(gray.shape)<24 or float(np.std(gray))<4:return strict
    span=p.get('arc_span_deg');start=p.get('arc_start_deg');angle=strict.get('angle_deg')
    if finite(angle) and finite(start) and finite(span) and 40<=span<=130:
        offset=(float(angle)-start+180)%360-180
        return quantized(lo+offset/span*(hi-lo),lo,hi,'existing_pointer_range_projection',strict)
    # Retain current image evidence even when tick/pivot calibration was rejected.
    reg=core.register(ref,gray)
    if reg.get('ok'):gray=reg['warped'];alignment='reference_registration'
    else:
        gray=cv2.resize(gray,(ref.shape[1],ref.shape[0]),interpolation=cv2.INTER_AREA)
        alignment='same_saved_pose_and_crop_assumed'
    a,b=core.prep(ref),core.prep(gray)
    h,w=a.shape;prior=(core.PRIOR_PIVOT[0]*w,core.PRIOR_PIVOT[1]*h)
    first=core.detect_pointer_line(a,prior,min_len_frac=.12,near_frac=.18,angle_window=(150.,220.),y_band=(.5,.9))
    second=core.detect_pointer_line(b,prior,min_len_frac=.12,near_frac=.18,angle_window=(140.,345.))
    if first is None or second is None:return strict
    # Compare line axes rather than the uncertain hidden pivot-to-tip segment.
    axis=lambda q:math.degrees(math.atan2(q['dir'][1],q['dir'][0]))%180.
    delta=axis(second)-axis(first)
    while delta < -30:delta+=180
    while delta > 150:delta-=180
    family=not finite(span) or not 40<=span<=130
    span=90. if family else float(span)
    return quantized(lo+delta/span*(hi-lo),lo,hi,'reference_relative_pointer_axis',strict,
        dict(alignment=alignment,reference_axis_deg=axis(first),current_axis_deg=axis(second),
             delta_deg=delta,span_deg=span,family_span_assumed=family,
             reference_line=first,current_line=second))
