# 外接 sherpa-onnx 实时语音识别

已有另一台电脑运行 sherpa-onnx 在线识别服务时，HeyBox 可以在说话过程中逐帧发送音频。唤醒检测仍在 NAS 上进行。要把识别也留在 NAS 上，保持[内置中文识别](stream-local.md)开启即可。

## 在面板上接入

1. 打开「识别与合成」，开启「全双工语音对话」，关闭「使用内置中文识别 · Zipformer」。
2. 「服务地址」填写在线服务的完整 WebSocket 地址。例如局域网电脑用 `ws://192.168.1.20:6006/`，带 TLS 的反向代理用 `wss://voice.example.org/asr`。程序保留填写的路径，不追加接口后缀。地址不能包含账号、查询参数或片段。
3. 由服务端选择识别模型。「模型名称」可保留原值。只有网关要求 Bearer 认证时才填 API Key，更换地址后请重填。WebSocket 识别无需开启「整句上传，分段返回转写 · SSE」，该选项仅适用于 [HTTP 识别](stream-remote.md)。
4. 点击「应用更改」，唤醒后说「现在几点了」。若无法识别，请确认服务端启用在线识别，接收 16 kHz 单声道浮点音频，且反向代理允许 WebSocket 升级。要关闭全双工，请先切回内置识别或 HTTP 识别。

连接遵循[现有网络设置](setup.md#本机与局域网)。`ws://` 仅限本机或可信局域网，音频与握手凭据均为明文。公网必须使用 `wss://`，系统会检查证书及主机名。客户端直接连接所选网络对应的目标，不使用系统代理，不跟随重定向。不要将无鉴权的识别服务直接暴露到公网。

## 协议和故障处理

- 每次唤醒后检测到有效语音才开始一条新连接。客户端把每帧 20 毫秒的 PCM16 归一化为 320 个小端 float32 样本，逐帧发二进制消息，不带 WAV 头。可选密钥仅在握手的 `Authorization: Bearer` 头发送。说完后发送文本 `Done`。
- 服务端以 JSON 文本返回 `text` 和 `segment`。同一段的后续文本可修订前一次结果，换段后保留之前的文字。中间结果仅供可选的本机回调使用。只有识别完整结束后，最终文字才会交给音箱执行。
- 兼容[官方 C++ 在线服务](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/sherpa-onnx/csrc/online-websocket-server-impl.cc)返回的 `Done!`，也兼容[官方 Python 在线服务](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/python-api-examples/streaming_server.py)收到 `Done` 后发送最终 JSON 并正常关闭连接。音频格式参照[上游文件客户端](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/python-api-examples/online-websocket-client-decode-file.py)。离线文件识别服务和其他厂商的实时协议需要各自的适配。
- 单轮录音最多 15 秒，整次识别最多等待 45 秒。接收队列的高水位为 8 帧，单条消息上限 64 KiB，累计 JSON 上限 1 MiB。取消会关闭已建立的连接并丢弃结果，已传出的音频无法撤回。系统解析地址或建立 TCP 连接时，音箱可先停止等待，后台任务最多同时保留四个。失败后不自动重发。

## 开发机复核

在仓库根目录运行以下命令。测试使用临时回环端口，覆盖双向收发、分段修订、结束标记、异常断线、超时、取消、地址固定、认证和拒绝重定向。TLS 主机名传递通过模拟连接检查。

```sh
.venv/bin/python -B -m unittest tests.test_online_asr
```

另做了两项独立的本机联调。

- 在回环地址用 websockets 16.0 运行 sherpa-onnx v2.0.4 的 `StreamingServer.handle_connection` 与 `stream_consumer_task`，跳过示例网页与静态资源加载，识别器使用随包的中文 Zipformer 14M。macOS 合成的「播放测试歌曲」「暂停音乐」「为什么天空是蓝色的」均在送完全部音频前收到中间结果，最终文字均与输入一致。
- 临时 WSS 服务使用仅匹配测试域名的证书。客户端拒绝了未信任的证书。仅在测试进程内信任该证书后，域名匹配时识别成功，域名不匹配时仍拒绝连接。

测试使用加速送帧，未连接实际 NAS、局域网服务或云端网关，也未测试现场声学效果。
