"""User-local offline Python/OCR runtime; never replace /usr/bin/python.

On TX2: python3 scripts/install_auto_reader_runtime.py --bundle ~/ocr-runtime-bundle
Check only: python3 scripts/install_auto_reader_runtime.py --check
"""
import argparse,hashlib,json,os,platform,re,shutil,subprocess,tarfile,tempfile,time,zipfile
from pathlib import Path

def probe(prefix):
    binary=prefix/'bin/python3.8'
    code="import ctypes,zlib,numpy,cv2,onnxruntime;from rapidocr_onnxruntime import RapidOCR;RapidOCR(intra_op_num_threads=2,inter_op_num_threads=1);print('OCR runtime OK',numpy.__version__,cv2.__version__,onnxruntime.__version__)"
    subprocess.check_call([str(binary),'-c',code],timeout=90)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--bundle');parser.add_argument('--prefix')
    parser.add_argument('--check',action='store_true');args=parser.parse_args()
    default=Path.home()/'inspection/runtimes/ocr-py38';prefix=Path(args.prefix).expanduser() if args.prefix else default
    prefix=Path(os.path.realpath(os.path.abspath(str(prefix))))
    if args.check:probe(prefix);return
    if platform.machine() not in ('aarch64','arm64'):raise ValueError('build on the ARM64 TX2, not the PC')
    if hasattr(os,'geteuid') and os.geteuid()==0:raise ValueError('run as the normal service user, without sudo')
    if not args.bundle:raise ValueError('--bundle is required')
    bundle=Path(args.bundle).expanduser().resolve();rows=json.loads((bundle/'manifest.json').read_text())
    if prefix.exists():raise ValueError('prefix exists; use --check or select a new private prefix')
    if not str(prefix).startswith(str(Path.home().resolve())+os.sep):raise ValueError('prefix must remain inside the current user home')
    if shutil.disk_usage(str(Path.home())).free<2*1024**3:raise ValueError('at least 2 GiB free space required for the bounded build')
    for row in rows:
        name=row['file']
        if Path(name).name!=name or not re.match(r'^[a-f0-9]{64}$',row['sha256']):raise ValueError('invalid bundle entry')
        if hashlib.sha256((bundle/name).read_bytes()).hexdigest()!=row['sha256']:raise ValueError('bundle hash mismatch: '+name)
    if not any(r['file']=='Python-3.8.20.tgz' for r in rows):raise ValueError('official Python source missing')
    work_parent=Path.home()/'inspection/runtime-builds';work_parent.mkdir(parents=True,exist_ok=True)
    work=Path(tempfile.mkdtemp(prefix='ocr-',dir=str(work_parent)));started=time.monotonic()
    with tarfile.open(str(bundle/'Python-3.8.20.tgz')) as archive:
        for member in archive.getmembers():
            target=os.path.abspath(os.path.join(str(work),member.name))
            if not target.startswith(str(work)+os.sep) or member.issym() or member.islnk():raise ValueError('source entry leaves build folder')
        archive.extractall(str(work))
    source=work/'Python-3.8.20'
    commands=[['./configure','--prefix='+str(prefix),'--without-ensurepip'],['make','-j2'],['make','install']]
    for index,command in enumerate(commands):
        print('Build step',index+1,'of',len(commands),flush=True)
        with (work/('step-%d.log'%index)).open('w') as log:
            subprocess.check_call(['nice','-n','10']+command,cwd=str(source),stdout=log,stderr=subprocess.STDOUT,timeout=1800)
    site=prefix/'lib/python3.8/site-packages';site.mkdir(parents=True,exist_ok=True)
    for row in rows:
        if not row['file'].endswith('.whl'):continue
        with zipfile.ZipFile(str(bundle/row['file'])) as archive:
            for name in archive.namelist():
                target=os.path.abspath(os.path.join(str(site),name))
                if not target.startswith(str(site)+os.sep) or '..' in Path(name).parts:raise ValueError('wheel entry leaves private runtime')
            archive.extractall(str(site))
    probe(prefix)
    (prefix/'installation.json').write_text(json.dumps(dict(prefix=str(prefix),work=str(work),packages=rows,
        elapsed_seconds=time.monotonic()-started,system_python_modified=False,network_service=False),indent=2))
    print('Installed private image-only OCR runtime; system Python is unchanged.',flush=True)
if __name__=='__main__':main()
