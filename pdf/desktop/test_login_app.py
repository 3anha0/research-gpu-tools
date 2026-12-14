"""不创建窗口，验证 GUI 与后台登录的边界和连接生命周期。"""
import importlib
import json
from pathlib import Path
import queue
import threading
import time
from types import SimpleNamespace


def app_fixture(tmp_path):
    mod = importlib.import_module('app')
    app = object.__new__(mod.PdfApp)
    app.settings = {'address': 'http://legacy-must-not-be-used', 'client_key': 'legacy-key',
                    'manage_shared_service_on_close': False, 'output': str(tmp_path)}
    app.settings_path = tmp_path / 'settings.json'
    app.events = queue.Queue()
    app.closing = threading.Event()
    app.batch_cancel = threading.Event()
    app.shutting_down = False
    app._destroyed = False
    app.busy = False
    app.service_pending = False
    app.service_state = 'unknown'
    app.close_after_service = False
    app.login_pending = False
    app.login_window = None
    app.connection_revision = 0
    app.rows = {}
    ui_thread = threading.get_ident()
    app.ui_calls = []
    def record(kind, value):
        assert threading.get_ident() == ui_thread, '后台连接线程访问了 Tk 状态'
        app.ui_calls.append((kind, value))
    widget = SimpleNamespace(configure=lambda **kw: record('widget', kw))
    for name in ('start_button', 'clear_button', 'settings_button', 'output_button',
                 'output_entry', 'service_switch', 'service_refresh'):
        setattr(app, name, widget)
    app.status = SimpleNamespace(set=lambda value: record('status', value))
    app.connection = SimpleNamespace(set=lambda value: record('connection', value))
    app.output = SimpleNamespace(get=lambda: str(tmp_path))
    app.progress = SimpleNamespace(stop=lambda: None)
    app.service_panel = SimpleNamespace(pack_forget=lambda: record('panel', 'hidden'))
    app.root = SimpleNamespace(after=lambda *args: None, destroy=lambda: record('destroy', True))
    return mod, app


class Session:
    def __init__(self):
        self.is_connected = False
        self.closed = False
    def connect(self, host, port, username, password, client_id):
        self.is_connected = True
        return {'endpoint': 'http://127.0.0.1:43210', 'access_code': 'memory-only',
                'host_key_sha256': 'SHA256:public'}
    def api(self):
        assert self.is_connected
        return SimpleNamespace(health=lambda: {'worker_ready': True})
    def close(self):
        self.closed = True
        self.is_connected = False


def test_login_is_background_only_and_keeps_token_out_of_settings(tmp_path, monkeypatch):
    mod, app = app_fixture(tmp_path)
    monkeypatch.setattr(mod, 'SshSession', Session)
    app.ssh_session = Session()
    assert callable(getattr(app, 'begin_login', None)), '缺少后台 SSH 登录入口'
    assert app.begin_login('ssh.example.org', 22, 'researcher', 'test-secret-only', False)
    event = app.events.get(timeout=5)
    assert event[0] == 'login_result'
    assert not any(kind == 'connection' and '已连接' in value for kind, value in app.ui_calls)
    app.events.put(event)
    app.drain()
    assert app.ssh_session.is_connected and not app.login_pending
    assert any(kind == 'connection' and '已连接' in value for kind, value in app.ui_calls)
    saved = app.settings_path.read_text(encoding='utf-8')
    assert 'test-secret-only' not in saved and 'memory-only' not in saved


def test_login_and_disconnect_do_not_switch_during_upload_batch(tmp_path):
    _, app = app_fixture(tmp_path)
    app.ssh_session = Session()
    app.ssh_session.is_connected = True
    app.busy = True
    assert callable(getattr(app, 'begin_login', None)), '缺少登录入口'
    assert not app.begin_login('host', 22, 'user', 'test-only', False)
    app.disconnect_login()
    assert app.ssh_session.is_connected and not app.ssh_session.closed
    assert not app.settings_path.exists()


def test_check_connection_uses_session_and_never_legacy_credentials(tmp_path, monkeypatch):
    mod, app = app_fixture(tmp_path)
    app.ssh_session = Session()
    app.ssh_session.is_connected = True
    monkeypatch.setattr(mod, 'Api', lambda *args: (_ for _ in ()).throw(AssertionError('使用了旧 HTTP 设置')))
    app.check_connection()
    event = app.events.get(timeout=3)
    assert event[0] == 'connection' and '已连接' in event[1]


def test_normal_close_cancels_local_tunnel_without_stopping_shared_service(tmp_path, monkeypatch):
    mod, app = app_fixture(tmp_path)
    app.ssh_session = Session()
    app.ssh_session.is_connected = True
    monkeypatch.setattr(mod, 'stop_shared_services', lambda: (_ for _ in ()).throw(AssertionError('不应停止共享服务')))
    app.close()
    assert app.ssh_session.closed and app.closing.is_set()


def test_late_login_event_cannot_reopen_closed_window(tmp_path):
    _, app = app_fixture(tmp_path)
    app.ssh_session = Session()
    app.connection_revision = 4
    app.login_pending = True
    app.events.put(('login_result', 3, None, 'SSH 已连接'))
    app.drain()
    assert app.login_pending
    assert not any(kind == 'connection' for kind, value in app.ui_calls)


def test_owner_close_cancels_delayed_login_before_shutdown_failure_and_allows_retry(tmp_path, monkeypatch):
    mod, app = app_fixture(tmp_path)
    import ssh_login
    from test_ssh_login import FakeConnection, factory
    cls = factory()
    cls.entered, cls.release = threading.Event(), threading.Event()
    stopped, stop_release = threading.Event(), threading.Event()
    app.settings['manage_shared_service_on_close'] = True
    app.ssh_session = Session()
    monkeypatch.setattr(mod, 'SshSession', lambda: ssh_login.SshSession(cls))
    monkeypatch.setattr(ssh_login, 'Api', lambda *args: SimpleNamespace(health=lambda: {'worker_ready': True}))
    monkeypatch.setattr(mod.messagebox, 'showerror', lambda *args, **kw: None)
    monkeypatch.setattr(app, 'refresh_service_status', lambda: None)
    def fail_stop():
        stopped.set()
        assert stop_release.wait(5)
        raise RuntimeError('测试停服失败')
    monkeypatch.setattr(mod, 'stop_shared_services', fail_stop)
    try:
        assert app.begin_login('host', 22, 'user', 'test-only', False)
        assert cls.entered.wait(3)
        app.close()
        assert stopped.wait(3) and app.closing.is_set()
        # 登录结果先到，在 closing 状态下被丢弃；停服失败稍后恢复窗口。
        cls.release.set()
        login_event = app.events.get(timeout=3)
        assert login_event[0] == 'login_result'
        app.events.put(login_event)
        app.drain()
        stop_release.set()
        shutdown_event = app.events.get(timeout=3)
        assert shutdown_event[0] == 'shutdown_result'
        app.events.put(shutdown_event)
        app.drain()
        assert not app.closing.is_set() and not app.shutting_down
        assert not app.login_pending, '停服失败恢复窗口后，登录状态不应永久卡住'
        assert not app.ssh_session.is_connected, '关闭开始时应取消本机连接'
        assert cls.instances[0].closed
        assert app.settings['manage_shared_service_on_close'] is True
        cls.entered = cls.release = None
        assert app.begin_login('host', 22, 'user', 'test-only', False), '恢复后应允许重新登录'
        assert app.events.get(timeout=3)[0] == 'login_result'
    finally:
        stop_release.set()
        if cls.release:
            cls.release.set()
        app.close_login_connection()
