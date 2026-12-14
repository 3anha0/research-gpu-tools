"""维护者开关的异步行为与远端进程状态契约。"""
import importlib
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest


def test_start_failure_does_not_start_worker():
    control = importlib.import_module('service_control')
    assert hasattr(control, 'start_shared_services'), '缺少窗口内启动服务接口'
    commands = []
    def run(command, **options):
        commands.append(command)
        return subprocess.CompletedProcess(command, 1, '', 'denied')
    with pytest.raises(RuntimeError, match='入口'):
        control.start_shared_services(runner=run)
    assert len(commands) == 1 and commands[0][-2] == 'service-gateway'


def test_start_services_in_dependency_order():
    control = importlib.import_module('service_control')
    assert hasattr(control, 'start_shared_services'), '缺少窗口内启动服务接口'
    commands = []
    def run(command, **options):
        assert options['timeout'] <= 40
        commands.append(command)
        payload = {'state': 'verified'} if command[-2] == 'service-gateway' else {'service': 'pdf', 'job_id': '1001', 'state': 'submitted'}
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), '')
    control.start_shared_services(runner=run)
    assert [command[-2] for command in commands] == ['service-gateway', 'service-cluster']
    assert commands[0][-1] == 'python3 ~/research-gpu-tools/pdf/gateway/service_control_linux.py start'
    assert commands[1][-1] == 'python3 ~/research-gpu-tools/deploy/slurm/service_control.py pdf start'


def managed_app(tmp_path, monkeypatch, managed=True):
    mod = importlib.import_module('app')
    monkeypatch.setattr(mod.messagebox, 'showerror', lambda *args, **kwargs: None)
    settings = tmp_path/'settings.json'
    settings.write_text(json.dumps({'manage_shared_service_on_close': managed}))
    app = mod.PdfApp(config_dir=tmp_path, visible=False, check_service=False,
                     defaults={'address': 'http://127.0.0.1:1', 'client_key': 'test'})
    return mod, app


def pump(app, until, seconds=5):
    deadline = time.monotonic()+seconds
    while not until() and time.monotonic() < deadline:
        app.root.update()
        time.sleep(.02)
    assert until(), '后台操作未完成'


def case_normal_client_has_no_service_switch(tmp_path, monkeypatch):
    _, app = managed_app(tmp_path, monkeypatch, managed=False)
    try:
        assert hasattr(app, 'service_panel'), '缺少维护者服务控制区'
        app.root.update()
        assert not app.service_panel.winfo_manager()
    finally:
        app.root.destroy()


def case_switch_starts_stops_without_closing_window(tmp_path, monkeypatch):
    mod, app = managed_app(tmp_path, monkeypatch)
    assert hasattr(app, 'service_switch'), '缺少维护者服务开关'
    release = threading.Event()
    running = {'gateway': False, 'worker': False}
    def start():
        release.wait(3)
        running.update(gateway=True, worker=True)
    monkeypatch.setattr(mod, 'start_shared_services', start)
    monkeypatch.setattr(mod, 'shared_service_status', lambda: dict(running))
    monkeypatch.setattr(mod, 'stop_shared_services', lambda: running.update(gateway=False, worker=False))
    monkeypatch.setattr(mod.messagebox, 'askyesno', lambda *args, **kwargs: True)
    try:
        app.service_switch.invoke()
        assert app.service_pending
        assert app.service_switch.instate(['disabled'])
        app.service_switch.invoke()  # 禁用期间不能重复启动。
        release.set()
        pump(app, lambda: not app.service_pending)
        assert app.service_enabled.get() and app.service_state == 'on'
        app.service_switch.invoke()
        pump(app, lambda: not app.service_pending)
        assert not app.service_enabled.get() and app.service_state == 'off'
        assert not app._destroyed
    finally:
        release.set()
        app.root.destroy()


def case_partial_start_failure_can_be_switched_off(tmp_path, monkeypatch):
    mod, app = managed_app(tmp_path, monkeypatch)
    assert hasattr(app, 'service_switch'), '缺少维护者服务开关'
    def fail():
        raise RuntimeError('GPU worker 启动失败')
    monkeypatch.setattr(mod, 'start_shared_services', fail)
    monkeypatch.setattr(mod, 'shared_service_status', lambda: {'gateway': True, 'worker': False})
    try:
        app.service_switch.invoke()
        pump(app, lambda: not app.service_pending)
        assert app.service_state == 'partial' and app.service_enabled.get()
        assert not app.service_switch.instate(['disabled'])
        assert not app._destroyed
    finally:
        app.root.destroy()


