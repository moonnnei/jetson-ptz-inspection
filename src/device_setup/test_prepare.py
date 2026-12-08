import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2]/'scripts/prepare_device_setup.py'
spec = importlib.util.spec_from_file_location('prepare_setup_fixture', str(SOURCE))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PrepareTests(unittest.TestCase):
    def test_migration_preserves_paths_and_existing_data_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root/'project'
            for name in ('src/device_setup/server.py', 'scripts/start_meter_preview.py'):
                file = project/name; file.parent.mkdir(parents=True, exist_ok=True); file.write_bytes(b'# fixture')
            model = root/'model'; model.mkdir(); (model/'meter_server.py').write_bytes(b'# fixture')
            data = root/'old/var/inspection-console'; data.mkdir(parents=True)
            db = data/'registry.sqlite3'; db.write_bytes(b'keep-existing-db')
            old = root/'legacy.json'
            config = dict(data=str(data), console_root=str(root/'old'), detector_root=str(model),
                          camera_origin='http://camera.local', camera_user='operator', password='do-not-copy')
            raw = json.dumps(config); old.write_text(raw, encoding='utf-8')
            target = module.prepare(str(old), str(root/'state'), project)
            runtime = json.loads(target.read_text(encoding='utf-8'))
            self.assertNotIn('do-not-copy', target.read_text(encoding='utf-8'))
            self.assertEqual(runtime['data'], str(data))
            self.assertEqual(old.read_text(encoding='utf-8'), raw)
            self.assertEqual(db.read_bytes(), b'keep-existing-db')
            self.assertEqual(module.prepare(str(old), str(root/'state'), project), target)
            runtime['preview_port'] = 8888
            target.write_text(json.dumps(runtime), encoding='utf-8')
            with self.assertRaises(ValueError):
                module.prepare(str(old), str(root/'state'), project)
            config['data'] = 'var/inspection-console'; old.write_text(json.dumps(config), encoding='utf-8')
            with self.assertRaises(ValueError):
                module.prepare(str(old), str(root/'another-state'), project)


if __name__ == '__main__':
    unittest.main()
