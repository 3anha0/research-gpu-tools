"""独立分享模型进程：只监听回环，由主动轮询连接校园网入口。"""
import argparse
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
from worker_lock import single_worker_lock


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True)
    args=parser.parse_args()
    config_path=Path(args.config).resolve()
    cfg=json.loads(config_path.read_text(encoding='utf-8-sig'))
    root=config_path.parent.parent
    # Slurm 直接运行本脚本；操作系统在进程退出时自动释放唯一锁。
    with single_worker_lock(config_path.parent/'shared-worker.lock'):
        (config_path.parent/'shared-worker.pid').write_text(str(os.getpid()),encoding='ascii')
        os.environ.update(SAM2_SHARED='1',SAM2_SHARED_WORKER_KEY=cfg['worker_key'],
                          SAM2_SHARED_DATA_ROOT=str(root/'share-data'),PYTHONUTF8='1')
        sys.path.insert(0,str(root));sys.path.insert(0,str(config_path.parent))
        import local_server
        from waitress import serve
        from worker_relay import RelayWorker
        shared=local_server.shared_state
        shared.max_sessions=cfg.get('max_sessions',4)
        shared.max_objects=cfg.get('max_objects',8)
        shared.user_quota_bytes=cfg.get('user_quota_bytes',20*1024**3)
        shared.min_free_bytes=cfg.get('min_free_bytes',32*1024**3)
        # 仅回收独立分享目录里已失效的解码帧，不触碰个人版workspace或任何结果。
        for folder in local_server.DATA.iterdir():
            if folder.is_dir() and __import__('re').fullmatch('[a-f0-9]{32}',folder.name):local_server.discard_frames(folder)
        threading.Thread(target=serve,kwargs=dict(app=local_server.app,host='127.0.0.1',port=7264,threads=16,
            max_request_body_size=8*1024**3+1024**2),daemon=True).start()
        relay=RelayWorker(cfg['gateway'],cfg['worker_key'],root/'share-data'/'spool',min_free_bytes=shared.min_free_bytes)
        relay.external_budget=shared.external_space
        for _ in range(60):
            try:health=relay.health();break
            except Exception:time.sleep(.5)
        else:raise RuntimeError('分享GPU回环服务未就绪。')
        if health['model']!='sam2.1_hiera_large' or not health['device'].startswith('cuda:'):raise RuntimeError('分享模型或CUDA设备不匹配。')
        logging.info('SAM2分享GPU已就绪；仅通过计算节点身份主动连接入口。')
        relay.run(cfg.get('relay_threads',8))


if __name__=='__main__':main()
