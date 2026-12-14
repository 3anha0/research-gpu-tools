"""客户端共用的 SSH 认证及回环转发；连接中可取消，不管理远端服务。"""
import base64
import hashlib
import hmac
import json
from pathlib import Path
import re
import select
import socket
import socketserver
import threading

import paramiko

BOOTSTRAP = 'python3 ~/research-gpu-tools/shared/desktop_access.py'
SERVICE_PORTS = {'sam2':18741, 'pdf':18740}


class ServiceConnectionError(Exception):
    @property
    def public_message(self):
        return str(self)


def fingerprint(key):
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')


class _PinnedHostKeys(paramiko.MissingHostKeyPolicy):
    def __init__(self, path):
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
            self.keys = [(record['type'],base64.b64decode(record['base64'],validate=True)) for record in data['keys']]
            if not self.keys:
                raise ValueError()
        except Exception:
            raise ServiceConnectionError('连接组件的服务器身份资料不可用，请重新获取软件。') from None

    def missing_host_key(self, client, hostname, key):
        if not any(kind == key.get_name() and hmac.compare_digest(value,key.asbytes()) for kind,value in self.keys):
            raise ServiceConnectionError('服务器身份校验失败，请联系维护者。')


class _ForwardServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False


class _ForwardHandler(socketserver.BaseRequestHandler):
    def handle(self):
        connection = self.server.connection
        channel = None
        try:
            transport = connection._ssh.get_transport()
            channel = transport.open_channel('direct-tcpip',('127.0.0.1',connection._remote_port),
                                             self.request.getpeername(),timeout=connection.timeout)
            channel.settimeout(60)
            self.request.settimeout(60)
            with connection._lock:
                if connection._closed.is_set():
                    return
                connection._streams.update((self.request,channel))
            readers = [self.request,channel]
            while readers and not connection._closed.is_set():
                ready,_,_ = select.select(readers,[],[],.15)
                for source in ready:
                    data = source.recv(65536)
                    destination = channel if source is self.request else self.request
                    if data:
                        destination.sendall(data)
                    else:
                        readers.remove(source)
                        if source is self.request:
                            channel.shutdown_write()
                        else:
                            try:self.request.shutdown(socket.SHUT_WR)
                            except OSError:pass
        except (OSError,EOFError,paramiko.SSHException,AttributeError):
            pass
        finally:
            with connection._lock:
                connection._streams.discard(self.request)
                if channel is not None:connection._streams.discard(channel)
            if channel is not None:
                try:channel.close()
                except (OSError,EOFError,paramiko.SSHException):pass


