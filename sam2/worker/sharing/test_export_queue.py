"""真实后端函数的轻量测试；不载入 CUDA。"""
import ast
from collections import deque
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from contextlib import contextmanager
g=SimpleNamespace()
class App:
    def get(self,*a):return lambda f:f
    post=get
    @contextmanager
    def test_request_context(self,path,method="GET",json=None):
        self.ns["request"]=SimpleNamespace(get_json=lambda **kw:json)
        yield
def jsonify(*a,**kw):return SimpleNamespace(get_json=lambda: a[0] if a else kw)
import pytest


def backend():
    path=Path(__file__).parents[1]/'local_server.py'
    tree=ast.parse(path.read_text(encoding='utf-8-sig'))
    ns=dict(threading=threading,time=time,deque=deque,SHARED=True,jobs={},state_lock=threading.RLock(),job_lock=threading.RLock(),
            app=App(),jsonify=jsonify,request=None,g=g,has_request_context=lambda:True)
    ns['app'].ns=ns
    ns['export_condition']=threading.Condition(ns['job_lock'])
    ns['export_queue']=deque()
    ns['export_thread']=None
    names={'actor','task_view','tasks','cancel','check_cancelled','export_worker','enqueue_export','ExportCancelled'}
    nodes=[node for node in tree.body if isinstance(node,(ast.FunctionDef,ast.ClassDef)) and node.name in names]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),ns)
    return ns


def test_tasks_owner_filter_position_and_cancel_without_inference_lock():
    n=backend(); assert 'tasks' in n, '缺少本人任务接口'
    n['jobs'].update(a=dict(owner='a',status='running',done=1,total=3,created=1),
                     b=dict(owner='b',status='queued',done=0,total=3,created=2),
                     c=dict(owner='a',status='queued',done=0,total=3,created=3))
    n['export_queue'].extend([('s','b'),('s','c')])
    with n['app'].test_request_context('/local/tasks'):
        g.shared_owner='a'
        values=n['tasks']().get_json()['tasks']
        assert [v['job'] for v in values]==['a','c']
        assert [v['position'] for v in values]==[0,2]
        assert 'owner' not in values[0]
    with n['app'].test_request_context('/local/cancel',method='POST',json={'job':'c'}):
        g.shared_owner='a'; result=n['cancel']().get_json()
        assert result['status']=='cancelled'
    with n['app'].test_request_context('/local/cancel',method='POST',json={'job':'a'}):
        g.shared_owner='a'; assert n['cancel']().get_json()['status']=='cancelling'
    with n['app'].test_request_context('/local/cancel',method='POST',json={'job':'b'}):
        g.shared_owner='a'
        with pytest.raises(ValueError):n['cancel']()
    with pytest.raises(n['ExportCancelled']):n['check_cancelled']('a')
    n['jobs']['a'].update(status='done',cancel_requested=False)
    with n['app'].test_request_context('/local/cancel',method='POST',json={'job':'a'}):
        g.shared_owner='a'; assert n['cancel']().get_json()['status']=='done'


def test_fifo_single_worker_skips_cancelled():
    n=backend(); assert 'enqueue_export' in n, '缺少单线程FIFO队列'
    started=[]; gate=threading.Event(); complete=threading.Event()
    def run(sid,jid):
        started.append(jid)
        if jid=='a':gate.wait(2)
        if jid=='c':complete.set()
    n['run_export']=run
    n['jobs'].update({j:dict(status='queued') for j in ['a','b','c']})
    n['enqueue_export']('s','a'); n['enqueue_export']('s','b'); n['enqueue_export']('s','c')
    with n['state_lock']:n['jobs']['b']['status']='cancelled'
    gate.set(); assert complete.wait(2)
    assert started==['a','c']


def test_relay_allows_tasks_and_cancel():
    from worker_relay import check_path
    check_path('GET','/local/tasks');check_path('POST','/local/cancel')


def test_cancel_does_not_wait_for_state_transaction():
    n=backend(); n['jobs']['a']=dict(owner='a',status='running',done=0,total=3)
    held=threading.Event(); release=threading.Event()
    def hold():
        with n['state_lock']:held.set();release.wait(2)
    t=threading.Thread(target=hold);t.start();assert held.wait(1)
    try:
        with n['app'].test_request_context('/local/cancel',method='POST',json={'job':'a'}):
            g.shared_owner='a';assert n['cancel']().get_json()['status']=='cancelling'
    finally:release.set();t.join()


