"""PC-only official offline dependency bundle for the legacy ARM64 TX2.

Usage: python prepare_runtime_bundle.py --output ocr-runtime-bundle
No installation, system modification or camera connection is performed here.
"""
import argparse,hashlib,json
from pathlib import Path
from urllib.request import urlopen

PACKAGES=[('onnxruntime','1.12.1'),('numpy','1.21.6'),('opencv-python-headless','4.5.5.64'),
 ('rapidocr-onnxruntime','1.3.24'),('pyclipper','1.3.0.post5'),('Shapely','2.0.1'),
 ('PyYAML','6.0.1'),('Pillow','9.5.0'),('packaging','23.2'),('flatbuffers','23.5.26'),
 ('coloredlogs','15.0.1'),('humanfriendly','10.0'),('protobuf','3.20.3'),('sympy','1.11.1'),('mpmath','1.2.1'),('six','1.16.0')]

def fetch(url,path,expected=None):
    if not path.exists():
        with urlopen(url,timeout=120) as response:path.write_bytes(response.read())
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    if expected and sha!=expected:raise ValueError('hash mismatch: '+path.name)
    return sha

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);args=parser.parse_args()
    output=Path(args.output).resolve();output.mkdir(parents=True,exist_ok=True);rows=[]
    url='https://www.python.org/ftp/python/3.8.20/Python-3.8.20.tgz';name='Python-3.8.20.tgz'
    rows.append(dict(name='CPython',version='3.8.20',file=name,url=url,sha256=fetch(url,output/name)))
    for name,version in PACKAGES:
        with urlopen('https://pypi.org/pypi/'+name+'/'+version+'/json',timeout=30) as r:meta=json.load(r)
        native=[r for r in meta['urls'] if 'aarch64' in r['filename'] and 'manylinux' in r['filename'] and
                ('cp38-cp38' in r['filename'] or 'cp36-abi3' in r['filename'])]
        pure=[r for r in meta['urls'] if r['filename'].endswith('none-any.whl')]
        candidates=native or pure
        if not candidates:raise ValueError('no compatible official wheel: '+name)
        item=sorted(candidates,key=lambda r:('manylinux_2_17' not in r['filename'],len(r['filename'])))[0]
        sha=fetch(item['url'],output/item['filename'],item['digests']['sha256'])
        rows.append(dict(name=name,version=version,file=item['filename'],url=item['url'],sha256=sha))
        (output/'manifest.json').write_text(json.dumps(rows,indent=2),encoding='utf8')
        print(name,version,flush=True)
if __name__=='__main__':main()
