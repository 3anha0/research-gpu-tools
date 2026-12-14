# 用 Slurm 运行推理服务

适合网关和计算节点分开的 Linux 集群。网关常驻，SAM2 和 PDF 各提交一份 GPU 作业，计算节点经 SSH 主动访问网关。管理机只负责提交、查询和停止作业。每套服务可以单独部署。

## 准备两端

1. 在网关机和集群共享家目录分别放置源码，建议仓库目录为 `~/research-gpu-tools`。登录节点和计算节点需在同一路径看到集群副本，且能使用文件锁。控制器按自身位置定位仓库。需要 Linux、Python 3.9+、Bash 5.1+、OpenSSH 和 Slurm 命令行工具。
2. 按 [SAM2 说明](../../sam2/README.md) 或 [PDF 说明](../../pdf/README.md) 配好模型和独立的 worker 虚拟环境。集群侧的解释器应位于 `sam2/worker/.venv/bin/python` 或 `pdf/worker/.venv/bin/python`。
3. 在网关机仓库根目录生成所需服务的配对配置。将下方示例目录替换为计算节点看到的仓库绝对路径。两端路径相同时可以省略 `--worker-root`。已有配置时跳过生成步骤。

```bash
python3 deploy/init_config.py sam2 --worker-root /srv/research-gpu-tools
python3 deploy/init_config.py pdf --worker-root /srv/research-gpu-tools
```

4. 只将所需的 worker 配置安全复制到集群副本的同一相对路径，权限设为仅所有者可读写。SAM2 使用 `sam2/worker/sharing/share_worker_config.json`，PDF 使用 `pdf/worker/worker_config.json`。网关配置、客户端登记、管理凭据均留在网关。按对应服务说明启动网关。
5. 在计算节点可读的个人 SSH 配置中设置 `service-gateway` 别名，指向网关的真实 SSH 入口。使用已获授权的专用身份，把服务器主机密钥通过可信渠道核对后加入 `known_hosts`。作业使用批处理模式，不弹出认证提示。若启用 PDF 桌面维护功能，另在维护机配置 `service-cluster` 指向集群登录节点，以及 `service-gateway` 指向网关。

```sshconfig
Host service-gateway
    HostName ssh.example.org
    User researcher
    IdentityFile ~/.ssh/service_gateway_ed25519
    IdentitiesOnly yes
    StrictHostKeyChecking yes
```

该别名不要附带其他端口映射或后台运行设置。计算节点和网关必须允许上述连接及 SSH 本地转发。提交后，作业通过仅限当前用户访问的临时控制套接字申请回环转发，SAM2 使用 18741，PDF 使用 18740。若对应本地端口已被占用，作业会退出。端口绑定成功不代表服务已就绪，仍需查看网关的 worker 状态。

## 提交与停止

先检查 `sam2.sbatch` 和 `pdf.sbatch`。示例均申请 `gpu` 分区、1 张 GPU、8 个 CPU 线程和 8 小时运行时间。SAM2 默认申请 64 GiB 内存，PDF 默认 32 GiB。按集群规范调整分区、资源、账户及时间上限。只要作业在运行，即使无人使用也会占用调度资源。

在集群登录节点的仓库根目录执行。可将 `sam2` 换为 `pdf`。

```bash
python3 deploy/slurm/service_control.py sam2 start
python3 deploy/slurm/service_control.py sam2 status
```

`submitted` 表示调度器已接收作业，`PENDING` 表示排队，`RUNNING` 表示已分配资源。模型加载完成前客户端仍可能显示未就绪。日志和作业记录位于 `deploy/slurm/.slurm-state/<服务名>/`。

停止该服务的计算作业会影响该服务的全部用户。确认任务和结果已处理后执行以下命令。

```bash
python3 deploy/slurm/service_control.py sam2 stop
python3 deploy/slurm/service_control.py sam2 status
```

控制器通过 [sbatch](https://slurm.schedmd.com/sbatch.html) 设置仓库工作目录与日志位置。请从控制器提交，避免绕过作业登记。停止时核对当前用户名、作业编号和脚本绝对路径，再用 [scancel](https://slurm.schedmd.com/scancel.html) 请求取消。`stopping` 只表示已发出请求。网关由独立进程管理。若达到作业时限、网络中断或进程退出，系统不会自动重投。

控制器只跟踪这份仓库副本登记的作业。若手工提交过作业、提交回执丢失、迁移过仓库或误删状态文件，重新启动前请先用 `squeue -u "$USER"` 核对。保留运行中的状态目录。

## 本地验证

在仓库根目录运行。测试使用临时目录模拟调度器和 SSH 命令，不需要集群账号、模型或 GPU。

```bash
python3 -B -m unittest discover -s deploy/slurm -p 'test_slurm_control.py'
bash deploy/slurm/test_slurm_worker.sh
```

这两项检查覆盖身份不匹配、重复启动、查询失败、转发拒绝、工作目录和退出清理。实际 GPU 分配、专用 SSH 身份、网络可达性和推理结果仍需在部署环境单独验证。
