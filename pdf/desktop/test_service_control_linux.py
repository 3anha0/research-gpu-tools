"""只验证控制函数协议；所有启停使用替身，不连接真实服务或创建窗口。"""
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

spec = importlib.util.spec_from_file_location('linux_desktop_control', Path(__file__).with_name('service_control.py'))
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)


def result(command, state, worker=False):
    payload = {'state': state}
    if worker:
        payload.update(service='pdf', job_id='1001')
    return subprocess.CompletedProcess(command, 0, json.dumps(payload), '')


def test_linux_start_targets_gateway_before_slurm():
    calls = []
    def runner(command, **options):
        calls.append(command[-2:])
        return result(command, 'verified' if len(calls) == 1 else 'submitted', worker=len(calls) == 2)
    control.start_shared_services(runner=runner)
    assert calls == [
        ['service-gateway', 'python3 ~/research-gpu-tools/pdf/gateway/service_control_linux.py start'],
        ['service-cluster', 'python3 ~/research-gpu-tools/deploy/slurm/service_control.py pdf start'],
    ]


@pytest.mark.parametrize('worker_state,expected', [('RUNNING', True), ('PENDING', True),
                                                 ('COMPLETING', True), ('stopped', False)])
def test_linux_status_preserves_boolean_contract(worker_state, expected):
    calls = []
    def runner(command, **options):
        calls.append(command[-2:])
        return result(command, 'verified' if command[-2] == 'service-gateway' else worker_state,
                      worker=command[-2] == 'service-cluster')
    assert control.shared_service_status(runner=runner) == {'gateway': True, 'worker': expected}
    assert calls == [
        ['service-gateway', 'python3 ~/research-gpu-tools/pdf/gateway/service_control_linux.py status'],
        ['service-cluster', 'python3 ~/research-gpu-tools/deploy/slurm/service_control.py pdf status'],
    ]


def test_stop_waits_until_slurm_stopped_before_gateway(monkeypatch):
    if hasattr(control, 'time'):
        monkeypatch.setattr(control.time, 'sleep', lambda seconds: None)
    calls = []
    states = iter(['stopping', 'COMPLETING', 'stopped'])
    def runner(command, **options):
        calls.append(command[-2:])
        return result(command, next(states), worker=True) if command[-2] == 'service-cluster' else result(command, 'stopped')
    assert control.stop_shared_services(runner=runner) == {'worker': 'stopped', 'gateway': 'stopped'}
    assert calls == [
        ['service-cluster', 'python3 ~/research-gpu-tools/deploy/slurm/service_control.py pdf stop'],
        ['service-cluster', 'python3 ~/research-gpu-tools/deploy/slurm/service_control.py pdf status'],
        ['service-cluster', 'python3 ~/research-gpu-tools/deploy/slurm/service_control.py pdf status'],
        ['service-gateway', 'python3 ~/research-gpu-tools/pdf/gateway/service_control_linux.py stop'],
    ]


@pytest.mark.parametrize('worker_stdout,code', [('{"state":"unknown"}', 0), ('not-json', 0),
                                             ('{"state":"stopped","service":"sam2"}', 0), ('', 1)])
def test_query_failure_never_becomes_false(worker_stdout, code):
    def runner(command, **options):
        if command[-2] == 'service-gateway':
            return result(command, 'verified')
        return subprocess.CompletedProcess(command, code, worker_stdout, 'private diagnostic')
    with pytest.raises(RuntimeError):
        control.shared_service_status(runner=runner)


def test_worker_query_failure_after_stop_keeps_gateway_running(monkeypatch):
    if hasattr(control, 'time'):
        monkeypatch.setattr(control.time, 'sleep', lambda seconds: None)
    calls = []
    def runner(command, **options):
        calls.append(command[-2:])
        return result(command, 'stopping', worker=True) if len(calls) == 1 else subprocess.CompletedProcess(command, 1, '', '')
    with pytest.raises(RuntimeError):
        control.stop_shared_services(runner=runner)
    assert len(calls) == 2
    assert all(host == 'service-cluster' for host, remote in calls)
