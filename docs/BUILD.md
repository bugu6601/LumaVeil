# 从源码到 Windows 运行包

## 准备环境

在本地可写的短路径中解压或检出源码。使用 Windows x64 和 CPython 3.13 x64，在含 `main.py` 的目录打开 PowerShell。确认 `python -c "import platform,sys; print(sys.version,platform.machine())"` 指向预期的解释器。构建启动器会使用 Windows 下的 `Microsoft.NET\Framework64\v4.0.30319\csc.exe`。

`setup.ps1` 会创建项目专用的 `.venv`，按 `requirements-dev.txt` 安装依赖，下载并校验英中、多语和 OCR 模型，再生成英中 DirectML 推理图。源码仓库只保留获取脚本、随附词库与校验信息。首次运行需要网络和充足的磁盘空间。若中断可重试。

```powershell
.\setup.ps1
$py = '.\.venv\Scripts\python.exe'
& $py -m pip check
& $py -X utf8 main.py
```

`requirements-lock.txt` 是本版开发依赖的版本清单。需要重建相同依赖时，在全新虚拟环境先安装该文件，再执行初始化。避免混装多个 ONNX Runtime 包。若系统策略限制脚本，请参见 [逐项安装命令](USAGE.md#从源码运行)。

## 视频字幕验证

完整模型就绪后，`& $py -B -X utf8 scripts\verify_video.py` 在合成动态画面上验证识别流程，`& $py -B -X utf8 scripts\verify_video_track.py` 通过离屏主窗口验证合成字幕、预取、时间轴拖动、切换语言和覆盖层。

`& $py -B -X utf8 scripts\verify_inline_video.py` 使用合成网页、复杂背景、底栏和双行字幕检查视频文字。可加 `--case highres` 或 `--case double` 单独检查。`& $py -B -X utf8 scripts\verify_video_clip.py` 对合成视频编码和解码，检查切句、暂停、恢复与清空。以上样例不读取真实网页。

英语系统声音是可选功能。需要离线语音包时执行以下命令。第一条会联网获取原始运行库、模型与许可文件，校验后生成独立 ZIP。若已有 ZIP，可直接执行第二条并用 `--package` 指定实际位置。验证脚本使用合成语音。

```powershell
& $py -B -X utf8 scripts\package_video_audio.py
& $py -B -X utf8 scripts\verify_video_audio.py --package '.\artifacts\AB-audio\译幕-AB-英语语音包.zip'
```

语音包单独分发，请保留包内原件、校验值和[第三方许可](../THIRD_PARTY.md)。发布前另测所需播放器、显示器和音频设备。

## 测试与打包

先退出测试中的应用。以下命令在项目根目录执行，各阶段成功后再继续。无模型环境只运行 [离屏测试集](../CONTRIBUTING.md)。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -X utf8 scripts\prepare_phrases.py --check
& $py -B -X utf8 -m pytest tests -q -rs --tb=short
.\build.ps1
$release = (Get-Content -LiteralPath .\dist\current.txt -First 1).Trim()
$exe = Join-Path (Join-Path $PWD "dist\$release") '译幕.exe'
& $py -X utf8 scripts\package_portable.py
& $py -X utf8 scripts\package_single.py
$target = Join-Path $PWD 'dist\译幕-AB-多语词库完整版-Windows-x64.zip'
$run = Start-Process -FilePath $exe -ArgumentList '--make-transfer', ('"' + $target + '"') -WindowStyle Hidden -PassThru -Wait
if ($run.ExitCode) { throw "搬运包生成失败，返回值 $($run.ExitCode)" }
& $py -X utf8 scripts\verify_transfer.py
& $py -X utf8 scripts\verify_single.py
```

- `build.ps1` 用 PyInstaller 写入新的 `dist/Yimu-日期-时间`，收集许可文本、准备启动器与校验清单。成功后 `dist/current.txt` 指向该目录。修改源码后用 `main.py` 查看更改。
- `package_portable.py` 生成常规文件夹 ZIP。单文件启动器将该 ZIP 封装为 `dist/译幕.exe`。发布时可以改成带版本号的 EXE 文件名。
- `--make-transfer` 生成带有外层 `启动译幕.exe` 的搬运包。请使用新路径，避免覆盖历史版本。验证脚本按约定的版本文件名找包。
- 公布前请在干净目录验证首次自检、同一机器第二次启动、英译中和多语翻译、显示器和手动分工。依赖许可证、模型说明、词库归属和完整性清单须和发行文件一起保留。记录实测平台、未测条件和 SHA-256。

仅开发验证需要的脚本可能短暂打开合成测试窗口。请串行执行需要桌面或显卡的测试。不要把 `artifacts`、`dist`、`build`、`models`、虚拟环境或用户数据加入 Git。
