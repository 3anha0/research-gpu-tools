"""本人队列、取消与实时导出任务协议回归。"""
import importlib
import json
import threading
import io

import pytest

from test_gateway import gateway, obj, enqueue, claim, complete


def test_queue_cancel_is_owned_persistent_and_skipped_by_claim(gateway):
    first = enqueue(gateway)
    other = enqueue(gateway, token='beta')
    queue = gateway.request('GET', '/shared/queue')
    assert queue[0] == 200
    assert obj(queue)['operations'] == [dict(id=first, path='/local/load', state='queued',
        position=1, created=gateway.store.state['commands'][first]['created'], cancellable=True)]
    assert gateway.request('POST', '/shared/cancel', {'operation':other})[0] == 404
    assert gateway.request('POST', '/shared/cancel', {'operation':first})[0] == 200
    assert not (gateway.store.command_root / first / 'input.bin').exists()
    gateway.store = importlib.import_module('gateway').GatewayStore(gateway.config_for_test)
    assert obj(gateway.request('GET', '/shared/operations/'+first))['state'] == 'cancelled'
    assert obj(gateway.request('GET', '/shared/queue')) == {'operations':[]}
    assert claim(gateway)['id'] == other


def test_running_operation_cannot_be_cancelled(gateway):
    operation = enqueue(gateway)
    command = claim(gateway)
    response = gateway.request('POST', '/shared/cancel', {'operation':operation})
    assert response[0] == 409
    assert obj(gateway.request('GET', '/shared/queue'))['operations'][0]['cancellable'] is False
    assert complete(gateway, command, {})[0] == 200


def test_tasks_are_filtered_and_always_refetched(gateway):
    gateway.store.config['get_wait_sec'] = 0.05
    job = '20261025-120000-1234abcd'
    enqueue(gateway, '/local/export')
    complete(gateway, claim(gateway), {'job':job})
    for state in ('queued', 'running'):
        assert gateway.request('GET', '/local/tasks')[0] == 504
        command = claim(gateway)
        assert command['path'] == '/local/tasks'
        payload = dict(job=job, status=state, done=0, total=10, position=1, created=1)
        assert complete(gateway, command, {'tasks':[dict(payload, secret='private'),
            dict(job='20261025-120000-deadbeef', status='running')], 'secret':'private'})[0] == 200
        assert obj(gateway.request('GET', '/shared/operations/'+command['id']))['response_json'] == {'tasks':[payload]}
        assert json.loads((gateway.store.command_root / command['id'] / 'response.bin').read_text()) == {'tasks':[payload]}
    assert claim(gateway) is None


def test_local_cancel_requires_owned_job_and_invalidates_job_cache(gateway):
    gateway.store.config['get_wait_sec'] = 0.05
    job = '20261025-120000-1234abcd'
    assert gateway.request('POST', '/local/cancel', {'job':job})[0] == 404
    enqueue(gateway, '/local/export')
    complete(gateway, claim(gateway), {'job':job})
    path = '/local/job/'+job
    assert gateway.request('GET', path)[0] == 504
    complete(gateway, claim(gateway), {'status':'done'})
    assert gateway.request('GET', path)[0] == 200
    assert gateway.request('POST', '/local/cancel', {'job':job}, token='beta')[0] == 404
    response = gateway.request('POST', '/local/cancel', {'job':job})
    assert response[0] == 202
    command = claim(gateway)
    assert command['path'] == '/local/cancel'
    assert complete(gateway, command, {'job':job, 'status':'cancelled'})[0] == 200
    assert gateway.request('GET', path)[0] == 504
    assert claim(gateway)['path'] == path


def test_cancel_and_claim_race_has_one_winner(gateway):
    mod = importlib.import_module('gateway')
    for unused in range(10):
        operation = enqueue(gateway)
        barrier = threading.Barrier(2)
        outcomes = []

        def cancel():
            barrier.wait()
            try:
                outcomes.append(('cancel', gateway.store.cancel('a'*32, operation)))
            except mod.GatewayError as error:
                outcomes.append(('error', error.status))

        thread = threading.Thread(target=cancel)
        thread.start()
        barrier.wait()
        command = gateway.store.claim('c'*32)
        thread.join(3)
        assert not thread.is_alive()
        state = gateway.store.operation('a'*32, operation)['state']
        if state == 'cancelled':
            assert command is None
            assert outcomes == [('cancel', {'state':'cancelled'})]
        else:
            assert state == 'running' and command['id'] == operation
            assert outcomes == [('error', 409)]
            gateway.store.finish(operation, command['lease'], 2, io.BytesIO(b'{}'), 200, 'application/json')


