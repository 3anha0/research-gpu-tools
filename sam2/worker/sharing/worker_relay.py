"""GPU 主动轮询入口；请求和响应均落盘流式传输，不依赖第三方网络库。"""
import http.client
import json
import logging
from pathlib import Path
import re
import shutil
import threading
import time
from urllib.parse import urlsplit
import uuid
from contextlib import nullcontext

MAX_BODY=8*1024**3+1024**2
MAX_RESPONSE=20*1024**3
CHUNK=256*1024
POST_PATHS={'/local/load','/local/prompt','/local/export','/local/reset','/local/clear_prompt','/local/cancel'}
GET_PATTERN=re.compile(r'/local/(?:health|tasks|session/[a-f0-9]{32}|(?:frame|preview)/[a-f0-9]{32}/\d+|job/\d{8}-\d{6}-[a-f0-9]{8}|results/\d{8}-\d{6}-[a-f0-9]{8}/(?:masks\.zip|overlay\.mp4|metadata\.json|overlay_\d{5}\.jpg))')


def check_path(method,path):
    parsed=urlsplit(path)
    if parsed.scheme or parsed.netloc or parsed.fragment or '%' in path or path.startswith('//'):
        raise ValueError('请求地址不属于分享接口。')
    if parsed.query and not ((parsed.path.startswith('/local/preview/') and re.fullmatch(r't=\d+(?:\.\d+)?',parsed.query)) or
                             (parsed.path.startswith('/local/results/') and parsed.query=='download=1')):
        raise ValueError('请求参数不属于分享接口。')
    if not ((method=='POST' and parsed.path in POST_PATHS) or (method=='GET' and GET_PATTERN.fullmatch(parsed.path))):
        raise ValueError('请求接口未开放。')


class NetworkReply:
    def __init__(self,connection,response):
        self.connection,self.response=connection,response
        self.status,self.headers=response.status,response.headers
    def read(self,size=-1):return self.response.read(size)
    def __enter__(self):return self
    def __exit__(self,*args):self.response.close();self.connection.close()


class Transport:
    def __init__(self,base,key=None,timeout=60):
        value=urlsplit(base)
        if value.scheme not in ('http','https') or not value.hostname or value.username or value.password or value.path not in ('','/'):
            raise ValueError('入口地址应仅包含协议、主机和端口。')
        self.base,self.key,self.timeout=value,key,timeout
    def request(self,method,path,body=None,headers=None):
        if not path.startswith('/') or path.startswith('//'):raise ValueError('请求路径无效。')
        connection=(http.client.HTTPSConnection if self.base.scheme=='https' else http.client.HTTPConnection)(
            self.base.hostname,self.base.port,timeout=self.timeout)
        combined=dict(headers or {})
        if self.key:combined['Authorization']='Bearer '+self.key
        try:
            connection.request(method,path,body=body,headers=combined)
            return NetworkReply(connection,connection.getresponse())
        except Exception:connection.close();raise
    def json(self,path,data):
        body=json.dumps(data,separators=(',',':')).encode('utf-8')
        with self.request('POST',path,body,{'Content-Type':'application/json','Content-Length':str(len(body))}) as reply:
            result=reply.read(2*1024**2)
            if reply.status!=200:raise RuntimeError('入口控制请求失败：HTTP {}'.format(reply.status))
            return json.loads(result)


