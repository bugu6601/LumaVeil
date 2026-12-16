# 第三方组件与模型

译幕原作者为杨不谷及 davidDai-cmd。项目原创代码采用 GPL-3.0。下列第三方组件、模型和数据分别适用各自的许可条款。

本项目保留依赖包内的许可证与模型 README。再次分发时请连同这些文件一起提供。

## 扩展词库数据

- 浏览器及界面文字使用 [Chromium 浏览器资源](https://chromium.googlesource.com/chromium/src/+/main/chrome/app/resources/)、[通用界面和辅助功能](https://chromium.googlesource.com/chromium/src/+/main/ui/strings/translations/)和 [Chromium 组件本地化](https://chromium.googlesource.com/chromium/src/+/main/components/strings/)。版权归 The Chromium Authors，采用 [Chromium 许可证](https://chromium.googlesource.com/chromium/src/+/main/LICENSE)。经筛选、去除格式控制符和快捷键后按原始 ID 对齐。
- 国家与地区、语言、货币、单位、日期、时区和部分常用事物名称取自 [Unicode CLDR](https://cldr.unicode.org/index/downloads) 49.0.0 数据包 cldr-localenames-full、cldr-numbers-full、cldr-annotations-full、cldr-units-full、cldr-dates-full。五份数据的许可证内容相同，单位和日期使用随包所附 cldr-annotations-full-LICENSE.txt 中的相同许可。
- 完整许可文本和原始输入的文件散列保存在源码 lexicons/notices/、发行程序 _internal/lexicons/notices/。资源恢复 ZIP 中对应目录为 Yimu/_internal/lexicons/notices/。随程序或语言资源分发时请保留这些文件。

## 程序组件

| 组件 | 用途 | 上游 |
|---|---|---|
| PySide6 / Qt | 原生窗口、透明绘制 | https://doc.qt.io/qtforpython-6/ （LGPLv3/GPLv3/商业许可，按模块适用） |
| MSS | 连续屏幕采集 | https://python-mss.readthedocs.io/ （MIT） |
| RapidOCR | 本地文字检测与识别 | https://github.com/RapidAI/RapidOCR （Apache-2.0，模型详情参见上游） |
| ONNX Runtime DirectML 1.24.4 | 文字识别和跨品牌显卡翻译 | https://onnxruntime.ai/docs/execution-providers/DirectML-ExecutionProvider.html |
| NVIDIA cuBLAS 12.4.5.8 | CUDA 翻译所需的两个 DLL | https://pypi.org/project/nvidia-cublas-cu12/12.4.5.8/ |
| CTranslate2 | 本地机器翻译推理 | https://github.com/OpenNMT/CTranslate2 （MIT） |
| SentencePiece | 分词与解码 | https://github.com/google/sentencepiece （Apache-2.0） |
| Argos Translate en_zh 1.9 | 英文→中文模型 | https://github.com/argosopentech/argospm-index |
| M2M-100 418M | 其余语言方向的本地翻译 | [Meta 原始模型](https://huggingface.co/facebook/m2m100_418M) · [CTranslate2 INT8 转换](https://huggingface.co/mydubber-org/m2m100-418M-ct2-int8/tree/71ff251591f41fa743595db5577a144460d77296) |
| PP-OCRv5 mobile | 韩语、俄语及乌克兰语补充识别 | [RapidOCR 模型目录](https://www.modelscope.cn/models/RapidAI/RapidOCR/files) |

## 可选英语语音包

该组件由用户另行下载或导入，默认关闭。AB 版离线包名为 `译幕-AB-英语语音包.zip`。离线 ZIP 中含以下上游原件，重新分发时请一并保留原始许可和声明。

- [Vosk 0.3.45 Windows x64](https://pypi.org/project/vosk/0.3.45/) 由 Alpha Cephei Inc. 提供。本地英语识别使用 [vosk-model-small-en-us-0.15](https://alphacephei.com/vosk/models)。二者采用 Apache License 2.0，参见包内 `COPYING` 和 [Vosk 源码许可](https://github.com/alphacep/vosk-api/blob/master/COPYING)。
- 上游 Windows 运行包附带的 GNU GCC 运行库 `libgcc_s_seh-1.dll`、`libstdc++-6.dll` 按原许可保留，参见 `COPYING3`、`COPYING.RUNTIME` 和 [GCC 运行库例外条款](https://www.gnu.org/licenses/gcc-exception-3.1.html)。MinGW-w64 的 `libwinpthread-1.dll` 适用原始 [winpthreads 许可](https://github.com/mingw-w64/mingw-w64/blob/master/mingw-w64-libraries/winpthreads/COPYING)，见 `winpthreads-COPYING`。

## 多语言模型

M2M-100 使用 Facebook, Inc. and its affiliates 的 MIT 许可。便携版随模型保留 `_internal/models/m2m100/LICENSE`。权重、分词器、词表及配置固定到同一版本，下载和 SHA-256 校验清单见 `scripts/download_multilingual.py`。

常规识别使用 RapidOCR 随附的 PP-OCRv6 small。补充识别文件来自 RapidAI/RapidOCR 的 v3.10.0 模型库，路径为 `onnx/PP-OCRv5/rec/` 下的 `korean_PP-OCRv5_rec_mobile.onnx` 和 `eslav_PP-OCRv5_rec_mobile.onnx`。校验清单见 `scripts/download_ocr.py`。模型项目见 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)。

CPU 指令集要求参见 [CTranslate2 4.6.0 硬件支持](https://github.com/OpenNMT/CTranslate2/blob/v4.6.0/docs/hardware_support.md)。语言控制标记见 [CTranslate2 的 Transformers 推理示例](https://opennmt.net/CTranslate2/guides/transformers.html)。

## 英中模型归属

模型包：`translate-en_zh-1_9.argosmodel`，官方来源 `https://data.argosopentech.com/argospm/v1/translate-en_zh-1_9.argosmodel`。官方索引的现行域名是 argos-net.com；安装器使用官方历史分发域名提供的同一版本文件。

归档 SHA-256：`433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab`。安装清单记录实际下载 URL、校验值和大小，见模型目录 `download-manifest.json`。

该英中模型来自 OPUS-MT，原始模型使用 **CC BY 4.0**。归属为 Jörg Tiedemann and Santhosh Thottingal, “OPUS-MT — Building open translation services for the World”, EAMT 2020, Lisbon. 模型包原有 README 位于 `models/translate-en_zh/README.md`，随便携包一起保留。CPU 优先使用 INT8，CUDA 优先使用 FP16，两者也可使用 FP32。

随程序提供的 ONNX Runtime 和 NVIDIA 组件的许可证及第三方声明位于 `THIRD_PARTY_LICENSES/onnxruntime-directml` 和 `THIRD_PARTY_LICENSES/nvidia-cublas-cu12`。显卡运行库随应用私有安装，无需更改系统路径或安装 CUDA 开发套件。

`models/directml/encoder.onnx` 和 `decoder.onnx` 由 `scripts/export_translation.py` 基于上述 Argos en_zh 1.9 / OPUS-MT 权重转换为 ONNX，保留 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 归属。转换包括拆分编码器和解码器、展开量化权重运算并固定输入长度，没有重新训练。ONNX 1.18.0 仅用于构建。CUDA 设备按 [CTranslate2 设备索引](https://opennmt.net/CTranslate2/python/ctranslate2.Translator.html) 选择，DirectML 使用 Windows 的 DXGI 编号。

- 模型许可证说明：https://community.libretranslate.com/t/model-licenses-for-argos-translate/2442
- CC BY 4.0：https://creativecommons.org/licenses/by/4.0/
- OPUS-MT：https://github.com/Helsinki-NLP/Opus-MT

## 关键 API 依据

- Qt 透明背景与窗口要求：https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QWidget.html
- Windows 采集排除：https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity
- RapidOCR 安装与模型说明：https://rapidai.github.io/RapidOCRDocs/main/en/install_usage/rapidocr/install/
