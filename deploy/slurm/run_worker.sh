#!/usr/bin/env bash
# Slurm 给每个服务分配一个作业。转发失败时不向本机已有的监听进程发送任何业务数据。
set -euo pipefail
umask 077
: "${SLURM_JOB_ID:?请通过 Slurm 运行}"
case "${1:-}" in
    sam2) port=18741 ;;
    pdf) port=18740 ;;
    *) echo "用法：run_worker.sh sam2|pdf 命令 [参数...]" >&2; exit 2 ;;
esac
service="$1"
shift
[[ "$#" -gt 0 ]] || exit 2
here="$(cd -- "$(dirname -- "$0")" && pwd)"
cd "$here/../../$service/worker"
socket_dir="$(mktemp -d /tmp/research-gpu.XXXXXXXX)"
control="$socket_dir/ssh"
tunnel_pid=''
worker_pid=''
cleanup() {
    if [[ -n "$worker_pid" ]]; then kill -TERM "$worker_pid" 2>/dev/null || true; fi
    if [[ -n "$tunnel_pid" ]]; then kill -TERM "$tunnel_pid" 2>/dev/null || true; fi
    wait 2>/dev/null || true
    rm -f -- "$control"
    rmdir -- "$socket_dir"
}
trap cleanup EXIT
trap 'exit 143' TERM INT
bash "$here/gateway_tunnel.sh" "$control" &
tunnel_pid=$!
deadline=$((SECONDS + 20))
until ssh -S "$control" -O check service-gateway >/dev/null 2>&1; do
    if ! kill -0 "$tunnel_pid" 2>/dev/null || (( SECONDS >= deadline )); then
        echo "无法建立 SSH 主连接，请核对 service-gateway、主机密钥和网络。" >&2
        exit 1
    fi
    sleep 0.2
done
# 必须由本次作业的 SSH 主连接确认已绑定回环端口。
ssh -S "$control" -O forward -L "127.0.0.1:$port:127.0.0.1:$port" service-gateway
"$@" &
worker_pid=$!
wait -n "$worker_pid" "$tunnel_pid"
