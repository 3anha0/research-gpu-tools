"""验证真实密码 SSH、固定公钥及大文件转发，避免只验证假连接。"""
import hashlib
import json
import socket
import threading
import time
import urllib.request

import pytest

from ssh_test_fixture import SSHFixture


@pytest.fixture
def server():
    fixture = SSHFixture()
    yield fixture
    fixture.close()


def connection(server, tmp_path, **values):
    try:
        from service_connection import ServiceConnection
    except ImportError:
        pytest.fail('尚未实现自动 SSH 连接组件')
    key_file = server.write_keys(tmp_path/'keys.json', wrong=values.pop('wrong_key', False))
    return ServiceConnection('127.0.0.1', server.port, 'fixture-user',
                             values.pop('password', 'fixture-password'), 'a'*32,
                             host_keys_path=key_file, timeout=3, **values)


def test_password_login_forwards_real_http_and_large_upload(server, tmp_path):
    client = connection(server, tmp_path)
    try:
        result = client.connect('sam2')
        assert result['access_code'] == 'fixture-application-code'
        assert result['owner'] == 'b'*32
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        assert opener.open(result['endpoint']+'/ping', timeout=5).read() == b'fixture-http-through-ssh'
        body = b'upload\0fixture'*200000
        request = urllib.request.Request(result['endpoint']+'/upload', data=body)
        response = json.load(opener.open(request, timeout=10))
        assert response == {'bytes': 2800000, 'sha256': hashlib.sha256(body).hexdigest()}
        assert server.forward_targets == [('127.0.0.1',18741), ('127.0.0.1',18741)]
        assert server.bootstrap_requests == [dict(version=1,service='sam2',client_id='a'*32,label='')]
        assert client.is_connected
    finally:
        client.close()
    host, port = result['endpoint'].split('//')[1].split(':')
    with socket.socket() as probe:
        assert probe.connect_ex((host,int(port))) != 0
    assert not client.is_connected


def test_wrong_password_fails_without_exposing_it(server, tmp_path):
    client = connection(server, tmp_path, password='wrong-fixture-password')
    with pytest.raises(Exception) as error:
        client.connect('pdf')
    assert 'wrong-fixture-password' not in str(error.value)
    assert server.bootstrap_requests == []
    assert not client.is_connected


def test_wrong_host_key_is_rejected_before_password(server, tmp_path):
    client = connection(server, tmp_path, wrong_key=True)
    with pytest.raises(Exception):
        client.connect('sam2')
    assert server.auth_attempts == []
    assert server.bootstrap_requests == []


def test_remote_reply_cannot_redirect_to_arbitrary_port(server, tmp_path):
    server.return_port = 22
    client = connection(server, tmp_path)
    with pytest.raises(Exception):
        client.connect('sam2')
    assert not client.is_connected
    assert server.forward_targets == []


def test_close_during_connect_prevents_late_listener(server, tmp_path):
    server.block_bootstrap = True
    client = connection(server, tmp_path)
    results = []
    def connect():
        try:
            results.append(client.connect('sam2'))
        except Exception:
            results.append('cancelled')
    worker = threading.Thread(target=connect, daemon=True)
    worker.start()
    assert server.bootstrap_entered.wait(4)
    client.close()
    server.release_bootstrap.set()
    worker.join(4)
    assert not worker.is_alive()
    assert results == ['cancelled']
    assert not client.is_connected


def test_close_before_connect_never_authenticates(server, tmp_path):
    client = connection(server, tmp_path)
    client.close()
    with pytest.raises(Exception):
        client.connect('pdf')
    assert server.auth_attempts == []


def test_remote_disconnect_updates_connection_state(server, tmp_path):
    client = connection(server, tmp_path)
    client.connect('pdf')
    for transport in server.transports:
        transport.close()
    deadline = time.monotonic()+3
    while client.is_connected and time.monotonic()<deadline:
        time.sleep(.02)
    assert not client.is_connected
    client.close()
