"""维护者电脑通过既有 SSH 身份管理共享服务，不携带远端凭据。"""
import json
import os
from pathlib import Path
import subprocess
import time


GATEWAY_ROOT = '~/research-gpu-tools/pdf/gateway'
GATEWAY_CONTROL = 'python3 '+GATEWAY_ROOT+'/service_control_linux.py'
WORKER_CONTROL = 'python3 ~/research-gpu-tools/deploy/slurm/service_control.py pdf'
WORKER_ACTIVE_STATES = {'submitted', 'stopping', 'RUNNING', 'PENDING', 'CONFIGURING',
                        'COMPLETING', 'SUSPENDED', 'RESIZING', 'REQUEUED', 'REQUEUE_FED',
                        'REQUEUE_HOLD', 'SIGNALING', 'STAGE_OUT', 'STOPPED'}
STOP_TIMEOUT_SECONDS = 120


def stop_shared_services(ssh_config=None, runner=None):
    """先确认 Slurm 作业已退出，再停入口；查询失败时保留入口。"""
    try:
        state = _worker_action('stop', ssh_config, runner)
        deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
        while state != 'stopped':
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('等待 Slurm 作业退出超时，尚未停止内网入口')
            time.sleep(min(1, remaining))
            state = _worker_action('status', ssh_config, runner)
    except RuntimeError as error:
        raise RuntimeError('GPU worker停止失败：'+str(error)+'。请检查本机 SSH 连接后重试。') from error
    try:
        _gateway_action('stop', ssh_config, runner)
    except RuntimeError as error:
        raise RuntimeError('GPU worker已停止；内网入口停止失败：'+str(error)+'。可关闭开关重试。') from error
    return {'worker': 'stopped', 'gateway': 'stopped'}


def _run_control(host, name, remote, ssh_config=None, runner=None):
    config = Path(ssh_config) if ssh_config else Path.home()/'.ssh'/'config'
    command = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-F', str(config), host, remote]
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    try:
        result = (runner or subprocess.run)(command, capture_output=True, text=True, encoding='utf-8',
                                            errors='replace', timeout=40, **options)
        if result.returncode:
            raise RuntimeError('SSH 执行失败或进程身份核验未通过')
        return result.stdout
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        raise RuntimeError(name+'操作失败：'+str(error)) from error


def start_shared_services(ssh_config=None, runner=None):
    """先启动 Linux 入口，再由 Slurm 控制器幂等启动 worker。"""
    _gateway_action('start', ssh_config, runner)
    try:
        if _worker_action('start', ssh_config, runner) == 'stopped':
            raise RuntimeError('未收到 Slurm 作业启动确认')
    except RuntimeError as error:
        raise RuntimeError('内网入口已启动；'+str(error)+'。可重试开启，或关闭开关停止已启动的入口。') from error


def shared_service_status(ssh_config=None, runner=None):
    """只读核验两端，返回原布尔接口；故障始终抛错而非报告关闭。"""
    gateway = _gateway_action('status', ssh_config, runner)
    worker = _worker_action('status', ssh_config, runner)
    return {'gateway': gateway == 'verified', 'worker': worker != 'stopped'}


def _control_state(output, name, allowed, worker=False):
    try:
        payload = json.loads(output)
        if not isinstance(payload, dict) or (worker and payload.get('service') != 'pdf'):
            raise ValueError('服务身份不匹配')
        state = payload['state']
        if state not in allowed:
            raise ValueError('未收到远端状态确认')
        return state
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError(name+'状态未确认，不能确定远端是否运行') from error


def _worker_action(action, ssh_config=None, runner=None):
    output = _run_control('service-cluster', 'GPU worker', WORKER_CONTROL+' '+action, ssh_config, runner)
    return _control_state(output, 'GPU worker', WORKER_ACTIVE_STATES | {'stopped'}, worker=True)


def _gateway_action(action, ssh_config=None, runner=None):
    output = _run_control('service-gateway', '内网入口', GATEWAY_CONTROL+' '+action, ssh_config, runner)
    allowed = {'start': {'verified'}, 'status': {'verified', 'already_stopped'},
               'stop': {'stopped', 'already_stopped'}}[action]
    return _control_state(output, '内网入口', allowed)
