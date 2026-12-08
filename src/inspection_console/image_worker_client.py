"""A bounded, single-request-at-a-time image worker for Python 3.5 controllers."""
import json
import queue
import subprocess
import threading
import time


class ImageWorkerError(RuntimeError):
    pass


class PersistentImageWorker(object):
    MAX_REQUEST = 200000
    MAX_RESPONSE = 1000000

    def __init__(self, command, max_timeout=12.):
        if not 0<max_timeout<=90:raise ValueError('invalid maximum image worker timeout')
        self.max_timeout=max_timeout
        self.command = list(command)
        self.process = None
        self.lock = threading.RLock()
        self.serial = 0
        self.closed = False
        self.metrics = dict(process_starts=0, requests=0, failures=0, seconds=0.)

    def _start(self):
        if self.closed:
            raise ImageWorkerError('image_worker_session_closed')
        if self.process is None:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self.metrics['process_starts'] += 1
        if self.process.poll() is not None:
            raise ImageWorkerError('image_worker_exited')
        return self.process

    def _discard(self):
        process, self.process = self.process, None
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1.)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2.)
        for pipe in (process.stdin, process.stdout):
            pipe.close()

    def close(self):
        with self.lock:
            self.closed = True
            self._discard()

    def request(self, payload, timeout=12., cancel=None):
        """Never retries an interrupted operation or accepts a previous response."""
        with self.lock:
            if not 0 < timeout <= self.max_timeout:
                raise ValueError('invalid image worker timeout')
            if cancel is not None and cancel.is_set():
                raise ImageWorkerError('image_worker_cancelled')
            self.serial += 1
            envelope = dict(protocol=1, id=self.serial, request=payload)
            raw = json.dumps(envelope, allow_nan=False).encode('utf-8') + b'\n'
            if len(raw) > self.MAX_REQUEST:
                raise ValueError('image worker request exceeds budget')
            started = time.monotonic()
            self.metrics['requests'] += 1
            process = self._start()
            responses = queue.Queue(maxsize=1)

            def exchange():
                try:
                    # The helper thread also bounds a blocked write on every OS.
                    pending = memoryview(raw)
                    while pending:
                        count = process.stdin.write(pending)
                        if not count:
                            raise ImageWorkerError('image_worker_input_closed')
                        pending = pending[count:]
                    process.stdin.flush()
                    line = process.stdout.readline(self.MAX_RESPONSE + 1)
                    responses.put((True, line))
                except Exception:
                    responses.put((False, None))

            thread = threading.Thread(target=exchange, name='image-worker-exchange')
            thread.daemon = True
            thread.start()
            try:
                deadline = started + timeout
                while True:
                    if cancel is not None and cancel.is_set():
                        raise ImageWorkerError('image_worker_cancelled')
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ImageWorkerError('image_worker_timeout')
                    try:
                        ok, line = responses.get(timeout=min(.05, remaining))
                    except queue.Empty:
                        continue
                    if not ok or not line or len(line) > self.MAX_RESPONSE or not line.endswith(b'\n'):
                        raise ImageWorkerError('image_worker_response_incomplete')
                    response = json.loads(line.decode('utf-8'))
                    if (response.get('protocol') != 1 or response.get('id') != self.serial
                            or response.get('ok') is not True
                            or not isinstance(response.get('result'), dict)):
                        raise ImageWorkerError('image_worker_response_rejected')
                    if cancel is not None and cancel.is_set():
                        raise ImageWorkerError('image_worker_cancelled')
                    if time.monotonic() > deadline:
                        raise ImageWorkerError('image_worker_late_response')
                    return response['result']
            except Exception:
                self.metrics['failures'] += 1
                self.closed = True
                self._discard()
                raise
            finally:
                self.metrics['seconds'] += time.monotonic() - started
                thread.join(timeout=.5)
