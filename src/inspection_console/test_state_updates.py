"""Polling must preserve current runtime changes even without registry writes."""
import json,threading,unittest
from urllib.error import HTTPError
from urllib.request import build_opener,ProxyHandler
from unittest.mock import patch
from test_console import RegistryFixture
from server import Server


class StateUpdatesTests(RegistryFixture):
    def setUp(self):
        RegistryFixture.setUp(self)
        self.server=Server(('127.0.0.1',0),self.store)
        self.thread=threading.Thread(target=self.server.serve_forever);self.thread.daemon=True;self.thread.start()
        self.base='http://127.0.0.1:%d'%self.server.server_address[1]
        self.opener=build_opener(ProxyHandler({}))
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join(2)
        RegistryFixture.tearDown(self)
    def get(self,path):
        with self.opener.open(self.base+path,timeout=3) as r:return json.loads(r.read().decode())
    def test_unchanged_poll_keeps_new_runtime_and_changed_registry_requires_full_refresh(self):
        before=self.get('/api/state');rev=before['revision']
        with patch.object(self.store,'snapshot',wraps=self.store.snapshot) as snapshots:
            update=self.get('/api/updates?revision='+str(rev))
            self.assertEqual(snapshots.call_count,1)
        self.assertTrue(update['unchanged']);self.assertNotIn('maps',update)
        self.assertLess(len(json.dumps(update)),len(json.dumps(before)))
        self.server.manual.stop_error='STOP_unconfirmed'
        current=self.get('/api/updates?revision='+str(rev))
        self.assertTrue(current['unchanged'])
        self.assertEqual(current['status']['manual_control']['stop_error'],'STOP_unconfirmed')
        self.store.change(rev,'poll_change',{},lambda s:s.update(annotation_paused=True))
        changed=self.get('/api/updates?revision='+str(rev))
        self.assertFalse(changed['unchanged']);self.assertIsNone(changed['status'])
        self.assertGreater(changed['revision'],rev)
        self.assertTrue(self.get('/api/state')['annotation_paused'])
    def test_poll_requires_one_finite_nonnegative_revision_and_preserves_host_gate(self):
        for query in ('','?revision=-1','?revision=0&revision=1','?revision=1&x=1','?revision=999999999999999999999999999'):
            with self.assertRaises(HTTPError) as error:self.get('/api/updates'+query)
            self.assertEqual(error.exception.code,404);error.exception.close()


if __name__=='__main__':unittest.main()
