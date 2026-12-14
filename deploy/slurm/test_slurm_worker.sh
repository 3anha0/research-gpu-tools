#!/usr/bin/env bash
# 本地回归。所有 ssh 命令均由临时探针接管，不访问服务器。
set -euo pipefail
here="$(cd -- "$(dirname -- "$0")" && pwd)"
[[ -f "$here/run_worker.sh" && -f "$here/gateway_tunnel.sh" ]] || {
    echo "缺少可迁移的 worker 启动器" >&2
    exit 1
}
sandbox="$(mktemp -d)"
trap 'rm -f -- "$sandbox/bin/ssh" "$sandbox/commands" "$sandbox/closed" "$sandbox/started" "$sandbox/deploy/slurm/"*.sh "$sandbox/trigger"; rmdir -- "$sandbox/bin" "$sandbox/sam2/worker" "$sandbox/sam2" "$sandbox/deploy/slurm" "$sandbox/deploy" "$sandbox"' EXIT
mkdir -p "$sandbox/bin" "$sandbox/sam2/worker" "$sandbox/deploy/slurm"
cp "$here/run_worker.sh" "$here/gateway_tunnel.sh" "$sandbox/deploy/slurm/"
cat > "$sandbox/bin/ssh" <<'SH'
#!/usr/bin/env bash
set -eu
echo "$*" >> "$TEST_ROOT/commands"
case " $* " in
    *" -O check "*) test -e "$TEST_ROOT/trigger" ;;
    *" -O forward "*) test "$DENY_FORWARD" = 0 ;;
    *)
        trap 'echo yes > "$TEST_ROOT/closed"; exit 0' TERM
        touch "$TEST_ROOT/trigger"
        while :; do sleep 0.1; done ;;
esac
SH
chmod +x "$sandbox/bin/ssh"
export PATH="$sandbox/bin:$PATH" TEST_ROOT="$sandbox" SLURM_JOB_ID=11
[[ "$(command -v ssh)" == "$sandbox/bin/ssh" ]]
cd "$sandbox"
worker='[[ "$PWD" == "$TEST_ROOT/sam2/worker" ]] && touch "$TEST_ROOT/started"'
if DENY_FORWARD=1 bash deploy/slurm/run_worker.sh sam2 bash -c "$worker"; then
    echo "绑定端口失败时不应执行 worker" >&2
    exit 1
fi
[[ -e closed && ! -e started ]]
rm -f -- trigger closed
DENY_FORWARD=0 bash deploy/slurm/run_worker.sh sam2 bash -c "$worker"
[[ -e closed && -e started ]]
grep -q -- '-L 127.0.0.1:18741:127.0.0.1:18741 service-gateway' commands
echo "本机模拟的转发拒绝、工作目录和进程清理通过。"
