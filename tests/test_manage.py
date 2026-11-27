import hashlib
import json
from pathlib import Path
import sys
import tempfile
import shutil
import uuid
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import manage


class InitializationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()) / ('observer-test-' + uuid.uuid4().hex)
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.inventory = self.root / 'input.json'
        self.inventory.write_text(json.dumps({'servers': [
            {'id': 'node-a', 'name': 'Node A', 'gpu_count': 1},
            {'id': 'node-b', 'name': 'Node B', 'gpu_count': 2},
        ]}), encoding='utf-8')

    def initialize(self, password='Example-Unit-Test-Password-123!'):
        return manage.initialize(self.inventory, 'https://monitor.example.org',
                                 'viewer', password, root=self.root)

    def test_distinct_tokens_match_hashes_and_are_not_in_env(self):
        runtime = self.initialize()
        hashes = json.loads((runtime / 'agent_tokens.json').read_text())
        tokens = []
        for server_id in ('node-a', 'node-b'):
            path = runtime / 'agents' / (server_id + '.json')
            config = json.loads(path.read_text())
            tokens.append(config['token'])
            self.assertEqual(hashlib.sha256(config['token'].encode()).hexdigest(), hashes[server_id])
            self.assertEqual(config['endpoint'], 'https://monitor.example.org/api/v1/ingest')
            self.assertFalse(config['network_login_enabled'])
            if sys.platform != 'win32':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(*tokens)
        env = (self.root / 'observer/.env').read_text()
        self.assertIn('MONITOR_BIND_ADDRESS=127.0.0.1', env)
        self.assertNotIn('Example-Unit-Test-Password', env)
        for token in tokens:
            self.assertNotIn(token, env)

    def test_rerun_refuses_and_retains_credentials(self):
        runtime = self.initialize()
        before = (runtime / 'agents/node-a.json').read_bytes()
        with self.assertRaisesRegex(ValueError, 'refusing'):
            self.initialize()
        self.assertEqual(before, (runtime / 'agents/node-a.json').read_bytes())

    def test_invalid_inputs_do_not_write_secrets(self):
        with self.assertRaises(ValueError):
            self.initialize(password='weak')
        self.assertFalse((self.root / 'runtime').exists())
        for endpoint in ('https://user:password@example.org', 'file:///tmp/x',
                         'https://example.org/api/v1', 'https://example.org?token=x'):
            with self.assertRaises(ValueError):
                manage.initialize(self.inventory, endpoint, 'viewer', 'Valid-Test-Password-123!', root=self.root)
        self.assertFalse((self.root / 'runtime').exists())

    def test_duplicate_and_unsafe_ids_are_rejected(self):
        for invalid in ('all', '../escape', 'bad/id', ''):
            with self.assertRaises(ValueError):
                manage.validate_nodes({'servers': [{'id': invalid, 'name': 'Invalid'}]})
        with self.assertRaises(ValueError):
            manage.validate_nodes({'servers': [{'id': 'same', 'name': 'A'}, {'id': 'same', 'name': 'B'}]})

    def test_compose_path_and_project_are_independent_of_working_directory(self):
        self.initialize()
        with patch.object(manage, 'ROOT', self.root), patch.object(manage, 'ENV_FILE', self.root / 'observer/.env'), \
                patch.object(manage.shutil, 'which', return_value='docker'), \
                patch.object(manage.subprocess, 'run') as probe, \
                patch.object(manage.subprocess, 'call', return_value=0) as call:
            probe.return_value.returncode = 0
            manage.compose(['ps'])
            command = call.call_args.args[0]
            self.assertIn('gpu-compute-observer', command)
            self.assertIn(str(self.root / 'observer/docker-compose.yml'), command)


if __name__ == '__main__':
    unittest.main()
