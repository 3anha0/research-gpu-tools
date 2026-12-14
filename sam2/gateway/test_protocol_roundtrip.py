"""真实localhost HTTP测试入口与worker的流式接口，不加载GPU。"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading

from test_gateway import gateway, obj, claim
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'worker' / 'sharing'))
from worker_relay import RelayWorker


def test_gateway_and_worker_agree_on_streaming_protocol(gateway,tmp_path):
    observed={}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            observed['owner']=self.headers.get('X-SAM2-Owner')
            observed['worker_key']=self.headers.get('X-SAM2-Worker-Key')
            observed['authorization']=self.headers.get('Authorization')
            observed['body']=self.rfile.read(int(self.headers['Content-Length']))
            payload=json.dumps({'session':'e'*32,'kind':'image','frames':1,'width':2,'height':2,'fps':1,'prompts':[]}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
    backend=HTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=backend.serve_forever,daemon=True);thread.start()
    relay=RelayWorker('http://127.0.0.1:'+str(gateway.server_address[1]),'worker-test-secret',tmp_path/'relay',
                      local_url='http://127.0.0.1:'+str(backend.server_address[1]),min_free_bytes=0)
    try:
        data=b'raw-multipart-body\x00\xff'
        result=gateway.request('POST','/local/load',data,headers={'Content-Type':'multipart/form-data; boundary=sample'})
        assert result[0]==202
        operation=obj(result)['operation']
        command=claim(gateway)
        relay.execute(command)
        finished=obj(gateway.request('GET','/shared/operations/'+operation))
        assert finished['state']=='done' and finished['response_json']['session']=='e'*32
        assert observed=={'owner':'a'*32,'worker_key':'worker-test-secret','authorization':None,'body':data}
        assert obj(gateway.request('GET','/shared/me'))['session']['session']=='e'*32
        assert gateway.request('GET','/shared/operations/'+operation,token='beta')[0] in (403,404)
    finally:
        backend.shutdown();backend.server_close();thread.join(3)
