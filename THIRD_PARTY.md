# 第三方依赖说明

本项目提供桌面应用、工作台、服务接口与调度脚本。上游项目及模型需由部署者按各自条款获取。本仓库的 MIT 许可证只覆盖本仓库作者有权许可的代码。

| 依赖 | 用途 | 上游资料 |
| --- | --- | --- |
| Meta SAM 2 | 图像分割、视频传播和官方后端推理接口 | [固定源码版本](https://github.com/facebookresearch/sam2/tree/2b90b9f5ceec907a1c18123530e92e794ad901a4) · [许可证](https://github.com/facebookresearch/sam2/blob/main/LICENSE) · [附加许可](https://github.com/facebookresearch/sam2/blob/main/LICENSE_cctorch) |
| MinerU | PDF 结构化解析和模型管理 | [上游仓库](https://github.com/opendatalab/MinerU) · [项目条款](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md) |
| WebView2 | 在 Windows 桌面承载中文工作台 | [WebView2 SDK](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4314.35) |
| Paramiko、PyInstaller | SSH 客户端与应用构建 | [Paramiko](https://github.com/paramiko/paramiko) · [PyInstaller](https://github.com/pyinstaller/pyinstaller) |
| FFmpeg、PyAV、OpenCV | 视频读取、抽帧与导出 | [FFmpeg](https://ffmpeg.org/legal.html) · [PyAV](https://github.com/PyAV-Org/PyAV) · [OpenCV](https://github.com/opencv/opencv) |

完整安装版本见各目录的依赖文件。仓库不附模型权重、上游源码镜像、编译好的第三方运行库或示例论文。若另行打包客户端或模型，请一并核对所分发组件的通知文件、许可及使用条件。
