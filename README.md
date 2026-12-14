# Research GPU Tools

在 Windows 上选视频、标注目标，或拖入一批 PDF，交给自己管理的 Linux GPU 服务器处理。两个客户端共用 SSH 连接组件，可以分别安装，也可以共用一个网关。

| 应用 | 在桌面上操作 | 保存到本机 |
| --- | --- | --- |
| [SAM2 对象跟踪](sam2/README.md) | 选择图片或视频，用正负点击和框选标注目标，逐帧修正，查看队列或取消任务 | PNG 蒙版 ZIP、叠加视频和处理参数 |
| [PDF 解析助手](pdf/README.md) | 拖放多个 PDF，选择输出目录，在后台排队解析，重复提交时复用缓存 | Markdown、插图、结构化定位数据和分页面的译前稿 |

这是两套**自托管软件的源码**。部署者需要准备自己的网关、GPU 环境和上游模型。发行包没有内置服务器、账号或预设密码。Windows 客户端不需要安装 CUDA。

## 先在本地试跑

在 Linux 或 WSL 中克隆源码。下面的检查只使用 Python 3.10+ 标准库、临时目录和本机随机端口，无需 GPU、SSH 账号或模型。

```bash
git clone https://github.com/3anha0/research-gpu-tools.git
cd research-gpu-tools
python3 -B -m unittest discover -s deploy -p 'test_*.py' -v
python3 -B -m unittest discover -s shared -p 'test_desktop_access.py' -v
```

第一组会初始化两套临时配置，启动真实 HTTP 网关，加载 SAM2 工作台，检查 PDF 状态，并确认两个应用不能混用凭据。第二组检查设备登记、撤销、并发写入和故障恢复。测试结束时临时服务会退出。

## 从桌面到 GPU

```mermaid
flowchart LR
  A[Windows · SAM2 工作台] -->|SSH| C[Linux 网关]
  B[Windows · PDF 解析助手] -->|SSH| C
  C --> D[SAM2 队列]
  C --> E[PDF 队列]
  F[SAM 2.1 Hiera Large] <-->|领取任务与回传结果| D
  G[MinerU 4.2.3] <-->|领取任务与回传结果| E
  subgraph Slurm GPU 作业
    F
    G
  end
```

客户端校验网关主机身份后，在本机建立回环连接。网关保存队列和任务状态。计算节点通过独立 SSH 连接主动领取任务，返回结果。其他用户的文件不会经过维护者的 Windows 电脑。普通客户端退出后，已提交的后台任务可以继续执行。

## 选择部署方式

- **在单台 CUDA 机器上试用图像分割**，从 [SAM2 工作台](sam2/README.md) 开始。推荐先用一张图片或十秒视频确认提示和导出效果。
- **用集群提供桌面服务**，按照 [SAM2](sam2/README.md) 或 [PDF](pdf/README.md) 的说明安装对应模型。先在网关执行一次配置初始化，再按 [Slurm 部署指南](deploy/slurm/README.md) 把对应 worker 配置交给集群，提交作业。服务在运行期间会占用已申请的 GPU。
- **构建 Windows 客户端**，先确认部署者提供的 SSH 主机公钥，再按各应用的构建步骤操作。共用的 [pin_host.py](shared/pin_host.py) 会把信任信息写到本地，两个构建可以复用。示例域名 `ssh.example.org` 和用户名 `researcher` 需要替换。

默认 SSH 命令会执行 `python3 ~/research-gpu-tools/shared/desktop_access.py`。网关上的登录身份必须能访问这份部署及相应私有配置，并允许 SSH 执行命令和本地端口转发。SAM2 客户端使用 SSH 端口 22。PDF 客户端可以设置端口。两套网关默认仅监听回环地址。

**使用边界**　适合个人或相互信任的团队。SAM2 按设备区分任务，PDF 在同一部署内共享应用身份和缓存。请勿向他人分发个人 SSH 密码或私钥。面向不同权限的用户时，应分别部署或由管理员配置访问隔离。详见[权限与数据](SECURITY.md)。

## 代码与许可证

| 目录 | 内容 |
| --- | --- |
| [sam2](sam2/) | C# / WebView2 桌面、中文工作台、网关、推理服务与导出 |
| [pdf](pdf/) | Python / Tk 桌面、队列、解析服务、结果整理与缓存 |
| [shared](shared/) | SSH 主机身份校验、端口转发、设备登记、测试服务 |
| [deploy](deploy/) | 私有配置生成、无模型联调、Slurm 作业与控制脚本 |

本仓库自研代码按 [MIT 许可证](LICENSE) 发布。[Meta SAM 2](https://github.com/facebookresearch/sam2) 与 [MinerU](https://github.com/opendatalab/MinerU) 由部署者另行获取。上游代码、权重、运行库和 SDK 分别遵循其原有条款，见[第三方依赖说明](THIRD_PARTY.md)。
