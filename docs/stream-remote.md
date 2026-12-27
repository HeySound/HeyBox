# 外接服务的流式问答与语音

**先用普通问答确认地址和模型，再按服务能力逐项开启流式选项。** 只有 Windows 电脑跑问答时，识别和合成都可留在 NAS。已有 [Windows 局域网网关](windows.md#已有网关与流式问答)可以继续使用普通 JSON 问答。

## 管理面板

1. 在「识别与合成」确认「全双工语音对话」已开启，点「应用更改」。关闭全双工会暂停下面三项 HTTP 流式功能。
2. 在「智能问答」选择「AI 模式 · 直连模型」，填好服务地址和模型名。先保存并测试普通问答。服务支持 SSE 后，再开启「流式回答 · 需支持 SSE」，保存并重新运行「测试两轮问答」。测试将通过已选协议发送两条固定问题，可能计费。耗时统计到每轮完整结束，不代表首声延迟。「检查模型目录」只核对模型名。OpenClaw 使用独立的问答通路。
3. 要接外部识别或合成服务，在「识别与合成」单独关闭对应的内置选项，再输入服务地址、模型和所需凭据。外部识别服务会收到唤醒后的指令录音，合成服务会收到朗读文本。只启用自己信任的服务。

三个 HTTP 流式选项默认均关闭，彼此独立。服务地址填到接口前缀，例如 `http://127.0.0.1:8000/v1`。HeyBox 自动追加下表中的路径。某项不兼容时关闭对应选项即可。一次流式请求失败后，HeyBox 不会自动改协议重发，避免重复计费和重复朗读。

| 面板选项 | 开启时的请求和返回 | 关闭时 |
| --- | --- | --- |
| 流式回答 `stream_chat` | `POST /chat/completions`，JSON 带 `stream: true`，返回 SSE 文本增量 | JSON 完整回答 |
| 整句上传，分段返回转写 `stream_asr` | `POST /audio/transcriptions`，multipart 表单带 `stream=true`，返回 SSE 转写事件 | JSON 完整转写 |
| 流式语音 `stream_tts` | `POST /audio/speech`，JSON 带 `response_format: "pcm"`，按块读取音频 | 每次合成请求返回完整 WAV |

## 服务需要支持的格式

- **文字问答**按 [Chat Completions SSE 事件](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events/)解析 `text/event-stream`。只取 `choices[0].delta.content`，忽略独立推理字段，过滤被 `think`、`thinking`、`analysis`、`reasoning` 标签包围的内容。先等待首句边界、思考结束标签或流结束，再交付正文。遇到工具调用、异常终止或缺少 `data: [DONE]` 时，不将这轮写入对话。若服务把未标记的思考文字当作普通正文，客户端无法可靠区分，应先在服务端禁用或分离思考输出。
- **HTTP 语音识别**按[文件转写](https://developers.openai.com/api/docs/guides/speech-to-text)流程，在说完后一次上传 16 kHz 单声道 PCM16 WAV。程序可从 `transcript.text.delta` 取得累计中间文本，只有 `transcript.text.done` 中的完整 `text` 才用于执行指令。要在说话期间逐帧送入模型，可用[内置识别](stream-local.md)或[实时 WebSocket 识别](online-asr.md)。使用 `ws://` 或 `wss://` 时不走 HTTP 转写接口。
- **语音合成**按[原始 PCM 格式](https://developers.openai.com/api/docs/guides/text-to-speech)接收 24 kHz、单声道、有符号 16 位小端数据，无文件头。支持 `audio/pcm`、`audio/x-pcm`、`audio/raw` 和 `application/octet-stream`。每收齐 9,600 字节就封装成一份可独立解码的 200 毫秒 WAV 交给播放器，结束时处理余下的完整样本。无头 PCM 无法自动判断真实采样参数，请先核对服务设置。回答可能分成多次合成请求，服务端一次性返回所有数据或代理缓冲整个响应都会推迟首声。

## 中断、网络和上下文

直连问答保留最多四轮、每轮五分钟的本机内存上下文。再次唤醒打断播报时，即使模型已答完，这一轮也不会传给下个问题。说「新对话」可清除本机问答上下文。已传给外部服务的内容和已产生的费用由服务商处理。

HTTP 和 HTTPS 复用[现有网络策略](setup.md#本机与局域网)，不读取系统代理，不跟随重定向。HTTP 明文只限本机和可信局域网，公网须用 HTTPS。全双工通路的每次 HTTP 模型请求最多等待 60 秒，JSON 或 SSE 上限 1 MiB，单个 SSE 事件最多 64 KiB，音频响应最多 16 MiB。Windows 网关另有 55 秒上游时限。

取消时停止消费响应并关闭已建立的连接。若系统仍在解析地址、建连或 TLS 握手，语音线程会先退出等待。后台请求在建连后重新检查取消状态，不再发送过期正文。同时进行的后台 HTTP 请求最多六个。服务端收到断开通知后的停止时间取决于其实现。

## 开发机复核

在仓库根目录运行下列命令，需要 Python 3.12 和 Go 1.23 或以上版本。

```sh
.venv/bin/python -B -m unittest tests.test_stream_remote
export HEYBOX_TEST_PYTHON="$PWD/.venv/bin/python"
(cd scripts/windows/gateway && go vet ./... && go test -count=1 ./...)
```

测试只在本机回环端口启动临时模拟服务。覆盖分块中文和思考标签、首句提前交付、PCM 分块、转写终态、取消、超时、截断与重定向，并通过 Python 客户端和 Go 网关检查 JSON 与 SSE 两轮问答。测试不打开麦克风、连接 NAS 或调用付费模型。真实服务兼容性、显卡耗时和音箱首声需另行验证。
