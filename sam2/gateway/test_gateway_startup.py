"""入口启动不应依赖服务器反向DNS可用。"""
import socket


def test_startup_does_not_wait_for_reverse_dns(tmp_path,monkeypatch):
    import gateway
    monkeypatch.setattr(socket,'getfqdn',lambda *args:(_ for _ in ()).throw(RuntimeError('反向DNS不可用')))
    config={'host':'127.0.0.1','port':0,'data_root':str(tmp_path/'data'),'users':{},'worker_key':'test',
            'min_free_bytes':0,'workbench_path':str(tmp_path/'workbench.html')}
    server=gateway.make_server(config)
    try:assert server.server_address[1]>0
    finally:server.server_close()
