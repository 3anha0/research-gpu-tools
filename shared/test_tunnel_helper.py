"""验证真实子进程协议、EOF清理和密码认证，不启动桌面界面。"""
import json
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import threading
import urllib.request

import pytest

from ssh_test_fixture import SSHFixture


def launch(tmp_path, server, password='fixture-password', wrong_key=False):
    script = Path(__file__).with_name('tunnel_helper.py')
    if not script.exists():
        pytest.fail('尚未实现 SSH 子进程协议')
    for name in ('tunnel_helper.py','service_connection.py'):
        shutil.copy2(script.with_name(name),tmp_path/name)
    server.write_keys(tmp_path/'service_host_keys.json',wrong=wrong_key)
    proc = subprocess.Popen([sys.executable,'-u',str(tmp_path/'tunnel_helper.py'),'--service','sam2'],
                            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    proc.stdin.write((json.dumps(dict(version=1,host='127.0.0.1',port=server.port,
        username='fixture-user',password=password,client_id='a'*32,label=''))+'\n').encode())
    proc.stdin.flush()
    return proc


def line(proc):
    result = queue.Queue()
    threading.Thread(target=lambda:result.put(proc.stdout.readline()),daemon=True).start()
    data = result.get(timeout=10)
    assert data
    return json.loads(data),data


@pytest.fixture
def server():
    fixture = SSHFixture()
    yield fixture
    fixture.close()


def test_helper_ready_serves_http_and_eof_closes_listener(tmp_path,server):
    proc = launch(tmp_path,server)
    try:
        value,raw = line(proc)
        assert value['type']=='ready' and value['version']==1
        assert value['service']=='sam2'
        assert b'fixture-password' not in raw
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(value['endpoint']+'/ping',timeout=5) as response:
            assert response.read()==b'fixture-http-through-ssh'
        proc.stdin.close()
        assert proc.wait(5)==0
        host,port=value['endpoint'].split('//')[1].split(':')
        with socket.socket() as probe:assert probe.connect_ex((host,int(port)))!=0
        assert proc.stderr.read()==b''
    finally:
        if proc.poll() is None:proc.kill();proc.wait(5)


def test_helper_bad_password_reports_safe_error_and_exits(tmp_path,server):
    proc = launch(tmp_path,server,password='wrong-fixture-password')
    try:
        value,raw = line(proc)
        assert value['type']=='error'
        assert b'wrong-fixture-password' not in raw
        assert 'access_code' not in value
        assert proc.wait(5)==1
        assert proc.stderr.read()==b''
    finally:
        if proc.poll() is None:proc.kill();proc.wait(5)


def test_helper_stop_during_login_never_sends_late_ready(tmp_path,server):
    server.block_bootstrap=True
    proc = launch(tmp_path,server)
    try:
        assert server.bootstrap_entered.wait(5)
        proc.stdin.write(b'{"type":"stop"}\n');proc.stdin.flush()
        assert proc.wait(5)==0
        server.release_bootstrap.set()
        assert b'"ready"' not in proc.stdout.read()
    finally:
        if proc.poll() is None:proc.kill();proc.wait(5)
