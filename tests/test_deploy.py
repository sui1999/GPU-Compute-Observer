import importlib.util
from pathlib import Path
import stat
import sys
import types
import unittest
from unittest.mock import Mock

TOOLS = Path(__file__).resolve().parents[1] / 'observer/tools'
sys.path.insert(0, str(TOOLS))
# Dependency-free local tests; CI additionally imports real Paramiko.
try:
    import paramiko
except ImportError:
    module = types.ModuleType('paramiko')
    module.MissingHostKeyPolicy = object
    sys.modules['paramiko'] = module
spec = importlib.util.spec_from_file_location('deployer_under_test', TOOLS / 'deploy_agents.py')
deployer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployer)


class DeploymentSafetyTests(unittest.TestCase):
    def test_remote_directory_rejects_symlinks_other_owners_and_writable_groups(self):
        for mode, uid in ((stat.S_IFLNK | 0o700, 1000),
                          (stat.S_IFDIR | 0o700, 2000),
                          (stat.S_IFDIR | 0o775, 1000)):
            sftp = Mock()
            sftp.lstat.return_value = types.SimpleNamespace(st_mode=mode, st_uid=uid)
            with self.assertRaises(RuntimeError):
                deployer.verify_remote_parent(sftp, '/home/observer', 1000)

    def test_safe_directory_is_accepted(self):
        sftp = Mock()
        sftp.lstat.return_value = types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o750, st_uid=1000)
        deployer.verify_remote_parent(sftp, '/home/observer', 1000)


if __name__ == '__main__':
    unittest.main()
