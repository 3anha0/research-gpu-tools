# PDF 解析助手

把 PDF 拖进 Windows 窗口，选择本机输出目录，点击“开始解析”。服务器排队调用 MinerU 4.2.3，桌面端下载并检查结果，按文档分别保存。已有同名目录会保留。身处同一可信团队的使用者可以复用相同 PDF 在同一引擎版本上的解析结果。

| 组件 | 用途 |
| --- | --- |
| [desktop](desktop) | Tk 桌面、拖放、多文件排队、SSH 登录、结果安全解压、可选服务管理 |
| [gateway](gateway) | 仅监听回环地址的 HTTP 接口、持久队列、任务租约与重试 |
| [worker](worker) | 在 Slurm 单卡作业内领取任务、校验输入、调用 MinerU 并上传结果 |

每个结果目录保留 MinerU 的 `markdown.md`、图片、`middle_json.json`、`structured_content.json`，并生成按页整理的 `translation_input.md`、`references.md` 和 `reading_index.json`。译前稿去掉页眉、页脚和参考文献，不自动翻译。重要公式、下标和表格数值请对照原文。

单篇上限为 100 MiB、500 页。加密 PDF 需要先另存为未加密版本。单次解析超时为两小时，结果 ZIP 上限为 200 MiB，桌面解压上限为 500 MiB。退出普通客户端后已提交任务继续运行，重新提交相同 PDF 可取回已完成结果。

## 部署前

先阅读[仓库说明](../README.md)。下列命令从各自机器的仓库根目录运行，默认路径为 `~/research-gpu-tools`。本项目不提供公共服务器、模型文件或登录账号。网关和 Slurm 集群可分别部署一份源码。

- 网关需要 Linux、Python 3.9 或更新版本、SSH 认证与本地端口转发。队列使用 Python 标准库。
- 集群需要 Linux x86-64、Python 3.12、Slurm、兼容的 NVIDIA 驱动、Vulkan 加载器和 NVIDIA ICD。计算节点要能用独立 SSH 密钥连接 `service-gateway`。请按[调度脚本](../deploy/slurm)配置别名和分区。
- PDF 服务使用一个共享的应用身份。仅为相互信任、允许共享文档缓存的成员部署。网关的 `data/` 与计算端的 `jobs/` 会保留源文件、结果和任务记录。请由管理员设置访问权限和保留期限。

## 1. 网关与配置

在网关上执行一次，配置文件会以仅当前用户可读写的权限创建。

```bash
umask 077
python3 deploy/init_config.py pdf
python3 pdf/gateway/service_control_linux.py start
python3 pdf/gateway/service_control_linux.py status
```

生成的 `pdf/gateway/server_config.json` 留在网关。将 `pdf/worker/worker_config.json` 安全复制到集群同一相对路径，保持权限 `600`。如果两机上的仓库绝对路径不同，首次初始化时加上 `--worker-root /path/to/research-gpu-tools`，填写集群上的真实仓库根路径。程序不会自动覆盖已有配置。

端口 `18740` 只需在网关本机可用。客户端和计算端分别经 SSH 转发连接，外部无需开放此 HTTP 端口。桌面登录由 [shared/desktop_access.py](../shared/desktop_access.py) 读取网关配置，用户使用的是部署者授权的 SSH 身份。

## 2. 解析环境和模型

在集群的共享文件系统准备独立环境。此示例使用 [MinerU 4.2.3](https://github.com/opendatalab/MinerU/releases/tag/mineru-4.2.3-released) 的 standard 档，使用 ONNX 小模型和 llama.cpp 的视觉语言模型。下载前请核对上游软件及模型许可。

```bash
cd pdf/worker
umask 077
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
export MINERU_HOME="$PWD/state"
.venv/bin/mineru-kit models download --tier standard --small-backend onnx --vlm-engine llama-cpp
.venv/bin/mineru-kit models verify --tier standard --small-backend onnx --vlm-engine llama-cpp
```

没有自定义 `model.base_dir` 时，模型位于 `pdf/worker/state/models/`。离线集群可在可联网的相同环境按上述命令准备，再将完整的 `state/` 传到工作目录并重新执行校验。运行期使用本地模型并关闭模型仓库联网下载。若已有旧模型，升级后务必重新检查表格模型与所用版本是否兼容。

作业脚本保留 Slurm 分配的 `CUDA_VISIBLE_DEVICES`。默认假设作业内 Vulkan 仅枚举一张 GPU，使用索引 0。若集群能枚举多张卡，管理员需先核对 Vulkan 设备映射和可见性，再配置 `GGML_VK_VISIBLE_DEVICES` 和必要的 `VK_DRIVER_FILES`。不要将节点上的 CUDA 编号直接当作 Vulkan 索引。

## 3. 提交和停止

回到集群仓库根目录，通过控制器提交作业。GPU 推理由 Slurm 分配执行，调度中可能需要排队。

```bash
python3 deploy/slurm/service_control.py pdf start
python3 deploy/slurm/service_control.py pdf status
```

需要停机时，先在集群执行 `python3 deploy/slurm/service_control.py pdf stop`，等状态为 `stopped` 后，在网关执行 `python3 pdf/gateway/service_control_linux.py stop`。关闭计算服务会中断正在解析的任务，已完成结果保留。重启后租约过期的任务会回到队列。

## 4. 构建 Windows 客户端

在 Windows x64 的 PowerShell 中使用 Python 3.12。先从管理员获取网关**主机公钥**，通过独立渠道核对指纹。这里的 `gateway-host.pub` 仅为示例文件名。若已为同一网关完成仓库共用的公钥固定步骤，跳过 `pin_host.py`。

```powershell
py -3.12 -m venv pdf/desktop/.build-env
$buildPython = (Resolve-Path pdf/desktop/.build-env/Scripts/python.exe).Path
& $buildPython -m pip install -r pdf/desktop/requirements-build.txt
& $buildPython shared/pin_host.py gateway-host.pub
powershell.exe -NoProfile -ExecutionPolicy Bypass -File pdf/desktop/build.ps1 -CheckOnly
powershell.exe -NoProfile -ExecutionPolicy Bypass -File pdf/desktop/build.ps1 -RunTests
```

输出为 `pdf/desktop/dist/PDF解析助手.exe`。也可用 `& $buildPython pdf/desktop/app.py` 从源码启动。首次登录将 `ssh.example.org`、`researcher` 替换为已授权的真实网关和账号，输入该入口的密码，点击“登录并连接”。默认不保存密码，勾选记住密码后由 Windows 当前用户加密保存。

维护模式默认关闭。只有管理电脑需要在 `%LOCALAPPDATA%\ResearchGpuTools\PdfParser\settings.json` 中将 `manage_shared_service_on_close` 设为 `true`。该模式通过本机 OpenSSH 配置中可免交互登录的 `service-gateway` 和 `service-cluster` 别名启停服务，**关闭维护窗口会停止所有人的 PDF 服务**。普通登录不需要这些别名。

## 无模型验证

下列命令可分别执行。网关测试使用临时目录和回环 HTTP，Linux 测试以临时进程代替模型。Windows 构建脚本的 `-RunTests` 会在打包前执行非 GUI 测试。

```bash
python3 -m pytest -q pdf/gateway
python3 -m unittest discover -s pdf/worker -p 'test_*.py'
```

首次部署后，再用一份无敏感内容的小型 PDF 实际检查正文、图片和重复提交。非 GUI 测试不能证明模型已正常加载。
