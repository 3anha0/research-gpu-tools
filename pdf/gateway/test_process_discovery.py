"""验证重建 PID 记录时只检查本用户的服务候选进程。"""
import os
from pathlib import Path

import pytest

from service_process_linux import discover_gateway


def test_unrelated_unreadable_cwd_does_not_block_start(tmp_path, monkeypatch):
    root, proc = tmp_path / "gateway", tmp_path / "proc"
    root.mkdir()
    unrelated = proc / "123"
    unrelated.mkdir(parents=True)
    (unrelated / "cmdline").write_bytes(b"system-daemon\0")
    original = Path.resolve

    def resolve(path, *args, **kwargs):
        if path == unrelated / "cwd":
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(os, "getuid", lambda: unrelated.stat().st_uid, raising=False)
    assert discover_gateway(root, proc) is None
    (unrelated / "cmdline").write_bytes(b"python3\0-u\0service.py\0--config\0server_config.json\0")
    with pytest.raises(RuntimeError, match="无法核验"):
        discover_gateway(root, proc)
