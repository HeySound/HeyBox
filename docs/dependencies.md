# HeyBox 安装包依赖与来源

本清单对应 x86_64 Linux、CPython 3.12 和 `requirements-linux.lock`。GitHub 提供的完整打包工程不含飞牛开发者签名、API 密钥、用户录音、曲库或聊天大模型权重。

## 重建安装包

已有[完整工程](local-build.md)时可直接本机打包。若从源码重建，按下文准备工具和依赖。

在仓库根目录使用 Python 3.12、Go 1.23 或更新版本、[Rust 工具链和 musl 目标](#本地中文合成程序)、[uv](https://docs.astral.sh/uv/) 和[飞牛 fnpack](https://developer.fnnas.com/docs/cli/fnpack/)。本次重建使用 Rust 1.101.0、Go 1.27.5、uv 0.11.32、fnpack 1.3.4。后者可用 `fnpack --help` 查看版本。

```sh
# 可选，直接运行源码时准备唤醒、识别与原声模型
python3 scripts/prepare_model.py

# 构建时独立下载和校验模型，不读取工作区的 models/
./scripts/build.sh

# 已有全部或部分压缩包时，可为对应模型设置环境变量
KWS_ARCHIVE=/path/to/kws.tar.bz2 ASR_ARCHIVE=/path/to/asr.tar.bz2 TTS_ARCHIVE=/path/to/tts.tar.bz2 ./scripts/build.sh
```

1.1.0 起随包提供独立的 `app/bin/heybox-music`，源自[音桥](https://github.com/qianlipp/fn-music-bridge)的只读子集，沿用 AGPL-3.0。详见[变更、原始来源和构建说明](../bridge/README.md)。仅使用 Go 标准库，关闭 CGO 和网络模块下载。应用内「飞牛音乐 → 内置音桥源码与许可」提供 `app/notices/heybox-music-source.zip`，含对应版本源代码、构建脚本、上游声明及 Go 许可。发布工程检查会在临时目录重新构建，逐字节核对二进制和源码包。打包完成后可在不安装 Go 的 NAS 上运行。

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
| [pywebrtc-audio](https://github.com/strands-labs/pywebrtc-audio) 0.2.0 | WebRTC 音频处理与回声消除 | Apache-2.0，保留轮子内的 LICENSE 和 NOTICE。原生依赖声明见随包 notices 目录 |
| [websockets](https://github.com/python-websockets/websockets) 16.0 | 外接实时识别 | BSD-3-Clause，保留轮子内的 LICENSE |
| [NumPy](https://github.com/numpy/numpy) 2.2.6 | 样本数组处理 | BSD，保留 `numpy-2.2.6.dist-info/LICENSE.txt` 内的第三方说明及子目录许可 |
| [CFFI](https://pypi.org/project/cffi/2.1.1/) 2.1.1、[pycparser](https://pypi.org/project/pycparser/3.12/) 3.12 | miniaudio 依赖 | 轮子分别声明 MIT-0、BSD-3-Clause，保留两者的 `dist-info/licenses/LICENSE` |

[中文 Zipformer KWS](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html) 使用[上游的 WenetSpeech 3.3M 压缩包](https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2)。原始压缩包 SHA-256 为 `b2f7c89690dc8ce4c6ed6afeab7cd800c36ad1421fb6b6302b4a4b194cf7f35f`。包内 README 标注 Apache License 2.0。保留原 README、tokens.txt，选取 epoch-12-avg-2-chunk-16-left-64 的 INT8 encoder、decoder、joiner，仅缩短文件名，放到 `app/models/kws/`。未打包训练数据、测试录音或其他模型版本。Apache-2.0 全文随 sherpa-onnx 轮子提供。

[Zipformer 中文 ASR 14M](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23/tree/204ad334e2e683fd295359930cc16fc0432a23ac) 的[官方包](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23.tar.bz2) SHA-256 为 `2cbd71b640d9c37d3784f29367333a4577b0398b62e9deeed418170b081cba8b`。归档与模型卡标注 Apache-2.0。保留 README、tokens 和 epoch-99-avg-1 的三份 INT8 文件，放到 `app/models/asr/`。

[AISHELL-3 VITS](https://huggingface.co/csukuangfj/icefall-tts-aishell3-vits-low-2024-04-06/blob/57345c004e13ed640e408c4c29ab56187b18f065/README.md) 的[官方包](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-icefall-zh-aishell3.tar.bz2) SHA-256 为 `ab468db3a3308cdd861495e0db2f25d79418a0c00639f74944c7cdf5dd8c6ec1`。模型卡标注 Apache-2.0，打包的 model.onnx 与上游 exp/vits-epoch-960.onnx 的 SHA-256 相同。保留 model、lexicon、tokens、speakers 和 phone、date、number 三份 FST，放到 `app/models/tts/`。使用说话人编号 21。

## 本地中文合成程序

1.2.0 增加可选的陆川音色。现成的 fnpack 工程已包含编译产物和模型。只有从源码构建才需要 Cargo、rustc 与 `x86_64-unknown-linux-musl` 标准库。使用 rustup 的构建机可执行以下命令。

```sh
rustup target add x86_64-unknown-linux-musl
cargo fetch --locked --manifest-path native/mili/Cargo.toml
./scripts/build.sh
```

[构建脚本](../scripts/build_voice.py) 使用 [Cargo.lock](../native/mili/Cargo.lock) 固定版本、静态链接 musl、重映射本机路径并检查 Linux ELF 架构。随包的 `app/notices/heybox-mili-source.zip` 包含适配器、构建脚本和 Rust 标准库声明。构建脚本读取工具链附带的声明，路径为 `rustc --print sysroot` 下的 `share/doc/rust/COPYRIGHT-library.html`。发布工程重新构建两个辅助程序，检查源码压缩包、二进制内容以及模型目录摘要。

| 组件 | 版本、来源及声明 |
| --- | --- |
| 中文前端 | [mili-tts 03ea40c](https://github.com/kevinzhow/mili-tts/tree/03ea40c0c4fb2c9403ba76f497219a663e96d35f) 的 zh_frontend，启用 neural-yomi。保留 Apache-2.0 和上游 NOTICE、分词及拼音词典声明。 |
| 推理与 GGUF | [chibi-core 与 chibi-tts 114bf31](https://github.com/kevinzhow/chibi_tts_flutter/tree/114bf3142e45d5c21ad97385ec8c7d8a7a0c151d)。保留上游 Apache-2.0、NOTICE 和 Rust 依赖许可，静态链接 [musl 1.2.5](https://musl.libc.org/releases/musl-1.2.5.tar.gz)。 |
| 声学与读音模型 | [mili-tts 权重 5e3e9c7](https://huggingface.co/kevinzhow/mili-tts/tree/5e3e9c79d4d21f04d1265e3c804919a327c05246) 中的陆川 Q8_0 和中文读音 Q8_0，分别为 5,054,720 和 3,003,648 字节，保留权重的 Apache-2.0 与 NOTICE。 |

完整声明在 [docs/notices/mili](notices/mili/) 和安装包 `app/notices/mili` 中。适配层只调整部分读音、停顿与音量，不改权重。NAS 运行时只用本地文件和匿名管道。构建机可设置 `MILI_MODELS` 指向保留上游两级目录结构的本地模型根目录。未设置时从上述固定版本下载。两种路径均校验精确大小和 SHA-256。

```text
52a472d3fd8bb9e5ace8933175054f165fe993551ee9b67573cf2f334b129ddc  mili-tts-zh/mili-tts-zh-luchuan-q8_0.gguf
fb2c694ef77499d2764ba3dc23f904cedc418f1d611543b41b36e54754bfa476  mili-yomi-zh/mili-yomi-zh-q8_0.gguf
```

## 轮子中的原生库

[第三方声明索引](notices/README.txt)列出安装路径、源包名称、哈希、许可全文位置与上游构建方式。构建脚本把整个 `docs/notices/` 放到 `app/notices/`。下面的核对仅适用于本版锁定的 Linux x86_64 轮子。

| 轮子中的库 | 版本与核对依据 | 随包声明 |
| --- | --- | --- |
| ONNX Runtime | [sherpa-onnx 2.0.4 构建配置](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/cmake/onnxruntime-linux-x86_64.cmake) 指向 1.28.2。实际 `libonnxruntime.so` 与该 ZIP 内的库 SHA-256 一致 | [MIT 许可](notices/onnxruntime-LICENSE.txt)与[第三方声明](notices/onnxruntime-ThirdPartyNotices.txt)来自 [Microsoft v1.28.2](https://github.com/microsoft/onnxruntime/tree/v1.28.2) |
| Eigen | [ONNX Runtime 固定的提交](https://github.com/microsoft/onnxruntime/blob/v1.28.2/cmake/deps.txt#L24)及[补丁](https://github.com/microsoft/onnxruntime/blob/v1.28.2/cmake/external/eigen.cmake) | MPL 2.0 全文见 ONNX Runtime 第三方声明，源码和补丁链接见[声明索引](notices/README.txt) |
| ALSA Library | [Linux 轮子构建流程](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/.github/workflows/build-wheels-linux.yaml#L88-L95) 使用 [alsa-lib v1.2.12](https://github.com/alsa-project/alsa-lib/tree/v1.2.12)，与库内版本一致 | [LGPL 2.1](notices/LGPL-2.1.txt)，另提供源码 |
| sherpa-onnx 其他组件 | 按 [v2.0.4 CMake 配置](https://github.com/k2-fsa/sherpa-onnx/tree/v2.0.4/cmake)选择对应版本 | [pybind11、JSON、OpenFst 等](notices/sherpa-onnx-components.txt)与 [Kaldi 相关声明](notices/kaldi-LICENSE.txt) |
| OpenBLAS 及 LAPACK | [NumPy 2.2.6](https://github.com/numpy/numpy/blob/v2.2.6/requirements/ci_requirements.txt) 固定 [scipy-openblas64 0.3.29.0.0](https://pypi.org/project/scipy-openblas64/0.3.29.0.0/)，其 Linux 库与实际打包库的 ELF Build ID 一致 | NumPy 许可文件内的 OpenBLAS 和 LAPACK 条款 |
| libgfortran 与 libquadmath | 与 [CentOS 7.9.2009](https://vault.centos.org/7.9.2009/os/x86_64/Packages/) 的 `libgfortran5-8.3.1-2.1.1.el7` 及 `libquadmath-4.8.5-44.el7` 逐一比对，ELF Build ID 和改名前的文件哈希前缀均匹配 | NumPy 许可文件内的 GPL 3、GCC 运行库例外 3.1 及 libquadmath 声明，另附 LGPL 2.1 和两个源码包 |
| libffi | [CFFI 2.1.1](https://github.com/python-cffi/cffi/blob/v2.1.1/.github/workflows/ci.yaml#L167-L180) 静态链接 libffi 3.4.6 | [MIT 许可](notices/libffi-LICENSE.txt) |

## 提供对应源码

发布 Linux 完整工程或安装包时，将下列命令准备的三个源包作为独立附件，与安装包放在同一下载位置，向获得安装包的人提供同等下载权限。保留原文件名和内容。源码约 207 MiB，安装、运行 HeyBox 均无需下载。以离线介质交付时一同提供这三个文件。保留 LGPL 库的替换能力以及修改和调试权利。

```sh
# 放在安装包和仓库之外。已有同名文件只做校验，不覆盖。
python3.12 scripts/prepare_notice_sources.py --output ../heybox-sources

# 在发布前或取得附件后离线复核
python3.12 scripts/prepare_notice_sources.py --output ../heybox-sources --verify
```

脚本按文件大小和 SHA-256 复核。两个 CentOS 源码 RPM 的校验值来自[原仓库元数据](https://vault.centos.org/7.9.2009/os/Source/repodata/repomd.xml)，包含源码、构建说明与补丁。升级任何轮子时重新比对实际库和附件，不沿用旧版本的检查结论。

## 外部依赖与发布检查

- 飞牛 Python 3.12 运行时、声卡与设备权限及飞牛音乐由 NAS 单独提供。使用独立 OpenSubsonic 模式时才需要另装音桥。对话端点和可选的外部语音端点单独部署或配置，推理框架、模型权重及云服务的许可和数据处理条款各自核对。打包过程不连接这些服务。
- 在目标 fnOS 上验证动态加载、麦克风与扬声器、安装升级和停启。如需提交飞牛应用中心，另行完成[开发者签名](https://developer.fnnas.com/docs/quick-started/app-signing/)，调试包不能直接上架。

## 可选天气服务与城市数据

- `app/heybox/cities.txt` 取自 [GeoNames](https://www.geonames.org/) 的 [cities15000](https://download.geonames.org/export/dump/cities15000.zip)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 许可使用。本版摘选 378 个地点，整理为简体中文常用名，经纬度四舍五入到小数点后两位。源压缩包 SHA-256 为 `5f51364a6f016c6a957c30716a0bd2a358bd949e8f089b636e9e47fe7f1edcee`。
- 预报数据来自 [Open-Meteo](https://open-meteo.com/)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 将天气代码转为中文，温度和概率取整。预报数据未随包分发。默认关闭，设置城市后才可查询。公共免费接口仅限非商业用途，参见[条款](https://open-meteo.com/en/terms)与[用量限制](https://open-meteo.com/en/pricing)。商业部署需另行安排有相应授权的服务。
