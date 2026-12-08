"""Asynchronous image-only readings: no camera ownership, finite tasks/timeouts."""
import queue,threading
from image_worker_client import PersistentImageWorker,ImageWorkerError
from reading_store import ReadingRepository,settings,preset_binding
from automatic_reading import AUTO_ENGINE

class ReadingService:
    def __init__(self,store,command=None,worker_factory=PersistentImageWorker):
        self.store,self.command=store,command
        self.factory=(lambda command:PersistentImageWorker(command,max_timeout=90.)) if worker_factory is PersistentImageWorker else worker_factory
        self.repository=ReadingRepository(store);self.repository.recover()
        self.lock=threading.RLock();self.notifications=queue.Queue(maxsize=64)
        self.thread=None;self.cancel=threading.Event();self.worker=None;self.active_task=None;self.closed=False
        self.starts=0;self.completed=0;self.last_error=None;config=settings(store.snapshot())
        self.enabled=config['enabled'];self.engine=config.get('engine','classical_6l2_zero_v1')
        self.automatic_available=bool(command and any(str(a).endswith('auto_worker.py') for a in command))
    def status(self):
        with self.lock:return dict(available=bool(self.command),enabled=self.enabled,active=self.active_task is not None,
            instrument_id=self.active_task['instrument_id'] if self.active_task else None,
            queued=self.notifications.qsize(),completed=self.completed,worker_starts=self.starts,last_error=self.last_error,
            counts=self.repository.counts(),scope='experimental_not_accuracy_validated',camera_motion=False,
            engine=self.engine,automatic_available=self.automatic_available)
    def configure(self,revision,enabled,engine=None):
        if not self.command:raise ValueError('reading worker is not installed')
        if engine==AUTO_ENGINE and not self.automatic_available:raise ValueError('自动 OCR 运行时尚未安装')
        result=self.repository.configure(revision,enabled,engine);self.enabled=enabled
        self.engine=result['result']['engine']
        if enabled:self.start()
        else:self.cancel.set()
        return result
    def start(self):
        with self.lock:
            if self.closed or not self.enabled or not self.command or self.thread is not None and self.thread.is_alive():return
            self.cancel=threading.Event();self.thread=threading.Thread(target=self.run,name='image-only-meter-reading');self.thread.daemon=True;self.thread.start()
    def notify(self,job_id,result):
        if not self.enabled or result.get('status')!='captured':return
        try:self.notifications.put_nowait((job_id,result['capture_id']))
        except queue.Full:self.last_error='reading_notification_queue_full'
        self.start()
    def run_existing(self,job_id):
        if not self.enabled or not self.command:raise ValueError('enable experimental readings first')
        state=self.store.snapshot(include_history=True)
        job=next((j for j in state['jobs']+state.get('job_history',[]) if j['id']==job_id),None)
        if not job or job['status']=='running':raise ValueError('choose a finished capture round')
        queued=[]
        for result in job['results']:
            if result.get('status')=='captured':
                task=self.repository.enqueue(job_id,result['capture_id'],manual=True)
                if task:queued.append(task)
        self.start();return dict(queued=queued,skips_reference_image=settings(state).get('engine')!=AUTO_ENGINE,camera_motion=False)
    def run(self):
        try:
            self.repository.recover()
            # Recover missed notifications once, never replay all old history.
            s=self.store.snapshot();config=settings(s)
            for job in s['jobs']:
                for r in job['results']:
                    if r.get('status')=='captured' and r.get('captured_at','')>=config['enabled_at']:
                        self.repository.enqueue(job['id'],r['capture_id'])
            while not self.cancel.is_set():
                try:
                    key,capture=self.notifications.get(timeout=.2)
                    self.repository.enqueue(key,capture)
                except queue.Empty:pass
                except Exception:self.last_error='reading_enqueue_failed'
                task=self.repository.next()
                if task is None:continue
                self.active_task=task
                try:
                    asset=next((a for a in self.store.snapshot()['instruments'] if a['id']==task['instrument_id']),None)
                    if not asset or preset_binding(asset)!=task['profile']['preset_binding']:
                        answer=dict(status='cancelled',value=None,reason='preset_changed')
                    else:
                        if self.worker is None:self.worker=self.factory(self.command);self.starts+=1
                        answer=self.worker.request(dict(profile=task['profile'],target=task['target']),
                            timeout=90. if task['profile'].get('engine')==AUTO_ENGINE else 12.,cancel=self.cancel)
                except Exception as e:
                    answer=dict(status='error',value=None,reason='reading_cancelled' if self.cancel.is_set() else str(e)[:120])
                    self.last_error=answer['reason']
                    if self.worker:self.worker.close();self.worker=None
                try:self.repository.finish(task,answer);self.completed+=1
                except Exception:self.last_error='reading_persistence_failed'
                finally:self.active_task=None
        except Exception:
            self.last_error='reading_service_interrupted'
        finally:
            if self.worker:self.worker.close();self.worker=None
            self.active_task=None
            with self.lock:
                self.thread=None
                if self.enabled and not self.closed and self.cancel.is_set():self.start()
    def close(self):
        self.closed=True;self.cancel.set();thread=self.thread
        if thread:
            thread.join(timeout=15)
            if thread.is_alive():raise RuntimeError('reading_worker_shutdown_unconfirmed')
