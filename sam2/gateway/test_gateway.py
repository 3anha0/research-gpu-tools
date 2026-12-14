"""网关协议集成测试；仅在临时目录和 localhost 临时端口运行。"""
import hashlib
import http.client
import importlib
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest


def test_gateway_entrypoint_exists():
    assert os.path.isfile(os.path.join(os.path.dirname(__file__), 'gateway.py')), '缺少协议网关实现'


@pytest.fixture
def gateway(tmp_path):
    assert os.path.isfile(os.path.join(os.path.dirname(__file__), 'gateway.py')), '网关入口尚未实现'
    mod = importlib.import_module('gateway')
    config = dict(host='127.0.0.1', port=0, data_root=str(tmp_path / 'data'),
                  worker_key='worker-test-secret', min_free_bytes=0,
                  user_quota_bytes=1024*1024, get_wait_sec=1, lease_seconds=3,
                  users={'a'*32: dict(name='甲', token_sha256=hashlib.sha256(b'alpha').hexdigest(), enabled=True),
                         'b'*32: dict(name='乙', token_sha256=hashlib.sha256(b'beta').hexdigest(), enabled=True)},
                  workbench_path=str(tmp_path / 'workbench.html'))
    (tmp_path / 'workbench.html').write_text('<html>分享工作台<script>window.test=1;</script></html>', encoding='utf-8')
    server = mod.make_server(config)
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()

    def request(method, path, body=None, token='alpha', headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=4)
        values = dict(headers or {})
        if token is not None:
            values['Authorization'] = 'Bearer ' + token
        if isinstance(body, dict):
            body = json.dumps(body).encode('utf-8')
            values.setdefault('Content-Type', 'application/json')
        conn.request(method, path, body=body, headers=values)
        response = conn.getresponse()
        content = response.read()
        result = (response.status, dict(response.getheaders()), content)
        conn.close()
        return result

    server.request = request
    server.config_for_test = config
    yield server
    server.shutdown()
    server.server_close()
    thread.join(3)


def obj(result):
    return json.loads(result[2].decode('utf-8'))


def claim(gateway):
    return obj(gateway.request('POST', '/worker/claim', {'generation': 'c'*32}, token='worker-test-secret'))['command']


def enqueue(gateway, path='/local/load', body=b'payload', token='alpha'):
    response = gateway.request('POST', path, body, token, {'Content-Type': 'multipart/form-data; boundary=abc'})
    assert response[0] == 202
    return obj(response)['operation']


def complete(gateway, command, payload, status=200, content_type='application/json'):
    if isinstance(payload, dict):
        payload = json.dumps(payload).encode('utf-8')
    return gateway.request('POST', '/worker/complete/' + command['id'], payload,
                           'worker-test-secret', {'X-Lease': command['lease'],
                           'X-Response-Status': str(status), 'Content-Type': content_type})


def test_authentication_whitelist_and_no_secret_in_page(gateway):
    for token in (None, 'wrong', 'worker-test-secret'):
        assert gateway.request('GET', '/local/', token=token)[0] == 401
    assert gateway.request('GET', '/local/')[0] == 200
    for path in ('/local/import', '/local/results/../secret', '/local/%2e%2e/private', '/api', '/worker/input/abc'):
        assert gateway.request('GET', path)[0] in (401, 404)
    assert b'worker-test-secret' not in gateway.request('GET', '/local/')[2]


def test_post_is_streamed_queued_owned_and_input_lease_protected(gateway):
    op = enqueue(gateway)
    assert obj(gateway.request('GET', '/shared/operations/' + op))['state'] == 'queued'
    assert gateway.request('GET', '/shared/operations/' + op, token='beta')[0] == 404
    command = claim(gateway)
    assert (command['id'], command['owner'], command['method'], command['path'], command['body_size']) == (op, 'a'*32, 'POST', '/local/load', 7)
    assert command['headers'] == {'Content-Type': 'multipart/form-data; boundary=abc'}
    assert claim(gateway) is None
    assert gateway.request('GET', '/worker/input/' + op, token='worker-test-secret')[0] == 409
    assert gateway.request('GET', '/worker/input/' + op, token='worker-test-secret', headers={'X-Lease':command['lease']})[2] == b'payload'
    assert complete(gateway, command, {'session':'d'*32, 'name':'x.png'})[0] == 200
    assert obj(gateway.request('GET', '/shared/operations/' + op))['response_json']['session'] == 'd'*32
    assert obj(gateway.request('GET', '/shared/me')) == {'session':{'session':'d'*32, 'name':'x.png'}, 'job':None}
    assert obj(gateway.request('GET', '/shared/me', token='beta')) == {'session':None, 'job':None}


