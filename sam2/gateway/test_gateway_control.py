"""仅在独立 Linux 临时目录和随机回环端口测试入口生命周期。"""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform.startswith('linux'), '网关控制使用 Linux /proc 与 fcntl')
class GatewayLifecycleTests(unittest.TestCase):
    def test_start_status_stop(self):
        with tempfile.TemporaryDirectory(prefix='sam2-gateway-') as tmp:
            root = Path(tmp)
            for name in ('gateway.py', 'gateway_control.py', 'gateway_process.py'):
                shutil.copyfile(Path(__file__).with_name(name), root / name)
            with socket.socket() as port_probe:
                port_probe.bind(('127.0.0.1', 0))
                port = port_probe.getsockname()[1]
            page = root / 'workbench.html'
            page.write_text('<html><script></script></html>', encoding='utf-8')
            config = dict(host='127.0.0.1', port=port, data_root=str(root / 'data'),
                          users={}, worker_key=secrets.token_urlsafe(32), workbench_path=str(page))
            (root / 'server_config.json').write_text(json.dumps(config), encoding='utf-8')

            def run(action):
                result = subprocess.run([sys.executable, str(root / 'gateway_control.py'), action],
                                        cwd=root, capture_output=True, text=True, timeout=40)
                if result.returncode:
                    detail = root / 'control.err.log'
                    self.fail(detail.read_text(encoding='utf-8') if detail.is_file() else result.stdout)
                return json.loads(result.stdout)

            self.assertEqual(run('status')['state'], 'already_stopped')
            try:
                status = run('start')
                self.assertEqual(status['state'], 'verified')
                self.assertEqual(run('status'), status)
                self.assertEqual(run('start'), status)
                with socket.create_connection(('127.0.0.1', port), timeout=2):
                    pass
            finally:
                stopped = run('stop')
            self.assertEqual(stopped['state'], 'stopped')
            self.assertEqual(run('status')['state'], 'already_stopped')
            with socket.socket() as probe:
                self.assertNotEqual(probe.connect_ex(('127.0.0.1', port)), 0)


if __name__ == '__main__':
    unittest.main()
