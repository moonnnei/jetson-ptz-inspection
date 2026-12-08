# -*- coding: utf-8 -*-
"""Image-only classical reading worker; Python 2.7/3, no camera or network."""
from __future__ import division,print_function,unicode_literals
import argparse,hashlib,json,math,os,re,sys,time
import cv2
import numpy as np
import classical_core as core
import best_effort

ENGINE='classical_6l2_zero_v1'
cv2.setNumThreads(1)
try:os.nice(8)
except (AttributeError,OSError):pass

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode('utf8')).hexdigest()
def checked_image(root,name,expected):
    if not re.match(r'^[a-f0-9]{64}\.(jpg|png)$',name or '') or name.split('.')[0]!=expected:raise ValueError('invalid_image_binding')
    path=os.path.join(root,'images',name)
    if os.path.islink(path) or os.path.realpath(os.path.dirname(path))!=os.path.realpath(os.path.join(root,'images')):raise ValueError('image_path_rejected')
    with open(path,'rb') as f:raw=f.read(10000001)
    if len(raw)>10000000 or hashlib.sha256(raw).hexdigest()!=expected:raise ValueError('image_hash_mismatch')
    image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
    if image is None or max(image.shape[:2])>4096:raise ValueError('invalid_reading_image')
    return image
def sanitize(value):
    if isinstance(value,dict):return {str(k):sanitize(v) for k,v in value.items() if not str(k).startswith('_')}
    if isinstance(value,(list,tuple)):return [sanitize(v) for v in value]
    if isinstance(value,np.ndarray):return sanitize(value.tolist())
    if isinstance(value,np.integer):return int(value)
    if isinstance(value,np.floating):value=float(value)
    if isinstance(value,float) and not np.isfinite(value):return None
    return value
def diagnostic(root,image,profile,result):
    scale=3.;canvas=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
    pivot=np.asarray(profile['pivot_s'],float)/core.S*scale
    angle=result.get('angle_deg');p=tuple(int(round(x)) for x in pivot)
    cv2.circle(canvas,p,5,(0,0,255),-1)
    radius=profile['radius_s']/core.S*scale
    for a in (profile['arc_start_deg'],profile['arc_end_deg']):
        ar=math.radians(a);q=(int(round(pivot[0]+radius*math.cos(ar))),int(round(pivot[1]+radius*math.sin(ar))))
        cv2.line(canvas,p,q,(0,180,255),1)
    if angle is not None:
        ar=math.radians(angle);q=(int(round(pivot[0]+.7*radius*math.cos(ar))),int(round(pivot[1]+.7*radius*math.sin(ar))))
        cv2.line(canvas,p,q,(0,0,255),2)
    cv2.putText(canvas,'EXPERIMENTAL / '+result['status'],(6,24),cv2.FONT_HERSHEY_SIMPLEX,.48,(0,0,255),1)
    ok,buffer=cv2.imencode('.png',canvas)
    if not ok:raise ValueError('diagnostic_encode_failed')
    raw=buffer.tobytes();sha=hashlib.sha256(raw).hexdigest();name=sha+'.png';path=os.path.join(root,'images',name)
    if os.path.islink(path):raise ValueError('diagnostic_symlink_rejected')
    if not os.path.exists(path):
        temporary=path+'.reading-'+str(os.getpid())
        with open(temporary,'wb') as f:f.write(raw)
        os.rename(temporary,path)
    return name
