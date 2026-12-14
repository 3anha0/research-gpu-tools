"""SAM2嵌入连接组件的JSON管道入口；无密码参数或普通stdout日志。"""
import argparse
import json
import logging
import os
import queue
import sys
import threading
import time

from service_connection import ServiceConnection, ServiceConnectionError


def parse_login(raw):
    if not raw or len(raw)>32768:
        raise ValueError()
    value=json.loads(raw.decode('utf-8'))
    required={'version','host','port','username','password','client_id'}
    if (not isinstance(value,dict) or not required<=set(value)
            or set(value)-required-{'label'} or type(value.get('version')) is not int
            or value['version']!=1):
        raise ValueError()
    return value


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--service',choices=['sam2','pdf'],required=True)
    args=parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8',errors='strict',newline='\n')
    logger=logging.getLogger('paramiko')
    logger.addHandler(logging.NullHandler())
    logger.propagate=False
    output_lock=threading.Lock()
    stopping=threading.Event()
    finished=threading.Event()
    ready=threading.Event()
    exit_status=[0]
    incoming=queue.Queue(maxsize=8)

    def read_input():
        # os.read 不持有 BufferedReader 的锁；主进程退出时不被守护读线程卡住。
        pending=bytearray()
        try:
            while not stopping.is_set():
                block=os.read(sys.stdin.fileno(),4096)
                if not block:break
                pending.extend(block)
                if len(pending)>32768:
                    incoming.put(b'!invalid');return
                while b'\n' in pending:
                    raw,_,tail=pending.partition(b'\n')
                    pending=bytearray(tail)
                    incoming.put(bytes(raw))
        except OSError:
            pass
        finally:
            if pending:incoming.put(bytes(pending))
            incoming.put(None)

    def emit(kind,**value):
        with output_lock:
            if stopping.is_set():return
            try:
                sys.stdout.write(json.dumps(dict(version=1,type=kind,**value),ensure_ascii=False,separators=(',',':'))+'\n')
                sys.stdout.flush()
            except (BrokenPipeError,OSError):
                stopping.set()

    try:
        reader=threading.Thread(target=read_input,daemon=True)
        reader.start()
        request=parse_login(incoming.get())
        connection=ServiceConnection(request['host'],request['port'],request['username'],
            request.pop('password'),request['client_id'],label=request.get('label',''))
    except Exception:
        emit('error',message='连接请求格式无效，请重新启动软件。')
        return 1

    def connect():
        try:
            result=connection.connect(args.service)
            if not stopping.is_set():
                emit('ready',service=args.service,**result)
                ready.set()
        except ServiceConnectionError as error:
            if not stopping.is_set():
                emit('error',message=error.public_message)
                exit_status[0]=1
        except Exception:
            if not stopping.is_set():
                emit('error',message='连接组件暂时无法建立通道，请重新登录。')
                exit_status[0]=1
        finally:
            finished.set()

    connector=threading.Thread(target=connect,daemon=True)
    connector.start()
    try:
        while not stopping.is_set():
            try:
                raw=incoming.get(timeout=.05)
            except queue.Empty:
                raw=False
            if raw is None:break
            if raw is not False:
                try:
                    if len(raw)>4096 or json.loads(raw.decode('utf-8'))!={'type':'stop'}:
                        raise ValueError()
                except Exception:
                    emit('error',message='连接控制指令无效，请重新登录。')
                    exit_status[0]=1
                break
            if finished.is_set() and not ready.is_set():break
            if ready.is_set() and not connection.is_connected:
                emit('disconnect',message='与服务器的连接已断开，请重新登录。')
                exit_status[0]=1
                break
    finally:
        stopping.set()
        connection.close()
        connector.join(timeout=.5)
    return exit_status[0]


if __name__=='__main__':
    raise SystemExit(main())
