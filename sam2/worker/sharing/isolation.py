"""共享推理的用户归属、驻留会话和磁盘额度；不依赖 CUDA。"""
import json
import io
import os
from pathlib import Path
import re
import shutil
import time
import threading
import zipfile
from contextlib import contextmanager


def valid_owner(value):
    if not isinstance(value,str) or not re.fullmatch('[0-9a-f]{32}',value):
        raise ValueError('访问身份无效。')
    return value


class SharedState:
    def __init__(self,sessions,jobs,workspace,results,max_sessions=4,max_objects=8,
                 user_quota_bytes=20*1024**3,min_free_bytes=32*1024**3,clock=time.time):
        self.sessions,self.jobs=sessions,jobs
        self.workspace,self.results=Path(workspace).resolve(),Path(results).resolve()
        self.max_sessions,self.max_objects=max_sessions,max_objects
        self.user_quota_bytes,self.min_free_bytes=user_quota_bytes,min_free_bytes
        self.clock=clock
        self.write_lock=threading.RLock()
        self.external_reserved=0

    def active(self,owner):
        return any(j.get('owner')==owner and j['status'] in ('queued','running','cancelling') for j in self.jobs.values())

    def discard(self,folder):
        folder=Path(folder).resolve()
        if folder.parent!=self.workspace or not re.fullmatch('[a-f0-9]{32}',folder.name):
            raise ValueError('临时目录不属于分享服务。')
        if folder.exists():shutil.rmtree(folder)

    def check_capacity(self,owner):
        valid_owner(owner)
        for sid,s in list(self.sessions.items()):
            if self.clock()-s.get('last_access',self.clock())>3600 and not self.active(s['owner']):
                self.discard(s['folder']);del self.sessions[sid]
        if not any(s['owner']==owner for s in self.sessions.values()) and len(self.sessions)>=self.max_sessions:
            raise ValueError('当前驻留会话容量已满，请稍后重试或联系维护者。')

    def replace(self,owner,sid,value):
        self.check_capacity(owner)
        old=[(key,item['folder']) for key,item in self.sessions.items() if item['owner']==owner]
        value.update(owner=owner,last_access=self.clock())
        (Path(value['folder'])/'.owner').write_text(owner,encoding='ascii')
        self.sessions[sid]=value
        for key,folder in old:
            if key!=sid:self.discard(folder);del self.sessions[key]

    def lookup(self,sid,owner):
        valid_owner(owner)
        value=self.sessions.get(sid)
        if not value or value.get('owner')!=owner:
            raise ValueError('会话不存在、已过期或不属于当前用户，请重新载入。')
        value['last_access']=self.clock()
        return value

    def check_job(self,jobid,owner):
        valid_owner(owner)
        value=self.jobs.get(jobid)
        if not value or value.get('owner')!=owner:raise ValueError('任务不存在或不属于当前用户。')
        return value

    def check_result(self,jobid,owner):
        valid_owner(owner)
        if not re.fullmatch(r'\d{8}-\d{6}-[a-f0-9]{8}',jobid):raise ValueError('结果编号无效。')
        metadata=self.results/jobid/'metadata.json'
        if (metadata.parent/'.incomplete').exists():raise ValueError('结果尚未完整完成。')
        if not metadata.is_file() or json.loads(metadata.read_text(encoding='utf-8')).get('owner')!=owner:
            raise ValueError('结果不存在或不属于当前用户。')
        folder=metadata.parent
        marker=folder/'.complete';archive=folder/'masks.zip'
        try:
            commit=json.loads(marker.read_text(encoding='utf-8'))
            ready=commit.get('owner')==owner and archive.is_file() and archive.stat().st_size==commit.get('zip_bytes')
        except (OSError,ValueError):ready=False
        if not ready:raise ValueError('结果尚未完整完成，请等待或重新导出。')

    def mark_complete(self,jobid,owner,budget=None):
        valid_owner(owner)
        if not re.fullmatch(r'\d{8}-\d{6}-[a-f0-9]{8}',jobid):raise ValueError('结果编号无效。')
        folder=self.results/jobid;archive=folder/'masks.zip'
        meta=json.loads((folder/'metadata.json').read_text(encoding='utf-8'))
        if meta.get('owner')!=owner or not zipfile.is_zipfile(archive):raise ValueError('结果压缩尚未完成。')
        if meta.get('kind')=='video' and not (folder/'overlay.mp4').is_file():raise ValueError('叠加视频尚未完成。')
        content=json.dumps({'owner':owner,'zip_bytes':archive.stat().st_size}).encode('utf-8')
        temporary=folder/'complete.tmp'
        with (budget or self.budget(owner)).open(temporary) as stream:
            stream.write(content);stream.flush();os.fsync(stream.file.fileno())
        os.replace(temporary,folder/'.complete')

    def check_object(self,session,obj):
        if not 1<=obj<=self.max_objects:raise ValueError('分享版单次最多{}个目标。'.format(self.max_objects))

    def usage(self,owner):
        valid_owner(owner)
        used=0
        for base in (self.workspace,self.results):
            for folder in base.iterdir():
                if not folder.is_dir():continue
                marker=folder/'.owner'
                if marker.is_file():found=marker.read_text(encoding='ascii').strip()
                elif (folder/'metadata.json').is_file():
                    found=json.loads((folder/'metadata.json').read_text(encoding='utf-8')).get('owner')
                else:continue
                if found==owner:
                    for file in folder.rglob('*'):
                        try:
                            if file.is_file():used+=file.stat().st_size
                        except FileNotFoundError:pass
        return used

    def check_quota(self,owner,pending_bytes=0):
        used=self.usage(owner)
        if used+pending_bytes>self.user_quota_bytes:raise ValueError('本人存储额度不足，请联系维护者清理不需要的结果。')
        if shutil.disk_usage(self.workspace).free-pending_bytes-self.external_reserved<self.min_free_bytes:
            raise ValueError('计算节点可用磁盘不足，暂不接收新文件，请联系维护者。')

    def budget(self,owner):
        self.check_quota(owner)
        return WriteBudget(self,owner,self.usage(owner))

    @contextmanager
    def external_space(self,size):
        if size<0:raise ValueError('临时空间预留无效。')
        with self.write_lock:
            if shutil.disk_usage(self.workspace).free-size-self.external_reserved<self.min_free_bytes:
                raise ValueError('计算节点临时空间不足，暂不能解码此文件。')
            self.external_reserved+=size
        try:yield
        finally:
            with self.write_lock:self.external_reserved-=size


