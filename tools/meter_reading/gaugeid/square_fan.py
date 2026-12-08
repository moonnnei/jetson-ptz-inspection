"""Automatic square, positive fan-scale A/V reader. No operator zero/range.

Uses printed numbers + radial tick concurrency; the needle is never used to
infer a range endpoint. Missing printed zero uses a declared 90-degree family
prior and is returned as estimated, not as a metrology-validated measurement.
Negative/centre-zero/multiple-scale meters are outside this engine's scope.
"""
from __future__ import division
import hashlib,itertools,json,math
import cv2
import numpy as np
from . import geometry,imageio,infer,tokens as tk,pointer_axis

ENGINE='square_fan_auto_v1'

def scale_numbers(numbers,pivot):
    """A split must span separate labels, not two halves of a normal '150'."""
    result=[]
    for row in numbers:
        if not row.get('split'):
            result.append(row);continue
        siblings=[other for other in numbers if other.get('split') and
            other.get('split_of')==row.get('split_of') and other.get('quad')==row.get('quad') and
            other.get('variant')==row.get('variant') and other.get('split_index')!=row.get('split_index')]
        angle=geometry.angle_deg(pivot[1],pivot[0],row['cy'],row['cx'])
        if any(geometry.ang_diff(angle,geometry.angle_deg(pivot[1],pivot[0],s['cy'],s['cx']))>=8.
                for s in siblings):result.append(row)
    return result

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),
        ensure_ascii=True,allow_nan=False).encode('utf8')).hexdigest()

def line_candidates(gray,bh):
    h,w=gray.shape
    rows=geometry.line_components(bh,thr=50,min_len=3,max_area=450,
        min_elong=2.5,max_len_frac=.2,max_thickness=6)
    segs=cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(gray)[0]
    if segs is not None:
        for x1,y1,x2,y2 in segs[:,0]:
            length=math.hypot(x2-x1,y2-y1)
            if .015*w<length<.16*w:
                rows.append(dict(center=[float((x1+x2)/2),float((y1+y2)/2)],
                    dir=[float((x2-x1)/length),float((y2-y1)/length)],length=length,area=length*2))
    return rows

def choose_frame(gray,bh,tokens):
    h,w=gray.shape;tokens=list(tokens)
    # A solitary O/D on the scale is an OCR hypothesis for a zero glyph, not
    # a blanket string replacement: the joint radial/monotone fit must select it.
    for t in list(tokens):
        confused={'O':'0','D':'0','o':'0','B':'8','S':'5','Z':'2'}
        clean=t['text'].strip().strip('.,:')
        if clean in confused:
            tokens.append(dict(t,text=confused[clean],raw_text=t['text'],score=t.get('score',0)*.8,origin='ocr_digit_confusion'))
        elif 2<=len(t['text'].strip())<=4 and tk.kind_of(t).get('kind') not in ('model','unit'):
            table={'O':'0','D':'0','o':'0','I':'1','l':'1','L':'1','S':'5','B':'8','Z':'2'}
            raw=t['text'].strip();fixed=''.join(table.get(c,c) for c in raw)
            if fixed!=raw and fixed.isdigit() and not fixed.startswith('0'):
                tokens.append(dict(t,text=fixed,raw_text=raw,score=t.get('score',0)*.75,origin='ocr_numeric_confusion'))
    nums,units,other=infer.build_candidates(tokens)
    nums=[n for n in nums if n.get('score',0)>=.65]
    unit=infer.infer_unit_type(units,other,nums)['unit']['unit']
    if unit not in ('A','V'):raise ValueError('automatic_family_requires_A_or_V')
    if any(n['value']<0 and n.get('score',0)>.8 for n in nums):
        raise ValueError('negative_scale_not_supported')
    comps=line_candidates(gray,bh);pivots=[]
    vote=geometry.vote_pivot(comps,w,h,region=(.72*w,.72*h,.46*min(w,h)),
        max_comps=220,cell=3,max_pairs=30000)
    if vote:
        pivots.extend([vote['center'],geometry.refine_pivot_ls(comps,vote['center'],tol=2)['center']])
    # Numeric circles are hypotheses only. Tick concurrence decides between
    # them, so a model/date OCR token cannot win just by adding a fourth number.
    numeric=sorted(nums,key=lambda n:-n.get('score',0))[:18]
    for triple in itertools.combinations(numeric,3):
        fit=geometry.fit_circle_ls([(t['cx'],t['cy']) for t in triple])
        if fit and .4*w<fit[0]<1.1*w and .4*h<fit[1]<1.1*h:pivots.append(fit[:2])
    for x in np.arange(.6,.96,.07):
        for y in np.arange(.6,.96,.07):pivots.append([x*w,y*h])
    best=None
    for p in pivots:
        chain,_=infer.select_chain(scale_numbers(nums,p),p,slope_limit=8.,minimum_span=20.)
        if not chain or len(chain['seq'])<2:continue
        if chain['direction']!='cw' or not 20<=chain['span_deg']<=125:continue
        # This declared family is upright: its scale runs from left to top.
        # Reject a spurious OCR circle built from text below/right of the dial.
        if not all(150<=s['angle']<=300 for s in chain['seq']):continue
        if not 240<=chain['seq'][-1]['angle']<=295:continue
        r=float(np.median([s['radius'] for s in chain['seq']]))
        bins=set()
        for c in comps:
            dx=c['center'][0]-p[0];dy=c['center'][1]-p[1];rad=math.hypot(dx,dy)
            dist=abs(dx*c['dir'][1]-dy*c['dir'][0])
            if .92*r<rad<1.5*r and dist<max(1.8,.006*w):
                bins.add(int(geometry.angle_deg(p[1],p[0],c['center'][1],c['center'][0])/3))
        score=chain['score']+.8*len(bins)
        if len(chain['seq'])==2 and len(bins)<10:continue
        if best is None or score>best['score']:
            best=dict(pivot=list(map(float,p)),radius=r,unit=unit,score=float(score),tick_bins=len(bins),
                labels=[dict(value=float(s['value']),angle=float(s['angle']),text=s['token']['text'],
                    score=float(s['token'].get('score',0)),raw_text=s['token'].get('split_of',s['token'].get('raw_text',s['token']['text'])),
                    origin='ocr_merged_scale_split' if s['token'].get('split') else s['token'].get('origin','ocr')) for s in chain['seq']])
    if best is None or best['tick_bins']<6:raise ValueError('automatic_scale_geometry_insufficient')
    # Unit belongs to this fitted dial, not to the most frequent A/V anywhere
    # in a context crop (which can include an adjacent meter).
    p=best['pivot'];r=best['radius']
    local=[u for u in units if u.get('unit') in ('A','V') and
           -2.1<(u['cx']-p[0])/r<-.35 and -2.1<(u['cy']-p[1])/r<-.35]
    if not local:raise ValueError('automatic_unit_not_associated_with_target')
    chosen=min(local,key=lambda u:((u['cx']-p[0])/r+1.05)**2+
        ((u['cy']-p[1])/r+1.22)**2+.1*(1-u.get('score',0)))
    best['unit']=chosen['unit'];best['unit_evidence']={k:chosen.get(k) for k in ('text','cx','cy','score','quad')}
    return best