def test_result_range_cache_and_cross_owner_rejection(gateway):
    job = '20261025-120000-1234abcd'
    enqueue(gateway, '/local/export')
    assert complete(gateway, claim(gateway), {'job': job})[0] == 200
    result_path = '/local/results/' + job + '/masks.zip'
    outcome = []
    thread = threading.Thread(target=lambda:outcome.append(gateway.request('GET', result_path)))
    thread.start()
    command = None
    for unused in range(30):
        command = claim(gateway)
        if command: break
        time.sleep(0.005)
    assert command and command['path'] == result_path
    assert complete(gateway, command, b'0123456789', content_type='application/zip')[0] == 200
    thread.join(2)
    assert outcome[0][2] == b'0123456789'
    response = gateway.request('GET', result_path, headers={'Range':'bytes=2-5'})
    assert response[0] == 206 and response[2] == b'2345'
    assert response[1]['Content-Range'] == 'bytes 2-5/10'
    assert gateway.request('GET', result_path, headers={'Range':'bytes=-2'})[2] == b'89'
    assert gateway.request('GET', result_path, headers={'Range':'bytes=30-'})[0] == 416
    assert gateway.request('GET', result_path, token='beta')[0] == 404
    assert claim(gateway) is None


def test_get_timeout_is_bounded_and_unknown_session_is_rejected(gateway):
    assert gateway.request('GET', '/local/session/'+'e'*32)[0] == 404
    enqueue(gateway)
    complete(gateway, claim(gateway), {'session':'d'*32})
    started = time.time()
    result = gateway.request('GET', '/local/frame/'+'d'*32+'/0')
    assert result[0] == 504 and time.time()-started < 2
    assert obj(result)['operation']


def test_expired_post_is_not_replayed_and_stale_complete_rejected(gateway):
    gateway.store.config['lease_seconds'] = 0.15
    op = enqueue(gateway)
    command = claim(gateway)
    time.sleep(0.2)
    assert claim(gateway) is None
    assert obj(gateway.request('GET', '/shared/operations/'+op))['state'] == 'error'
    assert complete(gateway, command, {})[0] == 409


def test_heartbeat_renews_only_current_lease_and_health_is_filtered(gateway, monkeypatch):
    from types import SimpleNamespace
    clock = [time.time()]
    monkeypatch.setattr(importlib.import_module('gateway'), 'time', SimpleNamespace(time=lambda:clock[0]))
    gateway.store.config['lease_seconds'] = 0.4
    assert gateway.request('GET', '/local/health')[0] == 503
    enqueue(gateway)
    command = claim(gateway)
    clock[0] += 0.22
    response = gateway.request('POST', '/worker/heartbeat', {'generation':'c'*32, 'health':{'model':'SAM2', 'device':'cuda', 'gpu':'4090', 'torch':'x', 'path':'C:/secret'}, 'active':[command['id']]}, 'worker-test-secret')
    assert response[0] == 200
    clock[0] += 0.22
    assert obj(gateway.request('GET', '/local/health'))['worker_ready'] is True
    assert 'path' not in obj(gateway.request('GET', '/local/health'))
    assert complete(gateway, command, {'session':'d'*32})[0] == 200


def test_fail_and_http_error_are_sanitized(gateway):
    op = enqueue(gateway)
    command = claim(gateway)
    response = gateway.request('POST', '/worker/fail/'+op, {'error':'failed C:\\private\\secret.png worker-test-secret'}, 'worker-test-secret', {'X-Lease':command['lease']})
    assert response[0] == 200
    info = obj(gateway.request('GET', '/shared/operations/'+op))
    assert info['state'] == 'error'
    assert 'private' not in info['error'] and 'worker-test-secret' not in info['error']
    op = enqueue(gateway)
    complete(gateway, claim(gateway), {'error':'bad /home/private/input.jpg'}, 400)
    info = obj(gateway.request('GET', '/shared/operations/'+op))
    assert info['state'] == 'error' and info['response_status'] == 400
    assert 'private' not in json.dumps(info)


def test_quota_and_disk_reserve_refuse_before_enqueue(gateway):
    gateway.store.config['user_quota_bytes'] = 4
    assert gateway.request('POST', '/local/load', b'12345')[0] == 413
    assert claim(gateway) is None
    gateway.store.config['user_quota_bytes'] = 1024
    gateway.store.config['min_free_bytes'] = 10**20
    assert gateway.request('POST', '/local/load', b'x')[0] == 507
    assert claim(gateway) is None


