# 工作原理和代码入口

一次画面翻译从屏幕区域出发，最后返回带坐标的译文。识别、语言推理和叠加绘制分开执行。识别到的文字不一定需要送入翻译模型。

| 环节 | 入口 | 维护时要检查的行为 |
| --- | --- | --- |
| 晶透玻璃 | `glass.py`、`glass_rows.py`、`glass_optics.py`、`glass_controls.py`、`wallpaper.py` | 装饰动画与应用内壁纸共用当前画面，滚动时复用材质与位移场。主窗口、面板、控件和弹窗按坐标取样，文字和图标在折射后绘制。 |
| 启动 | `main.py`、`linguaglass/app.py`、`preflight.py`、`startup.py` | 首次检查、失败重试、缓存命中和免检后的设备绑定。 |
| 画面 | `displays.py`、`screen_map.py`、`pipeline.py` | 使用物理像素处理多屏、负坐标和缩放，屏幕改变后重新确认范围。 |
| 跟随 | `scroll.py`、`panes.py`、`wheel.py`、`visual_cache.py` | 滚轮活动可提前触发检查，位移仍由真实画面确认。固定栏和独立滚动区分别处理。 |
| 文字 | `ocr.py`、`page_ocr.py`、`unit_columns.py` | 从文字框识别完整行。密集列表分批交付，可分离的动态数值保留原数字。 |
| 翻译 | `translation.py`、`phrase_match.py`、`dynamic.py`、`technical.py`、`inference.py` | 尊重个人纠正，复用词库和缓存。未命中的文本由本地模型推理。按语言方向区分英中专用模型与多语模型。 |
| 显示 | `layout.py`、`windows.py`、`lettering.py` | 先计算位置和字号，再绘制覆盖层或画中画。界面玻璃与屏幕叠加层独立。设置、词库管理和语言资源页按控件位置折射当前装饰背景，文字与图标独立绘制。 |
| 分发 | `packs.py`、`transfer.py`、`scripts/prepare_transfer.py` | 按清单选择文件并校验，区分自选资源删除与文件意外缺失。 |

表中省略目录的应用模块位于 `linguaglass`。界面在 `ui.py` 组装，颜色与材质由 `appearance.py`、`glass.py`、`glass_optics.py` 等维护。

## 视频字幕

`video_ui.VideoDialog` 管理三种互斥的输入。`video.VideoOptions` 保存画面选项。切换来源会更新会话，避免旧画面或旧译文覆盖新字幕。

- **画面文字**　`video_capture.py` 和 `video_capture_native.py` 在采集线程选择 Windows 图形捕获、DXGI 或 MSS。技术故障可以回退。黑屏和受保护内容只提示原因。`video.py` 区分滚动与持续变化的画面，`video_ocr.py` 处理局部字幕。视频模式优先读下方 35%，窄字幕带整体识别，自定义上下边界按选区高度计算。`motion_bounds` 用连续画面估算运动位置。上方区域也会按原尺寸寻找候选，降低网页内嵌视频漏读的概率。视频播放时优先处理局部文字，静止后可补做常规检测。`Ink` 按字形核对已识别行，检查背景变化和局部换词。两行英文字幕可在跟踪后按句子衔接和相对位置合并。
- **字幕文件**　`video_track_data.py` 和 `video_track_mp4.py` 提取文本与起止时间。`video_track.py` 负责当前字幕、暂停、倍速、拖动和偏移。用户勾选跟随后，`video_track_session.py` 从 Windows 媒体会话读取时间轴。`Pipeline.submit_caption` 提交当前原文和待预取的后续字幕，空档清屏。
- **系统声音**　`video_audio_pack.py` 校验可选运行库与模型。用户开启后，`video_audio_loopback.py` 读取默认播放设备的混合输出，`video_audio_worker.py` 在单独进程做英语识别。`video_audio.py` 把识别结果交给字幕翻译流程。暂停翻译即停止收听。

字幕文件和系统声音不需要采集桌面或执行 OCR。译文仍使用本机翻译模型与显示层。切换语言、移除字幕或停止翻译时请检查过期任务和资源释放。

## 硬件选择

1. `hardware_controls.py` 读取本机可用设备、语言方向和用户约束。设置改动会停止不适用的旧测速，等待连续更改结束。
2. `performance.py` 组织设备、CPU 线程和分组测试。手动线程数保持不变。使用手动多组时，总线程数等于各组预算之和。
3. 先筛掉与手动设置冲突的设备，再由 `routing.py` 形成至多四组候选。`pair_benchmark.py` 对字幕、普通网页、密集页面测量识别和翻译。可用组合不足时无需强行比较。
4. 自动部分使用与当前设备和参数匹配的结果。持续负载、切换间隔和预期收益共同影响运行中是否换用其他组合。机器温度、电源模式、其他应用和语言方向都可能影响实测。

## 回归建议

界面改动可先运行 `tests/test_glass.py` 和 `tests/test_wheel_options.py`。硬件改动应覆盖 `tests/test_hardware_controls.py`、`tests/test_adaptive_routes.py`、`tests/test_pair_benchmark.py` 和 `tests/test_startup_cache.py`。滚动和表格可从 `tests/test_live_table_progress.py`、`tests/test_unit_columns.py` 入手，再用本地合成样例确认实际覆盖效果。无模型测试范围见 [CI 清单](../.github/windows-tests.args)。