def tick_peaks(bh,p,r,labels):
    a0=min(t['angle'] for t in labels)-80;a1=max(t['angle'] for t in labels)+12
    angles=np.arange(a0,a1,.15);rs=np.linspace(1.13*r,1.29*r,25)
    xx=(p[0]+rs[:,None]*np.cos(np.radians(angles))[None,:]).astype('float32')
    yy=(p[1]+rs[:,None]*np.sin(np.radians(angles))[None,:]).astype('float32')
    vals=cv2.remap(bh,xx,yy,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT)
    prof=np.percentile(vals,60,axis=0).astype('float32')
    base=cv2.morphologyEx(prof[None,:],cv2.MORPH_OPEN,np.ones((1,35),np.uint8)).ravel()
    signal=np.convolve(prof-base,[.2,.6,.2],mode='same')
    on=signal>=max(18,float(np.percentile(signal,95))*.3);groups=[];start=None
    for i,active in enumerate(on):
        if active and start is None:start=i
        if start is not None and (not active or i==len(on)-1):
            end=i if not active else i+1
            if end-start>=2:
                k=start+int(np.argmax(signal[start:end]))
                groups.append(dict(angle=float(angles[k]),strength=float(signal[k]),width=(end-start)*.15))
            start=None
    return groups

def build(image,tokens,image_sha256):
    gray=imageio.to_gray(image);h,w=gray.shape;kernel=max(9,int(w*.045))|1
    bh=imageio.blackhat(gray,kernel=kernel);f=choose_frame(gray,bh,tokens)
    labels=f['labels'];peaks=tick_peaks(bh,f['pivot'],f['radius'],labels)
    def snap(a):
        near=min(peaks,key=lambda t:abs(t['angle']-a)) if peaks else None
        return near['angle'] if near and abs(near['angle']-a)<=3. else a
    anchors=[dict(angle=snap(t['angle']),value=t['value']) for t in labels]
    zero=next((a for a in anchors if a['value']==0),None);zero_source='printed_zero'
    if zero is None:
        # Limited family fallback. No pointer image/angle or operator zero state
        # is an input to this endpoint decision; its assumption stays in JSON.
        end=anchors[-1]['angle'];first=anchors[0]['angle']
        candidates=[t for t in peaks if 75<end-t['angle']<115 and t['angle']<first-4]
        if not candidates:raise ValueError('automatic_zero_endpoint_missing')
        a=min(candidates,key=lambda t:abs((end-t['angle'])-90)/20.
            -min(t['strength'],255)/200.-.3*t['width'])['angle']
        zero=dict(angle=a,value=0.);anchors.insert(0,zero);zero_source='positive_90deg_family_tick_prior'
    if not 55<=anchors[-1]['angle']-anchors[0]['angle']<=125:
        raise ValueError('automatic_family_span_invalid')
    # Dynamic printed anchors, not global angle/max multiplication. A tick-index
    # map is used only when all printed intervals independently support it.
    ticks=sorted(t['angle'] for t in peaks if anchors[0]['angle']-.5<=t['angle']<=anchors[-1]['angle']+.5)
    indices=[int(np.argmin(np.abs(np.asarray(ticks)-a['angle']))) for a in anchors] if ticks else []
    slopes=[]
    for i in range(1,len(anchors)):
        gap=indices[i]-indices[i-1] if indices else 0
        if gap>0:slopes.append((anchors[i]['value']-anchors[i-1]['value'])/gap)
    use_ticks=(len(slopes)==len(anchors)-1 and min(slopes)>0 and max(slopes)/min(slopes)<1.25)
    f.update(schema='square-fan-profile/1',engine=ENGINE,image_sha256=image_sha256,image_size=[w,h],
        anchors=anchors,zero_source=zero_source,range_min=0.,range_max=max(a['value'] for a in anchors),
        mapping='tick_index_piecewise' if use_ticks else 'printed_anchor_piecewise',
        ticks=ticks if use_ticks else [],kernel=kernel,assumptions=['positive_single_scale_square_fan_A_V'],
        accuracy_validated=False,physical_zero_reference_used=False)
    f['sha256']=digest(f);return f