class WriteBudget:
    """一个用户的写入事务；逐块检查额度与全盘保留，跨用户共享写锁。"""
    def __init__(self,state,owner,used):self.state,self.owner,self.used=state,owner,used
    def open(self,path):
        path=Path(path).resolve()
        if not (path.is_relative_to(self.state.workspace) or path.is_relative_to(self.state.results)):
            raise ValueError('写入位置不属于分享数据目录。')
        with self.state.write_lock:
            old=path.stat().st_size if path.exists() else 0
            file=path.open('w+b');self.used-=old
        return BudgetFile(self,file)


class BudgetFile:
    def __init__(self,budget,file):self.budget,self.file,self.length=budget,file,0
    def write(self,data):
        with self.budget.state.write_lock:
            growth=max(0,self.file.tell()+len(data)-self.length)
            if self.budget.used+growth>self.budget.state.user_quota_bytes:
                raise ValueError('本人存储额度不足，已中止写入；旧结果保留。')
            if shutil.disk_usage(self.budget.state.workspace).free-growth-self.budget.state.external_reserved-65536<self.budget.state.min_free_bytes:
                raise ValueError('计算节点磁盘保留空间不足，已中止写入。')
            count=self.file.write(data)
            actual=max(0,self.file.tell()-self.length)
            self.length=max(self.length,self.file.tell());self.budget.used+=actual
            return count
    def __getattr__(self,name):return getattr(self.file,name)
    def fileno(self):
        # Pillow的JPEG编码器若取得原生FD，会绕过Python write()预算检查。
        raise io.UnsupportedOperation('写入必须经过额度检查。')
    def __enter__(self):return self
    def __exit__(self,*args):self.file.close()
