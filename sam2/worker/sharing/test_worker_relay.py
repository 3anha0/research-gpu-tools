"""在内存传输边界验证GPU转发；不加载CUDA或联系真实入口。"""
from io import BytesIO
import importlib
import json
from pathlib import Path

import pytest


class Reply:
    def __init__(self,body=b'',status=200):self.body=BytesIO(body);self.status=status;self.headers={'Content-Type':'application/json'}
    def read(self,size=-1):return self.body.read(size)
    def __enter__(self):return self
    def __exit__(self,*args):self.body.close()


def relay(tmp_path):
    assert (Path(__file__).parent/'worker_relay.py').is_file(), '尚未实现GPU主动连接转发'
    return importlib.import_module('worker_relay').RelayWorker('http://127.0.0.1:1','worker-secret',tmp_path,min_free_bytes=0)


def test_relay_preserves_owner_and_streams_body_and_response(tmp_path):
    worker=relay(tmp_path)
    command={'id':'1'*32,'lease':'2'*32,'owner':'a'*32,'method':'POST','path':'/local/prompt',
             'headers':{'Content-Type':'application/json','Authorization':'Bearer attacker'},'body_size':17}
    original=b'{"object":123456}'
    assert len(original)==17
    transferred={}
    class Gateway:
        def request(self,method,path,body=None,headers=None):
            if method=='GET':return Reply(original)
            assert headers['X-Lease']=='2'*32
            transferred['response']=body.read();return Reply(b'{"ok":true}')
    class Backend:
        def request(self,method,path,body=None,headers=None):
            assert headers['X-SAM2-Owner']=='a'*32 and headers['X-SAM2-Worker-Key']=='worker-secret'
            assert 'Authorization' not in headers
            transferred['input']=body.read();return Reply(b'{"areas":{"1":5}}')
    worker.gateway=Gateway();worker.backend=Backend()
    worker.execute(command)
    assert transferred['input']==original
    assert json.loads(transferred['response'])=={'areas':{'1':5}}
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('path',['http://evil.test/local/prompt','/local/import','/graphql',
    '/local/results/../../secret','//evil.test/x','/local/session/'+'1'*32+'?url=http://evil.test'])
def test_relay_rejects_arbitrary_paths_before_network(tmp_path,path):
    worker=relay(tmp_path)
    class NoNetwork:
        def request(self,*a,**kw):raise AssertionError('不应访问网络')
    worker.gateway=worker.backend=NoNetwork()
    command={'id':'1'*32,'lease':'2'*32,'owner':'a'*32,'method':'POST','path':path,'headers':{},'body_size':0}
    with pytest.raises(ValueError):worker.execute(command)
