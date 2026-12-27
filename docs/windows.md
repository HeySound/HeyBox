# 用 Windows 显卡给 HeyBox 跑本地问答

**基础模式可直接唤醒、调音量和使用已配置的飞牛音乐。** 需要接入对话模型或 OpenClaw 时切换到 AI 模式。本页以直连 Windows 上的 Ollama 为例，保留 NAS 的内置识别与合成。麦克风和音箱仍接在 NAS 上。电脑收到提问和短时对话上下文，返回文字。电脑休眠或断开时，本地控制仍可独立工作。

| 已有条件 | 推荐连接 | HeyBox 中的服务地址示例 |
| --- | --- | --- |
| 可信局域网中的 Windows 显卡主机，仅供一台 NAS 问答 | [HeyBox 局域网网关](#局域网直连)，无需登录 Windows 账号或使用 SSH 隧道 | `http://192.168.1.20:11435/v1` |
| 需要在 NAS 终端操作 Windows，或希望加密传送问答 | Windows 上 Ollama 只监听本机，由 NAS 建立临时 SSH 隧道 | `http://127.0.0.1:11435/v1` |

[Ollama 的 Windows 版](https://docs.ollama.com/windows)支持 NVIDIA 显卡，[GPU 列表](https://docs.ollama.com/gpu)包含 RTX 3060。对 6 GB 显存，先试已在本机准备好的小型量化中文对话模型。例如 [qwen3:4b](https://ollama.com/library/qwen3:4b) 的 Q4_K_M 权重约 2.5 GB。运行还需要上下文缓存和计算空间，桌面程序也会占用显存。实际能否全部留在显卡上、等待多久，都要在这台电脑上测。

## 1. 在 Windows 准备 Ollama

已有本地服务和模型时跳到下方检查。首次配置可选择独立目录或常规安装。

### 普通账号下的独立目录

在 x64 Windows 上，用普通权限打开 64 位 PowerShell，在仓库根目录运行 [HeyBox-LocalAI.ps1](../scripts/windows/HeyBox-LocalAI.ps1)。保留同目录的 [HeyBox-Ollama.ps1](../scripts/windows/HeyBox-Ollama.ps1)。先执行第一行查看电脑情况，确认要下载安装再执行第二行。

```powershell
.\scripts\windows\HeyBox-LocalAI.ps1
.\scripts\windows\HeyBox-LocalAI.ps1 -Action Prepare
```

- `Prepare` 首次从 [Ollama 官方发布页](https://github.com/ollama/ollama/releases/tag/v0.40.26)下载约 1.81 GB 的 Windows x64 运行包，校验固定的 SHA256 后解压，再通过 Ollama 下载约 2.5 GB 的 `qwen3:4b`。运行包、解压目录和独立模型目录保留在 `%LOCALAPPDATA%\HeyBox`。首次下载请预留 12 GiB。Ollama 自身也可能写入用户目录。
- `Start` 复用已有文件和模型。两种启动方式都只用 `127.0.0.1:11434`，核实监听地址和进程归属后发一次固定的中文问答，显示显存占用。已有服务占用端口时立即停止。工具不设置开机启动、不需要开放防火墙端口。
- 保留窗口供 NAS 隧道调用。按 Ctrl+C 结束本次服务。以后在同一用户下重新启动只需下方命令。普通安装的 Ollama 可能使用另一份模型目录。

```powershell
.\scripts\windows\HeyBox-LocalAI.ps1 -Action Start
```

### 常规安装

首次配置用普通用户登录 Windows，建议使用下文要远程登录的同一个本地标准账号。先按 [Windows 要求](https://docs.ollama.com/windows)核对系统和 NVIDIA 驱动，再从 [Ollama 官网](https://ollama.com/download/windows)下载并运行 `OllamaSetup.exe`。默认安装到当前账号，打开后在后台提供 `127.0.0.1:11434` 服务。无需把模型端口加入防火墙例外。

新开普通 PowerShell 窗口，确认使用默认本机服务。下面的 [pull 命令](https://docs.ollama.com/cli)会联网下载模型并占用磁盘空间，只需准备一次。

```powershell
ollama.exe --version
ollama.exe pull qwen3:4b
ollama.exe list
```

### 检查显卡和服务

在仓库根目录用普通用户的 Windows PowerShell 5.1 或 PowerShell 7 运行 [HeyBox-Ollama.ps1](../scripts/windows/HeyBox-Ollama.ps1)。先查看脚本，再按自己电脑的脚本执行策略运行。工具不需要管理员权限，不安装程序或驱动，不下载模型，不调整防火墙或开机启动。

```powershell
.\scripts\windows\HeyBox-Ollama.ps1
```

默认的 `Check` 只读取 Ollama 程序位置、本机私网 IPv4、指定端口的监听情况和 `nvidia-smi` 报告的显卡、驱动与显存。不发送问答。默认检查 `127.0.0.1:11434`，可用 `-Port` 指定其他端口。电脑有虚拟网卡或 VPN 时，检查哪一个地址和 NAS 在同一网络。不要公开含个人路径或内网地址的输出。

**已有 Ollama 在本机监听时直接复用。** 如果默认端口空闲且已安装程序，可在一个窗口用以下命令临时启动，保留这个窗口，在另一个窗口继续。

```powershell
.\scripts\windows\HeyBox-Ollama.ps1 -Action Serve
```

`Serve` 前台启动一个 `ollama.exe serve`。所选端口已有任何 TCP 监听时会退出，不停止或替换已有服务。仅为本次子进程设置 2,048 token 默认上下文、单路并发、每张卡最多加载一个模型，禁用 Ollama 云功能并跳过自动清理。按 Ctrl+C 结束本次服务。已有服务的配置不会改变。Ollama 自身仍可能写入运行文件和缓存。[Ollama 运行参数](https://github.com/ollama/ollama/blob/main/envconfig/config.go)和[官方 FAQ](https://docs.ollama.com/faq)说明了这些设置。需要离线运行时，请检查当前版本是否支持 `OLLAMA_NO_CLOUD`，在启动日志确认 `Ollama cloud disabled: true`。

## 2. 核对模型和问答

先看清单，再把示例名换成其中一个完整的本地对话模型名，保留冒号后的标签。

```powershell
.\scripts\windows\HeyBox-Ollama.ps1 -Action Models
.\scripts\windows\HeyBox-Ollama.ps1 -Action Test -Model 'qwen3:4b'
.\scripts\windows\HeyBox-Ollama.ps1 -Action Dialogue -Model 'qwen3:4b'
```

- `Models` 读取 [GET /api/tags](https://docs.ollama.com/api/tags)，过滤带远程模型标记和常见云标签的条目。清单为空时需自行准备模型。
- `Test` 会加载所选模型，向 [POST /v1/chat/completions](https://docs.ollama.com/api/openai-compatibility) 发一句固定的中文测试请求，检查 `choices[0].message.content` 有没有非空文本。脚本不输出回答正文，不使用代理，不跟随重定向。单次请求限 60 秒，响应上限 1 MiB。
- `Dialogue` 还会核对 `/v1/models` 目录，按 HeyBox 的直连提示和消息格式测试两轮问答。首轮告诉模型小猫叫“栗子”，第二轮带上对话历史，只问名字。只在第二轮按要求答出“栗子”时显示通过，名字后可带句号或感叹号。出现额外解释会导致该项未通过。正文中出现思考标签时，检查会停止，以免传入下一轮。测试不用麦克风，不显示回答正文。
- 两轮各自计时，从发出请求到收到并解析完整响应，不含识别、语音合成或播放。首次加载模型可能明显慢于连续问答。若下载已校验但首次问答失败，等原服务退出后用 `Start` 复用本地文件，再执行 `Dialogue`。见[Windows 本机实测](validation.md#windows-本机问答)。
- 成功后从 [GET /api/ps](https://docs.ollama.com/api/ps) 读取该模型的显存用量。可用指向同一实例的 `ollama ps` 复核 `PROCESSOR`，`100% GPU` 表示模型全部加载到显卡。显存不够或回答太慢，关闭占用显存的程序，优先试更小的本地模型。
- 复用已有服务时，先核实其本地模式和模型来源。清单过滤无法约束服务端实际路由。Windows 本机测试通过也不能证明 NAS 已经连通。

## 3. 只选一种连接方式

### 局域网直连

使用第 1 步的便携版和 `qwen3:4b`。首次准备完成后按 Ctrl+C 退出原窗口。直连时 NAS 通过私网访问 Windows 上的 [HeyBox 网关](../scripts/windows/gateway/)，网关再调用同机 Ollama。麦克风、唤醒、本地指令和语音合成仍由 NAS 负责。

1. 确认 NAS 访问电脑时的源 IPv4 和电脑的专用网 IPv4。下面用 `192.168.1.10` 表示 NAS、`192.168.1.20` 表示电脑。地址仅作示例。建议保留两台设备的 DHCP 租约，避免地址被重新分配。
2. 在有 Python 3.10+ 和 Go 1.23+ 的开发机上，从仓库根目录用实际地址运行以下命令。目标目录须在仓库外且尚不存在。构建只用标准库，生成 Windows x64 程序和针对这对地址的启动脚本，无需在 Windows 安装开发工具。

```sh
python3 scripts/windows/build_lan.py --windows 192.168.1.20 --nas 192.168.1.10 --output ../HeyBox-LAN
```

3. 将整个目录复制到 Windows 上同一账号管理的固定位置。先核对来源和脚本。启动器会核对随包文件摘要以发现误传。这无法代替对整个目录和启动器来源的核验。PowerShell 执行策略 `RemoteSigned` 仅用于本次进程，遇到组织策略限制请联系管理员。
4. 右键 **1-Install-Rule.cmd**，选择「以管理员身份运行」。[规则脚本](../scripts/windows/HeyBox-Lan.ps1)仅创建一条名为 `HeyBox-AI-From-NAS` 的[入站规则](https://learn.microsoft.com/powershell/module/netsecurity/new-netfirewallrule)，限定专用网、网卡、网关程序完整路径、电脑 IPv4、NAS IPv4 和 TCP 11435。规则持久保留。校验失败会尝试撤销本次创建的规则，已有同名规则不会被覆盖。无需允许整个应用访问所有网络。
5. **用普通权限**双击 **2-Start.cmd**。每次启动前重新检查网络和规则。Ollama 独占 `127.0.0.1:11434`，本机测试成功后网关才监听 `192.168.1.20:11435`。窗口显示服务就绪后按第 4 节在 NAS 保存地址、模型，密钥留空。无需配置 Windows SSH 密码。
6. 保留运行窗口。按 Ctrl+C 可停止本次网关和模型服务，不配置开机启动。下次使用只需运行 **2-Start.cmd**。撤销授权时先停服务，在原目录右键 **Remove-Rule.cmd** 以管理员身份运行。移动程序路径或更换 IP 时先撤销旧规则，再用新参数重新构建。

**访问范围。** 网关也会核对 TCP 对端地址，仅提供 `GET /v1/models` 和 `POST /v1/chat/completions`。模型限定为 `qwen3:4b`，只传递文本消息，单路推理，不转发上游管理操作、调用方的密钥或 Cookie。HTTP 明文传输，来源地址限制无法验证设备身份。仅用于可信局域网，不要配置公网转发。需要加密时选下方隧道。

#### 已有网关与流式问答

**已有网关可以继续用。** 保持「流式回答」关闭，NAS 仍使用原来的 JSON 问答协议。即使开启全双工语音对话，也能用这条路径在收到完整回答后分句播报。无需更换 Windows 程序、模型或防火墙规则。

想在回答生成完之前开始播报，需要网关和本机 Ollama 都支持 [Chat Completions 流式响应](https://docs.ollama.com/api/openai-compatibility)。本目录的新版[网关源码](../scripts/windows/gateway/stream.go)支持 SSE，旧网关会拒绝含 `stream` 的请求。使用旧版时可先保留现状。升级时请按上方流程从新源码构建完整目录，停掉旧服务后再切换。启动器会核对文件摘要，不能只替换其中的 EXE。更改目录或地址时按第 6 步撤销旧规则并重新建立。

新版仍只向同机 Ollama 发送固定模型的文字消息。网关按事件重新生成回答，过滤独立推理字段和常见思考标签，NAS 断开时取消上游请求。上游限时 55 秒。若首段发出后服务异常，网关终止响应并省略成功标记，HeyBox 会丢弃这轮上下文。网关不提供语音识别、语音合成或模型管理接口。开发机上的模拟回环已覆盖两种问答协议，真实 Windows 显卡的流式延迟有待实测。

### SSH 登录和隧道

这条路线允许你从 NAS 的终端操作 Windows，同时让 HeyBox 调用模型。命令行权限属于登录的 Windows 用户，HeyBox 仅访问模型接口，不持有 SSH 凭据，也不把语音指令交给 Windows 终端执行。

下面用 `192.168.1.10` 表示 **NAS 的出站 IPv4**，`192.168.1.20` 表示 **Windows 的 IPv4**，`windowsuser` 表示普通 Windows 本地账号。全部换成自己的值，建议在路由器上保留两台设备的地址。不要把 SSH 或模型端口转发到公网。

#### 在 Windows 本机准备 OpenSSH Server

**仅用于首次安装。** 在 Windows 本机审阅 [HeyBox-Ssh.ps1](../scripts/windows/HeyBox-Ssh.ps1)，在脚本所在目录打开 64 位 Windows PowerShell 5.1。脚本不接受密码，不创建账号，不更改登录策略，也不启动模型。已有 SSH 服务、主机配置、端口占用或相关规则冲突时会停止，请保留原配置。

先按实际情况替换两个示例地址。`NasIP` 是 Windows 看到的 NAS 来源地址，`WindowsIP` 是 Windows 当前使用的私网 IPv4。不要公开带有用户名和内网 IP 的输出。工具会打印当前终端身份。提升权限所用账号可能和桌面登录账号不同，远程登录建议使用已有的普通本地账号。

```powershell
.\HeyBox-Ssh.ps1 -NasIP '192.168.1.10' -WindowsIP '192.168.1.20'
```

默认只读。验证 Windows 网卡为可信的专用网络，三个防火墙配置文件均已开启且默认阻止入站。检查[生效的策略](https://learn.microsoft.com/powershell/module/netsecurity/get-netfirewallprofile)和已有 TCP 22 规则。若普通权限无法读取系统状态，可在管理员 PowerShell 中先重复上面的检查。非管理员检查会跳过 Windows 可选组件状态。

看到应用的全端口放行规则时，先保留原规则。脚本检查端口、程序、服务及[能否覆盖阻断的安全筛选器](https://learn.microsoft.com/powershell/module/netsecurity/get-netfirewallsecurityfilter)。普通应用的全端口放行本身不会让安装中止。已有明确涵盖 TCP 22 的端口规则、针对 sshd 的规则、通用阻断，或无法排除[经 IPsec 身份验证后覆盖阻断](https://learn.microsoft.com/powershell/module/netsecurity/new-netfirewallrule#-overrideblockrules)的风险时，脚本会列出需复核的规则并停止。无需禁用 Windows 自带应用的规则。

确认地址无误后，在 **Windows 本机的管理员 PowerShell** 中手工运行以下命令。它会重新检查所有条件，并通过 [Windows 官方可选组件](https://learn.microsoft.com/windows-server/administration/openssh/openssh_install_firstuse)联网安装 OpenSSH Server。

```powershell
.\HeyBox-Ssh.ps1 -NasIP '192.168.1.10' -WindowsIP '192.168.1.20' -Install
```

如果看到“在此系统上禁止运行脚本”且报错指向启动时加载的 `HeyBox-Ssh.ps1`，本次安装脚本尚未执行。先在同一管理员窗口核对文件来源、内容和策略。

```powershell
Get-ExecutionPolicy -List
Get-FileHash -LiteralPath .\HeyBox-Ssh.ps1 -Algorithm SHA256
```

仅当文件来自已核验的本地副本、组织策略允许且 Windows 使用默认的受限设置时，可在单独的进程中启动。请先把下方地址换成实际的来源和目标，去掉 `-Install` 可只检查环境。

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ".\HeyBox-Ssh.ps1" -NasIP '192.168.1.10' -WindowsIP '192.168.1.20' -Install
```

[微软执行策略说明](https://learn.microsoft.com/powershell/module/microsoft.powershell.core/about/about_execution_policies?view=powershell-5.1)指出，进程设置会随会话结束而失效，组策略仍然优先。如果要求签名、文件被标为来自互联网或策略禁止运行，请停止并核对策略。无需修改整机或当前用户的长期设置。

- 工具先临时阻断所有入站 TCP 22。如果安装生成了 `OpenSSH-Server-In-TCP` 通用放行规则，工具会将它停用并核对生效策略。[显式阻断优先于普通放行](https://learn.microsoft.com/windows/security/operating-system-security/network-security/windows-firewall/rules)。
- 工具为 `sshd.exe` [创建持久规则](https://learn.microsoft.com/powershell/module/netsecurity/new-netfirewallrule)，显式阻断 IPv6、非 NAS 来源、其他本机地址以及公用和域网络。仅放行指定网卡的专用网络上，指定 NAS IPv4 到指定 Windows IPv4 的 TCP 22。不会放行模型端口。
- 工具在启动前和解除临时阻断前分别回读规则的生效状态、程序、端口与地址范围。Windows 的 [EnforcementStatus](https://learn.microsoft.com/windows/win32/fwp/wmi/wfascimprov/msft-netfirewallrule) 可返回多个状态。跨网络的规则可同时显示 `ProfileInactive` 和 `Enforced`。临时阻断、地址限制与 NAS 放行都必须明确生效。只有专门阻断域网络和公用网络的规则允许在这两类网络均未启用时处于休眠状态。
- 服务保持手动启动。确认新服务正在监听并显示 ED25519 主机指纹后，工具解除临时阻断。安装失败时会尝试停掉新服务并保留临时阻断。请先查看错误，再选择离线恢复或按下文撤销。不要直接重复安装、禁用防火墙或打开默认规则。
- 端口限制约束来源设备，Windows 仍按原有策略验证登录账号。需要进一步限制账号时，单独参考微软的 [AllowUsers 配置](https://learn.microsoft.com/windows-server/administration/openssh/openssh-server-configuration)。Windows 重启后要再次连接，先在本机复核防火墙和设备地址，再由管理员运行 `Start-Service -Name sshd`。

#### 联网安装找不到源文件时

仅当本次安装因缺少源文件而中断，且仍保留本工具创建的 `HeyBox-SSH-Setup` TCP 22 临时阻断时，才用离线恢复。先核对[组件状态](https://learn.microsoft.com/windows-hardware/manufacture/desktop/dism/dismpackagefeaturestate-enumeration)。仅接受未安装、已暂存或仅保留元数据的状态。待安装、待卸载、部分安装、已有服务和存在其他 SSH 规则时，先查明原因。

从对应 Windows 版本和架构的微软 Languages and Optional Features 介质取出 [OpenSSH Server 的 x64 CAB](https://learn.microsoft.com/windows-hardware/manufacture/desktop/features-on-demand-non-language-fod#openssh-server)。放在本地目录，确保目录内没有其他 CAB。传输前从可信原件独立计算 SHA256。下面先运行只读检查，确认无误后在相同命令末尾加 `-Install`。把两个示例地址、路径和摘要替换为实际值。

```powershell
Get-WindowsCapability -Online -Name 'OpenSSH.Server~~~~0.0.1.0'
$cab = 'C:\HeyBox\OpenSSH-Server-Package~31bf3856ad364e35~amd64~~.cab'
$hash = '替换为可信原件的64位十六进制SHA256'
.\HeyBox-Ssh.ps1 -NasIP '192.168.1.10' -WindowsIP '192.168.1.20' -ResumeFrom $cab -CabHash $hash
```

恢复会检查持久规则和生效规则中是否各有一条完整的临时阻断。安装前再次核实阻断范围和摘要，再通过 [Add-WindowsCapability 的本地源和 LimitAccess](https://learn.microsoft.com/powershell/module/dism/add-windowscapability) 安装。不会重新访问 Windows Update。安装后按同一套规则限制 SSH，全部通过才解除临时阻断。

#### 核对主机指纹，在 NAS 登录

在 **Windows 本机**查看 [SSH 主机公钥](https://learn.microsoft.com/windows-server/administration/openssh/openssh_keymanagement)的 [SHA256 指纹](https://man.openbsd.org/ssh-keygen#l)。如缺少 `ssh-keygen.exe`，可从 Windows「可选功能」添加 OpenSSH Client。只读取以 `.pub` 结尾的公钥。

```powershell
ssh-keygen.exe -l -E sha256 -f "$env:ProgramData\ssh\ssh_host_ed25519_key.pub"
```

在 **NAS 终端**使用有权运行 OpenSSH 客户端的普通账号。下面的命令同时打开 Windows 命令行和一条[本地端口转发](https://man.openbsd.org/ssh#L)。首次连接时逐字核对显示的 ED25519 指纹，吻合后再确认。指纹变化或不一致时停止连接，回到 Windows 本机查明原因。登录密码仅在 SSH 提示时输入，不能用 Windows Hello PIN 代替。

```sh
ssh -o HostKeyAlgorithms=ssh-ed25519 -o ExitOnForwardFailure=yes -L 127.0.0.1:11435:127.0.0.1:11434 windowsuser@192.168.1.20
```

登录后可运行 `whoami` 核对 Windows 身份，用 `ollama.exe list` 和 `ollama.exe ps` 查看模型。若 Ollama 尚未启动，可在该账号的终端前台运行 `ollama.exe serve`，保持窗口打开。若只需要转发，在上面的 `ssh` 后加 `-NT`，不打开远端命令行。

NAS 的 `127.0.0.1:11435` 经 SSH 转到 Windows 的 `127.0.0.1:11434`。保持会话打开，HeyBox 填 `http://127.0.0.1:11435/v1`。其他能访问 NAS 本机回环的进程也可调用此端口。[ExitOnForwardFailure](https://man.openbsd.org/ssh_config#ExitOnForwardFailure)只检查转发是否成功建立，模型服务仍须按第 4 节单独验证。

#### 断开或撤销

临时断开时，如果在远端前台启动了 Ollama，先按 Ctrl+C 结束它，再在 Windows 命令行输入 `exit`。使用 `-NT` 时在 NAS 按 Ctrl+C。原有 Windows 后台服务仍可运行，重连需重新执行 SSH 命令。

若要撤销新开的访问，先退出会话。**仅对本次新装的组件和新建的规则**，在 Windows 本机管理员 PowerShell 查看状态。若安装在中途失败，部分项目可能尚不存在。

```powershell
Get-Service -Name sshd -ErrorAction SilentlyContinue
Get-NetFirewallRule -PolicyStore ActiveStore | Where-Object { $_.Name -like 'HeyBox-SSH-*' -or $_.Name -eq 'OpenSSH-Server-In-TCP' }
```

先停服务，确认已停止或尚未安装。保持系统的通用放行规则停用。停服失败时保留所有阻断规则，先在 Windows 本机排查。

```powershell
Stop-Service -Name sshd -ErrorAction Stop
Get-Service -Name sshd
```

确认上述条件后，[移除本次工具创建的规则](https://learn.microsoft.com/powershell/module/netsecurity/remove-netfirewallrule)。最后一项为安装失败时可能保留的临时阻断。如果不再使用本次安装的 OpenSSH Server，可以从「可选功能」卸载。无需删除密钥或用户资料。

```powershell
$rules = @(
    'HeyBox-SSH-From-NAS', 'HeyBox-SSH-IPv6', 'HeyBox-SSH-OtherSources',
    'HeyBox-SSH-OtherDestinations', 'HeyBox-SSH-OtherNetworks', 'HeyBox-SSH-Setup'
)
foreach ($name in $rules) {
    Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction Stop
}
```

### 已有独立访问控制时直接绑定 Ollama

[Ollama 本地接口默认无需认证](https://docs.ollama.com/api/authentication)。直接绑定私网 IP 会开放整个 Ollama HTTP 接口，包含模型管理操作。HTTP 明文传送问答，**仅在已有访问控制把来源限制为 NAS 时使用**。不要开放到公网。没有这类限制，优先使用上面的隧道。

用 `Check` 列出的 Windows 私网 IPv4 替换下例地址。第一行在一个窗口运行，其余命令在同目录的另一窗口执行。端口 `11435` 只是示例，多实例可能争用同一显卡。

```powershell
.\scripts\windows\HeyBox-Ollama.ps1 -Action Serve -AllowLan -Address 192.168.1.20 -Port 11435
.\scripts\windows\HeyBox-Ollama.ps1 -Action Models -AllowLan -Address 192.168.1.20 -Port 11435
.\scripts\windows\HeyBox-Ollama.ps1 -Action Test -AllowLan -Address 192.168.1.20 -Port 11435 -Model 'qwen3:4b'
```

脚本只接受 `127.0.0.1`，或同时给出 `-AllowLan` 及本机正在使用的 `10.x.x.x`、`172.16.x.x` 至 `172.31.x.x`、`192.168.x.x` 地址。绑定 IP 不能限制访问者。HeyBox 填 `http://192.168.1.20:11435/v1`。用完在启动服务的窗口按 Ctrl+C。

## 4. 在 HeyBox 完成验证

1. 切到 **AI 模式**，在「智能问答」选择「直连模型」，填写上面对应的服务地址和测试过的完整模型名。地址填到 `/v1` 即可，Ollama 本地服务的 API Key 留空。点击「应用更改」。
2. 重新打开「智能问答」，点击「检查模型目录」。面板仅由 NAS 请求 `GET /v1/models`，核对目录中是否有与保存值完全一致的模型 ID。**这一步不发送问题，不验证推理、显卡使用或音箱出声。** 若目录查询失败，先检查隧道是否仍在、两端端口和 [NAS 出站网络](setup.md#本机与局域网)。
3. 0.6.0 开始可点「测试两轮问答」。NAS 会向已保存的直连模型发送一组固定中文问题，先说小猫叫栗子，再请模型复述猫名。每轮最多等约 60 秒，返回耗时和严格匹配结果。两轮均使用独立于日常语音的临时对话，无需开麦。测试不输出回复正文。付费服务可能计费。只想确认目录时跳过此步。
4. 可选的[流式问答](stream-remote.md)需要先在「识别与合成」开启「全双工语音对话」，再在「智能问答」勾选「流式回答 · 需支持 SSE」。应用更改后重新运行「测试两轮问答」。这时测试会检查 SSE 通路，耗时仍统计到每轮完整结束。若普通问答成功但流式失败，请关闭「流式回答」并核对网关版本。只用 Windows 跑问答时，识别和合成保留内置选项即可。
5. 开启麦克风，说「你好小飞」，听到提示音后再问一句简短的问题。听到正常回答后，可在 Windows 用 `ollama.exe ps` 确认模型的处理器。断开隧道或临时服务后，再复核本地音量指令和点歌。

### 已有 llama.cpp 时

可以复用已加载本地 GGUF 的 [llama-server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)，不必另装 Ollama。用其 `GET /v1/models` 确认模型 `id` 或已配置的 `--alias`，选用支持聊天模板和 `POST /v1/chat/completions` 的模型。若它只监听 Windows 的 `127.0.0.1:8080`，将上面 SSH 命令最右侧的 `11434` 改为 `8080` 即可，HeyBox 仍填 `http://127.0.0.1:11435/v1`。本页脚本使用 Ollama 专用清单与显存接口，仅适用于 Ollama。
