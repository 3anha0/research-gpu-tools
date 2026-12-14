"""PDF 桌面的 SSH 会话与 Windows 当前用户凭据保存，不依赖 Tk。"""
import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import threading
import uuid

from network import Api


DEFAULT_HOST = 'ssh.example.org'
DEFAULT_PORT = 22
DEFAULT_USERNAME = 'researcher'


def _dpapi(data, decrypt=False):
    if os.name != 'nt':
        raise RuntimeError('记住密码需要 Windows 当前用户加密保护。')

    class Blob(ctypes.Structure):
        _fields_ = [('length', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    protect = crypt.CryptProtectData
    protect.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob),
                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    protect.restype = wintypes.BOOL
    unprotect = crypt.CryptUnprotectData
    unprotect.argtypes = [ctypes.POINTER(Blob), ctypes.POINTER(wintypes.LPWSTR),
                          ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                          wintypes.DWORD, ctypes.POINTER(Blob)]
    unprotect.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    # 不使用 LOCAL_MACHINE 标志；密文只可由当前 Windows 用户解密。
    ok = (unprotect(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result))
          if decrypt else protect(ctypes.byref(source), 'PDF解析助手 SSH', None,
                                  None, None, 1, ctypes.byref(result)))
    if not ok:
        raise RuntimeError('Windows 无法读取或保存已记住的密码，请重新输入。')
    try:
        return ctypes.string_at(result.data, result.length)
    finally:
        kernel.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


def _identity(host, port, username):
    host, username = str(host).strip(), str(username).strip()
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ValueError('SSH 端口须为 1 到 65535 的整数。') from None
    if not host or not username:
        raise ValueError('请填写 SSH 服务器和用户名。')
    if not 1 <= port <= 65535:
        raise ValueError('SSH 端口须为 1 到 65535 的整数。')
    return {'host': host, 'port': port, 'username': username}


def update_login_settings(settings, host, port, username, password, remember):
    identity = _identity(host, port, username)
    encrypted = None
    if remember:
        payload = dict(identity, password=password)
        encrypted = base64.b64encode(_dpapi(json.dumps(payload).encode('utf-8'))).decode('ascii')
    settings.update(ssh_host=identity['host'], ssh_port=identity['port'],
                    ssh_username=identity['username'], remember_ssh_password=bool(remember))
    settings.setdefault('ssh_client_id', uuid.uuid4().hex)
    settings.pop('ssh_password', None)
    if encrypted:
        settings['ssh_password_dpapi'] = encrypted
    else:
        settings.pop('ssh_password_dpapi', None)


def login_defaults(settings):
    identity = _identity(settings.get('ssh_host', DEFAULT_HOST),
                         settings.get('ssh_port', DEFAULT_PORT),
                         settings.get('ssh_username', DEFAULT_USERNAME))
    password = ''
    if settings.get('remember_ssh_password') and settings.get('ssh_password_dpapi'):
        try:
            raw = base64.b64decode(settings['ssh_password_dpapi'], validate=True)
            saved = json.loads(_dpapi(raw, decrypt=True).decode('utf-8'))
            if all(saved.get(key) == value for key, value in identity.items()):
                password = saved['password']
        except (RuntimeError, ValueError, KeyError, TypeError, UnicodeError):
            pass
    return dict(identity, password=password, remember=bool(password))


def connection_error_message(error):
    """只展示连接组件的固定安全原因；第三方异常不回显原文。"""
    try:
        _, public_error_type = _connection_types()
    except Exception:
        public_error_type = None
    if type(error) is public_error_type:
        return error.public_message
    name = type(error).__name__
    if 'HostKey' in name:
        return '服务器身份校验失败，请联系维护者确认服务器信息。'
    if 'Authentication' in name:
        return 'SSH 登录失败，请核对用户名和密码后重试。'
    if isinstance(error, (OSError, TimeoutError)):
        return '无法连接 SSH 服务器，请检查网络、服务器和端口后重试。'
    return 'SSH 登录未完成，请检查服务器、用户名和密码后重试。'


def _connection_types():
    if not getattr(sys, 'frozen', False):
        shared = str(Path(__file__).resolve().parents[2] / 'shared')
        if shared not in sys.path:
            sys.path.insert(0, shared)
    from service_connection import ServiceConnection, ServiceConnectionError
    return ServiceConnection, ServiceConnectionError


def _connection_factory(*args, **kwargs):
    connection_type, _ = _connection_types()
    return connection_type(*args, **kwargs)


class SshSession:
    """使关闭、重试及晚到连接结果相互隔离；访问码仅存于会话内存。"""
    def __init__(self, connection_factory=None):
        self._factory = connection_factory or _connection_factory
        self._lock = threading.RLock()
        self._generation = 0
        self._candidate = None
        self._current = None
        self._info = None
        self._closed = False

    @property
    def is_connected(self):
        with self._lock:
            return bool(self._current and self._info and self._current.is_connected)

    def connect(self, host, port, username, password, client_id):
        identity = _identity(host, port, username)
        if not password:
            raise ValueError('请输入 SSH 密码。')
        with self._lock:
            if self._closed:
                raise RuntimeError('本次登录已取消，请重新登录。')
            connection = self._factory(identity['host'], identity['port'], identity['username'],
                                       password, client_id, label='PDF解析助手')
            previous = (self._current, self._candidate)
            self._generation += 1
            generation = self._generation
            self._current, self._info = None, None
            self._candidate = connection
        for item in previous:
            if item:
                item.close()
        try:
            info = connection.connect('pdf')
        except BaseException:
            connection.close()
            with self._lock:
                if generation == self._generation:
                    self._candidate = None
            raise
        with self._lock:
            cancelled = generation != self._generation
            if not cancelled:
                self._current, self._info = connection, dict(info)
                self._candidate = None
        if cancelled:
            connection.close()
            raise RuntimeError('本次登录已取消。')
        return dict(info)

    def api(self):
        with self._lock:
            if not self.is_connected:
                raise RuntimeError('请先登录 SSH 服务器。')
            return Api(self._info['endpoint'], self._info['access_code'])

    def close(self):
        with self._lock:
            self._closed = True
            self._generation += 1
            connections = (self._candidate, self._current)
            self._candidate, self._current, self._info = None, None, None
        for connection in connections:
            if connection:
                connection.close()
