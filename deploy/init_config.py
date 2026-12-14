#!/usr/bin/env python3
"""为一个服务创建配对的网关和 worker 私有配置。只在网关端运行一次。"""
import argparse
import json
import os
from pathlib import Path
import secrets


def initialize(root, service, worker_root=None):
    root = Path(root).resolve()
    if service not in ("sam2", "pdf"):
        raise ValueError("请选择 sam2 或 pdf")
    worker_root = root if worker_root is None else Path(worker_root).expanduser()
    if not worker_root.is_absolute():
        raise ValueError("--worker-root 需要计算节点上的绝对路径")
    base = root / service
    gateway = base / "gateway" / "server_config.json"
    worker = base / "worker"
    key = secrets.token_urlsafe(32)
    host = "127.0.0.1"
    port = 18741 if service == "sam2" else 18740
    common = dict(host=host, port=port, worker_key=key)
    endpoint = f"http://{host}:{port}"
    if service == "sam2":
        workbench = worker / "workbench.html"
        if not workbench.is_file():
            raise FileNotFoundError(workbench)
        common.update(data_root=str(gateway.parent / "data"),
                      workbench_path=str(workbench), users={})
        target = worker / "sharing" / "share_worker_config.json"
        settings = dict(gateway=endpoint, worker_key=key, max_sessions=4, max_objects=8)
    else:
        common.update(storage=str(gateway.parent / "data"), client_key=secrets.token_urlsafe(32))
        target = worker / "worker_config.json"
        settings = dict(address=endpoint, worker_key=key,
                        parser_root=str(worker_root / "pdf" / "worker"))
    for file in (gateway, target):
        if not file.parent.is_dir():
            raise FileNotFoundError(file.parent)
        if file.exists() or file.is_symlink():
            raise FileExistsError(file)
    created = []
    try:
        for path, data in ((gateway, common), (target, settings)):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created.append(path)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return gateway, target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=["sam2", "pdf"])
    parser.add_argument("--worker-root", type=Path, help="计算节点上的仓库根目录，默认与网关同路径")
    args = parser.parse_args()
    try:
        paths = initialize(Path(__file__).resolve().parents[1], args.service, args.worker_root)
    except FileExistsError as error:
        parser.exit(1, f"已存在配置，未覆盖。请先核对现有配置 {error}\n")
    except (ValueError, OSError) as error:
        parser.exit(1, f"配置创建失败 {error}\n")
    for path in paths:
        print(f"已创建 {path}")
    print("分机部署只需将第二份配置安全复制到计算集群的同一相对路径。")


if __name__ == "__main__":
    main()
