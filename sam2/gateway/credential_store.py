"""SAM 凭据写入的进程锁与私密备份；调用者持锁后再读、改、写。"""
from contextlib import contextmanager
import os
from pathlib import Path
import uuid


@contextmanager
def credential_lock(config_path):
    import fcntl
    path = Path(str(config_path) + '.lock')
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, 'a') as handle:
        os.chmod(str(path), 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def save_private_json(path, value):
    from gateway import atomic_json
    path = Path(path)
    if path.exists():
        backup = path.parent / (path.name + '.backup.' + uuid.uuid4().hex)
        descriptor = os.open(str(backup), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(path.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
    atomic_json(str(path), value)