def test_oversized_json_and_invalid_chunked_body_rejected(gateway):
    assert gateway.request('POST', '/local/prompt', b'', headers={'Content-Length':str(1024*1024+1)})[0] == 413
    assert gateway.request('POST', '/local/load', b'x', headers={'Transfer-Encoding':'chunked'})[0] == 400
    assert claim(gateway) is None


def test_restart_retains_queue_me_and_results_but_never_replays_running(gateway):
    mod = importlib.import_module('gateway')
    enqueue(gateway)
    complete(gateway, claim(gateway), {'session':'d'*32})
    running = enqueue(gateway, '/local/prompt')
    claim(gateway)
    queued = enqueue(gateway, '/local/reset')
    restarted = mod.GatewayStore(gateway.config_for_test)
    assert restarted.operation('a'*32, running)['state'] == 'error'
    assert restarted.operation('a'*32, queued)['state'] == 'queued'
    assert restarted.me('a'*32)['session']['session'] == 'd'*32


@pytest.mark.skipif(os.name != 'posix', reason='服务端配置写锁依赖 POSIX fcntl')
def test_admin_generates_private_file_and_revoke_is_immediate(gateway, tmp_path):
    config_path = tmp_path / 'gateway.json'
    config_path.write_text(json.dumps(gateway.config_for_test), encoding='utf-8')
    output_path = tmp_path / 'private-access.txt'
    script = os.path.join(os.path.dirname(__file__), 'gateway_admin.py')
    command = [sys.executable, script, '--config', str(config_path)]
    result = subprocess.run(command+['add-user', '--name', '测试用户', '--output', str(output_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert result.returncode == 0, result.stderr.decode('utf-8', errors='replace')
    private = json.loads(output_path.read_text(encoding='utf-8'))
    assert private['token'].encode() not in result.stdout
    assert b'worker-test-secret' not in result.stdout
    assert subprocess.run(command+['revoke', private['owner']], stdout=subprocess.PIPE).returncode == 0
    assert json.loads(config_path.read_text(encoding='utf-8'))['users'][private['owner']]['enabled'] is False
    # 文件配置每次鉴权重新读取，撤销不需要重启。
    gateway.store.config_path = str(config_path)
    gateway.request('GET', '/shared/me')
    values = json.loads(config_path.read_text(encoding='utf-8'))
    values['users']['a'*32]['enabled'] = False
    config_path.write_text(json.dumps(values), encoding='utf-8')
    assert gateway.request('GET', '/shared/me')[0] == 401


def test_workbench_shared_flag_precedes_business_script(gateway):
    page = gateway.request('GET', '/local/')[2]
    assert page.index(b'window.sam2Shared=true') < page.index(b'window.test=1')


def test_concurrent_claims_receive_distinct_commands(gateway):
    queued = [enqueue(gateway, '/local/prompt') for unused in range(3)]
    commands = [claim(gateway) for unused in range(3)]
    assert [item['id'] for item in commands if item] == queued
    assert len({item['lease'] for item in commands}) == 3


def test_truncated_upload_is_not_enqueued(gateway):
    connection = socket.create_connection(gateway.server_address)
    connection.sendall(b'POST /local/load HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer alpha\r\nContent-Length: 100\r\n\r\nshort')
    connection.shutdown(socket.SHUT_WR)
    assert b'400' in connection.recv(4096)
    connection.close()
    assert claim(gateway) is None
    assert list(gateway.store.command_root.iterdir()) == []


def test_worker_credential_and_generation_are_separate(gateway):
    assert gateway.request('POST', '/worker/claim', {'generation':'c'*32})[0] == 401
    assert gateway.request('POST', '/worker/heartbeat', {'generation':'invalid'}, token='worker-test-secret')[0] == 400
    assert gateway.request('POST', '/worker/claim', {'generation':'c'*32}, token='beta')[0] == 401


def test_result_cache_survives_restart_and_worker_offline(gateway):
    job = '20261025-120000-1234abcd'
    enqueue(gateway, '/local/export')
    complete(gateway, claim(gateway), {'job':job})
    path = '/local/results/'+job+'/metadata.json'
    assert gateway.request('GET', path)[0] == 504
    complete(gateway, claim(gateway), {'frames':2})
    gateway.store = importlib.import_module('gateway').GatewayStore(gateway.config_for_test)
    assert gateway.request('GET', '/local/health')[0] == 503
    assert obj(gateway.request('GET', path)) == {'frames':2}
    assert obj(gateway.request('GET', '/shared/me'))['job'] == job


def test_large_json_response_remains_available_as_original_operation_json(gateway):
    gateway.store.config['user_quota_bytes'] = 3*1024*1024
    operation = enqueue(gateway, '/local/prompt')
    payload = {'details':'x'*(1024*1024+1), 'areas':{'1':12}}
    assert complete(gateway, claim(gateway), payload)[0] == 200
    info = obj(gateway.request('GET', '/shared/operations/'+operation))
    assert info['response_json'] == payload


def test_terminal_success_releases_input_quota_without_deleting_response(gateway):
    gateway.store.config['user_quota_bytes'] = 100
    operation = enqueue(gateway, body=b'x'*70)
    command = claim(gateway)
    folder = gateway.store.command_root / operation
    assert (folder / 'input.bin').is_file()
    assert complete(gateway, command, {})[0] == 200
    assert not (folder / 'input.bin').exists()
    assert (folder / 'response.bin').read_bytes() == b'{}'
    enqueue(gateway, body=b'y'*70)


@pytest.mark.parametrize('terminal', ['fail', 'http_error', 'expired', 'restart'])
def test_terminal_failures_release_only_owned_input(gateway, terminal):
    operation = enqueue(gateway)
    command = claim(gateway)
    other = enqueue(gateway, body=b'other', token='beta')
    input_path = gateway.store.command_root / operation / 'input.bin'
    if terminal == 'fail':
        assert gateway.request('POST', '/worker/fail/'+operation, {'error':'失败'}, 'worker-test-secret', {'X-Lease':command['lease']})[0] == 200
    elif terminal == 'http_error':
        assert complete(gateway, command, {'error':'失败'}, status=400)[0] == 200
    elif terminal == 'expired':
        with gateway.store.lock:
            gateway.store.state['commands'][operation]['deadline'] = 0
        assert obj(gateway.request('GET', '/shared/operations/'+operation))['state'] == 'error'
    else:
        gateway.store = importlib.import_module('gateway').GatewayStore(gateway.config_for_test)
    assert not input_path.exists()
    assert (gateway.store.command_root / other / 'input.bin').read_bytes() == b'other'


def test_active_worker_input_download_delays_terminal_cleanup(gateway, monkeypatch):
    operation = enqueue(gateway, body=b'original-body')
    command = claim(gateway)
    handler = importlib.import_module('gateway').GatewayHandler
    original_send_file = handler.send_file
    entered, proceed = threading.Event(), threading.Event()

    def delayed_send_file(self, path, content_type, ranges=True):
        if path.name == 'input.bin':
            entered.set()
            assert proceed.wait(3)
        return original_send_file(self, path, content_type, ranges)

    monkeypatch.setattr(handler, 'send_file', delayed_send_file)
    responses = []
    thread = threading.Thread(target=lambda:responses.append(gateway.request('GET', '/worker/input/'+operation, token='worker-test-secret', headers={'X-Lease':command['lease']})))
    thread.start()
    try:
        assert entered.wait(2)
        assert complete(gateway, command, {})[0] == 200
        assert (gateway.store.command_root / operation / 'input.bin').is_file()
    finally:
        proceed.set()
        thread.join(3)
    assert responses[0][2] == b'original-body'
    # 客户端拿到最后字节后，服务端 finally 仍可能尚未获得调度。
    deadline = time.monotonic()+2
    while (gateway.store.command_root / operation / 'input.bin').exists() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert not (gateway.store.command_root / operation / 'input.bin').exists()
    assert (gateway.store.command_root / operation / 'response.bin').is_file()


@pytest.mark.parametrize('status', ['done', 'queued', 'running', 'error'])
def test_only_done_job_status_survives_worker_offline_and_is_owner_isolated(gateway, status):
    gateway.store.config['get_wait_sec'] = 0.05
    gateway.config_for_test['get_wait_sec'] = 0.05
    job = '20261025-120000-1234abcd'
    enqueue(gateway, '/local/export')
    assert complete(gateway, claim(gateway), {'job':job})[0] == 200
    path = '/local/job/'+job
    assert gateway.request('GET', path)[0] == 504
    payload = {'status':status, 'done':3, 'total':3}
    if status == 'done':
        payload.update(download='/local/results/'+job+'/masks.zip', video='/local/results/'+job+'/overlay.mp4')
    assert complete(gateway, claim(gateway), payload)[0] == 200
    # 重启入口令 worker 离线，同时验证终态缓存已经持久化。
    gateway.store = importlib.import_module('gateway').GatewayStore(gateway.config_for_test)
    assert gateway.request('GET', '/local/health')[0] == 503
    assert gateway.request('GET', path, token='beta')[0] == 404
    response = gateway.request('GET', path)
    if status == 'done':
        assert response[0] == 200 and obj(response) == payload
        assert claim(gateway) is None
    else:
        assert response[0] == 504
        assert claim(gateway)['path'] == path