def read(root,request,cache):
    started=time.time();profile=request['profile'];target=request['target']
    if profile['engine'] not in (ENGINE,'gauge_profile_v2') or profile['schema_version']!=1:raise ValueError('unsupported_profile')
    checked=dict(profile);expected=checked.pop('sha256')
    if digest(checked)!=expected:raise ValueError('profile_hash_mismatch')
    image=checked_image(root,target['crop_image'],target['crop_sha256'])
    reference=checked_image(root,profile['reference']['crop_image'],profile['reference']['crop_sha256'])
    base=dict(engine=ENGINE,reading_verified=False,scope='experimental_not_accuracy_validated',
        reference_zero_confirmed=profile['zero_confirmed'],profile_sha256=expected,opencv=cv2.__version__,
        crop_sha256=target['crop_sha256'],value=None,unit=profile['unit'],diagnostic_image=None)
    if profile['engine']=='gauge_profile_v2':
        from gaugeid import read as gauge_read
        gauge=profile['gauge_profile']
        result=gauge_read.read_file(gauge,os.path.join(root,'images',target['crop_image']),
            options=dict(reference_path=os.path.join(root,'images',profile['reference']['crop_image']),allow_suggested=True),
            expected_sha256=target['crop_sha256'])
        result.update(engine='gauge_profile_v2',reading_verified=False,scope='experimental_not_accuracy_validated',
            crop_sha256=target['crop_sha256'],profile_sha256=expected,unit=profile['unit'])
        raw=result.get('diagnostics',{}).get('raw_value')
        if result.get('status')=='unreadable' and best_effort.finite(raw):
            factor=(gauge.get('display',{}).get('multiplier') or {}).get('factor',1.)
            result=best_effort.quantized(raw*factor,profile['range_min'],profile['range_max'],
                'gauge_pointer_range_projection',result)
        return sanitize(result)
    if not profile['zero_confirmed']:
        base.update(status='uncalibrated',reason='zero_reference_not_confirmed');return base
    if profile['range_min'] is None or profile['range_max'] is None:
        base.update(status='uncalibrated',reason='range_required');return base
    if expected not in cache:
        p=core.build_profile(core.to_gray(reference),'runtime-reading-v1',profile['instrument_id'],
            profile['reference']['capture_id'],profile['reference']['crop_sha256'])
        # The operator explicitly confirmed this freshly photographed zero.
        # Keep the observed upper endpoint; record all family-prior fallbacks.
        p['arc_start_deg']=p['zero_angle_deg'];p['arc_span_deg']=p['arc_end_deg']-p['arc_start_deg']
        if not 40.<=p['arc_span_deg']<=130.:p.update(valid=False,invalid_reason='calibration_arc_invalid')
        # A pivot explicitly diagnosed as far from the reference pointer cannot
        # anchor its zero angle. Legacy OpenCV can select a different line.
        if 'pointer_centerline' not in p['pivot_source']:
            p.update(valid=False,invalid_reason='reference_pointer_pivot_inconsistent')
        if p['valid']:
            # Sanity check of calibration only; never count this as a successful
            # evaluation sample or as evidence of numeric accuracy.
            check=core.read_sample(core.to_gray(reference),core.to_gray(reference),p,0.,1.,'ratio','zero_reference_sanity')
            if check.get('status')!='accepted' or check.get('value')!=0:
                p.update(valid=False,invalid_reason='reference_zero_self_check_failed')
        if len(cache)>=64:cache.clear()
        cache[expected]=p
    p=cache[expected]
    result=core.read_sample(core.to_gray(image),core.to_gray(reference),p,
        profile['range_min'],profile['range_max'],profile['unit'],profile['range_source'])
    aligned=result.pop('_warped',None)
    if result.get('status')=='accepted':
        angle=float(result['angle_deg']);start=p['arc_start_deg'];span=p['arc_span_deg']
        while angle<start-180:angle+=360
        while angle>start+180:angle-=360
        ratio=(angle-start)/span;result['raw_ratio']=ratio
        # Do not retain the research prototype's -20% zero slack / +5% cap.
        if ratio < -1.5/span or ratio > 1.:
            result.update(status='unreadable',value=None,reason='pointer_outside_calibrated_range')
    result=best_effort.estimate(image,reference,p,profile,result)
    base.update({k:result.get(k) for k in ('status','value','reason','angle_deg','ratio','raw_ratio','confidence','zero',
        'precision_step','degradation','original_result')})
    if base['status'] not in ('accepted','estimated'):base['value']=None
    base.update(arc_source=p['arc_source'],pivot_source=p['pivot_source'],
        zero_deadband_deg=1.5,profile_valid=p['valid'],elapsed_ms=1000*(time.time()-started))
    if p['valid']:
        view=cv2.cvtColor(aligned,cv2.COLOR_GRAY2BGR) if aligned is not None else image
        base['diagnostic_image']=diagnostic(root,view,p,base)
    return sanitize(base)
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True);parser.add_argument('--serve',action='store_true')
    args=parser.parse_args();cache={};root=os.path.realpath(args.root)
    if not os.path.isdir(os.path.join(root,'images')):raise ValueError('image_root_missing')
    for raw in iter(sys.stdin.readline,''):
        if len(raw)>200000 or not raw.endswith('\n'):raise ValueError('request_budget_exceeded')
        message=json.loads(raw)
        if message.get('protocol')!=1 or not isinstance(message.get('request'),dict):raise ValueError('invalid_protocol')
        try:response=dict(protocol=1,id=message['id'],ok=True,result=read(root,message['request'],cache))
        except Exception as e:response=dict(protocol=1,id=message['id'],ok=True,result=dict(status='error',value=None,reason=type(e).__name__,engine=ENGINE,reading_verified=False))
        print(json.dumps(response,allow_nan=False,ensure_ascii=True));sys.stdout.flush()
        if not args.serve:break
if __name__=='__main__':main()
