# HeyBox 自己负责什么，什么时候接 Agent

**接上麦克风和音箱后，HeyBox 自己管理每轮语音、播放队列和上下文。** 这部分就是音箱所需的轻量 harness。日常点歌、调音和普通问答都能独立完成。已有 OpenClaw 且需要它的会话能力时，可以把问题转给一个单独的语音助手。两条路径复用同一套中文语音模型和声卡。

## 从一句话到一个动作

```mermaid
flowchart TD
    A[本机监听唤醒词] --> B[暂挂音乐并播放提示音]
    B --> C[端点检测和语音识别]
    C --> D{HeyBox 识别意图}
    D -->|调音或查询| E[读取或调整音乐增益]
    D -->|点歌和切歌| F[音桥检索飞牛曲库并取流]
    D -->|播放控制| G[操作本机队列]
    D -->|报时、日期、帮助、播放状态| N[本机生成回答]
    N --> L
    D -->|其他问题| H{选择问答方式}
    H -->|直连| I[本地或云端模型]
    H -->|问助手开头| J[独立 OpenClaw 语音助手]
    H -->|基础模式| O[朗读本地引导]
    O --> M
    H -->|助手前缀不符| K[不转发问题]
    I --> L[整理为中文口语并合成]
    J --> L
    E --> M[按用户的播放状态恢复监听]
    F --> M
    G --> M
    K --> M
    L --> M
    M --> A
```

