"""用真实子进程检查单 worker 锁；只依赖 Python 标准库。"""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent


class WorkerLockTests(unittest.TestCase):
    def lock_function(self):
        if importlib.util.find_spec('worker_lock') is None:
            self.fail('缺少可供 Linux/Windows 使用的 worker 唯一锁。')
        from worker_lock import single_worker_lock
        return single_worker_lock

    def child(self, path, wait=False):
        code = """
import sys
from worker_lock import single_worker_lock
try:
    with single_worker_lock(sys.argv[1]):
        print('acquired', flush=True)
        if sys.argv[2] == 'wait':
            sys.stdin.readline()
except RuntimeError:
    print('busy', flush=True)
    sys.exit(3)
"""
        return subprocess.Popen([sys.executable, '-c', code, str(path), 'wait' if wait else 'exit'],
                                cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def test_other_process_is_refused_until_owner_releases(self):
        lock = self.lock_function()
        with tempfile.TemporaryDirectory(prefix='sam2-lock-') as directory:
            path = Path(directory) / 'worker.lock'
            with lock(path):
                other = self.child(path)
                output, error = other.communicate(timeout=5)
                self.assertEqual(other.returncode, 3, error)
                self.assertEqual(output.strip(), 'busy')
            other = self.child(path)
            output, error = other.communicate(timeout=5)
            self.assertEqual(other.returncode, 0, error)
            self.assertEqual(output.strip(), 'acquired')

    def test_os_releases_lock_when_owner_process_dies(self):
        lock = self.lock_function()
        with tempfile.TemporaryDirectory(prefix='sam2-lock-') as directory:
            path = Path(directory) / 'worker.lock'
            owner = self.child(path, wait=True)
            try:
                self.assertEqual(owner.stdout.readline().strip(), 'acquired')
                with self.assertRaises(RuntimeError):
                    with lock(path):
                        self.fail('不应同时持有另一个进程的锁。')
            finally:
                owner.kill()
                owner.communicate(timeout=5)
            with lock(path):
                self.assertTrue(path.is_file())


if __name__ == '__main__':
    unittest.main(verbosity=2)
