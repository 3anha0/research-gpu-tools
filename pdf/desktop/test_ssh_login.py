"""只验证登录状态、凭据保存和关闭通道；不创建 Tk 窗口或联系服务器。"""
import importlib.util
import json
from pathlib import Path
import sys
import threading

import pytest


def module():
    assert importlib.util.find_spec('ssh_login'), '缺少 SSH 登录状态模块'
    import ssh_login
    return ssh_login


def test_settings_preserve_output_and_owner_preference_without_plaintext():
    login = module()
    settings = {'output': r'论文结果', 'address': 'http://old', 'client_key': 'old-key',
                'manage_shared_service_on_close': True}
    login.update_login_settings(settings, 'ssh.example.org', '22', 'researcher',
                                'test-secret-only', False)
    assert settings['output'] == r'论文结果'
    assert settings['manage_shared_service_on_close'] is True
    assert settings['client_key'] == 'old-key'
    assert 'test-secret-only' not in json.dumps(settings)
    assert 'ssh_password_dpapi' not in settings
    assert len(settings['ssh_client_id']) == 32
    first_id = settings['ssh_client_id']
    login.update_login_settings(settings, 'ssh.example.org', 22, 'researcher', 'other', False)
    assert settings['ssh_client_id'] == first_id


def test_remember_password_uses_real_current_user_dpapi_and_can_be_cleared():
    login = module()
    settings = {}
    login.update_login_settings(settings, 'ssh.example.org', 22, 'researcher',
                                'test-secret-only', True)
    assert 'test-secret-only' not in json.dumps(settings)
    restored = login.login_defaults(settings)
    assert restored['password'] == 'test-secret-only'
    assert restored['remember'] is True
    assert restored['port'] == 22
    login.update_login_settings(settings, 'ssh.example.org', 22, 'researcher', '', False)
    assert login.login_defaults(settings)['password'] == ''
    assert 'ssh_password_dpapi' not in settings


def test_corrupt_or_other_identity_secret_is_not_used():
    login = module()
    settings = {}
    login.update_login_settings(settings, 'ssh.example.org', 22, 'first', 'test-only', True)
    settings['ssh_username'] = 'another'
    assert login.login_defaults(settings)['password'] == ''
    settings['ssh_password_dpapi'] = 'not-base64!'
    assert login.login_defaults(settings)['password'] == ''


class FakeConnection:
    """替代外部 SSH 网络；生命周期和竞争由真实会话控制器负责。"""
    instances = []
    entered = None
    release = None
    fail = False

    def __init__(self, host, port, username, password, client_id, label=''):
        self.is_connected = False
        self.closed = False
        self.instances.append(self)

    def connect(self, service):
        assert service == 'pdf'
        if self.entered:
            self.entered.set()
            self.release.wait(3)
        if self.fail:
            raise RuntimeError('test-secret-only should never be shown')
        self.is_connected = True
        return {'endpoint': 'http://127.0.0.1:43210', 'access_code': 'memory-only-code',
                'host_key_sha256': 'SHA256:public-test'}

    def close(self):
        self.closed = True
        self.is_connected = False


def factory():
    FakeConnection.instances = []
    FakeConnection.entered = None
    FakeConnection.release = None
    FakeConnection.fail = False
    return FakeConnection


def test_session_api_requires_login_and_uses_only_bootstrap_memory():
    login = module()
    session = login.SshSession(factory())
    with pytest.raises(RuntimeError, match='登录'):
        session.api()
    info = session.connect('ssh.example.org', 22, 'researcher', 'test-secret-only', 'a'*32)
    api = session.api()
    assert session.is_connected
    assert api.address == 'http://127.0.0.1:43210'
    assert api.key == 'memory-only-code'
    assert info['host_key_sha256'] == 'SHA256:public-test'
    session.close()
    assert not session.is_connected
    assert FakeConnection.instances[0].closed
    with pytest.raises(RuntimeError, match='登录'):
        session.api()


def test_close_while_connecting_discards_late_success_and_closes_tunnel():
    login = module()
    cls = factory()
    cls.entered = threading.Event()
    cls.release = threading.Event()
    session = login.SshSession(cls)
    errors = []
    def connect():
        try:
            session.connect('ssh.example.org', 22, 'researcher', 'test-only', 'b'*32)
        except Exception as error:
            errors.append(error)
    thread = threading.Thread(target=connect)
    thread.start()
    assert cls.entered.wait(3)
    session.close()
    cls.release.set()
    thread.join(3)
    assert not thread.is_alive()
    assert not session.is_connected
    assert cls.instances[0].closed
    assert errors


def test_failed_login_closes_candidate_and_public_error_hides_secret():
    login = module()
    cls = factory()
    cls.fail = True
    session = login.SshSession(cls)
    with pytest.raises(RuntimeError):
        session.connect('ssh.example.org', 22, 'researcher', 'test-secret-only', 'c'*32)
    assert not session.is_connected
    assert cls.instances[0].closed
    assert 'test-secret-only' not in login.connection_error_message(RuntimeError('test-secret-only'))


def test_close_before_background_connect_starts_prevents_late_tunnel():
    login = module()
    cls = factory()
    session = login.SshSession(cls)
    session.close()
    with pytest.raises(RuntimeError, match='取消'):
        session.connect('host', 22, 'user', 'test-only', 'd'*32)
    assert cls.instances == []


@pytest.mark.parametrize('message', [
    'SSH 用户名或密码不正确。',
    '服务器身份校验失败，请联系维护者。',
    '本设备访问权限已撤销，请联系维护者。',
])
def test_exact_shared_connection_error_shows_safe_public_reason(message, monkeypatch):
    login = module()
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / 'shared'))
    from service_connection import ServiceConnectionError
    assert login.connection_error_message(ServiceConnectionError(message)) == message


def test_other_exception_public_message_is_never_trusted(monkeypatch):
    login = module()
    class Untrusted(RuntimeError):
        @property
        def public_message(self):
            raise AssertionError('不应读取第三方异常的 public_message')
    forged_same_name = type('ServiceConnectionError', (RuntimeError,),
                            {'public_message': 'test-secret-only'})
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / 'shared'))
    from service_connection import ServiceConnectionError
    class UntrustedSubclass(ServiceConnectionError):
        @property
        def public_message(self):
            raise AssertionError('不应信任可覆盖属性的派生异常')
    for error in [Untrusted('test-secret-only'), forged_same_name('test-secret-only'),
                  UntrustedSubclass('test-secret-only')]:
        assert 'test-secret-only' not in login.connection_error_message(error)
