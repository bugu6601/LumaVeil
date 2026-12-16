<p align="center"><img src="assets/linguaglass.png" alt="译幕图标" width="72"></p>

# 译幕 · LumaVeil

Windows 可视化翻译工具，在本地识别屏幕文字和视频字幕，支持原位覆盖、旁译和画中画。

**[下载完整版 ZIP · 1.31 GB](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Windows-x64-Full.zip)**　·　**[直接运行 EXE · 1.25 GB](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Windows-x64.exe)**　·　[英译中精简版 · 769 MB](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Windows-x64-English-Chinese.zip)

Windows 10 2004 及以上版本或 Windows 11，x64。三种程序任选一种，无需另装 Python。**第一次使用建议选完整版**，右键「全部解压」，打开 `译幕 AB版`，双击 **`启动译幕.exe`**。保留旁边的 `程序` 文件夹。

[下载与使用指南](docs/DOWNLOADS.md) · [v1.21.1 全部附件](https://github.com/bugu6601/LumaVeil/releases/tag/v1.21.1) · [SHA-256 校验表](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/SHA256SUMS.txt)。本版 EXE 未签名，建议先核对校验值。绿色「Code → Download ZIP」供开发者下载源码。

在网页上读一段外语、看视频字幕，或查看游戏里的文字时，可以选中整屏，也可以只框出关心的区域。译文显示在透明浮层上，鼠标可以穿透浮层操作原来的窗口。

[使用手册](docs/USAGE.md) · [构建指南](docs/BUILD.md) · [工作原理](docs/ARCHITECTURE.md) · [数据与隐私](docs/PRIVACY.md) · [更新记录](CHANGELOG.md)

![译幕浅色界面，晶透玻璃关闭](docs/media/light.png)

## 其他下载

想一次带走全部程序、资源、开发包和发布材料，可用[批量下载与校验命令](docs/DOWNLOADS.md#一次下载全部附件)获取全部 13 个附件。

| 想做什么 | 下载与操作 |
| --- | --- |
| 翻译没有字幕的英语视频 | [英语语音包](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-English-Speech.zip)。完整版已附带。在「视频字幕 → 系统声音」导入原 ZIP，再开启英语语音识别。 |
| 为精简版增加语种 | [可选语言资源](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Language-Resources.zip)。暂停翻译，在「词库管理 → 语言资源」选择「恢复全部」。 |
| 恢复已删除的词库 | [23 种语言词库](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Lexicons-23.zip)。选中对应词库的「恢复」。 |
| 试用晶透玻璃 | [动态玻璃背景和演示](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Glass-GIFs.zip)。在「设置 → 界面外观」开启玻璃后选择本地 GIF。 |
| 换电脑继续开发 | [离线开发交接包](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Offline-Dev.zip)。完整解压后先读接手说明，依次执行 05 校验、01 初始化、02 运行源码。 |
| 让代码助手阅读项目 | [AI 源码阅读包](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-AI-Source.zip)。含源码和说明。完整运行和测试请用开发交接包。 |
| 查阅发布资料 | [GitHub 源码归档](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-GitHub-Source.zip) · [发布材料和许可](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Release-Kit.zip) · [版本记录](CHANGELOG.md) |

## 功能

- **画面翻译**　识别选区内的文字，在原位覆盖或贴近原文显示译文，也能在独立画中画中查看。支持多显示器、区域预设与滚动跟随。
- **视频字幕**　可识别画面中的文字，读取 SRT、ASS、SSA、VTT 和部分视频内嵌文字轨。可另装离线英语语音包，识别默认播放设备上的英语对白。
- **语言与词库**　安装完整语言资源后可在 23 种语言中选择原文与译文。支持随手译、历史记录、纠正译文、个人词库导入与导出。
- **设备分工**　可在本机测试识别与翻译的设备组合，或手动选择可用的 CPU、GPU 及线程数。实际可用的后端取决于语言方向、模型和驱动。
- **界面外观**　支持跟随系统、浅色与深色。晶透玻璃默认关闭。需要时可在「设置 → 界面外观」开启，并为本次运行选择本地 GIF 背景。

<details>
<summary>查看手动开启晶透玻璃后的深色界面</summary>

![深色界面与可选的晶透玻璃](docs/media/dark.png)

</details>

## 运行方法

### 解压运行

需要 Windows 10 2004 及以上版本或 Windows 11，处理器需支持 x86-64-v2。建议预留 4 GB 空间，将完整版解压到本机可写的短路径。

第一次打开时等待自检完成，选择原文、目标语言和显示器，再点击「开始翻译」。可先用「测试场景」确认译文显示。播放器只占屏幕一部分时，可以先框选播放器，再到「视频字幕」中选择画面文字、字幕文件或系统声音。

若要听译英语对白，把原文设为英语，打开「视频字幕 → 系统声音 → 导入离线包」，选择完整版内的 `译幕-AB-英语语音包.zip` 或独立下载的语音包，再开启英语语音识别。语音包本身不用解压，翻译画面文字和字幕文件时也不用导入。

### 从源码运行

开发者另需 CPython 3.13 x64 和 Git。首次初始化需要联网下载依赖与模型，并在本地生成推理文件。源码仓库不含用户偏好、模型权重或构建产物。

在 PowerShell 中执行以下命令。

```powershell
git clone https://github.com/bugu6601/LumaVeil.git
Set-Location LumaVeil
.\setup.ps1
.\.venv\Scripts\python.exe -X utf8 main.py
```

完成初始化后，画面文字与文件字幕可以在本地翻译。快速运动、文字过小或受保护的画面可能导致漏识别。开启系统声音后，其他应用通过同一设备播放的声音也可能被识别。详见[视频字幕使用说明](docs/USAGE.md#视频字幕)。

## 共同开发

`main.py` 是桌面端入口。识别与翻译逻辑、Windows 采集和 Qt 界面位于 `linguaglass/`，测试位于 `tests/`。建议从 `main` 创建独立功能分支，提交前用可公开的样例复测，再通过拉取请求合并。移动端可沿用语言选择、词条格式和测试样例，屏幕采集与浮层仍需针对平台实现。

请参阅[贡献说明](CONTRIBUTING.md)和[安全问题报告方式](SECURITY.md)。提交问题时请移除私人屏幕内容、配置和访问凭据。

## 作者

- [杨不谷（bugu6601）](https://github.com/bugu6601)
- [davidDai-cmd](https://github.com/davidDai-cmd)

## 许可证

项目原创代码使用 [GNU GPL 3.0](LICENSE)（GPL-3.0-only）。各第三方组件、语言数据、模型及素材保留其原有许可，详见[第三方声明](THIRD_PARTY.md)和随附的许可文件。
