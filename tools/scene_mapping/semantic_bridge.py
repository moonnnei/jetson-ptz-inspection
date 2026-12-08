"""Optional bounded bridge from legacy image worker to isolated OCR process."""
from __future__ import print_function
import json,os,subprocess,threading

def verifier(request):
    binary=os.path.expanduser('~/inspection/runtimes/ocr-py38/bin/python3.8')
    script=os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))),'meter_reading','semantic_identity.py')
    if not os.path.isfile(binary) or not os.path.isfile(script):return None
    def check(source_box,target_box):
        payload=dict(source=request['source'],target=request['target'],source_bbox=source_box,target_bbox=target_box)
        process=subprocess.Popen([binary,script],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        result=[]
        def exchange():result.append(process.communicate(json.dumps(payload).encode('utf8')))
        thread=threading.Thread(target=exchange);thread.daemon=True;thread.start();thread.join(28.)
        if thread.is_alive():
            process.kill();thread.join(2.);return dict(accepted=False,reason='static_scale_identity_timeout')
        if process.returncode or not result or len(result[0][0])>100000:return dict(accepted=False,reason='static_scale_identity_failed')
        try:return json.loads(result[0][0].decode('utf8'))
        except (ValueError,TypeError):return dict(accepted=False,reason='static_scale_identity_response_invalid')
    return check