class RelayWorker:
    def __init__(self,gateway,key,spool,local_url='http://127.0.0.1:7264',min_free_bytes=32*1024**3):
        self.gateway=Transport(gateway,key,timeout=120)
        self.backend=Transport(local_url,timeout=1800)
        self.key,self.spool,self.min_free_bytes=key,Path(spool).resolve(),min_free_bytes
        self.spool.mkdir(parents=True,exist_ok=True)
        self.generation=uuid.uuid4().hex
        self.active=set();self.active_lock=threading.Lock();self.stop=threading.Event()
        self.load_gate=threading.Semaphore(1)
        self.external_budget=lambda size:nullcontext()
    def copy(self,reply,path,limit,expected=None,reserve=True):
        total=0
        with path.open('wb') as stream:
            while True:
                block=reply.read(CHUNK)
                if not block:break
                total+=len(block)
                if total>limit:raise ValueError('传输内容超过允许的大小。')
                if reserve and shutil.disk_usage(self.spool).free-len(block)<self.min_free_bytes:raise ValueError('计算节点临时磁盘不足。')
                stream.write(block)
        if expected is not None and total!=expected:raise ValueError('传输未完成，请重试。')
        return total
    def execute(self,command):
        if command['path']=='/local/load':
            size=int(command.get('body_size',0))
            if not 0<=size<=MAX_BODY:raise ValueError('上传内容超过允许的大小。')
            # 大文件最多一份在计算节点解包，给HTTP及multipart临时副本预留空间。
            with self.load_gate,self.external_budget(size*4+4*1024**2):
                return self._execute(command)
        return self._execute(command)
    def _execute(self,command):
        method,path=command['method'],command['path']
        check_path(method,path)
        for key in ('id','lease','owner'):
            if not re.fullmatch('[a-f0-9]{32}',command[key]):raise ValueError('命令身份无效。')
        size=int(command.get('body_size',0))
        if not 0<=size<=MAX_BODY:raise ValueError('上传内容超过允许的大小。')
        control = method == 'GET' or path == '/local/cancel'
        if control and size > 65536:raise ValueError('控制请求内容过大。')
        if not control and shutil.disk_usage(self.spool).free-size*2<self.min_free_bytes:raise ValueError('计算节点临时磁盘不足。')
        folder=self.spool/command['id']
        folder.mkdir()
        try:
            incoming,outgoing=folder/'input.bin',folder/'output.bin'
            if size:
                with self.gateway.request('GET','/worker/input/'+command['id'],headers={'X-Lease':command['lease']}) as reply:
                    if reply.status!=200:raise RuntimeError('入口文件不可用。')
                    self.copy(reply,incoming,size,expected=size,reserve=not control)
            else:incoming.write_bytes(b'')
            headers={'X-SAM2-Worker-Key':self.key,'X-SAM2-Owner':command['owner'],'Content-Length':str(size)}
            if command.get('headers',{}).get('Content-Type'):headers['Content-Type']=command['headers']['Content-Type']
            with incoming.open('rb') as body:
                with self.backend.request(method,path,body=body,headers=headers) as reply:
                    status=reply.status;content_type=reply.headers.get('Content-Type','application/octet-stream')
                    length=reply.headers.get('Content-Length')
                    length=int(length) if length is not None else None
                    count=self.copy(reply,outgoing,MAX_RESPONSE,expected=length,reserve=not control)
            with outgoing.open('rb') as body:
                with self.gateway.request('POST','/worker/complete/'+command['id'],body=body,
                        headers={'X-Lease':command['lease'],'X-Response-Status':str(status),
                                 'Content-Type':content_type,'Content-Length':str(count)}) as reply:
                    if reply.status!=200:raise RuntimeError('入口未接收本次结果，可能已超时。')
                    reply.read(1024**2)
        finally:
            # 目录来自已验证的命令ID，禁止清理spool外的路径。
            if folder.parent==self.spool and re.fullmatch('[a-f0-9]{32}',folder.name):shutil.rmtree(folder)
    def health(self):
        with self.backend.request('GET','/local/health',headers={'X-SAM2-Worker-Key':self.key,'X-SAM2-Owner':'0'*32}) as reply:
            if reply.status!=200:raise RuntimeError('GPU服务尚未就绪。')
            value=json.loads(reply.read(1024**2))
        return {k:value[k] for k in ('model','device','gpu','torch','cuda','max_duration_sec','max_objects')}
    def heartbeat_loop(self):
        while not self.stop.is_set():
            try:
                with self.active_lock:active=list(self.active)
                self.gateway.json('/worker/heartbeat',dict(generation=self.generation,health=self.health(),active=active))
            except Exception:logging.warning('入口心跳尚未确认，将在稍后重试。')
            self.stop.wait(5)
    def consume(self):
        while not self.stop.is_set():
            command=None
            try:
                command=self.gateway.json('/worker/claim',{'generation':self.generation}).get('command')
                if not command:self.stop.wait(.3);continue
                with self.active_lock:self.active.add(command['id'])
                self.execute(command)
            except Exception:
                logging.exception('分享命令未完成')
                if command:
                    try:
                        data=json.dumps({'error':'计算节点操作未完成，请重试；若持续失败请联系维护者。'}).encode('utf-8')
                        with self.gateway.request('POST','/worker/fail/'+command['id'],body=data,
                                headers={'X-Lease':command['lease'],'Content-Type':'application/json','Content-Length':str(len(data))}) as reply:reply.read(1024**2)
                    except Exception:logging.warning('入口未确认失败状态，将由租约到期处理。')
                self.stop.wait(2)
            finally:
                if command:
                    with self.active_lock:self.active.discard(command['id'])
    def run(self,threads=8):
        threading.Thread(target=self.heartbeat_loop,daemon=True).start()
        for _ in range(threads):threading.Thread(target=self.consume,daemon=True).start()
        while not self.stop.wait(1):pass
