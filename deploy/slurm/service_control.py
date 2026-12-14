#!/usr/bin/env python3
"""在 Linux 登录节点提交和管理两个独立的 Slurm 推理作业。"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def classify_job(record, script, user, job_id):
    keys = re.findall(r"(?:^|\s)(JobId|UserId|JobState|Command)=(.*?)(?=\s+[\w:/.-]+=|$)", record)
    fields = dict(keys)
    if (len(keys) != 4 or fields.get("JobId") != job_id
            or fields.get("UserId", "").split("(")[0] != user
            or fields.get("Command") != str(script) or not fields.get("JobState")):
        raise ValueError("Slurm 作业身份不匹配，拒绝操作。")
    return fields["JobState"]


def run(*args):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE).stdout.strip()


def control(repo, service, action, user, scheduler=run):
    """调用方持有服务独占锁。状态只跟踪本目录提交的作业。"""
    directory = repo / "deploy/slurm"
    script = directory / (service + ".sbatch")
    state_file = directory / ".slurm-state" / service / "slurm-job.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    job_id = str(state.get("job_id", "")) if isinstance(state, dict) else ""
    if state_file.exists() and not re.fullmatch(r"[1-9][0-9]*", job_id):
        raise ValueError("Slurm 作业记录损坏，拒绝操作。")
    status = "stopped"
    # 只有查询成功，才能将已离开队列的历史编号视为结束。
    queue = scheduler("squeue", "-h", "-u", user, "-o", "%i")
    active = job_id and job_id in queue.split()
    if active:
        record = scheduler("scontrol", "show", "job", "-o", job_id)
        status = classify_job(record, script, user, job_id)
    if action == "start" and not active:
        if not script.is_file():
            raise FileNotFoundError(script)
        result = scheduler("sbatch", "--parsable", "--chdir=" + str(repo),
                           "--output=" + str(state_file.parent / "slurm-%j.log"), str(script))
        job_id = result.split(";")[0]
        if not re.fullmatch(r"[1-9][0-9]*", job_id):
            raise ValueError("调度器没有返回有效作业编号，请先核对本人队列。")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=state_file.parent,
                                         delete=False) as stream:
            json.dump({"job_id": job_id}, stream)
        Path(stream.name).replace(state_file)
        status = "submitted"
    elif action == "stop" and active:
        scheduler("scancel", "--user=" + user, job_id)
        status = "stopping"
    return {"service": service, "job_id": job_id or None, "state": status}


def main():
    import fcntl
    import pwd

    parser = argparse.ArgumentParser(description="管理 SAM2 和 PDF 的 Slurm 推理服务")
    parser.add_argument("service", choices=["sam2", "pdf"])
    parser.add_argument("action", choices=["start", "stop", "status"])
    args = parser.parse_args()
    directory = Path(__file__).resolve().parent
    os.umask(0o077)
    state = directory / ".slurm-state" / args.service
    state.mkdir(parents=True, exist_ok=True)
    with (state / "control.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        result = control(directory.parent.parent, args.service, args.action,
                         pwd.getpwuid(os.getuid()).pw_name)
        print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
