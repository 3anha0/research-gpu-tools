#!/usr/bin/env bash
# 前台 SSH 主连接只允许使用已核验的主机身份和已配置的密钥。
set -euo pipefail
umask 077
: "${SLURM_JOB_ID:?请通过 Slurm 运行}"
: "${1:?缺少本次作业的 SSH 控制套接字路径}"
exec ssh -M -S "$1" -N -T \
    -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no \
    -o ForwardAgent=no -o ForwardX11=no -o ControlPersist=no \
    -o ExitOnForwardFailure=yes -o ConnectTimeout=10 \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=3 service-gateway
