# SAM2 对象跟踪

在中文工作台上用正点、负点或矩形框选中图像里的物体，给每个目标分配独立编号，再把提示传播到视频的其他帧。可以逐帧修正、取消排队或正在执行的导出任务，最后下载逐目标 PNG 蒙版、参数和无音轨叠加视频。

- 单机使用时，Linux GPU 主机直接运行本地网页工作台。
- 多机使用时，Windows 客户端通过 SSH 连接网关，GPU 进程主动向网关领取任务。若集群使用 Slurm，请按 [Slurm 部署说明](../deploy/slurm/README.md) 申请计算资源。
- 两种方式都需要独立安装 [Meta 官方 SAM 2](https://github.com/facebookresearch/sam2) 和 SAM 2.1 Hiera Large 权重。本目录只提供配套应用源码。

## 1. 在 Linux GPU 主机准备模型

下列命令从本仓库根目录开始，使用 Python 3.12、Linux x86-64 和 NVIDIA GPU。示例采用 PyTorch 2.7.1 的 CUDA 12.6 构建。如需编译官方 CUDA 扩展，请预装匹配的 CUDA Toolkit、Python 开发头文件与 C++ 编译器。集群用户须在允许进行构建和计算的节点执行。

```bash
cd sam2/worker
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cu126
python -m pip install -r requirements-linux.txt
git clone https://github.com/facebookresearch/sam2.git repo
git -C repo checkout --detach 2b90b9f5ceec907a1c18123530e92e794ad901a4
SAM2_BUILD_ALLOW_ERRORS=0 python -m pip install --no-build-isolation -e ./repo
curl -fL https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_large.pt \
  -o repo/checkpoints/sam2.1_hiera_large.pt
echo '2647878d5dfa5098f2f8649825738a9345572bae2d4350a2468587ece47dd318  repo/checkpoints/sam2.1_hiera_large.pt' | sha256sum -c -
python -c "import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0))"
```

`local_server.py` 按相对路径导入 `repo/demo/backend/server/app.py`。必须保留完整上游目录。该版本会读取官方图库，工作台本身不依赖默认视频。配置为 `configs/sam2.1/sam2.1_hiera_l.yaml`，与上述权重对应。运行时的帧缓存和 CPU 蒙版同步适配在 `frame_store.py` 中，不需要改动上游代码。请保留 `requirements-linux.txt` 中配套的 Strawberry GraphQL 和 graphql-core 版本。

## 2A. 单机网页

在已激活环境的 `sam2/worker` 下运行以下命令。

```bash
python local_server.py
```

同一台电脑打开 [本地工作台](http://127.0.0.1:7263/local/)。终端按 Ctrl+C 停止。工作台直接使用 `workbench.html`，不需要构建前端。页首指向的官方演示需要另按 [上游 demo 说明](https://github.com/facebookresearch/sam2/tree/2b90b9f5ceec907a1c18123530e92e794ad901a4/demo) 构建 `repo/demo/frontend/dist`，中文工作台可独立使用。

单机模式只供同一台电脑使用。解码帧暂存于 `workspace/`，导出文件保存在 `results/`。如需脚本导出已标注的会话，可用 `python export_masks.py SESSION_ID`，会话编号见载入文件后的地址栏。关闭进程后内存会话失效，已导出文件保留。

## 2B. SSH 客户端与网关

将网关端的仓库放在 SSH 登录用户的 `~/research-gpu-tools`。以下命令从该仓库根目录运行。

```bash
umask 077
python3 deploy/init_config.py sam2
python3 sam2/gateway/gateway_control.py start
python3 sam2/gateway/gateway_control.py status
```

初始化只运行一次。它生成相互配对的 `sam2/gateway/server_config.json` 和 `sam2/worker/sharing/share_worker_config.json`。前者留在网关。网关与计算节点分机部署时，只把后一份通过受信任的安全通道复制到计算侧同一相对路径，并依照 [Slurm 说明](../deploy/slurm/README.md) 设置计算侧到网关的连接。网关必须能读取 `sam2/worker/workbench.html`。网关配置和设备登记含有私密数据，请限制访问权限。

网关与 GPU 在同一台、允许直接运行推理的 Linux 主机时，另开一个终端，在仓库根目录运行以下命令。

```bash
cd sam2/worker
umask 077
.venv/bin/python -u sharing/shared_worker.py --config sharing/share_worker_config.json
```

保持推理进程运行。网关监听回环端口 18741，推理接口监听回环端口 7264。无需再启动单机网页进程。共享模式的临时文件、结果和中转数据在 `sam2/worker/share-data/`，网关队列在 `sam2/gateway/data/`。默认每用户配额 20 GiB，预留磁盘空间 32 GiB。可根据部署环境在两端配置中调整 `user_quota_bytes` 和 `min_free_bytes`。

需要停机时先结束推理进程或停止对应 Slurm 作业，再从仓库根目录执行 `python3 sam2/gateway/gateway_control.py stop`。这会影响该网关的所有用户。

## 3. 构建 Windows 客户端

在 Windows x64 上安装 Python 3.12、.NET Framework 4.8 和 Microsoft Edge WebView2 Runtime。通过可信管理员取得 SSH **服务器主机公钥**并核对指纹。下面的 `gateway-host.pub` 是本地公钥文件示例。若已为另一款客户端固定了同一服务器主机公钥，可以复用这份配置，跳过固定公钥步骤。

从仓库根目录打开 Windows PowerShell 5.1。

```powershell
py -3.12 -m venv .\shared\.build-env
.\shared\.build-env\Scripts\python.exe -m pip install -r .\shared\requirements-build.txt
.\shared\.build-env\Scripts\python.exe .\shared\pin_host.py .\gateway-host.pub
.\shared\build-helper.ps1
.\sam2\desktop\restore-webview2.ps1
.\sam2\desktop\build-shared.ps1
.\sam2\desktop\verify-package.ps1
```

`restore-webview2.ps1` 从 NuGet 获取 Microsoft.Web.WebView2 1.0.4314.35，校验压缩包 SHA256 后解压。离线时用 `-PackageFile` 指定同版 NuGet 原包。已有解压 SDK 时可跳过恢复步骤，构建时用 `-WebView2Sdk` 指定 SDK 根目录。若自行分发编译产物，请一并保留相应第三方许可及声明，特别是 SDK 的 `LICENSE.txt` 和 `NOTICE.txt`。

构建产物为 `sam2/desktop/dist/SAM2对象跟踪.exe`。首次登录时，将示例服务器和用户名换成获授权的 SSH 入口及账号，端口为 22。默认不保存密码。选中记住密码后使用 Windows 当前用户加密。退出客户端只断开本机连接。会话按设备标识区分，同一 SSH 系统账号的使用者仍共享该账号的系统权限。

## 4. 处理图片和视频

1. 选择文件。默认处理视频前 10 秒，每秒取 5 帧。上传时传输整个文件，处理时才按时间范围截取。单文件上限 8 GiB，单次视频时长最多 20 分钟。长视频先选短片段试标。
2. 给目标一个编号，在目标上左键点击，在需要排除的区域右键点击，也可以切换到框选。多个物体分别添加提示。共享模式最多 8 个目标。
3. 切换帧查看并修正。“清除本帧提示”只清除当前帧所有目标的提示。“重置整段提示”会清空整段标注。
4. 点击“生成结果”。在“我的任务”中查看进度、取消追踪或另存为。二值 PNG 中 255 为目标，0 为背景。

## 5. 开发验证

以下命令从 `sam2/` 目录运行。网关用 Linux Python 3 与 pytest 即可。worker 测试使用上述模型环境，媒体回归在临时目录生成短视频，无需提交测试视频。前端测试使用 Node.js 内置测试框架，无需 npm 安装。

```bash
python3 -m pytest -q gateway
worker/.venv/bin/python -m pytest -q worker --ignore=worker/repo
cd worker
node --test verify_frontend.cjs verify_limits.cjs verify_prompt_clearing.cjs verify_shared_frontend.cjs verify_task_queue.cjs
```

Windows 桌面测试需先恢复 WebView2 SDK，在仓库根目录运行 `.\shared\.build-env\Scripts\python.exe -m pytest -q sam2/desktop`。测试会编译并运行协议替身、检查上传与保存流程及打包资源，不会登录真实服务器或打开桌面窗口。