def read(image,profile):
    copy=dict(profile);expected=copy.pop('sha256',None)
    if expected!=digest(copy):raise ValueError('automatic_profile_hash_mismatch')
    gray=imageio.to_gray(image);h,w=gray.shape
    if [w,h]!=profile['image_size']:raise ValueError('automatic_profile_image_size_changed')
    bh=imageio.blackhat(gray,kernel=profile['kernel']);a=profile['anchors'];p=profile['pivot'];r=profile['radius']
    ptr=pointer_axis.detect(gray,bh,p,a[0]['angle'],a[-1]['angle'],1.2*r,profile.get('ocr_tokens',()))
    if ptr is None:
        ptr=geometry.detect_pointer(gray,bh,p,a[0]['angle'],a[-1]['angle'],1.2*r,work_scale=2.,angle_margin=7.)
        # A weak, isolated LSD edge must not override strong radial evidence.
        radial=ptr.get('radial') or {}
        if ptr.get('radial_ok') and ptr.get('line') and (ptr.get('support_frac') or 0)<.3:
            support=geometry._support(bh,p,1.2*r,radial['angle'])
            if support>.45:
                ptr.update(angle_deg=radial['angle'],source='radial_over_weak_line',support_frac=support)
    needle=ptr.get('angle_deg')
    if needle is None:raise ValueError('automatic_pointer_missing')
    needle=geometry.unwrap_near(needle,.5*(a[0]['angle']+a[-1]['angle']))
    xs=[t['angle'] for t in a];ys=[t['value'] for t in a]
    if profile['mapping']=='tick_index_piecewise' and xs[0]<=needle<=xs[-1]:
        ticks=profile['ticks'];idx=[int(np.argmin(np.abs(np.asarray(ticks)-x))) for x in xs]
        needle_index=float(np.interp(needle,ticks,list(range(len(ticks)))))
        raw=float(np.interp(needle_index,idx,ys))
    else:
        if needle<xs[0]:i=0
        elif needle>xs[-1]:i=len(xs)-2
        else:i=max(0,min(len(xs)-2,int(np.searchsorted(xs,needle))-1))
        raw=ys[i]+(needle-xs[i])*(ys[i+1]-ys[i])/(xs[i+1]-xs[i])
    # The visible card uses a finite best effort; raw evidence is retained.
    value=max(profile['range_min'],min(profile['range_max'],raw))
    # Decimal places are display rounding, never an accuracy certificate. Do not
    # print hundredths of a volt from a dial only ~200 native pixels wide.
    minimum=.002*(profile['range_max']-profile['range_min'])
    box=profile.get('analysis_bbox')
    native_r=r*((box[2]-box[0])/float(w) if box else 1.)
    pixel_step=math.degrees(math.atan2(.5,max(native_r,1.)))*(ys[-1]-ys[0])/(xs[-1]-xs[0])
    desired=max(minimum,pixel_step,1e-9);power=10.**math.floor(math.log10(desired))
    step=next(n*power for n in (1.,2.,5.,10.) if n*power>=desired-1e-12)
    value=round(round(value/step)*step,6)
    return dict(status='estimated',value=value,unit=profile['unit'],range_min=profile['range_min'],
        range_max=profile['range_max'],reason='automatic_printed_scale_and_current_pointer',
        angle_deg=needle,raw_value=raw,clipped=bool(raw<ys[0] or raw>ys[-1]),precision_step=step,
        precision_scope='display_rounding_not_accuracy',confidence=min(.85,.4+.025*profile['tick_bins']),
        degradation=dict(method=profile['mapping'],zero_source=profile['zero_source']),
        diagnostics=dict(pointer=ptr,anchors=a,pivot=p,mapping=profile['mapping']),
        engine=ENGINE,reading_verified=False,accuracy_scope='not_accuracy_validated')
