# HeyBox 开发包依赖与来源

本清单对应 x86_64 Linux、CPython 3.12 和 `requirements-linux.lock`。开发包仅供本地验证，不含开发者签名、API 密钥、用户录音、曲库或聊天大模型权重。

## 重建开发包

在仓库根目录使用 Python 3.12、[uv](https://docs.astral.sh/uv/) 和[飞牛 fnpack](https://developer.fnnas.com/docs/cli/fnpack/)。当前构建环境使用 uv 0.11.32、fnpack 1.3.4。后者可用 `fnpack --help` 查看版本。

```sh
# 可选，直接运行源码时在 models/ 准备三种语音模型
python3 scripts/prepare_model.py

# 构建时独立下载和校验模型，不读取工作区的 models/
./scripts/build.sh

# 已有全部或部分压缩包时，可为对应模型设置环境变量
KWS_ARCHIVE=/path/to/kws.tar.bz2 ASR_ARCHIVE=/path/to/asr.tar.bz2 TTS_ARCHIVE=/path/to/tts.tar.bz2 ./scripts/build.sh
```

脚本从零准备暂存目录，用 uv 校验哈希并选用 CPython 3.12、`x86_64-manylinux_2_28` 对应的二进制轮子。轮子装在包内 `app/vendor/`，不会修改当前 Python 环境。去掉 uv 生成的本机命令行入口及对应 RECORD 行，保留元数据、许可证和库文件。检查动态库 ELF 架构后，执行 `fnpack build --nosign`。构建完成更新 `dist/package/` 和 `dist/heybox-<版本>-x86-dev.fpk`，这两处仅放生成物。已锁定依赖和模型来源，打包时间等元数据可能影响整包哈希。

仅在主动升级依赖时重生成锁文件，并重新检查轮子、许可和实机兼容性。

```sh
uv pip compile requirements.txt --python-version 3.12 --python-platform x86_64-manylinux_2_28 --generate-hashes -o requirements-linux.lock
```

## 随包内容

| 组件 | 用途 | 本次核对的声明及随附文件 |
| --- | --- | --- |
| [ios27-design-system](https://github.com/seunghan91/ios27-design-system/tree/a112a1b76f57435ad223d926a948d88e12f4a8e7) | 通过 HeyPlay 面板复用并改编开关、玻璃按钮与悬浮栏样式 | MIT，Copyright (c) 2026 Dcode Labs (Seunghan Kim)。完整许可随包保存在 `app/heybox/LICENSE.ios27.txt` |
| [hermes-satellite](https://github.com/duaneoca/hermes-satellite/blob/c97cf5b479c872c908a9f4e60d78b901fe24a5db/src/hermes_satellite/core/speech_text.py) 的 make_speakable | 改写为中文朗读前处理，过滤围栏代码、链接地址、部分思考标签和列表符号，限制长度 | MIT，Copyright (c) 2026 Duane Pinkerton。完整声明随代码放在 `app/heybox/hermes-satellite-LICENSE.txt`。没有引入 Hermes 或 OpenClaw 运行时 |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 及 sherpa-onnx-core 2.0.4 | 本地唤醒、识别与合成 | 均声明 Apache-2.0。主轮子附 `sherpa_onnx-2.0.4.dist-info/licenses/LICENSE`，core 的 METADATA 声明该许可，未发现独立 LICENSE |
| [pypinyin](https://github.com/mozillazg/python-pinyin) 0.56.0 | 本地将自定义中文唤醒词转换成带调声母和韵母序列 | MIT，附 `pypinyin-0.56.0.dist-info/licenses/LICENSE.txt` |
| [miniaudio](https://github.com/irmen/pyminiaudio) 1.73 | 录音、解码、输出 | MIT，随附 LICENSE 包含 Python 绑定、miniaudio 与 stb_vorbis 署名 |
| [webrtcvad-wheels](https://github.com/daanzu/py-webrtcvad-wheels/blob/master/LICENSE) 2.0.14.post1 | 语音活动检测 | 包装代码 MIT，WebRTC 部分附三条款 BSD 声明 |
| [NumPy](https://github.com/numpy/numpy) 2.2.6 | 样本数组处理 | BSD，保留 `numpy-2.2.6.dist-info/LICENSE.txt` 内的第三方说明及子目录许可 |
| [CFFI](https://pypi.org/project/cffi/2.1.1/) 2.1.1、[pycparser](https://pypi.org/project/pycparser/3.12/) 3.12 | miniaudio 依赖 | 轮子分别声明 MIT-0、BSD-3-Clause，保留两者的 `dist-info/licenses/LICENSE` |

[中文 Zipformer KWS](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html) 使用[上游的 WenetSpeech 3.3M 压缩包](https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2)。原始压缩包 SHA-256 为 `b2f7c89690dc8ce4c6ed6afeab7cd800c36ad1421fb6b6302b4a4b194cf7f35f`。包内 README 标注 Apache License 2.0。保留原 README、tokens.txt，选取 epoch-12-avg-2-chunk-16-left-64 的 INT8 encoder、decoder、joiner，仅缩短文件名，放到 `app/models/kws/`。未打包训练数据、测试录音或其他模型版本。Apache-2.0 全文随 sherpa-onnx 轮子提供。

[Zipformer 中文 ASR 14M](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23/tree/204ad334e2e683fd295359930cc16fc0432a23ac) 的[官方包](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23.tar.bz2) SHA-256 为 `2cbd71b640d9c37d3784f29367333a4577b0398b62e9deeed418170b081cba8b`。归档与模型卡标注 Apache-2.0。保留 README、tokens 和 epoch-99-avg-1 的三份 INT8 文件，放到 `app/models/asr/`。

[AISHELL-3 VITS](https://huggingface.co/csukuangfj/icefall-tts-aishell3-vits-low-2024-04-06/blob/57345c004e13ed640e408c4c29ab56187b18f065/README.md) 的[官方包](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-icefall-zh-aishell3.tar.bz2) SHA-256 为 `ab468db3a3308cdd861495e0db2f25d79418a0c00639f74944c7cdf5dd8c6ec1`。模型卡标注 Apache-2.0，打包的 model.onnx 与上游 exp/vits-epoch-960.onnx 的 SHA-256 相同。保留 model、lexicon、tokens、speakers 和 phone、date、number 三份 FST，放到 `app/models/tts/`。使用说话人编号 21。

## 发布前仍须核对

- sherpa 轮子含 `libonnxruntime.so` 和 `sherpa_onnx.libs/libasound-*.so*`。尚未逐一匹配实际构建版本与 [ONNX Runtime 许可](https://github.com/microsoft/onnxruntime/blob/main/LICENSE)、[第三方声明](https://github.com/microsoft/onnxruntime/blob/main/ThirdPartyNotices.txt)、[ALSA 许可](https://github.com/alsa-project/alsa-lib/blob/master/COPYING)。公开分发前核对并补齐实际版本的第三方声明和所需源码或获取方式。
- NumPy 的 Linux 轮子含 OpenBLAS、LAPACK、libgfortran 与 libquadmath。随附文件列明 GCC 运行库例外、LGPL 等条款，须对照实际打包的共享库复核再分发条件。以上是文件盘点，尚未完成发布许可审核。
- 飞牛 Python 3.12 运行时、声卡与设备权限、[音桥](https://github.com/qianlipp/fn-music-bridge)及飞牛音乐由 NAS 单独提供。对话端点和可选的外部语音端点单独部署或配置，推理框架、模型权重及云服务的许可和数据处理条款各自核对。打包过程不连接这些服务。
- 在目标 fnOS 上验证动态加载、麦克风与扬声器、安装升级和停启。正式包另外完成[开发者签名](https://developer.fnnas.com/docs/quick-started/app-signing/)，调试包不能直接上架。

## 可选天气服务与城市数据

- `app/heybox/cities.txt` 取自 [GeoNames](https://www.geonames.org/) 的 [cities15000](https://download.geonames.org/export/dump/cities15000.zip)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 许可使用。本版摘选 378 个地点，整理为简体中文常用名，经纬度四舍五入到小数点后两位。源压缩包 SHA-256 为 `5f51364a6f016c6a957c30716a0bd2a358bd949e8f089b636e9e47fe7f1edcee`。
- 预报数据来自 [Open-Meteo](https://open-meteo.com/)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 将天气代码转为中文，温度和概率取整。预报数据未随包分发。默认关闭，设置城市后才可查询。公共免费接口仅限非商业用途，参见[条款](https://open-meteo.com/en/terms)与[用量限制](https://open-meteo.com/en/pricing)。商业部署需另行安排有相应授权的服务。
