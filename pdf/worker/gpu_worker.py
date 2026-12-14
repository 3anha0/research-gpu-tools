"""单GPU worker主动领取网关任务，不开放GPU主机入站端口。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import zipfile
from network import Api


def terminate_process_tree(proc, grace_seconds=10):
    """只终止本 worker 创建的解析进程组。"""
    if os.name == 'nt':
        if proc.poll() is not None:
            return
        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True)
        proc.wait(timeout=15)
        return
    # proc.pid 是创建解析子进程时 start_new_session=True 产生的 PGID。
    # 组长先退出时，其后代仍保留这个组号，不能据组长状态跳过清理。
    pgid = proc.pid
    def group_exists():
        proc.poll()  # 及时回收组长，避免它自己的僵尸状态延长等待。
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        proc.wait(timeout=5)
        return
    deadline = time.monotonic() + grace_seconds
    while group_exists() and time.monotonic() < deadline:
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    if group_exists():
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait(timeout=5)


def runtime_key(digest):
    config = {'sha256': digest, 'mineru_version': '4.2.3', 'tier': 'standard',
              'small_backend': 'onnx', 'vlm_engine': 'llama-cpp', 'wrapper_version': 1}
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:24]


def cached(jobdir, digest):
    try:
        if hashlib.sha256((jobdir / 'source.pdf').read_bytes()).hexdigest() != digest:
            return False
        if json.loads((jobdir / 'metrics.json').read_text())['exit_code'] != 0:
            return False
        with zipfile.ZipFile(jobdir / 'result.zip') as archive:
            return (archive.testzip() is None and
                    {'markdown.md', 'middle_json.json', 'structured_content.json'}.issubset(archive.namelist()))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return False


def process(api, job, root):
    job_id, digest, lease = job['id'], job['sha256'], job['lease']
    headers = {'X-Job-Lease': lease}
    key = runtime_key(digest)
    jobdir = root / 'jobs' / key
    jobdir.mkdir(parents=True, exist_ok=True)
    hit = cached(jobdir, digest)
    if not hit:
        data = api.request('/worker/jobs/'+job_id+'/source', binary=True, headers=headers)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('上传文件校验失败，请重新提交')
        (jobdir / 'source.pdf').write_bytes(data)
        from pypdf import PdfReader
        reader = PdfReader(jobdir / 'source.pdf')
        if reader.is_encrypted:
            raise ValueError('此PDF已加密，请先另存为未加密文件')
        if len(reader.pages) > 500:
            raise ValueError('此PDF超过500页，请拆分后提交')
        log_path = jobdir / 'worker.log'
        with log_path.open('w', encoding='utf-8') as log:
            command = [sys.executable, str(root / 'run_remote.py'), key, '--tier', 'standard']
            kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
            proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, **kwargs)
            began, last_heartbeat = time.time(), 0
            try:
                while proc.poll() is None:
                    if time.time()-began > 7200:
                        raise ValueError('解析超过两小时，请拆分PDF后重试')
                    if time.time()-last_heartbeat > 10:
                        try:
                            api.request('/worker/jobs/'+job_id+'/heartbeat', data={'message': '正在解析，共{}页'.format(len(reader.pages))}, headers=headers, timeout=10)
                        except RuntimeError:
                            pass
                        last_heartbeat = time.time()
                    time.sleep(1)
            finally:
                terminate_process_tree(proc)
        if proc.returncode or not cached(jobdir, digest):
            raise ValueError('该PDF未能完成解析，请确认文件可正常打开且未加密；维护者可查看服务日志')
    api.request('/worker/jobs/'+job_id+'/heartbeat', data={'message': '正在保存解析结果'}, headers=headers)
    api.request('/worker/jobs/'+job_id+'/result', data=(jobdir / 'result.zip').read_bytes(),
                headers=dict(headers, **{'X-Cache-Hit': '1' if hit else '0'}))
    print('{} completed cache={}'.format(job_id, hit), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
    root = Path(config['parser_root'])
    lock_file = (root / 'desktop-worker.lock').open('a+b')
    lock_file.seek(0)
    lock_file.write(b'1')
    lock_file.flush()
    lock_file.seek(0)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print('已有GPU worker运行，退出重复实例', flush=True)
        return
    api = Api(config['address'], config['worker_key'])
    def stop_worker(signum, frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, stop_worker)
    print('PDF worker started', flush=True)
    while True:
        job = None
        try:
            job = api.request('/worker/claim', data={}, timeout=15)['job']
            if job:
                process(api, job, root)
        except Exception as error:
            print('{} {}'.format(time.strftime('%Y-%m-%d %H:%M:%S'), type(error).__name__), flush=True)
            if job:
                try:
                    message = str(error) if isinstance(error, ValueError) else '计算节点暂时无法处理此文件，请稍后重试'
                    api.request('/worker/jobs/'+job['id']+'/fail', data={'error': message}, headers={'X-Job-Lease': job['lease']})
                except Exception:
                    pass
            time.sleep(5)
        time.sleep(2)


if __name__ == '__main__':
    main()