class ServiceConnection:
    def __init__(self,host,port,username,password,client_id,label='',*,host_keys_path=None,timeout=12,key_filename=None):
        self.host, self.port, self.username = host,port,username
        self._password, self.client_id, self.label = password,client_id,label
        self.key_filename = key_filename
        self.timeout = timeout
        self.host_keys_path = host_keys_path or Path(__file__).with_name('service_host_keys.json')
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._ssh = self._server = self._thread = None
        self._streams = set()
        self._started = False
        self._remote_port = None

    @property
    def is_connected(self):
        with self._lock:
            if self._closed.is_set() or self._server is None or self._ssh is None:
                return False
            transport = self._ssh.get_transport()
            return bool(transport and transport.is_active() and transport.is_authenticated())

    def _check_cancelled(self):
        if self._closed.is_set():
            raise ServiceConnectionError('连接已取消。')

    def _validate(self, service):
        if service not in SERVICE_PORTS:
            raise ServiceConnectionError('服务类型无效。')
        if (not isinstance(self.host,str) or not self.host.strip() or len(self.host)>253
                or any(char.isspace() or ord(char)<32 for char in self.host)
                or type(self.port) is not int or not 1<=self.port<=65535
                or not isinstance(self.username,str) or not self.username.strip() or len(self.username)>128
                or any(ord(char)<32 or ord(char)==127 for char in self.username)
                or not isinstance(self.client_id,str) or not re.fullmatch('[0-9a-f]{32}',self.client_id)
                or not isinstance(self.label,str) or len(self.label)>80
                or any(ord(char)<32 or ord(char)==127 for char in self.label)):
            raise ServiceConnectionError('服务器、用户名或客户端信息格式无效。')
        if self.key_filename is None and (not isinstance(self._password,str) or not self._password or len(self._password)>4096):
            raise ServiceConnectionError('请输入 SSH 登录密码。')

    def _bootstrap(self,service):
        stdin,stdout,stderr = self._ssh.exec_command(BOOTSTRAP,timeout=self.timeout)
        try:
            request = dict(version=1,service=service,client_id=self.client_id,label=self.label)
            stdin.write(json.dumps(request,ensure_ascii=False).encode('utf-8'))
            stdin.flush()
            stdout.channel.shutdown_write()
            raw = stdout.read(16385)
            self._check_cancelled()
            status = stdout.channel.recv_exit_status()
            if len(raw)>16384:
                raise ValueError()
            response = json.loads(raw.decode('utf-8'))
            if status != 0:
                if isinstance(response,dict) and response.get('code') == 'ACCESS_REVOKED':
                    raise ServiceConnectionError('本设备访问权限已撤销，请联系维护者。')
                raise ServiceConnectionError('该 SSH 账号暂时无法获得软件使用权限，请联系维护者。')
            allowed = {'version','service','access_code','remote_port'} | ({'owner'} if service=='sam2' else set())
            if (not isinstance(response,dict) or set(response)!=allowed
                    or type(response.get('version')) is not int or response['version']!=1
                    or response.get('service')!=service
                    or type(response.get('remote_port')) is not int or response['remote_port']!=SERVICE_PORTS[service]
                    or not isinstance(response.get('access_code'),str) or not response['access_code']
                    or len(response['access_code'])>4096
                    or any(ord(c)<32 or ord(c)==127 for c in response['access_code'])
                    or (service=='sam2' and (not isinstance(response.get('owner'),str) or not re.fullmatch('[0-9a-f]{32}',response['owner'])))):
                raise ValueError()
            return response
        except ServiceConnectionError:
            raise
        except Exception:
            self._check_cancelled()
            raise ServiceConnectionError('服务器返回的连接信息不完整，请联系维护者。') from None
        finally:
            stdout.channel.close()

    def connect(self,service='pdf'):
        with self._lock:
            self._check_cancelled()
            if self._started:
                raise ServiceConnectionError('此连接已启动，请先断开再重新登录。')
            self._started = True
        try:
            self._validate(service)
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(_PinnedHostKeys(self.host_keys_path))
            with self._lock:
                self._check_cancelled()
                self._ssh = client
            options = dict(hostname=self.host,port=self.port,username=self.username,
                           password=self._password,timeout=self.timeout,banner_timeout=self.timeout,
                           auth_timeout=self.timeout,allow_agent=False,look_for_keys=False)
            if self.key_filename is not None:
                options['key_filename'] = self.key_filename
            client.connect(**options)
            self._password = None
            self._check_cancelled()
            transport = client.get_transport()
            transport.set_keepalive(20)
            key_fingerprint = fingerprint(transport.get_remote_server_key())
            response = self._bootstrap(service)
            self._check_cancelled()
            with self._lock:
                self._check_cancelled()
                self._remote_port = SERVICE_PORTS[service]
                server = _ForwardServer(('127.0.0.1',0),_ForwardHandler)
                server.connection = self
                worker = threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.1},daemon=True)
                self._server,self._thread = server,worker
                worker.start()
                result = dict(endpoint='http://127.0.0.1:'+str(server.server_address[1]),
                              access_code=response['access_code'],host_key_sha256=key_fingerprint)
                if service=='sam2':result['owner']=response['owner']
                return result
        except ServiceConnectionError:
            self.close()
            raise
        except paramiko.AuthenticationException:
            self.close()
            raise ServiceConnectionError('SSH 用户名或密码不正确。') from None
        except Exception:
            cancelled = self._closed.is_set()
            self.close()
            raise ServiceConnectionError('连接已取消。' if cancelled else '无法连接服务器，请检查校园网和服务器地址。') from None
        finally:
            self._password = None

    def close(self):
        with self._lock:
            self._closed.set()
            server,worker,client = self._server,self._thread,self._ssh
            self._server = self._thread = self._ssh = None
            streams = list(self._streams)
            self._streams.clear()
            self._password = None
        for stream in streams:
            try:stream.close()
            except Exception:pass
        if client is not None:
            try:client.close()
            except Exception:pass
        if server is not None:
            if worker is not None and worker.is_alive():
                server.shutdown()
            server.server_close()
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=1)
