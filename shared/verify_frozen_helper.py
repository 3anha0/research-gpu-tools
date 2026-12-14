"""只检查已打包连接器的身份拒绝、退出和子进程清理，不打开 GUI。"""
import json
from pathlib import Path
import subprocess
import time

import psutil
from ssh_test_fixture import SSHFixture


def main():
    executable = Path(__file__).parent / 'dist' / 'ServiceTunnel.exe'
    server = SSHFixture()
    children = []
    proc = subprocess.Popen([str(executable), '--service', 'sam2'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    request = dict(version=1, host='127.0.0.1', port=server.port,
                   username='fixture-user', password='fixture-password',
                   client_id='f' * 32, label='')
    try:
        proc.stdin.write((json.dumps(request) + '\n').encode())
        proc.stdin.flush()
        deadline = time.monotonic() + 5
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                children.extend(psutil.Process(proc.pid).children(recursive=True))
            except psutil.NoSuchProcess:
                break
            time.sleep(.05)
        proc.wait(timeout=15)
        data, errors = proc.stdout.read(), proc.stderr.read()
        event = json.loads(data)
        assert proc.returncode == 1
        assert event['type'] == 'error'
        assert event['message'] == '服务器身份校验失败，请联系维护者。'
        assert errors == b''
        assert b'fixture-password' not in data
        assert not server.auth_attempts, '身份拒绝必须发生在密码发送前'
        assert all(not child.is_running() for child in children)
        report = dict(passed=True, frozen_host_identity_rejected=True,
                      password_never_sent=True, exit_code=proc.returncode,
                      stderr_empty=True, no_orphan_process=True,
                      gui_opened=False)
        (executable.parent / 'frozen-verification.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)
        server.close()


if __name__ == '__main__':
    main()
