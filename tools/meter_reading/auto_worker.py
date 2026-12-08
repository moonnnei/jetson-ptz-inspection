"""Isolated Python 3.8 OCR reader; same bounded IPC, no network/camera commands."""
import argparse,hashlib,json,os,sys,time,tempfile
os.environ.setdefault('OMP_NUM_THREADS','2')
import cv2
from worker import checked_image,sanitize,read as legacy_read
from gaugeid import dial_reading,square_fan,ocr,roi
from gaugeid.registration import register
cv2.setNumThreads(1)

def read(root,request,cache):
    p=request['profile'];target=request['target']
    if p['engine']!=square_fan.ENGINE:return legacy_read(root,request,cache)
    data=dict(p);sha=data.pop('sha256')
    if sha!=square_fan.digest(data):raise ValueError('automatic_request_hash_mismatch')
    image=checked_image(root,target['crop_image'],target['crop_sha256']);started=time.monotonic()
    key=(p['instrument_id'],p['preset_binding']);entry=cache.get(key)
    meta=p.get('auto_metadata');reference=p['reference'];alignment=None
    if entry and entry[1]==reference:meta,reference=entry
    native_face,face_box=roi.extract(image);face=roi.working_image(native_face);current=face;used_ocr=False
    if meta and meta.get('reader_revision')!=roi.REVISION:meta=None
    if meta:
        try:
            old=checked_image(root,reference['crop_image'],reference['crop_sha256'])
            x,y,r,b=meta['analysis_bbox'];old=roi.working_image(old[y:b,x:r])
            current,alignment=register(old,face)
        except (ValueError,OSError,KeyError):meta=None;current=face
    answer=None
    if meta is None:
        tokens,ocr_stats=ocr.read_tokens(face)
        kind,evidence=dial_reading.classify(tokens)
        if kind=='round':
            tokens=ocr.round_dial_tokens(face,tokens,ocr_stats)
            refined_kind,refined_evidence=dial_reading.classify(tokens)
            if refined_kind==kind:evidence=refined_evidence
        reference=target;used_ocr=True
        if kind is None:
            meta=square_fan.build(face,tokens,target['crop_sha256'])
        else:
            try:
                meta=dial_reading.build(face,tokens,target['crop_sha256'],kind,evidence)
            except ValueError as exc:
                unit=dial_reading.POWER_FACTOR if kind=='power_factor' else dial_reading.ROUND_UNITS[evidence[0]['unit']]
                answer=dict(status='unreadable',value=None,reason=str(exc),gauge_kind=kind,unit=unit)
        if meta is not None:
            meta.update(ocr_tokens=tokens,ocr_stats=ocr_stats,reader_revision=roi.REVISION,
                analysis_bbox=face_box,source_size=list(image.shape[1::-1]))
            meta.pop('sha256',None);meta['sha256']=square_fan.digest(meta)
    if answer is None and meta.get('schema')==dial_reading.SCHEMA:
        data=dict(meta);expected=data.pop('sha256',None)
        if expected!=square_fan.digest(data):raise ValueError('automatic_profile_hash_mismatch')
        try:
            answer=dial_reading.read(current,meta)
        except ValueError as exc:
            answer=dict(status='unreadable',value=None,reason=str(exc),gauge_kind=meta['gauge_kind'],unit=meta['unit'])
    if answer is None:answer=square_fan.read(current,meta)
    ok,encoded=cv2.imencode('.png',native_face)
    if not ok:raise ValueError('face_crop_encode_failed')
    raw=encoded.tobytes();face_sha=hashlib.sha256(raw).hexdigest();face_name=face_sha+'.png'
    face_path=os.path.join(root,'images',face_name)
    if os.path.islink(face_path):raise ValueError('face_crop_symlink_rejected')
    if not os.path.exists(face_path):
        with tempfile.NamedTemporaryFile(dir=os.path.join(root,'images'),prefix='.reading-face-',delete=False) as f:
            f.write(raw);temporary=f.name
        os.replace(temporary,face_path)
    if len(cache)>64:cache.clear()
    if answer['status'] in ('accepted','estimated'):cache[key]=(meta,reference)
    answer.update(auto_metadata=meta,auto_reference=reference,profile_sha256=sha,
        crop_sha256=target['crop_sha256'],elapsed_ms=(time.monotonic()-started)*1000,
        ocr_performed=used_ocr,alignment=alignment,physical_zero_reference_used=False)
    answer.update(face_image=face_name,face_sha256=face_sha,face_source_crop_sha256=target['crop_sha256'],
        face_bbox=face_box,face_size=list(native_face.shape[1::-1]),face_pixels_resampled=False)
    return sanitize(answer)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True);parser.add_argument('--serve',action='store_true')
    args=parser.parse_args();root=os.path.realpath(args.root);cache={}
    for raw in iter(sys.stdin.readline,''):
        if len(raw)>200000 or not raw.endswith('\n'):raise ValueError('request_budget_exceeded')
        envelope=json.loads(raw)
        if envelope.get('protocol')!=1 or not isinstance(envelope.get('request'),dict):raise ValueError('invalid_protocol')
        try:result=read(root,envelope['request'],cache)
        except Exception as exc:result=dict(status='error',value=None,reason=str(exc)[:160],engine=square_fan.ENGINE,reading_verified=False)
        print(json.dumps(dict(protocol=1,id=envelope['id'],ok=True,result=result),allow_nan=False,ensure_ascii=True),flush=True)
        if not args.serve:break
if __name__=='__main__':main()
