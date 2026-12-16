# 译幕 LumaVeil 1.21.1 · 下载与使用指南

**[第一次使用，下载 Windows 完整版 ZIP（约 1.31 GB）](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Windows-x64-Full.zip)**

完整解压，打开 `译幕 AB版`，双击 **`启动译幕.exe`**。请让启动器和 `程序` 文件夹留在一起。默认英语译简体中文。屏幕文字和字幕文件的翻译可以在本机离线完成。

[项目主页](https://github.com/bugu6601/LumaVeil) · [全部附件](https://github.com/bugu6601/LumaVeil/releases/tag/v1.21.1) · [详细手册](https://github.com/bugu6601/LumaVeil/blob/v1.21.1/docs/USAGE.md) · [数据与隐私](https://github.com/bugu6601/LumaVeil/blob/v1.21.1/docs/PRIVACY.md)

## 选一个程序

| 下载 | 适合的用途 |
| --- | --- |
| [Windows 完整版 ZIP](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Windows-x64-Full.zip) | 首次使用、换电脑或离线使用，含 23 种语言资源和可导入的英语语音包。 |
| [单文件 EXE](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Windows-x64.exe) | 双击运行，首次自动展开。无字幕英语视频另下语音包。 |
| [英译中精简版 ZIP](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Windows-x64-English-Chinese.zip) | 只需英语译简体中文时选用。全部解压后运行启动器。 |

三种运行方式任选一种。普通使用不需要安装 Python、Git 或开发工具。GitHub 绿色的「Code → Download ZIP」和发布页自动生成的「Source code」供开发者下载源码。

- 系统需要 Windows 10 2004 及以上版本或 Windows 11，x64 处理器需支持 x86-64-v2，包括 SSE4.2。未提供原生 macOS、Linux 或手机应用。
- 完整版解压约需 1.81 GB。建议准备 4 GB 空间，解压到本机可写的短路径。精简版解压约需 1.22 GB。单文件版首次运行还要在本机展开约 1.76 GB。
- 本版 EXE 未做数字签名。建议从上述仓库下载，在运行前对照页面下方的 SHA-256 校验方法核实文件。校验不一致时停止使用并重新下载。请保留系统安全防护。

## 第一次翻译

1. 首次启动等待自检完成。选择原文、目标语言和显示器，先使用全屏范围。
2. 点击「开始翻译」，切换到目标窗口。需要时选择原位覆盖、旁译或画中画。只想翻译一个窗口中的内容时，可框选对应区域。
3. 没看到译文时，先用「测试场景」检查。确认语言方向、显示器和识别范围与目标一致。小字、高速运动、受保护画面和部分独占全屏程序可能影响识别。
4. 计算设备默认自动择优。可按实际驱动支持选择 CPU 或 GPU。手动指定部分配置时，其余自动项仍会基于这些选择测试。增加线程数不一定更快。

## 视频怎么翻译

| 当前视频 | 操作 |
| --- | --- |
| 画面里已有字幕 | 在「视频字幕 → 画面文字」把「识别场景」设为「视频字幕」，点「应用到画面」。若翻译未启动再点击「开始翻译」。 |
| 字幕在顶部或中间 | 选择「自定义字幕区域」框住字幕。弹幕较多或同时显示多个视频时，优先框选一个播放器。 |
| 有字幕文件或内嵌文字轨 | 选择「字幕文件 → 导入字幕或视频」，打开 SRT、ASS、SSA、VTT 或含可读文字轨的 MP4、M4V、MOV。选择字幕轨，点「播放字幕」。可手动对齐进度。 |
| 看不见字幕，只有英语对白 | 使用下面的「系统声音」。此选项识别英语音频，不会自动推断其他口语。 |

### 无字幕视频的英语听译

1. 完整版用户在解压后的文件夹内找到 `译幕-AB-英语语音包.zip`。单文件版、精简版用户可下载[英语语音包](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-English-Speech.zip)。**语音 ZIP 本身不要解压。**
2. 主界面把原文设为「英语」，再选目标语言。打开「视频字幕 → 系统声音 → 导入离线包」，选择语音 ZIP。
3. 安装完成，点击「开启英语语音识别」，播放一段英语对白。没有结果时确认声音正从 Windows 默认播放设备输出。
4. 识别会听到同一输出设备上其他应用的声音。关闭设置窗口后仍可继续识别，暂停翻译或停止语音识别即可停止。需要卸载时先停止，再点「删除语音包」。

## 资源与界面

| 下载 | 适合的用途 |
| --- | --- |
| [英语语音包](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-English-Speech.zip) | 无字幕视频的英语对白识别。完整版内已附，单文件版和精简版可另下。 |
| [可选语言资源](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Language-Resources.zip) | 为精简版补齐多语翻译模型和词库，或恢复已移除的资源。 |
| [23 种语言词库](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Lexicons-23.zip) | 仅恢复词库。需要补充翻译模型时选「可选语言资源」。 |
| [动态玻璃背景和演示](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Glass-GIFs.zip) | 两张可选 GIF 背景和一段界面预览。默认关闭玻璃。 |

**补齐或恢复语言**　暂停翻译，等待随手译完成，进入「词库管理 → 语言资源 → 恢复全部」。确认后选择未解压的可选语言资源 ZIP。只想恢复某个词库时，在对应行点「恢复」，选择仅词库 ZIP。恢复出厂资源不能找回已删除的个人纠正。

**玻璃效果**　在「设置 → 界面外观」开启「晶透玻璃」。解压素材包，点「动态背景 → 选择 GIF…」，可在深色界面试用「潮汐」，浅色界面试用「晨光」。背景只在本次运行中使用，点「还原」恢复内置背景。「界面预览」中的演示动图用于直接观看。

## 开发与交接

| 下载 | 适合的用途 |
| --- | --- |
| [离线开发交接包](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Offline-Dev.zip) | 换到另一台 Windows x64 电脑后离线改代码、运行测试和重新打包。 |
| [AI 源码阅读包](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-AI-Source.zip) | 给代码助手阅读、分析和准备补丁，不带模型和运行环境。 |
| [GitHub 源码归档](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-GitHub-Source.zip) | 1.21.1 对应公开源码，适合联网构建或研究实现。 |
| [发布材料和许可](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Release-Kit.zip) | 用户指南、共同维护说明、发行记录、许可与校验方法。 |
| [SHA-256 校验表](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/SHA256SUMS.txt) | 各个下载文件的 SHA-256。建议运行程序前核对。 |

**离线开发**　将整个开发包解压到新建的可写短路径，进入 `Yimu`，先读 `00-接手说明.md` 和 `AI_HANDOFF.md`。在修改文件前依次运行 `05` 校验、`01` 初始化，再用 `02` 从源码启动，`03` 运行测试，`04` 构建。首次初始化需展开开发依赖和模型，建议预留至少 10 GB。请保留原始 ZIP，新建恢复点后再改代码。更改文件后，原始清单报告差异属于正常情况。

**让 AI 接手**　上传 AI 源码阅读包，先阅读 `00-PUBLIC.md`。要求说明当前行为、拟改模块和验证步骤，再生成补丁。阅读包适合审查代码。运行和打包请用离线开发交接包或依照[构建指南](https://github.com/bugu6601/LumaVeil/blob/v1.21.1/docs/BUILD.md)准备环境。历史说明中的路径与旧测试记录只作参考。

**共同维护**　[杨不谷（bugu6601）](https://github.com/bugu6601)和 [davidDai-cmd](https://github.com/davidDai-cmd) 共同署名。请以仓库最新 `main` 为基础开发，推送权限由 GitHub 管理。请勿把个人配置、屏幕内容、语音、密钥、本地快照或构建缓存提交到仓库。

## 文件校验

下载[SHA-256 校验表](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/SHA256SUMS.txt)，在下载目录打开 PowerShell。以下命令以完整版为例，其他附件换成对应文件名即可。

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath '.\LumaVeil-1.21.1-Windows-x64-Full.zip'
```

将结果与校验表对应文件的 64 位十六进制值逐字比较，大小写不影响结果。若有差异，不要运行。校验表不包含它自身。

## 一次下载全部附件

日常使用下载一个运行包即可。如果要把整个 1.21.1 版本带到另一台电脑，可在一个新的空文件夹中打开 Windows PowerShell，复制并执行下面的命令。它从本项目的 GitHub 发布页获取校验表和 12 个文件，共约 5.49 GB，逐个核对 SHA-256。命令只下载文件，完成后可自行选择需要运行的程序。

```powershell
$ErrorActionPreference = 'Stop'
$base = 'https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1'
$dest = Join-Path (Get-Location) 'LumaVeil-1.21.1'
if (Test-Path -LiteralPath $dest) { throw '请在空目录中执行，以免覆盖已有文件。' }
New-Item -ItemType Directory -Path $dest | Out-Null
$list = Join-Path $dest 'SHA256SUMS.txt'
Invoke-WebRequest -UseBasicParsing -Uri "$base/SHA256SUMS.txt" -OutFile $list
if ((Get-FileHash -LiteralPath $list -Algorithm SHA256).Hash -ne '1616942ef89ca725b61260b556151d559998e82be19ed659e335073d9b442f5a') {
    throw '校验表与本版不一致，已停止。'
}
foreach ($line in Get-Content -LiteralPath $list) {
    if ($line -notmatch '^([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9.-]+)$') { throw '校验表格式异常。' }
    $sha = $Matches[1]
    $name = $Matches[2]
    $path = Join-Path $dest $name
    Write-Host "下载 $name"
    Invoke-WebRequest -UseBasicParsing -Uri "$base/$name" -OutFile $path
    if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $sha) { throw "校验失败，请重新下载 $name" }
}
Write-Host "全部文件已下载并校验，保存位置为 $dest"
```

## 许可与反馈

项目原创代码采用 [GNU GPL 3.0](https://github.com/bugu6601/LumaVeil/blob/v1.21.1/LICENSE)。第三方组件、模型、词库与图像材料分别保留原有权利和许可。详见[第三方说明](https://github.com/bugu6601/LumaVeil/blob/v1.21.1/THIRD_PARTY.md)、程序内许可目录与[发布材料和许可](https://github.com/bugu6601/LumaVeil/releases/download/v1.21.1/LumaVeil-1.21.1-Release-Kit.zip)。分发单文件版时请同时保留适用的许可与声明。

若自检报错，请记录版本、Windows 版本、具体报错与复现步骤，再到 [Issues](https://github.com/bugu6601/LumaVeil/issues) 反馈。发出前请移除个人路径、姓名、屏幕内容和账户信息。
