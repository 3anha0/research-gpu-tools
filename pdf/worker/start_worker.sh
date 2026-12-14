#!/usr/bin/env bash
# 在已有 Slurm 单卡分配中启动；不在登录节点进行模型推理。
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
: "${SLURM_JOB_ID:?PDF worker 必须通过 Slurm 启动}"
: "${CUDA_VISIBLE_DEVICES:?缺少 Slurm GPU 设备分配}"
export PYTHONUTF8=1
export PYTHONUNBUFFERED=1
export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-8}"
export MKL_NUM_THREADS="$OMP_NUM_THREADS"
export MINERU_HOME="$PWD/state"
export MINERU_MODEL_SOURCE=local
export MINERU_MODEL_SMALL_BACKEND=onnx
export MINERU_MODEL_VLM_ENGINE=llama-cpp
export MINERU_LLAMA_CPP_BACKEND=vulkan
# 本集群单卡作业仅枚举一张 NVIDIA 卡；保持独立的 Vulkan 设备编号可覆盖。
export GGML_VK_VISIBLE_DEVICES="${GGML_VK_VISIBLE_DEVICES:-0}"
# 允许管理员按集群实际 Vulkan ICD 布局覆盖。
if [[ -z "${VK_DRIVER_FILES:-}" && -f /usr/share/vulkan/icd.d/nvidia_icd.json ]]; then
    export VK_DRIVER_FILES=/usr/share/vulkan/icd.d/nvidia_icd.json
fi
export HF_HUB_OFFLINE=1
export HF_HUB_DISABLE_TELEMETRY=1
export MODELSCOPE_OFFLINE=1
exec .venv/bin/python gpu_worker.py --config worker_config.json
