#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校园网分享入口；Python 3.6.8 标准库实现，不加载模型。"""
import argparse
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
from socketserver import ThreadingMixIn, TCPServer
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import time
from urllib.parse import urlsplit, parse_qs
import uuid

HEX = r'[0-9a-f]{32}'
JOB = r'\d{8}-\d{6}-[0-9a-f]{8}'
POST_PATHS = {'/local/load', '/local/prompt', '/local/export', '/local/reset', '/local/clear_prompt', '/local/cancel'}
GET_ROUTE = re.compile(r'^/local/(?:(session)/('+HEX+r')|(frame|preview)/('+HEX+r')/(\d+)|(job)/('+JOB+r')|(results)/('+JOB+r')/(masks\.zip|overlay\.mp4|overlay_\d{5}\.jpg|metadata\.json))$')
CHUNK = 256 * 1024


class GatewayError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def atomic_json(path, value):
    temporary = str(path) + '.' + uuid.uuid4().hex + '.tmp'
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            json.dump(value, handle, ensure_ascii=False, separators=(',', ':'))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, str(path))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_config(path):
    with open(path, 'r', encoding='utf-8-sig') as handle:
        return json.load(handle)


class GatewayStore:
    def __init__(self, config, config_path=None):
        self.config = dict(config)
        self.config_path = config_path
        self.root = Path(config['data_root']).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            os.chmod(str(self.root), 0o700)
        self.command_root = self.root / 'commands'
        self.command_root.mkdir(exist_ok=True)
        self.state_path = self.root / 'state.json'
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.reserved = {}
        self.input_readers = {}
        self.response_readers = {}
        self.worker_seen = 0
        self.generation = None
        self.health = {}
        self.state = load_config(str(self.state_path)) if self.state_path.exists() else dict(commands={}, users={}, cache={})
        # 已领取操作可能已产生副作用；重启后只报错，绝不自动重放。
        for command in self.state['commands'].values():
            if command['state'] == 'running':
                command.update(state='error', finished=time.time(), error='入口重启，执行状态未知，请确认后重新操作。')
            if command['state'] in ('done', 'error', 'cancelled'):
                command.setdefault('finished', time.time())
        self.save()

    def save(self):
        atomic_json(self.state_path, self.state)
        with self.changed:
            # 先持久化终态，再释放无需重放的原始请求，防止断电后把已删 body 当成排队任务。
            for command in self.state['commands'].values():
                self.discard_terminal_input(command)
            self.changed.notify_all()

    def discard_terminal_input(self, command):
        if command['state'] not in ('done', 'error', 'cancelled') or self.input_readers.get(command['id'], 0):
            return
        command_id = command['id']
        if not isinstance(command_id, str) or not re.fullmatch(HEX, command_id):
            return
        folder = self.folder(command)
        target = folder / 'input.bin'
        # 仅删除本应用命令直属目录的固定文件，不跟随目录或文件符号链接。
        if (folder.is_symlink() or target.is_symlink()
                or folder.resolve().parent != self.command_root.resolve()
                or folder.resolve().name != command_id):
            return
        try:
            target.unlink()
        except OSError:
            # 已不存在即完成；临时文件锁等错误在下一次 save/心跳时再试。
            pass

    def credential_config(self):
        try:
            return load_config(self.config_path) if self.config_path else self.config
        except (OSError, ValueError):
            raise GatewayError(503, '访问配置暂不可读，请稍后重试。')

    def authenticate(self, header, worker=False):
        config = self.credential_config()
        if not header or not header.startswith('Bearer '):
            raise GatewayError(401, '需要本人访问码。')
        token = header[7:]
        if not token or len(token) > 4096:
            raise GatewayError(401, '访问码无效或已撤销。')
        if worker:
            expected = config.get('worker_key', '')
            if expected and hmac.compare_digest(token.encode('utf-8'), expected.encode('utf-8')):
                return None
        else:
            digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
            for owner, user in config.get('users', {}).items():
                if (re.fullmatch(HEX, owner) and user.get('enabled', True)
                        and hmac.compare_digest(digest, user.get('token_sha256', ''))):
                    return owner
        raise GatewayError(401, '访问码无效或已撤销。')

    def sanitize(self, message):
        text = str(message or '操作失败，请重试。')
        for secret in (self.config.get('worker_key', ''),):
            if secret:
                text = text.replace(secret, '[已隐藏]')
        text = re.sub(r'(?i)(?:[a-z]:[\\/]|/)[^\s"\'<>，。；]+', '[路径已隐藏]', text)
        text = re.sub(r'[\x00-\x1f\x7f]', ' ', text)
        return text[:500]

    def folder(self, command):
        return self.command_root / command['id']

    def expire(self):
        changed = False
        for command in self.state['commands'].values():
            if command['state'] == 'running' and command['deadline'] <= time.time():
                command.update(state='error', finished=time.time(), error='GPU worker 失联，操作状态未知，请确认后重试。')
                changed = True
        if changed:
            self.save()

    def owned(self, owner, command_id):
        command = self.state['commands'].get(command_id)
        if not command or command['owner'] != owner:
            raise GatewayError(404, '操作不存在。')
        return command

    def operation(self, owner, command_id):
        with self.lock:
            self.expire()
            command = self.owned(owner, command_id)
            position = 0
            if command['state'] == 'queued':
                queue = sorted((c for c in self.state['commands'].values() if c['state'] == 'queued'), key=lambda c:c['created'])
                position = next(i+1 for i,c in enumerate(queue) if c['id'] == command_id)
            return dict(state=command['state'], position=position, response_status=command.get('response_status'),
                        response_json=command.get('response_json'), error=command.get('error', ''))

    def me(self, owner):
        with self.lock:
            value = self.state['users'].get(owner, {})
            return dict(session=value.get('session'), job=value.get('job'))

    def queue(self, owner):
        with self.lock:
            self.expire()
            active = sorted((c for c in self.state['commands'].values()
                             if c['state'] in ('queued', 'running')), key=lambda c:c['created'])
            positions = {c['id']:i+1 for i,c in enumerate(c for c in active if c['state'] == 'queued')}
            return dict(operations=[dict(id=c['id'], path=c['path'], state=c['state'],
                position=positions.get(c['id'], 0), created=c['created'],
                cancellable=c['state'] == 'queued') for c in active if c['owner'] == owner])

    def cancel(self, owner, command_id):
        if not isinstance(command_id, str) or not re.fullmatch(HEX, command_id):
            raise GatewayError(400, 'operation 无效。')
        with self.lock:
            self.expire()
            command = self.owned(owner, command_id)
            if command['state'] == 'cancelled':
                return dict(state='cancelled')
            if command['state'] != 'queued':
                raise GatewayError(409, '操作已执行，不能取消网关操作；请使用追踪任务取消。')
            command.update(state='cancelled', finished=time.time(), error='本人已取消排队操作。')
            self.save()
            return dict(state='cancelled')

    def invalidate_tasks(self, owner):
        # 使取消前已领取的状态查询也无法重新写入旧缓存。
        values = self.state['users'].setdefault(owner, {})
        values['cache_generation'] = values.get('cache_generation', 0)+1
        for key in list(self.state['cache']):
            if key.startswith(owner+' /local/job/') or key == owner+' /local/tasks':
                del self.state['cache'][key]

    def check_resource(self, owner, match):
        sid = match.group(2) or match.group(4)
        job = match.group(7) or match.group(9)
        with self.lock:
            values = self.state['users'].get(owner, {})
            if sid and sid not in values.get('sessions', []):
                raise GatewayError(404, '会话不存在或已过期，请重新载入。')
            if job and job not in values.get('jobs', []):
                raise GatewayError(404, '任务不存在。')

    def reserve(self, owner, size):
        with self.lock:
            used = 0
            for command in self.state['commands'].values():
                if command['owner'] == owner:
                    for name in ('input.bin', 'response.bin'):
                        path = self.folder(command) / name
                        if path.is_file():
                            used += path.stat().st_size
            if used + self.reserved.get(owner, 0) + size > self.config.get('user_quota_bytes', 20*1024**3):
                raise GatewayError(413, '本人存储额度不足，请联系维护者清理结果。')
            if shutil.disk_usage(str(self.root)).free - sum(self.reserved.values()) - size < self.config.get('min_free_bytes', 32*1024**3):
                raise GatewayError(507, '入口可用磁盘不足，暂不接收新文件。')
            self.reserved[owner] = self.reserved.get(owner, 0) + size

    def release(self, owner, size):
        with self.lock:
            self.reserved[owner] = max(0, self.reserved.get(owner, 0)-size)

    def prune_status_queries(self, owner, path):
        """只回收同一人的旧状态轮询，保留恢复点及活跃响应。调用者持锁。"""
        if path != '/local/tasks' and not re.fullmatch(r'/local/job/'+JOB, path):
            return
        terminal = sorted((c for c in self.state['commands'].values()
            if c['owner'] == owner and c['method'] == 'GET' and c['path'] == path
            and c['state'] in ('done', 'error', 'cancelled')),
            key=lambda c:c.get('finished', c['created']))
        cached = set(self.state['cache'].values())
        removable = []
        for command in terminal[:-1]:
            if (time.time()-command.get('finished', command['created']) <= 60
                    or command['id'] in cached or self.response_readers.get(command['id'], 0)
                    or self.input_readers.get(command['id'], 0)):
                continue
            command_id = command['id']
            folder = self.folder(command)
            if (not isinstance(command_id, str) or not re.fullmatch(HEX, command_id)
                    or folder.is_symlink() or folder.resolve().parent != self.command_root.resolve()
                    or folder.resolve().name != command_id):
                continue
            try:
                files = list(folder.iterdir())
                if any(p.name not in ('input.bin', 'response.bin') or p.is_symlink() or not p.is_file() for p in files):
                    continue
            except OSError:
                continue
            removable.append((command, files))
        if not removable:
            return
        for command, files in removable:
            del self.state['commands'][command['id']]
        self.save()
        for command, files in removable:
            try:
                for target in files:
                    target.unlink()
                self.folder(command).rmdir()
            except OSError:
                pass

    def enqueue(self, owner, method, path, content_type, size, source):
        if method == 'GET':
            with self.lock:
                self.prune_status_queries(owner, path)
        self.reserve(owner, size)
        command = dict(id=uuid.uuid4().hex, owner=owner, method=method, path=path,
                       headers={'Content-Type':content_type}, body_size=size, state='queued', created=time.time())
        folder = self.folder(command)
        try:
            folder.mkdir()
            stream_to_file(source, folder / 'input.bin', size)
            with self.lock:
                command['cache_generation'] = self.state['users'].get(owner, {}).get('cache_generation', 0)
                if path == '/local/cancel':
                    self.invalidate_tasks(owner)
                self.state['commands'][command['id']] = command
                self.save()
        except Exception:
            if folder.exists():
                shutil.rmtree(str(folder))
            raise
        finally:
            self.release(owner, size)
        return command

    def claim(self, generation):
        with self.lock:
            self.expire()
            if sum(c['state'] == 'running' for c in self.state['commands'].values()) >= self.config.get('max_inflight', 8):
                return None
            queued = sorted((c for c in self.state['commands'].values() if c['state'] == 'queued'), key=lambda c:c['created'])
            # 素材载入在后端串行；不要让等待载入占满worker线程而饿死取消等控制请求。
            load_running = any(c['state'] == 'running' and c['path'] == '/local/load'
                               for c in self.state['commands'].values())
            if load_running:
                queued = [c for c in queued if c['path'] != '/local/load']
            if not queued:
                return None
            command = queued[0]
            command.update(state='running', lease=uuid.uuid4().hex, generation=generation,
                           deadline=time.time()+self.config.get('lease_seconds', 60))
            self.save()
            return {key:command[key] for key in ('id', 'lease', 'owner', 'method', 'path', 'headers', 'body_size')}

    def leased(self, command_id, lease):
        self.expire()
        command = self.state['commands'].get(command_id)
        if not command or command['state'] != 'running' or not lease or not re.fullmatch(HEX, lease) or not hmac.compare_digest(command['lease'], lease):
            raise GatewayError(409, '任务租约已过期或无效。')
        return command

    def heartbeat(self, body):
        generation = body.get('generation')
        if not isinstance(generation, str) or not re.fullmatch(HEX, generation):
            raise GatewayError(400, 'worker generation 无效。')
        active = body.get('active', [])
        if not isinstance(active, list):
            raise GatewayError(400, 'worker active 无效。')
        with self.lock:
            self.expire()
            self.worker_seen, self.generation = time.time(), generation
            health = body.get('health', {})
            self.health = {key:health[key] for key in ('model', 'device', 'gpu', 'torch', 'cuda') if isinstance(health, dict) and key in health and isinstance(health[key], (str, int, float, bool))}
            for command in self.state['commands'].values():
                if command['state'] == 'running' and command['generation'] == generation and command['id'] in active:
                    command['deadline'] = time.time()+self.config.get('lease_seconds', 60)
            self.save()

    def finish(self, command_id, lease, size, source, status, content_type):
        with self.lock:
            command = self.leased(command_id, lease)
            owner = command['owner']
        self.reserve(owner, size)
        temporary = self.folder(command) / ('response.'+uuid.uuid4().hex+'.tmp')
        try:
            stream_to_file(source, temporary, size)
            response_json = None
            if 'json' in content_type.lower():
                try:
                    response_json = load_config(str(temporary))
                except (ValueError, UnicodeError):
                    pass
            with self.lock:
                command = self.leased(command_id, lease)
                if 200 <= status < 300:
                    if command['path'] == '/local/tasks':
                        jobs = self.state['users'].get(owner, {}).get('jobs', [])
                        tasks = response_json.get('tasks', []) if isinstance(response_json, dict) else []
                        if not isinstance(tasks, list):
                            tasks = []
                        visible = []
                        for task in tasks:
                            if not isinstance(task, dict) or task.get('job') not in jobs:
                                continue
                            item = {key:task[key] for key in
                                ('job', 'status', 'done', 'total', 'position', 'created') if key in task}
                            if task.get('status') == 'done':
                                prefix = '/local/results/'+task['job']+'/'
                                item.update(download=prefix+'masks.zip', preview=prefix+'overlay_00000.jpg')
                                if task.get('video') == prefix+'overlay.mp4':
                                    item['video'] = prefix+'overlay.mp4'
                            visible.append(item)
                        response_json = dict(tasks=visible)
                        atomic_json(temporary, response_json)
                    os.replace(str(temporary), str(self.folder(command) / 'response.bin'))
                    command.update(state='done', finished=time.time(), response_status=status, response_type=content_type, response_json=response_json)
                    values = self.state['users'].setdefault(owner, {})
                    if isinstance(response_json, dict):
                        sid = response_json.get('session')
                        job = response_json.get('job')
                        if command['path'] == '/local/load' and isinstance(sid, str) and re.fullmatch(HEX, sid):
                            values.update(session=response_json, sessions=[sid])
                        if command['path'] == '/local/export' and isinstance(job, str) and re.fullmatch(JOB, job):
                            values['job'] = job
                            values.setdefault('jobs', []).append(job)
                    completed_job = (re.fullmatch(r'/local/job/'+JOB, command['path'])
                                     and isinstance(response_json, dict) and response_json.get('status') == 'done')
                    if command['path'] == '/local/cancel':
                        self.invalidate_tasks(owner)
                    if command['method'] == 'GET' and (command['path'].startswith('/local/results/') or
                            (completed_job and command.get('cache_generation', 0) == values.get('cache_generation', 0))):
                        self.state['cache'][owner+' '+command['path']] = command_id
                else:
                    error = response_json.get('error', '') if isinstance(response_json, dict) else ''
                    command.update(state='error', finished=time.time(), response_status=status, response_json=None,
                                   error=self.sanitize(error or 'GPU 请求失败（HTTP {}）。'.format(status)))
                self.save()
        finally:
            if temporary.exists():
                temporary.unlink()
            self.release(owner, size)


