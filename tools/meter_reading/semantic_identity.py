"""Static printed-scale identity, independent of the current needle reading.

Only a geometric fixed-preset verifier may use this evidence. Matching A/V alone
is insufficient: three strong printed values and the highest label must agree.
No network, camera, registry writes or operator calibration.
"""
import argparse,hashlib,json,sys
from pathlib import Path
import cv2,numpy as np
from gaugeid import ocr,roi,square_fan

def compare(a,b):
    if a['unit']!=b['unit']:return dict(accepted=False,reason='printed_unit_changed')
    av=set(a['values']);bv=set(b['values']);common=av&bv
    if len(common)<3 or max(av)!=max(bv):return dict(accepted=False,reason='printed_scale_changed')
    return dict(accepted=True,reason='static_unit_and_three_scale_labels',unit=a['unit'],
        reference_values=sorted(av),current_values=sorted(bv),common_values=sorted(common))

def fingerprint(path,box):
    raw=Path(path).read_bytes()
    if not 4<len(raw)<=12000000:raise ValueError('semantic_image_size_invalid')
    image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
    if image is None or image.shape[:2]!=(1440,2560):raise ValueError('semantic_image_dimensions_invalid')
    x,y,r,b=[int(round(v)) for v in box]
    if not 0<=x<r<=2560 or not 0<=y<b<=1440 or min(r-x,b-y)<48:raise ValueError('semantic_box_invalid')
    patch=image[y:b,x:r];face,sub=roi.extract(patch);face=roi.working_image(face)
    tokens,stats=ocr.read_tokens(face,variants=('gray','clahe4'),widths=(900,))
    gray=cv2.cvtColor(face,cv2.COLOR_BGR2GRAY);bh=cv2.morphologyEx(gray,cv2.MORPH_BLACKHAT,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(21,21)))
    fields=square_fan.choose_frame(gray,bh,tokens)
    values=sorted(set(t['value'] for t in fields['labels'] if t['score']>=.8))
    if len(values)<3 or fields['unit_evidence']['score']<.85:raise ValueError('semantic_printed_evidence_insufficient')
    return dict(unit=fields['unit'],values=values,image_sha256=hashlib.sha256(raw).hexdigest(),bbox=box,
        unit_evidence=fields['unit_evidence'],scope='static_scale_identity_not_a_numeric_reading')

def main():
    request=json.loads(sys.stdin.read(200000))
    try:
        a=fingerprint(request['source'],request['source_bbox']);b=fingerprint(request['target'],request['target_bbox'])
        result=compare(a,b);result.update(reference=a,current=b)
    except Exception as e:result=dict(accepted=False,reason=str(e)[:160])
    print(json.dumps(result,allow_nan=False,ensure_ascii=True))
if __name__=='__main__':main()
