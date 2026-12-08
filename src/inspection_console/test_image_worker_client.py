"""Real subprocess protocol and cancellation tests; no camera or OpenCV needed."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

from image_worker_client import ImageWorkerError, PersistentImageWorker
from teaching_io import TeachingIO


FIXTURE = '''import json, os, sys, time
for raw in sys.stdin:
    message = json.loads(raw)
    request = message['request']
    time.sleep(request.get('delay', 0))
    value = dict(protocol=1, id=message['id'], ok=True,
                 result=dict(pid=os.getpid(), payload=request))
    if request.get('wrong_id'): value['id'] -= 1
    if request.get('error'): value.update(ok=False)
    if request.get('huge'): value['result']['huge'] = 'x' * 2000
    print(json.dumps(value))
    sys.stdout.flush()
'''


class ImageWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        script = self.root/'worker.py'
        script.write_text(FIXTURE, encoding='utf-8')
        self.worker = PersistentImageWorker([sys.executable, '-u', str(script)])

    def tearDown(self):
        self.worker.close()
        self.tmp.cleanup()

    def test_two_requests_use_one_process_and_preserve_results(self):
        one = self.worker.request(dict(action='normalize'))
        two = self.worker.request(dict(action='locate'))
        self.assertEqual(one['pid'], two['pid'])
        self.assertEqual(two['payload'], dict(action='locate'))
        process = self.worker.process
        self.worker.close()
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.worker.metrics['process_starts'], 1)
        self.assertEqual(self.worker.metrics['requests'], 2)

    def test_timeout_kills_process_and_refuses_reuse(self):
        with self.assertRaises(ImageWorkerError):
            self.worker.request(dict(delay=2.), timeout=.15)
        self.assertIsNone(self.worker.process)
        with self.assertRaises(ImageWorkerError):
            self.worker.request(dict(action='late'))
        self.assertEqual(self.worker.metrics['process_starts'], 1)

    def test_cancel_during_request_rejects_result_and_cleans_child(self):
        cancel = threading.Event()
        timer = threading.Timer(.1, cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(ImageWorkerError):
                self.worker.request(dict(delay=2.), cancel=cancel)
        finally:
            timer.join()
        self.assertLess(time.monotonic()-started, 1.5)
        self.assertIsNone(self.worker.process)

    def test_cancel_before_request_never_starts_worker(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ImageWorkerError):
            self.worker.request({}, cancel=cancel)
        self.assertEqual(self.worker.metrics['process_starts'], 0)

    def test_out_of_order_response_is_rejected(self):
        with self.assertRaises(ImageWorkerError):
            self.worker.request(dict(wrong_id=True))
        self.assertIsNone(self.worker.process)

    def test_worker_error_is_not_treated_as_success_or_retried(self):
        with self.assertRaises(ImageWorkerError):
            self.worker.request(dict(error=True))
        self.assertEqual(self.worker.metrics['failures'], 1)
        self.assertEqual(self.worker.metrics['process_starts'], 1)

    def test_oversized_response_is_rejected(self):
        self.worker.MAX_RESPONSE = 256
        with self.assertRaises(ImageWorkerError):
            self.worker.request(dict(huge=True))
        self.assertIsNone(self.worker.process)

    def test_oversized_request_never_starts_worker(self):
        with self.assertRaises(ValueError):
            self.worker.request(dict(huge='x'*200001))
        self.assertEqual(self.worker.metrics['process_starts'], 0)

    def test_teaching_io_session_uses_client_and_closes_on_exception(self):
        from unittest.mock import patch
        io = TeachingIO.__new__(TeachingIO)
        io.root = self.root
        io._vision_worker = io._vision_cancel = None
        io.image_worker_metrics = None
        with patch('image_worker_client.PersistentImageWorker', return_value=self.worker):
            with self.assertRaises(ValueError):
                with io.vision_session(threading.Event()):
                    first, second = io.vision(dict(a=1)), io.vision(dict(a=2))
                    self.assertEqual(first['pid'], second['pid'])
                    raise ValueError('caller failed')
        self.assertIsNone(io._vision_worker)
        self.assertIsNone(self.worker.process)
        self.assertEqual(io.image_worker_metrics['process_starts'], 1)
        self.assertEqual(io.image_worker_metrics['requests'], 2)


if __name__ == '__main__':
    unittest.main()
