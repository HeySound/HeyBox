# 开发验证记录

2026-12-27，macOS arm64、Apple M4、Python 3.12.13。以下结果用于判断哪些环节已经能在开发机运行。没有连接飞牛设备、接入个人账号或使用真实音乐。

## 0.2.0 的新增验证

| 检查项 | 结果 | 证据边界 |
| --- | --- | --- |
| 65 项 Python 测试 | 通过。覆盖问答关闭、音量解析与限幅、30 秒追问、上下文切换、凭据和 Gateway 请求、中文朗读整理。逐帧比对实际解码的 PCM 幅度和位置，含静音后仍可听提示与回答 | 内存中的 PCM 回调，没有用真实声卡或真人语音 |
| 普通话合成样本 | 3 个唤醒词与 1 句负例结果符合预期。识别“播放测试歌曲”“音量调到百分之三十”“再小一点”“暂停音乐”“为什么天空是蓝色的”“问助手为什么天空是蓝色的”，音量从 35% 到 30% 再到 20%，暂停状态跨问答保留 | Tingting 生成的输入，实际 VAD、Zipformer、VITS 和 miniaudio，模拟曲库、模型、Agent 和设备 |
| 上游 OpenClaw | 单独用 Node 26.10.0 和 npm openclaw 2026.12.21 的 startGatewayServer，隔离 HOME、凭据、工作区与网络。在本机回环未授权查询得到 401，授权得到 200 和 openclaw/heybox。实际 HeyBox 适配器完成三轮，模拟推理服务收到前两轮的连续历史，重置后只收到新问题 | 不是飞牛商店包，没有调用真人账号或真实模型。5 分钟轮换用模拟时钟测试。重置不验证历史删除 |
| 音桥、界面和原生包 | 重新运行上游音桥处理程序及跨语言测试，6 项通过。Edge 桌面选择设备并保存，390 像素窄屏验证独立助手凭据隐藏、关闭问答、无水平溢出。fnpack 构建后比对包内 1017 个应用文件和暂存目录，服务启停及音量、问答模式重启留存通过 | 沿用模拟飞牛曲库、设备与网关身份。未测试真实 Linux 动态库、GPU、远程服务或系统安装 |

网关测试时仅设置最小工具配置和拒绝规则，模拟后端仍看到了通用工具描述，测试端拒绝了这类请求。随后给模拟提供方加上 `compat.supportsTools=false`，再断言三轮均未收到工具字段内容。这个实验不能证明任意用户的网关没有工具权限。请按[助手隔离说明](agents.md)单独检查运行环境。

## 0.1.0 首版记录

| 检查项 | 实际覆盖 | 未验证 |
| --- | --- | --- |
| 33 项 Python 测试 | 识别、合成和对话请求格式，历史过期，音桥搜索和错误处理，声卡回调、音量和逐样本暂停恢复，身份和配置保护 | 真实显卡服务、云端账号与网络 |
| 语音样本 | 用 macOS Tingting 产生 3 个唤醒词、1 个无关句和 3 条指令。实际 KWS 检出了三个指定唤醒词，无关句没有唤醒。WebRTC VAD 加 Zipformer 正确转写“播放测试歌曲”“暂停音乐”“为什么天空是蓝色的”。模拟对话返回固定文本，VITS 生成非静音 WAV，miniaudio 解码到内存 | 真人发音、噪声、真实曲名和音箱出声。样本量太小，不能换算成产品唤醒率或字错率 |
| 语音质量 | 8 kHz VITS 能生成可解码的普通话音频。另把合成结果重采样后再交给内置 ASR，部分短句出现严重错字，如“暂停音乐”只识别出一个字 | 回转识别受到带宽、合成与识别三方影响，不能直接给音质打分。需真人盲听并与高采样率 TTS 比较 |
| 音桥互操作 | 核对上游 19 份 Go 源码和模块文件，运行 5 项上游测试及 1 项跨语言测试。真实音桥 HTTP 处理程序接收 9 次 POST，含 ping 3 次、search3 5 次、stream 1 次。检测已绑定、错误凭据、未绑定、中文歌手和曲名、无结果、歌手不符及返回音频完整性 | 音桥后面的飞牛音乐为模拟服务，取回的是 100 毫秒静音 WAV。曲库权限、实际编解码格式和大文件延迟需实机测量 |
| 管理页 | Edge 桌面和 390 像素窄屏，模拟设备与网关身份。检查了音频选择、保存、麦克风开关、密钥保存与移除、内置及外部模式切换 | 真实 fnOS 网关身份、套接字访问权限、实际声卡 |
| 原生包 | fnpack 1.3.4 构建开发 FPK。模拟服务验证重复启停、失效 PID、目录异常和套接字冲突。用构建目录的实际服务与启停脚本测试健康检查、管理页和配置重启留存 | 未执行 Linux 的 pidfd 分支、未在 macOS 加载 Linux 动态库。未经签名、安装或升级测试 |

fnOS 静态检查器对暂存包报告的两处 shell 调用位于 NumPy f2py 的编译诊断工具和 sherpa-onnx 的控制台清屏函数。检查了调用位置，HeyBox 没有调用这些功能，也不传入模型或用户输入。另两条提醒对应官方 Python 运行时路径与音频设备所需的 audio 附加组。仍需核对目标系统的实际运行时与组权限。

## 如何复现

准备好[构建依赖](dependencies.md)，在仓库根目录执行以下命令。语音样本检查额外依赖 macOS 中文语音 Tingting 和 FFmpeg，不会打开麦克风或扬声器。

```sh
uv venv --python 3.12
uv pip install -r requirements.txt
export PATH="$PWD/.venv/bin:$PATH"
python -m unittest discover -v
python scripts/prepare_model.py
python -m tests.speech_smoke
./tests/test_lifecycle.sh
./scripts/build.sh
./tests/test_package.sh
```

如已有自己的 16 kHz 单声道 PCM16 WAV 唤醒样本，可用 `python -m heybox wake-test sample.wav 你好小盒` 单独检查。

音桥回环用 Go 1.23 以上版本和带指定提交的上游 Git 检出。脚本将固定提交的 service 代码导出到临时目录，加入[Go 测试](../tests/bridge/heybox_test.go)并运行 [Python 客户端](../tests/bridge/heybox_probe.py)。本轮使用经 Git blob 核对的相同源文件在临时目录运行。

```sh
./tests/bridge/run.sh /path/to/fn-music-bridge
```

[固定上游版本](https://github.com/qianlipp/fn-music-bridge/tree/ad9ce203cbb7fdb54f9404a7abb2df605893f388) · [飞牛验收步骤](setup.md#实机验收清单)
