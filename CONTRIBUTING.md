# 参与译幕开发

建议先用可公开的样例写出复现步骤，再添加一个能发现问题的测试。改动请尽量聚焦同一个问题，并说明对原有偏好、词库和性能的影响。

## 在 Windows 上复现 CI

使用 CPython 3.13 x64，在仓库根目录打开新的 PowerShell 窗口。以下命令将测试环境放在临时目录中，首次安装依赖需要联网，无需下载模型。

```powershell
$envDir = Join-Path $env:TEMP ('yimu-ci-' + [guid]::NewGuid().ToString('N'))
python -m venv $envDir
$py = Join-Path $envDir 'Scripts\python.exe'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONUTF8 = '1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
& $py -I -m pip --isolated install --disable-pip-version-check --only-binary=:all: --require-hashes -r .github/windows-ci.lock
& $py -B -X utf8 -m pytest -q -rs --tb=short '@.github/windows-tests.args'
```

测试文件列在 [windows-tests.args](.github/windows-tests.args)。加入该清单的用例应使用合成画面、模拟设备或内存中的测试数据，且能在无模型、无交互桌面的环境下运行。更新 [依赖清单](.github/windows-ci.lock) 时请核对 Windows x64 轮子及其传递依赖的版本与 SHA-256。工作流使用只读权限，升级外部 Action 时请按 [GitHub 安全使用指南](https://docs.github.com/en/actions/reference/security/secure-use) 核对完整提交哈希。

## 验证实际翻译

关闭离屏测试窗口，另开 PowerShell。首次从源码运行请先阅读 README，再按需执行下列命令。初始化会安装开发依赖、下载模型并导出推理文件。

```powershell
.\setup.ps1
.\.venv\Scripts\python.exe -X utf8 main.py
```

- **滚动与覆盖**　用可公开文本检查屏幕底部、滚动停止后的位置、固定栏和多行重复单位。留意是否出现闪烁、重复翻译或数字被覆盖。
- **性能与设备**　说明语言对、显示缩放、设备和线程设置。区分首次加载与预热后耗时。涉及自动选择时，同时验证全自动和固定部分选项两种情况。
- **视频字幕**　使用合成画面、字幕和音频。先运行 `tests/test_video_capture.py`、`tests/test_video_track.py`、`tests/test_video_audio.py`，再按[构建说明](docs/BUILD.md#视频字幕验证)检查完整链路。报告复现步骤时注明来源、采集方式、字幕格式、同步选项或音频输出设备。请勿提供私人音视频。
- **词库**　请给出来源、许可和必要的归属信息。涉及短语资源时执行 `.\.venv\Scripts\python.exe -X utf8 scripts\prepare_phrases.py --check`。保留资源原始编码与换行，以免校验失败。

提交前检查 `git diff --cached`，排除模型、虚拟环境、生成包、备份、个人词库和日志。请在 PR 中写明实际验证结果及仍未覆盖的环境。发现安全问题请遵循 [安全报告说明](SECURITY.md)。
