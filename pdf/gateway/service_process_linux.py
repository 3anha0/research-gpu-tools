"""PDF入口进程精确核验；仅用于本应用独立目录。"""

import json
import os
from pathlib import Path
import re
import signal
import time

def gateway_command_matches(argv, root):
    if not argv or not re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', Path(argv[0]).name):
        return False
    args = argv[1:]
    if args and args[0] == '-u':
        args = args[1:]
    return (len(args) == 3 and (root/args[0]).resolve() == root/'service.py'
            and args[1] == '--config' and (root/args[2]).resolve() == root/'server_config.json')

def discover_gateway(root, proc_root):
    candidates = []
    for process in Path(proc_root).iterdir():
        if not process.name.isdigit():
            continue
        try:
            # 先排除其他账号和无关命令。部分系统进程即使同 UID 也禁止访问 cwd。
            if process.stat().st_uid != os.getuid():
                continue
            argv = (process/'cmdline').read_bytes().decode(errors='surrogateescape').rstrip('\0').split('\0')
            if gateway_command_matches(argv, root) and (process/'cwd').resolve(strict=True) == root:
                candidates.append(int(process.name))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            raise RuntimeError('入口进程无法核验，不能确定是否停止')
    if len(candidates) > 1:
        raise RuntimeError('发现多个未登记入口，无法唯一核验服务')
    return candidates[0] if candidates else None

def stop_gateway(root, proc_root='/proc', dry_run=False):
    root = Path(root).resolve()
    pid_path = root / 'service.pid'
    if not pid_path.is_file():
        pid = discover_gateway(root, proc_root)
        if pid is None:
            return {'state': 'already_stopped'}
    else:
        text = pid_path.read_text().strip()
        if not text.isdigit() or int(text) <= 0:
            raise RuntimeError('入口 PID 无效')
        pid = int(text)
    process = Path(proc_root) / str(pid)
    if not process.exists():
        return {'state': 'already_stopped'}
    if (process / 'cwd').resolve() != root:
        raise RuntimeError('入口 PID 工作目录不匹配，拒绝停止')
    argv = (process / 'cmdline').read_bytes().decode().rstrip('\0').split('\0')
    if not argv or not re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', Path(argv[0]).name):
        raise RuntimeError('入口 PID 解释器不匹配，拒绝停止')
    args = argv[1:]
    if args and args[0] == '-u':
        args = args[1:]
    if (len(args) != 3 or (root / args[0]).resolve() != root / 'service.py'
            or args[1] != '--config' or (root / args[2]).resolve() != root / 'server_config.json'):
        raise RuntimeError('入口 PID 启动参数不匹配，拒绝停止')
    identity = (process / 'stat').read_text().rsplit(')', 1)[1].split()[19]
    if dry_run:
        return {'state': 'verified', 'pid': pid}
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            fields = (process / 'stat').read_text().rsplit(')', 1)[1].split()
        except FileNotFoundError:
            return {'state': 'stopped'}
        if fields[19] != identity or fields[0] == 'Z':
            return {'state': 'stopped'}
        time.sleep(.1)
    raise RuntimeError('入口收到停止信号后仍未退出')