def test_run_export_stops_at_frame_boundary_and_never_publishes(tmp_path):
    from contextlib import nullcontext
    n=backend()
    tree=ast.parse((Path(__file__).parents[1]/'local_server.py').read_text(encoding='utf-8-sig'))
    node=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='run_export')
    exec(compile(ast.Module(body=[node],type_ignores=[]),'local_server.py','exec'),n)
    n['SHARED']=False;n['OUT']=tmp_path;n['json']=json;n['lock']=threading.Lock()
    n['logging']=SimpleNamespace(exception=lambda *a:None)
    n['torch']=SimpleNamespace(inference_mode=nullcontext)
    s=dict(kind='video',prompts={'p':{'frame':0}},state={},dirty_frames=set())
    n['get_session']=lambda *a:s
    class Mask:
        def __getitem__(self,k):return self
        def cpu(self):return self
        def numpy(self):return self
        def __gt__(self,k):return self
    def propagate(*a,**kw):
        yield 0,[1],[Mask()]
        n['jobs']['j']['cancel_requested']=True
        yield 1,[1],[Mask()]
        raise AssertionError('取消后不应再推理下一帧')
    n['inference_api']=SimpleNamespace(autocast_context=nullcontext,predictor=SimpleNamespace(propagate_in_video=propagate))
    saved=[];n['save_frame']=lambda out,index,*a: saved.append(index) or {}
    n['frame_image']=lambda *a:None
    n['jobs']['j']=dict(status='running',owner=None,done=0,total=3)
    n['run_export']('s','j')
    assert saved==[0]
    assert n['jobs']['j']['status']=='cancelled'
    assert 'last_export' not in s
    assert not (tmp_path/'j'/'metadata.json').exists()


def test_encoding_cancel_kills_only_owned_process(tmp_path):
    import subprocess,sys,tempfile
    n=backend()
    tree=ast.parse((Path(__file__).parents[1]/'local_server.py').read_text(encoding='utf-8-sig'))
    nodes=[x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='encode_export']
    assert nodes, '缺少可取消的编码封装'
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'local_server.py','exec'),n)
    n.update(tempfile=tempfile,subprocess=subprocess)
    n['jobs']['j']=dict(status='running',cancel_requested=False)
    other=subprocess.Popen([sys.executable,'-c','import time;time.sleep(20)'])
    timer=threading.Timer(.2,lambda:n['jobs']['j'].update(cancel_requested=True));timer.start()
    began=time.monotonic()
    try:
        with pytest.raises(n['ExportCancelled']):
            n['encode_export']([sys.executable,'-c','import time;time.sleep(20)'],tmp_path/'unused',None,'j')
        assert time.monotonic()-began<3
        assert other.poll() is None
    finally:timer.cancel();other.kill();other.wait()


@pytest.mark.parametrize(('method','path','payload'), [('GET','/local/tasks',b''),('POST','/local/cancel',b'{"job":"a"}')])
def test_relay_control_requests_survive_low_reserved_space(tmp_path,monkeypatch,method,path,payload):
    import worker_relay
    from test_worker_relay import Reply
    worker=worker_relay.RelayWorker('http://127.0.0.1:1','key',tmp_path,min_free_bytes=32*1024**3)
    monkeypatch.setattr(worker_relay.shutil,'disk_usage',lambda p:SimpleNamespace(free=1024))
    visited=[]
    class Gateway:
        def request(self,method,path,body=None,headers=None):
            return Reply(payload if method=='GET' else b'{}')
    class Backend:
        def request(self,method,path,body=None,headers=None):
            visited.append((method,path,body.read()));return Reply(b'{"tasks":[]}')
    worker.gateway=Gateway();worker.backend=Backend()
    worker.execute(dict(id='1'*32,lease='2'*32,owner='a'*32,method=method,path=path,body_size=len(payload)))
    assert visited==[(method,path,payload)]
    assert list(tmp_path.iterdir())==[]


