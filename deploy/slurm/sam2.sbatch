#!/bin/bash
#SBATCH --job-name=sam2-service
#SBATCH --partition=gpu
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --time=08:00:00

set -euo pipefail
umask 077
: "${SLURM_JOB_ID:?必须通过 Slurm 提交}"
export PYTHONUNBUFFERED=1
export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-8}"
export MKL_NUM_THREADS="$OMP_NUM_THREADS"
# service_control.py 将工作目录设为仓库根目录，Slurm 负责 GPU 分配。
exec bash deploy/slurm/run_worker.sh sam2 .venv/bin/python -u sharing/shared_worker.py --config sharing/share_worker_config.json