- [语音循环](../heybox/assistant.py)控制一问一答和播放中断。[控制逻辑](../heybox/harness.py)只从这次识别出的用户语句选择动作。模型给出“停止音乐”时，音箱只会朗读这句话。没有让模型在 NAS 上执行代码、读文件或循环挑选工具的入口。
- [音量解析](../heybox/volume.py)区分“播放《静音》”“怎么取消静音”和“音乐静音”。连续调音的上下文保留 30 秒，其他指令会结束它。例如刚说过“声音小一点”后，重新唤醒说“再小一点”就能继续调低。过期后不会猜测“小一点”指什么。
- 直连模型时每轮带上最多四轮未过期的问答。选独立助手时只发当前问题和随机会话标识，历史由它维护。选“基础模式”时，时间、日期、星期、播放状态、帮助、点歌、播放和音量等指令由本机规则处理，不请求模型或网关。外部语音识别和外部语音合成是独立选项，只想本机处理音频时保留两项内置设置。
- 三种方式都不改变音乐的权限。只经[音桥](https://github.com/qianlipp/fn-music-bridge)读取有权访问的曲目，直接解码到本机输出。没有把音桥密码、曲库路径或声卡控制权交给 Agent。

## 可以复用的开源代码

2026-12-27 检查。各链接固定到核对过的源码版本，表中区分实际移植与设计参考。

| 项目 | 上游做法 | 在 HeyBox 中的取舍 |
| --- | --- | --- |
| [hermes-satellite](https://github.com/duaneoca/hermes-satellite/blob/c97cf5b479c872c908a9f4e60d78b901fe24a5db/src/hermes_satellite/core/pipeline.py#L181-L338) · MIT | 常驻进程把唤醒、识别、Hermes 对话、朗读分开 | 移植了[回答清理](https://github.com/duaneoca/hermes-satellite/blob/c97cf5b479c872c908a9f4e60d78b901fe24a5db/src/hermes_satellite/core/speech_text.py)并适配中文、思考标签及播报长度，保留[完整许可](../heybox/hermes-satellite-LICENSE.txt)。语音前端沿用本机中文模型 |
| [openclaw-pi-voice-node](https://github.com/afalk42/openclaw-pi-voice-node/blob/6769a4f8f43261f6320856b03258ecd03734c776/voice-pipeline.py#L246-L441) · MIT | USB 麦克风、关键词、云识别、OpenClaw HTTP 和语音合成 | 参考分段连接方式。自行实现 [HTTP 适配器](../heybox/agent.py)，让语音会话定期轮换 |
| [wyoming-openclaw](https://github.com/vglafirov/wyoming-openclaw/blob/995fedc79e54f6ecdc2e95a2b4f138f7e9507c4c/wyoming_openclaw.py#L115-L150) · MIT | 在 Home Assistant Assist 与 OpenClaw 之间传递问题和会话 | 参考会话字段。NAS 直连硬件无需再部署 HA 或 Wyoming |
| [hermes-voice](https://github.com/handnewb/hermes-voice/blob/ce64c08cf38de24c7685069f81e73039926f6715/src/hermes_voice/loops.py#L292-L470) · Apache-2.0 | 唤醒、连续对话、播报打断和回声管理 | 回声消除与打断的参考，当前每轮重新唤醒 |
| [Kiwi Voice](https://github.com/ekleziast/kiwi-voice/blob/1da13fdaccb99ad32b72fc0d6cb5619953a5b468/kiwi/openclaw_ws.py#L1330-L1355) · MIT | 通过 WebSocket 发送聊天事件，支持说话人识别和语音交互 | 保持单次 HTTP 请求，不把语音当作管理员确认 |
| [openclaw-assistant-ui](https://github.com/LeiShi/openclaw-assistant-ui/blob/a9141136228cee25dae0429757c93ede0fbcd6d9/src/openclaw_ui/agent/client.py) · BSD-2-Clause | 以流式事件连接 OpenClaw 与语音交互界面 | OpenClaw 接入仍等完整回答，直连模型可用 SSE |

## 可选的 OpenClaw 接入

[飞牛应用教程](https://help.fnnas.com/articles/v1/ai/openclaw-weixin)能确认有 OpenClaw 应用和消息渠道。具体安装是否开放 HTTP、是否与 HeyBox 共用本机网络、是否支持独立助手，都要按本机版本核对。飞牛的 [AI 授权](https://help.fnnas.com/articles/v1/settings/authorize)用于让 Agent 访问 NAS 资源，HeyBox 不需要这项权限。

1. 准备**独立、受限的语音网关**或能固定助手和权限的受限代理。禁止访问个人工作区、系统命令、文件、浏览器、设备控制、审批及对外发送渠道。还应在操作系统层隔离权限。普通对话无需开通任何工具。
2. 按 [OpenClaw HTTP 文档](https://docs.openclaw.ai/gateway/openai-http-api)启用 `gateway.http.endpoints.chatCompletions.enabled`，默认关闭。仅在独立实例配置专用助手，例如 ID 为 `heybox`，设置简短中文回答。不要直接粘贴整份配置覆盖已有网关。
3. 在 HeyBox 的“智能问答”里选 OpenClaw，填写独立网关基址、助手标识、凭据。示例基址 `http://127.0.0.1:18789/v1` 只适用于两个进程在同一网络环境且端口一致的情况。支持[局域网地址](setup.md#本机与局域网)。网关凭据权限较高，跨机建议使用受信任的 HTTPS。助手标识示例为 `openclaw/heybox`，不接受 `openclaw/default` 和 `openclaw/main`。
4. 应用更改，重新打开“智能问答”，再点“检查已保存的助手”。这一步只请求 `GET /v1/models`。每次问答前也复核目标是否列出。查不到目标、认证失败或接口不可用时停止，不改投其他模型。
5. 说“你好小飞”，等提示音后说“问助手，天空为什么是蓝的”。追问时重新唤醒并加“问助手”。请求走 `POST /v1/chat/completions`，只传当前用户文本，`stream=false`。成功应答后空闲五分钟、重启麦克风或说“新对话”后使用新的 `user`。这不会删除服务端保存的历史或长期记忆。

**权限边界**　[上游文档](https://docs.openclaw.ai/gateway/openai-http-api)将共享网关令牌和密码视为所有者凭据。助手名称、会话标识、口头前缀均不能限制凭据权限。“问助手”只减少误发。识别出的文本可能触发远端拥有的工具，HeyBox 无法在事后拦截。共享房间及电视声音都可能唤醒设备。无法隔离时选直连模型或基础模式。

## 其他后端和 HeyPlay

- [Hermes Agent 的 API Server](https://hermesagent.com/docs/user-guide/features/api-server)支持兼容接口和独立配置。可研究单独的 voice profile、专用密钥和禁用工具的白名单。开源 Hermes 与腾讯马维斯是不同产品，当前未将它们作为已适配后端。
- [马维斯 NAS 版的合作报道](https://www.ithome.com/1/006/231.htm)和 [DeepSeek Harness 部署文档](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/guide/public-deployments.md)不足以确定可用的第三方入站语音会话协议。本版不依赖这些应用、网页 Cookie 或逆向接口。
- HeyPlay 负责接收手机等设备的投送。本次核对的接收端有按协议处理的音量和输出限制，未找到覆盖所有投送协议的统一外部调音接口。HeyBox 在自己的 PCM 输出路径上调节音乐，保留提示与说话音量。两者若需要同时使用同一声卡，先核对硬件或 ALSA 混音能力。后续联动可让 HeyPlay 暴露受限的当前会话音量读写接口，并由 HeyPlay 自身执行音量上限。
