# 飞牛上的 AI 音箱能复用什么

2026-12-27 调研。目标是坐在 NAS 旁边直接说话，听见接在 NAS 上的音箱回答或播放飞牛曲库。最接近的现成方案分为两类。一类已经能在 Linux 上听和说，另一类已经能控制飞牛音乐。把两者连起来的关键是本机声卡、回声处理和一套有稳定认证方式的曲库接口。

## 同类项目

关于现有智能体、开源语音模块和 HeyPlay 的追加调研见[音箱控制与外部 Agent](agents.md)。下表保留最初针对 Linux 语音助手的比较。

| 项目 | 现成能力 | 对 HeyBox 的取舍 |
| --- | --- | --- |
| [Linux Voice Assistant](https://github.com/OHF-Voice/linux-voice-assistant) · [行为说明](https://github.com/OHF-Voice/linux-voice-assistant/blob/main/docs/behavior.md) | Linux 音频设备、本地唤醒、播放时降低音乐音量、接入 Home Assistant Assist | **最接近直连硬件的体验**。借鉴播放状态切换。已有 HA 的家庭可以优先试这条路线，独立音箱没必要先部署 HA |
| [QSmartAssistant](https://github.com/xinhecuican/QSmartAssistant) | 模块化中文离线语音助手，可替换唤醒、识别、合成及技能 | 借鉴本机分层。完整移植还要处理 Qt 和各引擎的原生依赖 |
| [py-xiaozhi](https://github.com/huangjunsen0406/py-xiaozhi/blob/main/README.zh.md) | Python 客户端、Sherpa 唤醒、WebRTC 音频处理与混音 | 回声处理的重点参考，完整客户端仍要配套小智服务 |
| [wukong-robot](https://github.com/wzpan/wukong-robot) | 中文对话、插件、可替换语音与对话供应商 | 借鉴本地命令优先和多供应商配置。只给固定的音乐操作权限 |
| [rpi-voice-assistant](https://github.com/haveyouwantto/rpi-voice-assistant) | 本地 ONNX 语音处理和远端对话分工 | 接近小主机预算。NAS 版改用独立模型端点，可让 GPU 交给其他推理进程管理 |
| [TrackFerry](https://github.com/madrays/trackferry) | 飞牛音乐、智能音箱、AI 等多端生态 | 已有小爱音箱可比较该路线。这里需要普通麦克风直接接 NAS |
| [open-xiaoai-kws](https://github.com/idootop/open-xiaoai-kws) | 小爱音箱自定义中文唤醒 | 依赖专用音箱和相应系统改造，不作为通用外设前提 |
| [Home Assistant Assist](https://contributors.home-assistant.io/core/internals/assist-pipelines/) | 唤醒、识别、意图和合成分段执行 | 分段便于判定失败的是声卡、识别、曲库、聊天还是合成。保留后续 HA 适配空间 |

以上是上游资料对比，未逐一安装这些系统。首版不复制它们的业务代码，直接使用下文的引擎、协议和模型。

## 如何调用飞牛音乐

[飞牛开放平台目录](https://developer.fnnas.com/llms.txt)与 [API 概览](https://developer.fnnas.com/api/overview/)在本次核查中没有列出对外的曲库搜索和音频流 API。不能据此推断所有版本均不支持。也没有把 Subsonic 视为飞牛音乐自带功能。

| 路线 | 证据与限制 | 判断 |
| --- | --- | --- |
| 独立安装[音桥](https://github.com/qianlipp/fn-music-bridge) | [1.0.7 清单](https://github.com/qianlipp/fn-music-bridge/blob/ad9ce203cbb7fdb54f9404a7abb2df605893f388/package-src/manifest) 依赖 trim.music。上游面向 x86_64、fnOS 1.2.0300 起。先在桥内绑定有曲库权限的账号 | **首选**。按 OpenSubsonic 客户端开发。音桥是独立 AGPL-3.0 项目，未打入 HeyBox |
| [社区 Web 接口](https://github.com/seasonyuu/FnMusic/blob/main/api.md) | 社区资料明确标为非官方，飞牛升级可能影响路径、认证与返回字段 | 不把变动频繁的 Web 细节写进音箱主程序 |
| [FnMusic MCP](https://github.com/JDI235/FnMusic-mcp) | 适合查询、整理曲库。管理工具列表不能保证有音频流或 NAS 本机播放能力 | 查询与发声分开验收，首版无需赋予模型改库权限 |
| 挂载音乐目录后自己扫描 | 可自建索引，但要再处理用户授权、重复曲目、元数据及歌单同步 | 与用户想直接用飞牛音乐的目标有偏差 |

核对过音桥 [路由及 POST 参数](https://github.com/qianlipp/fn-music-bridge/blob/ad9ce203cbb7fdb54f9404a7abb2df605893f388/service/internal/service/server.go#L172-L208)、[账号验证](https://github.com/qianlipp/fn-music-bridge/blob/ad9ce203cbb7fdb54f9404a7abb2df605893f388/service/internal/service/auth.go#L41-L69) 与 [测试样例](https://github.com/qianlipp/fn-music-bridge/blob/ad9ce203cbb7fdb54f9404a7abb2df605893f388/service/internal/service/server_test.go)。按 ping → [search3](https://opensubsonic.github.io/docs/endpoints/search3/) → [stream](https://opensubsonic.github.io/docs/endpoints/stream/) 取回授权曲目，HeyBox 在 NAS 解码和输出。暂停、继续与停止由本机播放器处理。此方式不改变其他手机或网页播放器的当前播放状态。音桥默认端口 14040 可改，检查防火墙，客户端连回环也不代表桥只监听本机。

## 为什么这样选语音栈

- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 的[中文 Zipformer KWS](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html)只有约 330 万参数，CPU 常驻，使用拼音词表。WenetSpeech 模型压缩包内 README 标注 Apache License 2.0。[openWakeWord](https://github.com/dscripka/openWakeWord#license) 自带预训练模型偏英语，且有非商用限制。唤醒效果须逐个词和现场环境测量。
- [WebRTC VAD](https://github.com/daanzu/py-webrtcvad-wheels) 用短帧判断说话起止。音乐、电视人声以及风扇噪声都会影响分割。它没有消回声能力。
- [miniaudio](https://github.com/irmen/pyminiaudio) 处理 ALSA 录放、重采样和 MP3、FLAC、WAV、Ogg Vorbis 解码。避免依赖系统预装 arecord、aplay、FFmpeg。先验带硬件回声消除的同一只 USB 会议音箱，再验分体麦克风和有源音箱。多个应用独占同一声卡会冲突。
- [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR)、[Ollama](https://docs.ollama.com/api/openai-compatibility) 和 [vLLM-Omni TTS](https://docs.vllm.ai/projects/vllm-omni/en/stable/serving/speech_api/) 可以分别承担中文转写、聊天和合成。[Speaches](https://github.com/speaches-ai/speaches) 是另一种语音服务。独立填地址、模型和凭据，允许例如仅对话走云端。模型权重、显存、CUDA、许可证由相应部署单独核实。
- [飞牛原生应用](https://developer.fnnas.com/docs/examples/native)可声明 Python 3.12 依赖，[统一网关](https://developer.fnnas.com/docs/core-concepts/gateway-registration)提供桌面入口，按[包用户权限](https://developer.fnnas.com/docs/core-concepts/privilege)申请 audio 组。推理服务用 GPU，音箱进程无需驱动绑定、显卡权限或内部曲库目录授权。

## 先验哪些风险

1. 先分别测麦克风和音箱，再同时打开。不出声时区分声卡占用、静音、权限和解码。没有采集节点时检查硬件或虚拟机的 USB 透传。
2. 用相同音量从 0.5、2、4 米各唤醒 20 次，比较安静、NAS 风扇满速、播放人声音乐三种场景。记录命中率、误唤醒次数/小时和说完到首声的 P50/P95，当前无实测结果。
3. 早期原型播歌时允许唤醒，命中即暂停，播报时暂停唤醒。1.0 已加入播放参考、WebRTC 回声消除和按唤醒词打断。若音乐里的人声仍会误触发，优先采用带硬件 AEC 的麦克风与扬声器组合，必要时按[回声处理参考](https://github.com/OHF-Voice/linux-voice-assistant/blob/main/docs/features.md)引入同步的播放参考。全双工打断仍需单独验证。
4. 实机用自己有权播放的曲库，核对同名歌曲、无权限账号、错误密码和桥服务离线。核验空结果不会改播无关内容，普通用户不能读配置或启用麦克风。
