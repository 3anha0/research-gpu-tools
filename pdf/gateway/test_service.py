"""验证共享队列的并发、恢复、认证与缓存行为。"""
import concurrent.futures
import importlib
import importlib.util
import json
import threading
import urllib.error
import urllib.request
import pytest

PDF = b'%PDF-1.4\nshared research sample\n%%EOF'


def service():
    assert importlib.util.find_spec('service'), '尚未实现统一服务'
    return importlib.import_module('service')


def test_duplicate_upload_and_single_claim(tmp_path):
    store = service().JobStore(tmp_path)
    first = store.submit(PDF, '中文 论文.pdf')
    assert store.submit(PDF, 'renamed.pdf')['id'] == first['id']
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        claims = list(pool.map(lambda _: store.claim(), range(2)))
    assert len([c for c in claims if c]) == 1
    assert store.public(first['id'])['state'] == 'running'


def test_restart_lease_recovery_rejects_stale_worker(tmp_path):
    clock = [100.0]
    mod = service()
    store = mod.JobStore(tmp_path, lease_seconds=30, clock=lambda: clock[0])
    job = store.submit(PDF, 'paper.pdf')
    old = store.claim()
    restarted = mod.JobStore(tmp_path, lease_seconds=30, clock=lambda: clock[0])
    assert restarted.claim() is None
    clock[0] += 31
    new = restarted.claim()
    assert new['id'] == job['id'] and new['lease'] != old['lease']
    with pytest.raises(ValueError, match='租约'):
        restarted.heartbeat(job['id'], old['lease'])


def test_invalid_pdf_rejected_without_job(tmp_path):
    store = service().JobStore(tmp_path)
    with pytest.raises(ValueError, match='PDF'):
        store.submit(b'not pdf', 'paper.pdf')
    assert not store.jobs


def test_http_auth_and_worker_role(tmp_path):
    mod = service()
    store = mod.JobStore(tmp_path)
    http = mod.Server(('127.0.0.1', 0), mod.make_handler(store, 'client-test', 'worker-test'))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    base = 'http://127.0.0.1:' + str(http.server_port)
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(base + '/v1/health')
        assert error.value.code == 401
        request = urllib.request.Request(base + '/v1/health', headers={'Authorization': 'Bearer client-test'})
        assert json.load(urllib.request.urlopen(request))['service'] == 'PDF解析助手'
        request = urllib.request.Request(base + '/worker/claim', data=b'{}', headers={'Authorization': 'Bearer client-test'})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        assert error.value.code == 401
    finally:
        http.shutdown()
        http.server_close()
