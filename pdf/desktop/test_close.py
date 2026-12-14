"""验证管理员关闭流程、默认兼容行为和失败提示。"""
import importlib
import queue
import threading
from types import SimpleNamespace
import pytest


def app_fixture(managed):
    mod = importlib.import_module('app')
    app = object.__new__(mod.PdfApp)
    app.settings = {'manage_shared_service_on_close': managed}
    app.busy = False
    app.closing = threading.Event()
    app.shutting_down = False
    app._destroyed = False
    app.events = queue.Queue()
    app.root = SimpleNamespace(destroy=lambda: setattr(app, '_destroyed', True),
                               after=lambda *args: None)
    app.status = SimpleNamespace(set=lambda text: setattr(app, 'status_text', text))
    app.progress = SimpleNamespace(stop=lambda: None)
    widget = SimpleNamespace(configure=lambda **kwargs: None)
    for name in ('start_button', 'clear_button', 'settings_button', 'output_button', 'output_entry'):
        setattr(app, name, widget)
    return mod, app


def finish_shutdown(app):
    assert app.events.get(timeout=5)[0] == 'shutdown_result'


def test_default_close_preserves_shared_service(monkeypatch):
    mod, app = app_fixture(False)
    monkeypatch.setattr(mod, 'stop_shared_services', lambda: (_ for _ in ()).throw(AssertionError('不应停共享服务')), raising=False)
    app.close()
    assert app._destroyed and app.closing.is_set()


@pytest.mark.parametrize('busy', [False, True])
def test_owner_close_waits_for_verified_stop(monkeypatch, tmp_path, busy):
    mod, app = app_fixture(True)
    app.busy = busy
    release = threading.Event()
    stopped = tmp_path/'stopped'
    def stop():
        release.wait(5)
        stopped.write_text('worker and gateway stopped')
    monkeypatch.setattr(mod, 'stop_shared_services', stop, raising=False)
    app.close()
    try:
        assert app.shutting_down and not app._destroyed
    finally:
        release.set()
    event = app.events.get(timeout=5)
    app.events.put(event)
    app.drain()
    assert stopped.is_file() and app._destroyed


def test_owner_close_failure_stays_visible_for_retry(monkeypatch):
    mod, app = app_fixture(True)
    monkeypatch.setattr(mod, 'stop_shared_services', lambda: (_ for _ in ()).throw(RuntimeError('入口停止失败')), raising=False)
    monkeypatch.setattr(mod.messagebox, 'showerror', lambda *args, **kwargs: None)
    app.close()
    app.events.put(app.events.get(timeout=5))
    app.drain()
    assert not app._destroyed and not app.shutting_down
    assert '停止失败' in app.status_text
    monkeypatch.setattr(mod, 'stop_shared_services', lambda: None)
    app.close()
    app.events.put(app.events.get(timeout=5))
    app.drain()
    assert app._destroyed
