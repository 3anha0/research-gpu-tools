"""仅测试使用的真实 SSH/HTTP 服务，所有监听均为随机回环端口。"""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import select
import socket
import threading
import time

import paramiko


class FixtureHTTP(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b'fixture-http-through-ssh'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        response = json.dumps({'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(response)))
        self.end_headers()
        self.wfile.write(response)


class FixtureSSH(paramiko.ServerInterface):
    def __init__(self, fixture):
        self.fixture = fixture
        self.destinations = {}

    def get_allowed_auths(self, username):
        return 'password'

    def check_auth_password(self, username, password):
        self.fixture.auth_attempts.append((username, password))
        return paramiko.AUTH_SUCCESSFUL if (username, password) == ('fixture-user', 'fixture-password') else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, channel_id):
        return paramiko.OPEN_SUCCEEDED if kind == 'session' else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_direct_tcpip_request(self, channel_id, origin, destination):
        self.destinations[channel_id] = destination
        self.fixture.forward_targets.append(destination)
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        self.fixture.commands.append(command)
        if command != b'python3 ~/research-gpu-tools/shared/desktop_access.py':
            return False
        threading.Thread(target=self.bootstrap, args=(channel,), daemon=True).start()
        return True

    def bootstrap(self, channel):
        try:
            raw = bytearray()
            while True:
                block = channel.recv(8192)
                if not block:
                    break
                raw.extend(block)
            request = json.loads(raw)
            self.fixture.bootstrap_requests.append(request)
            if self.fixture.block_bootstrap:
                self.fixture.bootstrap_entered.set()
                self.fixture.release_bootstrap.wait(4)
            service = request['service']
            response = dict(version=1, service=service, access_code='fixture-application-code',
                            remote_port=self.fixture.return_port or (18741 if service == 'sam2' else 18740))
            if service == 'sam2':
                response['owner'] = 'b'*32
            channel.sendall(json.dumps(response).encode())
            channel.send_exit_status(0)
        except Exception:
            pass
        finally:
            channel.close()


class SSHFixture:
    def __init__(self):
        self.host_key = paramiko.RSAKey.generate(2048)
        self.auth_attempts = []
        self.bootstrap_requests = []
        self.commands = []
        self.forward_targets = []
        self.transports = []
        self.stopping = threading.Event()
        self.block_bootstrap = False
        self.bootstrap_entered = threading.Event()
        self.release_bootstrap = threading.Event()
        self.return_port = None
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), FixtureHTTP)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        self.listener.listen()
        self.listener.settimeout(.1)
        self.thread = threading.Thread(target=self.accept_loop, daemon=True)
        self.thread.start()

    def write_keys(self, path, wrong=False):
        key = paramiko.RSAKey.generate(2048) if wrong else self.host_key
        path.write_text(json.dumps({'keys': [{'type': key.get_name(), 'base64': key.get_base64()}]}))
        return path

    def accept_loop(self):
        while not self.stopping.is_set():
            try:
                stream, unused = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self.handle_transport, args=(stream,), daemon=True).start()

    def handle_transport(self, stream):
        transport = paramiko.Transport(stream)
        self.transports.append(transport)
        transport.add_server_key(self.host_key)
        server = FixtureSSH(self)
        try:
            transport.start_server(server=server)
            while transport.is_active() and not self.stopping.is_set():
                channel = transport.accept(.1)
                if channel is not None and channel.get_id() in server.destinations:
                    threading.Thread(target=self.forward, args=(channel,), daemon=True).start()
        except (paramiko.SSHException, OSError, EOFError):
            pass
        finally:
            transport.close()

    def forward(self, channel):
        upstream = socket.create_connection(self.http.server_address, timeout=3)
        try:
            while not self.stopping.is_set():
                ready, _, _ = select.select([channel, upstream], [], [], .1)
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is channel else channel).sendall(data)
        except (OSError, EOFError):
            pass
        finally:
            upstream.close()
            try:channel.close()
            except (OSError,EOFError):pass

    def close(self):
        self.stopping.set()
        self.release_bootstrap.set()
        self.listener.close()
        for transport in self.transports:
            transport.close()
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(timeout=1)
