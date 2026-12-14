"""远端单次解析：记录日志与显存采样，退出后释放模型。"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('job')
    parser.add_argument('--tier', choices=['basic', 'standard'], default='standard')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    job = root / 'jobs' / args.job
    if len(args.job) != 24 or any(c not in '0123456789abcdef' for c in args.job):
        raise ValueError('Invalid job key')
    if os.name != 'nt' and not os.environ.get('SLURM_JOB_ID'):
        raise RuntimeError('Linux 推理必须在 Slurm 分配内运行')
    env = os.environ.copy()
    env.update(PYTHONUTF8='1', MINERU_HOME=str(root / 'state'),
               MINERU_MODEL_SOURCE='local', MINERU_MODEL_SMALL_BACKEND='onnx',
               MINERU_MODEL_VLM_ENGINE='llama-cpp',
               MINERU_LLAMA_CPP_BACKEND='vulkan', OMP_NUM_THREADS='8', MKL_NUM_THREADS='8',
               HF_HUB_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
               MODELSCOPE_OFFLINE='1')
    executable = root / ('.venv/Scripts/mineru-kit.exe' if os.name == 'nt' else '.venv/bin/mineru-kit')
    command = [str(executable), 'parse',
               str(job / 'source.pdf'), '-o', str(job / 'result.zip'),
               '--format', 'zip', '--tier', args.tier]
    started = time.time()
    samples = []
    with (job / 'parse.log').open('w', encoding='utf-8') as log:
        proc = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        while True:
            try:
                result = subprocess.run(
                    ['nvidia-smi', '--query-gpu=index,memory.used,utilization.gpu',
                     '--format=csv,noheader,nounits'], capture_output=True, text=True,
                    timeout=8, check=True)
                samples.append({'seconds': round(time.time()-started, 2),
                                'gpus': result.stdout.strip().splitlines()})
            except (OSError, subprocess.SubprocessError):
                pass
            code = proc.poll()
            if code is not None:
                break
            time.sleep(1)
    metrics = {'tier': args.tier, 'elapsed_seconds': round(time.time()-started, 3),
               'exit_code': code, 'gpu_samples': samples,
               'result_bytes': (job / 'result.zip').stat().st_size
               if (job / 'result.zip').exists() else 0}
    (job / 'metrics.json').write_text(json.dumps(metrics, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in metrics.items() if k != 'gpu_samples'}), flush=True)
    return code


if __name__ == '__main__':
    sys.exit(main())
