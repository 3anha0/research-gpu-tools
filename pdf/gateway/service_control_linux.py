"""内网入口后台启停；不依赖维护者电脑持续在线。"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from service_process_linux import stop_gateway


def main():
    import fcntl
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['start','stop','status'])
    args=parser.parse_args()
    root=Path(__file__).resolve().parent
    os.umask(0o077)
    with (root/'control.lock').open('a+') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        state=stop_gateway(str(root),dry_run=True)
        if args.action=='status':print(json.dumps(state));return
        if args.action=='stop':print(json.dumps(stop_gateway(str(root))));return
        if state['state']=='verified':print(json.dumps(state));return
        config=json.loads((root/'server_config.json').read_text(encoding='utf-8'))
        with (root/'service.log').open('ab') as output:
            proc=subprocess.Popen([sys.executable,'-u',str(root/'service.py'),'--config',str(root/'server_config.json')],
                cwd=str(root),stdin=subprocess.DEVNULL,stdout=output,stderr=output,start_new_session=True)
        temporary=root/'service.pid.tmp';temporary.write_text(str(proc.pid),encoding='ascii')
        os.replace(str(temporary),str(root/'service.pid'))
        for _ in range(300):
            if proc.poll() is not None:raise RuntimeError('入口启动失败，请查看独立service.log。')
            target=socket.socket();target.settimeout(.3)
            try:
                if target.connect_ex(('127.0.0.1',int(config.get('port',18740))))==0:
                    print(json.dumps(stop_gateway(str(root),dry_run=True)));return
            finally:target.close()
            time.sleep(.1)
        raise RuntimeError('入口端口未就绪。')


if __name__=='__main__':
    try:main()
    except Exception:
        import traceback
        with (Path(__file__).resolve().parent/'control.err.log').open('a',encoding='utf-8') as log:traceback.print_exc(file=log)
        print(json.dumps({'error':'PDF内网入口操作未完成，请检查本服务日志。'}));sys.exit(1)
