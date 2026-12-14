"""验证 Linux 独占锁、Slurm 设备隔离及超时进程清理。"""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import gpu_worker


@unittest.skipUnless(sys.platform.startswith("linux"), "要求 Linux /proc 与进程组")
class LinuxRuntimeTests(unittest.TestCase):
    def test_cleanup_kills_term_resistant_descendant_after_parent_exit(self):
        self._check_term_resistant_descendant(parent_exits=True)

    def test_cleanup_kills_term_resistant_descendant_after_parent_term(self):
        self._check_term_resistant_descendant(parent_exits=False)

    def _check_term_resistant_descendant(self, parent_exits):
        child_code = ('import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
                      'print("ready",flush=True); time.sleep(60)')
        parent_code = ('import subprocess,sys,time; '
                       f'child=subprocess.Popen([sys.executable,"-c",{child_code!r}],stdout=subprocess.PIPE,text=True); '
                       'child.stdout.readline(); print(child.pid,flush=True); '
                       + ('sys.exit(0)' if parent_exits else 'time.sleep(60)'))
        proc = subprocess.Popen([sys.executable, '-c', parent_code], stdout=subprocess.PIPE,
                                text=True, start_new_session=True)
        child = int(proc.stdout.readline().strip())
        try:
            if parent_exits:
                proc.wait(timeout=5)
            gpu_worker.terminate_process_tree(proc, grace_seconds=0.2)
            time.sleep(0.1)
            status = Path(f'/proc/{child}/status')
            if status.exists():
                self.assertIn('State:\tZ', status.read_text(), '忽略 TERM 的后代仍在运行')
            self.assertIsNotNone(proc.poll())
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
            proc.stdout.close()

    def test_timeout_cleanup_terminates_parser_process_group(self):
        self.assertTrue(callable(getattr(gpu_worker, 'terminate_process_tree', None)),
                        'Linux 超时清理必须支持整个解析进程组')
        parent = ('import subprocess,sys,time; '
                  'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); '
                  'print(child.pid,flush=True); time.sleep(60)')
        proc = subprocess.Popen([sys.executable, '-c', parent], stdout=subprocess.PIPE,
                                text=True, start_new_session=True)
        child = int(proc.stdout.readline().strip())
        try:
            gpu_worker.terminate_process_tree(proc)
            self.assertIsNotNone(proc.poll())
            time.sleep(0.1)
            status = Path(f'/proc/{child}/status')
            if status.exists():
                self.assertIn('State:\tZ', status.read_text(), '解析子进程仍在运行')
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            proc.stdout.close()

    def test_worker_rejects_second_instance_on_linux(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'config.json'
            config.write_text(json.dumps(dict(parser_root=directory,
                address='http://127.0.0.1:1', worker_key='test-only')))
            command = [sys.executable, str(ROOT / 'gpu_worker.py'), '--config', str(config)]
            first = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, env=dict(os.environ, PYTHONUNBUFFERED='1'))
            try:
                time.sleep(0.5)
                self.assertIsNone(first.poll(), '首个 worker 必须取得 Linux 锁并持续运行')
                second = subprocess.run(command, capture_output=True, text=True, timeout=5)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertIn('已有GPU worker运行', second.stdout)
            finally:
                first.terminate()
                first.communicate(timeout=5)

    def test_wrapper_preserves_slurm_device_and_uses_linux_entrypoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'run_remote.py').write_bytes((ROOT / 'run_remote.py').read_bytes())
            executable = root / '.venv' / 'bin' / 'mineru-kit'
            executable.parent.mkdir(parents=True)
            executable.write_text('#!' + sys.executable + '\nimport os,json\n'
                'open(os.environ["CAPTURE_ENV"],"w").write(json.dumps(dict(os.environ)))\n')
            executable.chmod(0o755)
            job = root / 'jobs' / ('a' * 24)
            job.mkdir(parents=True)
            env = dict(os.environ, SLURM_JOB_ID='test-only', CUDA_VISIBLE_DEVICES='2',
                       GGML_VK_VISIBLE_DEVICES='2', CAPTURE_ENV=str(root / 'env.json'))
            result = subprocess.run([sys.executable, str(root / 'run_remote.py'), 'a' * 24],
                                    env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            actual = json.loads((root / 'env.json').read_text())
            self.assertEqual(actual['CUDA_VISIBLE_DEVICES'], '2')
            self.assertEqual(actual['GGML_VK_VISIBLE_DEVICES'], '2')
            self.assertEqual(actual['MINERU_LLAMA_CPP_BACKEND'], 'vulkan')

    def test_wrapper_rejects_inference_outside_slurm(self):
        env = {key: value for key, value in os.environ.items() if key != 'SLURM_JOB_ID'}
        result = subprocess.run([sys.executable, str(ROOT / 'run_remote.py'), 'a' * 24],
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Slurm', result.stderr)


if __name__ == '__main__':
    unittest.main()