def case_close_during_start_waits_then_stops(tmp_path, monkeypatch):
    mod, app = managed_app(tmp_path, monkeypatch)
    assert hasattr(app, 'service_switch'), '缺少维护者服务开关'
    release = threading.Event()
    stopped = threading.Event()
    monkeypatch.setattr(mod, 'start_shared_services', lambda: release.wait(3))
    monkeypatch.setattr(mod, 'shared_service_status', lambda: {'gateway': True, 'worker': True})
    monkeypatch.setattr(mod, 'stop_shared_services', lambda: stopped.set())
    app.service_switch.invoke()
    app.close()
    try:
        assert not app._destroyed and not stopped.is_set()
        release.set()
        pump(app, lambda: app._destroyed)
        assert stopped.is_set()
    finally:
        release.set()
        if not app._destroyed:
            app.root.destroy()


def case_shutdown_failure_restores_window_and_checks_partial_state(tmp_path, monkeypatch):
    mod, app = managed_app(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, 'stop_shared_services', lambda: (_ for _ in ()).throw(RuntimeError('入口停止失败')))
    monkeypatch.setattr(mod, 'shared_service_status', lambda: {'gateway': True, 'worker': False})
    try:
        app.close()
        pump(app, lambda: not app.shutting_down)
        pump(app, lambda: not app.service_pending)
        assert not app._destroyed and not app.closing.is_set()
        assert app.service_state == 'partial'
        assert not app.settings_button.instate(['disabled'])
        assert not app.output_button.instate(['disabled'])
    finally:
        app.root.destroy()


def case_cancel_stop_keeps_service_enabled(tmp_path, monkeypatch):
    mod, app = managed_app(tmp_path, monkeypatch)
    monkeypatch.setattr(mod.messagebox, 'askyesno', lambda *args, **kwargs: False)
    try:
        app.service_state = 'on'
        app.service_enabled.set(True)
        app.service_switch.invoke()
        assert app.service_enabled.get() and not app.service_pending
        assert not app.batch_cancel.is_set()
    finally:
        app.root.destroy()


def case_failed_close_does_not_lose_batch_completion(tmp_path, monkeypatch):
    mod, app = managed_app(tmp_path, monkeypatch)
    release = threading.Event()
    def fail():
        release.wait(3)
        raise RuntimeError('入口停止失败')
    monkeypatch.setattr(mod, 'stop_shared_services', fail)
    monkeypatch.setattr(mod, 'shared_service_status', lambda: {'gateway': True, 'worker': False})
    try:
        app.busy = True
        app.close()
        app.events.put(('done', 0))
        app.drain()  # 本批完成先于远端停机失败返回。
        release.set()
        pump(app, lambda: not app.shutting_down)
        pump(app, lambda: not app.service_pending)
        assert not app.busy
        assert not app.settings_button.instate(['disabled'])
    finally:
        release.set()
        app.root.destroy()


def case_disabling_owner_mode_restores_parse_button(tmp_path, monkeypatch):
    _, app = managed_app(tmp_path, monkeypatch)
    try:
        from types import SimpleNamespace
        app.ssh_session = SimpleNamespace(is_connected=True)
        app.service_state = 'off'
        app.service_controls()
        assert app.start_button.instate(['disabled'])
        app.settings['manage_shared_service_on_close'] = False
        app.refresh_service_panel()
        assert not app.service_panel.winfo_manager()
        assert not app.start_button.instate(['disabled'])
    finally:
        app.root.destroy()


def test_connection_waits_for_initial_worker_heartbeat(monkeypatch):
    import queue
    mod = importlib.import_module('app')
    app = object.__new__(mod.PdfApp)
    app.settings = {'address': 'http://127.0.0.1:1', 'client_key': 'test'}
    app.connection_revision = 0
    app.service_state = 'on'
    app.closing = threading.Event()
    app.closing.wait = lambda seconds: False
    app.events = queue.Queue()
    readiness = iter([False, True])
    class Health:
        def __init__(self, *args):
            pass
        def health(self):
            return {'worker_ready': next(readiness)}
    from types import SimpleNamespace
    app.ssh_session = SimpleNamespace(api=Health)
    app.check_connection()
    assert '已连接' in app.events.get()[1]


@pytest.mark.parametrize('case', ['normal_client_has_no_service_switch',
    'switch_starts_stops_without_closing_window', 'partial_start_failure_can_be_switched_off',
    'close_during_start_waits_then_stops', 'shutdown_failure_restores_window_and_checks_partial_state',
    'cancel_stop_keeps_service_enabled', 'failed_close_does_not_lose_batch_completion',
    'disabling_owner_mode_restores_parse_button'])
def test_gui_service_switch(tmp_path, case):
    # TkDnD 的 Tcl 解释器在独立进程中初始化，避免重建造成框架状态串扰。
    source = ('import sys,pytest;from pathlib import Path;import test_service_switch as t;'
              'getattr(t,"case_"+sys.argv[1])(Path(sys.argv[2]),pytest.MonkeyPatch())')
    result = subprocess.run([sys.executable, '-X', 'utf8', '-c', source, case, str(tmp_path)],
                            cwd=Path(__file__).parent, capture_output=True, text=True,
                            encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout+result.stderr
