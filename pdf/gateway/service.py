"""内网入口与持久化任务队列；兼容网关现有 Python 3.6。"""
import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import re
from socketserver import ThreadingMixIn
import threading
import time
from urllib.parse import parse_qs, urlparse
import uuid
import zipfile

MAX_PDF = 100 * 1024 * 1024
MAX_RESULT = 200 * 1024 * 1024
ENGINE = 'mineru-4.2.3-standard-onnx-llama-cpp-v1'


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(str(temporary), str(path))


class JobStore:
    def __init__(self, root, lease_seconds=180, clock=time.time):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.clock = clock
        self.lease_seconds = lease_seconds
        self.worker_seen = 0
        self.jobs = {}
        for record in self.root.glob('*/job.json'):
            data = json.loads(record.read_text(encoding='utf-8'))
            self.jobs[data['id']] = data

    def path(self, job_id, name):
        if not re.fullmatch('[a-f0-9]{24}', job_id) or job_id not in self.jobs:
            raise KeyError('任务不存在')
        return self.root / job_id / name

    def save(self, job):
        atomic_json(self.path(job['id'], 'job.json'), job)

    def submit(self, data, filename):
        if not data.lstrip()[:1024].startswith(b'%PDF-') or not filename.lower().endswith('.pdf'):
            raise ValueError('请选择有效的 PDF 文件')
        if len(data) > MAX_PDF:
            raise ValueError('PDF 超过100 MB，请拆分后提交')
        digest = hashlib.sha256(data).hexdigest()
        with self.lock:
            for job in self.jobs.values():
                if job['sha256'] == digest and job['engine'] == ENGINE:
                    if job['state'] == 'failed' or (job['state'] == 'completed' and not self.path(job['id'], 'result.zip').is_file()):
                        job.update(state='queued', error='', message='等待重新解析')
                        self.save(job)
                    return self.public(job['id'])
            job_id = uuid.uuid4().hex[:24]
            job = dict(id=job_id, sha256=digest, engine=ENGINE, filename=filename[:240],
                       state='queued', created=self.clock(), error='', message='等待GPU处理')
            self.jobs[job_id] = job
            self.path(job_id, 'source.pdf').parent.mkdir()
            self.path(job_id, 'source.pdf').write_bytes(data)
            self.save(job)
            return self.public(job_id)

    def public(self, job_id):
        with self.lock:
            job = self.jobs[job_id]
            out = {k: job.get(k) for k in ('id', 'sha256', 'filename', 'state', 'error', 'message', 'engine')}
            queued = sorted((x for x in self.jobs.values() if x['state'] == 'queued'), key=lambda x: x['created'])
            out['queue_position'] = next((i+1 for i, x in enumerate(queued) if x['id'] == job_id), 0)
            out['cache_hit'] = bool(job.get('cache_hit', False))
            return out

    def claim(self):
        with self.lock:
            self.worker_seen = self.clock()
            for job in self.jobs.values():
                if job['state'] == 'running' and job.get('lease_until', 0) < self.clock():
                    job.update(state='queued', message='计算节点恢复后继续处理')
                    self.save(job)
            pending = sorted((j for j in self.jobs.values() if j['state'] == 'queued'), key=lambda j: j['created'])
            if not pending:
                return None
            job = pending[0]
            job.update(state='running', lease=uuid.uuid4().hex,
                       lease_until=self.clock()+self.lease_seconds, message='正在解析')
            self.save(job)
            return dict(job)

    def owned(self, job_id, lease):
        job = self.jobs[job_id]
        if job['state'] != 'running' or not hmac.compare_digest(job.get('lease', ''), lease):
            raise ValueError('任务租约已失效')
        return job

    def heartbeat(self, job_id, lease, message='正在解析'):
        with self.lock:
            job = self.owned(job_id, lease)
            job.update(lease_until=self.clock()+self.lease_seconds, message=message[:160])
            self.worker_seen = self.clock()
            self.save(job)

    def finish(self, job_id, lease, data, cache_hit=False):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if not {'markdown.md', 'middle_json.json', 'structured_content.json'}.issubset(archive.namelist()):
                raise ValueError('解析结果缺少正文或定位数据')
            if archive.testzip():
                raise ValueError('结果压缩包损坏')
        with self.lock:
            job = self.owned(job_id, lease)
            path = self.path(job_id, 'result.zip')
            temporary = path.with_suffix('.tmp')
            temporary.write_bytes(data)
            os.replace(str(temporary), str(path))
            job.update(state='completed', message='解析完成', cache_hit=cache_hit,
                       result_sha256=hashlib.sha256(data).hexdigest())
            self.save(job)

    def fail(self, job_id, lease, error):
        with self.lock:
            job = self.owned(job_id, lease)
            job.update(state='failed', error=error[:2000], message='解析失败')
            self.save(job)


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_handler(store, client_key, worker_key):
    class Handler(BaseHTTPRequestHandler):
        # 不记录连接凭据、文档名称、请求参数或正文。
        def log_message(self, fmt, *args):
            pass

        def setup(self):
            BaseHTTPRequestHandler.setup(self)
            self.connection.settimeout(180)

        def send(self, status, value, binary=False):
            payload = value if binary else json.dumps(value, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/zip' if binary else 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(payload)

        def body(self, limit):
            size = int(self.headers.get('Content-Length', '-1'))
            if size < 0 or size > limit:
                raise ValueError('文件大小不符合要求')
            data = self.rfile.read(size)
            if len(data) != size:
                raise ValueError('文件上传不完整，请重试')
            return data

        def do_GET(self):
            self.dispatch('GET')

        def do_POST(self):
            self.dispatch('POST')

        def dispatch(self, method):
            parsed = urlparse(self.path)
            path = parsed.path
            expected = worker_key if path.startswith('/worker/') else client_key
            if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer '+expected):
                self.send(401, {'error': '连接码不正确，请检查服务设置'})
                return
            try:
                if path == '/v1/health' and method == 'GET':
                    self.send(200, dict(service='PDF解析助手', version='1.0.0',
                                        worker_ready=bool(store.worker_seen and store.clock()-store.worker_seen < 35),
                                        max_pdf_bytes=MAX_PDF))
                elif path == '/v1/jobs' and method == 'POST':
                    filename = parse_qs(parsed.query).get('filename', ['paper.pdf'])[0]
                    self.send(200, store.submit(self.body(MAX_PDF), filename))
                elif path.startswith('/v1/jobs/') and method == 'GET':
                    job_id = path.split('/')[3]
                    if path.endswith('/result'):
                        job = store.public(job_id)
                        if job['state'] != 'completed':
                            self.send(409, {'error': '任务尚未完成'})
                        else:
                            self.send(200, store.path(job_id, 'result.zip').read_bytes(), binary=True)
                    else:
                        self.send(200, store.public(job_id))
                elif path == '/worker/claim' and method == 'POST':
                    self.body(4096)
                    self.send(200, {'job': store.claim()})
                elif path.startswith('/worker/jobs/'):
                    job_id = path.split('/')[3]
                    lease = self.headers.get('X-Job-Lease', '')
                    action = path.split('/')[-1]
                    if action == 'source' and method == 'GET':
                        with store.lock:
                            store.owned(job_id, lease)
                        self.send(200, store.path(job_id, 'source.pdf').read_bytes(), binary=True)
                    elif action == 'heartbeat' and method == 'POST':
                        value = json.loads(self.body(4096))
                        store.heartbeat(job_id, lease, value.get('message', '正在解析'))
                        self.send(200, {'ok': True})
                    elif action == 'result' and method == 'POST':
                        store.finish(job_id, lease, self.body(MAX_RESULT), self.headers.get('X-Cache-Hit') == '1')
                        self.send(200, {'ok': True})
                    elif action == 'fail' and method == 'POST':
                        value = json.loads(self.body(8192))
                        store.fail(job_id, lease, value.get('error', '解析失败'))
                        self.send(200, {'ok': True})
                    else:
                        self.send(404, {'error': '接口不存在'})
                else:
                    self.send(404, {'error': '接口不存在'})
            except KeyError:
                self.send(404, {'error': '任务不存在'})
            except (ValueError, zipfile.BadZipFile) as error:
                self.send(400, {'error': str(error)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                self.send(500, {'error': '服务暂时无法处理请求，请稍后重试'})
    return Handler


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
    store = JobStore(config['storage'])
    http = Server((config.get('host', '127.0.0.1'), config.get('port', 18740)),
                  make_handler(store, config['client_key'], config['worker_key']))
    print('PDF解析服务已启动，端口 {}'.format(http.server_port), flush=True)
    http.serve_forever()