def test_stale_status_cannot_restore_cache_after_cancel(gateway):
    gateway.store.config['get_wait_sec'] = 0.05
    job = '20261025-120000-1234abcd'
    enqueue(gateway, '/local/export')
    complete(gateway, claim(gateway), {'job':job})
    path = '/local/job/'+job
    assert gateway.request('GET', path)[0] == 504
    stale = claim(gateway)
    assert gateway.request('POST', '/local/cancel', {'job':job})[0] == 202
    cancel = claim(gateway)
    assert complete(gateway, cancel, {'job':job, 'status':'cancelled'})[0] == 200
    assert complete(gateway, stale, {'status':'done'})[0] == 200
    assert gateway.request('GET', path)[0] == 504


@pytest.mark.parametrize('value', [None, 3, [], {}, 'invalid'])
def test_invalid_cancellation_payloads_are_rejected(gateway, value):
    assert gateway.request('POST', '/shared/cancel', {'operation':value})[0] == 400
    assert gateway.request('POST', '/local/cancel', {'job':value})[0] == 400
    assert claim(gateway) is None


@pytest.mark.parametrize('video', [None, 'https://evil.test/a.mp4', '/local/results/20261025-120000-1234abcd/overlay.mp4'])
def test_done_tasks_restore_only_safe_owned_result_links(gateway, video):
    gateway.store.config['get_wait_sec'] = 0.05
    job = '20261025-120000-1234abcd'
    enqueue(gateway, '/local/export')
    complete(gateway, claim(gateway), {'job':job})
    assert gateway.request('GET', '/local/tasks')[0] == 504
    command = claim(gateway)
    assert complete(gateway, command, {'tasks':[dict(job=job, status='done',
        video=video, download='https://evil.test/data', preview='/private') ]})[0] == 200
    task = obj(gateway.request('GET', '/shared/operations/'+command['id']))['response_json']['tasks'][0]
    assert task['download'] == '/local/results/'+job+'/masks.zip'
    assert task['preview'] == '/local/results/'+job+'/overlay_00000.jpg'
    assert task.get('video') == (video if video == '/local/results/'+job+'/overlay.mp4' else None)


def test_load_claim_limit_keeps_control_requests_and_queued_cancel_available(gateway):
    loads = [enqueue(gateway) for unused in range(9)]
    first = claim(gateway)
    assert first['id'] == loads[0]
    control = enqueue(gateway, '/local/reset')
    assert claim(gateway)['id'] == control
    assert claim(gateway) is None
    assert gateway.request('POST', '/shared/cancel', {'operation':loads[-1]})[0] == 200
    assert complete(gateway, first, {})[0] == 200
    assert claim(gateway)['id'] == loads[1]


@pytest.mark.parametrize('path', ['/local/tasks', '/local/job/20261025-120000-1234abcd'])
def test_status_poll_gc_is_bounded_and_preserves_business_data(gateway, monkeypatch, path):
    from types import SimpleNamespace
    mod = importlib.import_module('gateway')
    clock = [1000.0]
    monkeypatch.setattr(mod, 'time', SimpleNamespace(time=lambda:clock[0]))
    store = gateway.store
    owner = 'a'*32

    def request(method, target, payload=b''):
        command = store.enqueue(owner, method, target, 'application/json', len(payload), io.BytesIO(payload))
        leased = store.claim('c'*32)
        assert leased['id'] == command['id']
        store.finish(command['id'], leased['lease'], 20, io.BytesIO(b'{"status":"running"}'), 200, 'application/json')
        return command['id']

    # 原始上传及结果响应必须永远不进入此状态查询GC。
    upload = request('POST', '/local/load', b'input')
    result = request('GET', '/local/results/20261025-120000-1234abcd/masks.zip')
    foreign = store.enqueue('b'*32, 'GET', path, 'application/json', 0, None)
    lease = store.claim('c'*32)
    store.finish(foreign['id'], lease['lease'], 2, io.BytesIO(b'{}'), 200, 'application/json')
    old = []
    for unused in range(12):
        old.append(request('GET', path))
        clock[0] += 61
    retained = [c for c in store.state['commands'].values() if c['owner']==owner and c['path']==path]
    assert len(retained) <= 2
    assert len(list(store.command_root.iterdir())) <= 5
    assert (store.command_root / upload / 'response.bin').is_file()
    assert (store.command_root / result / 'response.bin').is_file()
    assert foreign['id'] in store.state['commands']
    assert old[-1] in store.state['commands']