def test_shared_request_guard_allows_cancel_during_running_job():
    import hmac,re
    from isolation import valid_owner
    n=backend()
    tree=ast.parse((Path(__file__).parents[1]/'local_server.py').read_text(encoding='utf-8-sig'))
    node=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='local_origin_check')
    node.decorator_list=[]
    exec(compile(ast.Module(body=[node],type_ignores=[]),'local_server.py','exec'),n)
    n.update(hmac=hmac,re=re,valid_owner=valid_owner,SHARED_KEY='secret')
    n['jobs']['j']=dict(status='running',owner='a'*32)
    n['request']=SimpleNamespace(method='POST',path='/local/cancel',headers={'X-SAM2-Worker-Key':'secret','X-SAM2-Owner':'a'*32})
    class NoStateLock:
        def acquire(self):raise AssertionError('取消入口不能等待载入/推理状态事务')
    n['state_lock']=NoStateLock()
    assert n['local_origin_check']() is None


def test_partial_local_result_remains_private_after_restart(tmp_path):
    n=backend();n['SHARED']=False;n['OUT']=tmp_path
    import re
    n['re']=re
    jid='20261112-123456-1234abcd'
    folder=tmp_path/jid;folder.mkdir();(folder/'metadata.json').write_text('{}');(folder/'.incomplete').touch()
    n['send_from_directory']=lambda *a,**kw:'意外公开部分结果'
    n['request']=SimpleNamespace(args={})
    tree=ast.parse((Path(__file__).parents[1]/'local_server.py').read_text(encoding='utf-8-sig'))
    node=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='result_file');node.decorator_list=[]
    exec(compile(ast.Module(body=[node],type_ignores=[]),'local_server.py','exec'),n)
    with pytest.raises(ValueError):n['result_file'](jid,'metadata.json')


@pytest.mark.parametrize('cancel_before_commit',[False,True])
def test_export_publication_is_atomic_with_cancel(tmp_path,cancel_before_commit):
    from contextlib import nullcontext
    import zipfile,logging
    n=backend();n.update(SHARED=False,OUT=tmp_path,json=json,zipfile=zipfile,logging=logging,
                         lock=threading.Lock(),torch=SimpleNamespace(inference_mode=nullcontext))
    tree=ast.parse((Path(__file__).parents[1]/'local_server.py').read_text(encoding='utf-8-sig'))
    node=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='run_export')
    exec(compile(ast.Module(body=[node],type_ignores=[]),'local_server.py','exec'),n)
    s=dict(kind='image',name='input.png',prompts={'p':{'frame':0}},folder=tmp_path,masks={0:{}},
           fps=1,frames=1,width=2,height=2,start_sec=0,dirty_frames={0},last_export='older')
    n['get_session']=lambda *a:s
    n['Image']=SimpleNamespace(open=lambda *a:None);n['np']=SimpleNamespace(array=lambda a:a)
    n['inference_api']=SimpleNamespace(autocast_context=nullcontext,predictor=SimpleNamespace(parameters=lambda:iter([SimpleNamespace(device='cuda')])))
    def save(out,*a):
        (out/'object_001').mkdir();(out/'object_001'/'00000.png').write_bytes(b'mask')
        return {'1':4}
    n['save_frame']=save
    n['jobs']['j']=dict(owner=None,status='running',done=0,total=1)
    ready=threading.Event();release=threading.Event()
    class PublicationGate:
        def __enter__(self):ready.set();assert release.wait(2)
        def __exit__(self,*a):pass
    if cancel_before_commit:
        n['state_lock']=PublicationGate()
        thread=threading.Thread(target=n['run_export'],args=('s','j'));thread.start()
        assert ready.wait(2)
        with n['app'].test_request_context('/local/cancel',method='POST',json={'job':'j'}):
            assert n['cancel']().get_json()['status']=='cancelling'
        release.set();thread.join(2);assert not thread.is_alive()
        assert n['jobs']['j']['status']=='cancelled'
        assert s['last_export']=='older'
        assert (tmp_path/'j'/'.incomplete').exists()
    else:
        n['run_export']('s','j')
        assert n['jobs']['j']['status']=='done'
        assert s['last_export']=='j'
        assert not (tmp_path/'j'/'.incomplete').exists()
        with zipfile.ZipFile(tmp_path/'j'/'masks.zip') as archive:
            assert archive.read('object_001/00000.png')==b'mask'
            assert '.incomplete' not in archive.namelist()