def stream_to_file(source, target, size):
    temporary = str(target)+'.part'
    try:
        with open(temporary, 'xb') as output:
            remaining = size
            while remaining:
                chunk = source.read(min(CHUNK, remaining))
                if not chunk:
                    raise GatewayError(400, '请求传输中断，未提交操作。')
                output.write(chunk)
                remaining -= len(chunk)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, str(target))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'SAM2Gateway/1'
    sys_version = ''

    def log_message(self, format, *args):
        # 请求 URL、访问码和素材名不写默认访问日志。
        pass

    def setup(self):
        BaseHTTPRequestHandler.setup(self)
        self.connection.settimeout(60)

    @property
    def store(self):
        return self.server.store

    def send_json(self, status, value):
        content = json.dumps(value, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(content)
        self.close_connection = True

    def length(self, maximum):
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
            raise GatewayError(400, '需要唯一有效的 Content-Length，不接受分块请求。')
        value = self.headers.get('Content-Length', '')
        if not re.fullmatch(r'\d+', value):
            raise GatewayError(400, 'Content-Length 无效。')
        size = int(value)
        if size > maximum:
            raise GatewayError(413, '请求超过允许大小。')
        return size

    def read_json(self):
        size = self.length(1024*1024)
        body = self.rfile.read(size)
        if len(body) != size:
            raise GatewayError(400, 'JSON 传输不完整。')
        try:
            value = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeError):
            raise GatewayError(400, 'JSON 请求无效。')
        if not isinstance(value, dict):
            raise GatewayError(400, 'JSON 请求必须是对象。')
        return value

    def do_POST(self):
        self.handle_route('POST')

    def do_GET(self):
        self.handle_route('GET')

    def handle_route(self, method):
        try:
            split = urlsplit(self.path)
            path = split.path
            if split.scheme or split.netloc or split.fragment or '%' in path or '\\' in path or '..' in path:
                raise GatewayError(404, '接口不存在。')
            worker = path.startswith('/worker/')
            owner = self.store.authenticate(self.headers.get('Authorization'), worker)
            if worker:
                self.worker_route(method, path, split.query)
            else:
                self.client_route(method, path, split.query, owner)
        except GatewayError as error:
            self.send_json(error.status, dict(error=error.message))
        except (socket.timeout, ConnectionError, BrokenPipeError):
            self.close_connection = True
        except (OSError, ValueError, KeyError, TypeError):
            try:
                self.send_json(500, dict(error='入口处理失败，请联系维护者。'))
            except OSError:
                self.close_connection = True

    def worker_route(self, method, path, query):
        if query:
            raise GatewayError(404, '接口不存在。')
        if method == 'POST' and path in ('/worker/claim', '/worker/heartbeat'):
            body = self.read_json()
            generation = body.get('generation')
            if not isinstance(generation, str) or not re.fullmatch(HEX, generation):
                raise GatewayError(400, 'worker generation 无效。')
            if path.endswith('/claim'):
                self.send_json(200, dict(command=self.store.claim(generation)))
            else:
                self.store.heartbeat(body)
                self.send_json(200, dict(ok=True))
            return
        match = re.fullmatch(r'/worker/(input|complete|fail)/('+HEX+r')', path)
        if not match:
            raise GatewayError(404, '接口不存在。')
        action, command_id = match.groups()
        lease = self.headers.get('X-Lease')
        with self.store.lock:
            command = self.store.leased(command_id, lease)
            if method == 'GET' and action == 'input':
                self.store.input_readers[command_id] = self.store.input_readers.get(command_id, 0)+1
        if method == 'GET' and action == 'input':
            try:
                self.send_file(self.store.folder(command) / 'input.bin', command['headers']['Content-Type'], ranges=False)
            finally:
                with self.store.lock:
                    self.store.input_readers[command_id] -= 1
                    if not self.store.input_readers[command_id]:
                        del self.store.input_readers[command_id]
                    self.store.discard_terminal_input(command)
        elif method == 'POST' and action == 'complete':
            size = self.length(self.store.config.get('user_quota_bytes', 20*1024**3))
            raw_status = self.headers.get('X-Response-Status', '')
            if not re.fullmatch(r'\d{3}', raw_status) or not 100 <= int(raw_status) <= 599:
                raise GatewayError(400, '响应状态无效。')
            self.store.finish(command_id, lease, size, self.rfile, int(raw_status), self.headers.get('Content-Type', 'application/octet-stream'))
            self.send_json(200, dict(ok=True))
        elif method == 'POST' and action == 'fail':
            body = self.read_json()
            with self.store.lock:
                command = self.store.leased(command_id, lease)
                command.update(state='error', finished=time.time(), error=self.store.sanitize(body.get('error')))
                self.store.save()
            self.send_json(200, dict(ok=True))
        else:
            raise GatewayError(404, '接口不存在。')

    def client_route(self, method, path, query, owner):
        if method == 'POST' and path == '/shared/cancel' and not query:
            self.send_json(200, self.store.cancel(owner, self.read_json().get('operation')))
            return
        if method == 'POST' and path in POST_PATHS and not query:
            if path == '/local/cancel':
                body = self.read_json()
                job = body.get('job')
                if not isinstance(job, str) or not re.fullmatch(JOB, job):
                    raise GatewayError(400, 'job 无效。')
                with self.store.lock:
                    if job not in self.store.state['users'].get(owner, {}).get('jobs', []):
                        raise GatewayError(404, '任务不存在。')
                data = json.dumps(dict(job=job)).encode('utf-8')
                command = self.store.enqueue(owner, method, path, 'application/json', len(data), io.BytesIO(data))
                self.send_json(202, dict(operation=command['id']))
                return
            size = self.length(8*1024**3+1024*1024 if path == '/local/load' else 1024*1024)
            command = self.store.enqueue(owner, method, path, self.headers.get('Content-Type', 'application/octet-stream'), size, self.rfile)
            self.send_json(202, dict(operation=command['id']))
            return
        if method != 'GET':
            raise GatewayError(404, '接口不存在。')
        if path == '/local/' and not query:
            with open(self.store.config['workbench_path'], 'rb') as source:
                page = source.read(2*1024*1024+1)
            if len(page) > 2*1024*1024:
                raise GatewayError(500, '工作台文件超过大小限制。')
            flag = b'<script>window.sam2Shared=true;</script>'
            first_script = re.search(br'<script\b', page, re.I)
            offset = first_script.start() if first_script else len(page)
            page = page[:offset]+flag+page[offset:]
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(page)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(page)
            return
        if path == '/shared/me' and not query:
            self.send_json(200, self.store.me(owner))
            return
        if path == '/shared/queue' and not query:
            self.send_json(200, self.store.queue(owner))
            return
        match = re.fullmatch(r'/shared/operations/('+HEX+r')', path)
        if match and not query:
            self.send_json(200, self.store.operation(owner, match.group(1)))
            return
        if path == '/local/health' and not query:
            with self.store.lock:
                if time.time()-self.store.worker_seen > 60:
                    raise GatewayError(503, 'GPU worker 离线，请稍后重试。')
                health = dict(self.store.health)
                for key in ('model', 'device', 'gpu', 'torch'):
                    health.setdefault(key, None)
                health.update(max_duration_sec=1200, max_objects=8, worker_ready=True, generation=self.store.generation)
            self.send_json(200, health)
            return
        match = GET_ROUTE.fullmatch(path)
        tasks = path == '/local/tasks' and not query
        if not tasks and (not match or (query and (match.group(3) != 'preview' or set(parse_qs(query, keep_blank_values=True)) != {'t'}))):
            raise GatewayError(404, '接口不存在。')
        if not tasks:
            self.store.check_resource(owner, match)
        fullpath = path+('?' + query if query else '')
        with self.store.lock:
            self.store.prune_status_queries(owner, fullpath)
            cached_id = None if tasks else self.store.state['cache'].get(owner+' '+fullpath)
            command = self.store.state['commands'].get(cached_id)
            if command and not (self.store.folder(command)/'response.bin').is_file():
                command = None
            # 多次轮询同一 GET 复用未完成命令，避免断网后无限堆积。
            if not command:
                command = next((c for c in self.store.state['commands'].values() if c['owner']==owner and c['method']=='GET' and c['path']==fullpath and c['state'] in ('queued','running')), None)
            if not command:
                command = self.store.enqueue(owner, 'GET', fullpath, 'application/octet-stream', 0, None)
            self.store.response_readers[command['id']] = self.store.response_readers.get(command['id'], 0)+1
        try:
            self.send_command_response(command)
        finally:
            with self.store.lock:
                self.store.response_readers[command['id']] -= 1
                if not self.store.response_readers[command['id']]:
                    del self.store.response_readers[command['id']]

    def send_command_response(self, command):
        deadline = time.time()+max(0.05, min(60, self.store.config.get('get_wait_sec', 25)))
        with self.store.changed:
            while command['state'] in ('queued', 'running'):
                self.store.expire()
                remaining = deadline-time.time()
                if remaining <= 0:
                    self.send_json(504, dict(error='GPU 响应等待超时，请稍后重试。', operation=command['id']))
                    return
                self.store.changed.wait(min(remaining, 1))
            if command['state'] == 'error':
                raise GatewayError(command.get('response_status', 502), command.get('error', 'GPU 请求失败。'))
            if command['state'] == 'cancelled':
                self.send_json(409, dict(state='cancelled', operation=command['id'], error='本人已取消排队操作。'))
                return
        # 等待过程中撤销的访问码也不能取得响应。
        self.store.authenticate(self.headers.get('Authorization'))
        self.send_file(self.store.folder(command)/'response.bin', command.get('response_type', 'application/octet-stream'))

    def send_file(self, path, content_type, ranges=True):
        try:
            size = path.stat().st_size
        except OSError:
            raise GatewayError(404, '文件不存在。')
        start, end, status = 0, size-1, 200
        byte_range = self.headers.get('Range') if ranges else None
        if byte_range:
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', byte_range)
            if not match or not any(match.groups()) or not size:
                raise GatewayError(416, '请求的文件范围无效。')
            first, last = match.groups()
            if first:
                start, end = int(first), min(int(last), size-1) if last else size-1
            else:
                start = max(0, size-int(last))
            if start > end or start >= size:
                raise GatewayError(416, '请求的文件范围无效。')
            status = 206
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(max(0, end-start+1)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if ranges:
            self.send_header('Accept-Ranges', 'bytes')
        if status == 206:
            self.send_header('Content-Range', 'bytes {}-{}/{}'.format(start, end, size))
        self.end_headers()
        with open(str(path), 'rb') as handle:
            handle.seek(start)
            remaining = end-start+1
            while remaining > 0:
                data = handle.read(min(CHUNK, remaining))
                if not data:
                    break
                self.wfile.write(data)
                remaining -= len(data)


class GatewayServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        # 校园网反向DNS可能超时；固定IP入口无需解析自身主机名。
        TCPServer.server_bind(self)
        self.server_name,self.server_port=self.server_address[:2]


def make_server(config, config_path=None):
    store = GatewayStore(config, config_path)
    server = GatewayServer((config.get('host', '127.0.0.1'), int(config.get('port', 18741))), GatewayHandler)
    server.store = store
    return server


def main():
    parser = argparse.ArgumentParser(description='SAM2 校园网分享入口')
    parser.add_argument('--config', required=True, help='维护者私有 JSON 配置文件')
    args = parser.parse_args()
    server = make_server(load_config(args.config), os.path.abspath(args.config))
    print('SAM2 分享入口已启动，监听 {}:{}'.format(*server.server_address))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
