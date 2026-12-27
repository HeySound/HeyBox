#Requires -Version 5.1
<#
.SYNOPSIS
检查本机 Ollama、列出本地模型、测试问答或临时启动服务。详见 docs/windows.md。
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [ValidateSet('Check', 'Models', 'Test', 'Dialogue', 'Serve')]
    [string]$Action = 'Check',
    [string]$Address = '127.0.0.1',
    [ValidateRange(1024, 65535)]
    [int]$Port = 11434,
    [switch]$AllowLan,
    [string]$Model
)
$ErrorActionPreference = 'Stop'

function Get-HeyBoxLanAddress {
    foreach ($nic in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if ($nic.OperationalStatus -ne 'Up') { continue }
        foreach ($entry in $nic.GetIPProperties().UnicastAddresses) {
            $ip = $entry.Address.ToString()
            if ($ip -match '^(10\.|172\.(1[6-9]|2\d|3[01])\.|192\.168\.)') { $ip }
        }
    }
}

function Start-HeyBoxOllama {
    # Keep the caller's environment and any existing service untouched.
    $start = [Diagnostics.ProcessStartInfo]::new($ollama.Source, 'serve')
    $start.UseShellExecute = $false
    $vars = $start.EnvironmentVariables
    $vars['OLLAMA_HOST'] = $AddressPort
    $vars['OLLAMA_NO_CLOUD'] = '1'
    $vars['OLLAMA_NOPRUNE'] = '1'
    $vars['OLLAMA_NUM_PARALLEL'] = '1'
    $vars['OLLAMA_MAX_LOADED_MODELS'] = '1'
    $vars['OLLAMA_CONTEXT_LENGTH'] = '2048'
    foreach ($key in 'OLLAMA_ORIGINS','OLLAMA_DEBUG','OLLAMA_API_KEY','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY') {
        $vars.Remove($key)
    }
    if ($Address -ne '127.0.0.1') {
        Write-Warning 'Ollama 接口没有认证。请确保网络只允许 NAS 访问此端口。'
    }
    Write-Host "临时启动 $BaseUrl/v1，按 Ctrl+C 结束本次服务。"
    $server = [Diagnostics.Process]::Start($start)
    try {
        while (-not $server.WaitForExit(250)) { }
        if ($server.ExitCode -ne 0) { throw "Ollama 已退出，退出码 $($server.ExitCode)。" }
    } finally {
        # Give the console child time to handle Ctrl+C itself.
        if (-not $server.WaitForExit(3000)) { $server.Kill() }
        $server.Dispose()
    }
}

function Invoke-HeyBoxJson([string]$Path, [hashtable]$Body) {
    $request = $null
    $response = $null
    try {
        $method = if ($Body) { [Net.Http.HttpMethod]::Post } else { [Net.Http.HttpMethod]::Get }
        $request = [Net.Http.HttpRequestMessage]::new($method, "$BaseUrl$Path")
        if ($Body) {
            $json = ConvertTo-Json -InputObject $Body -Depth 6 -Compress
            $request.Content = [Net.Http.StringContent]::new($json, [Text.Encoding]::UTF8, 'application/json')
        }
        try {
            $response = $client.SendAsync($request).GetAwaiter().GetResult()
        } catch {
            $cause = $_.Exception.GetBaseException()
            if ($cause -is [OperationCanceledException] -or $cause -is [TimeoutException]) {
                throw "读取 $Path 超过 60 秒。请检查模型是否加载完成。"
            }
            throw "无法读取 $Path，请核对服务、地址和端口。"
        }
        if ([int]$response.StatusCode -ne 200) {
            throw "$Path 返回 HTTP $([int]$response.StatusCode)。"
        }
        try {
            $content = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            ConvertFrom-Json -InputObject $content
        } catch {
            throw "$Path 未返回有效 JSON。"
        }
    } finally {
        if ($request) { $request.Dispose() }
        if ($response) { $response.Dispose() }
    }
}

$lan = @()
if ($Action -eq 'Check' -or $AllowLan) { $lan = @(Get-HeyBoxLanAddress) }
if ($Address -notmatch '^[0-9.]+\z' -or
    ($Address -ne '127.0.0.1' -and (-not $AllowLan -or $Address -notin $lan))) {
    throw '默认地址为 127.0.0.1。局域网需同时传 -AllowLan 和 -Address，使用 Check 列出的本机私网 IPv4。'
}
$AddressPort = '{0}:{1}' -f $Address, $Port
$BaseUrl = "http://$AddressPort"
$ollama = Get-Command ollama.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
$busy = @($listeners | Where-Object { $_.Port -eq $Port })

if ($Action -eq 'Check') {
    if ($ollama) { Write-Host "Ollama 路径  $($ollama.Source)" }
    else { Write-Warning 'PATH 中未找到 ollama.exe，无法使用 Serve。' }
    Write-Host "本机私网 IPv4  $($lan -join ', ')"
    if ($busy.Count) { Write-Host "端口已有监听  $($busy -join ', ')" }
    else { Write-Host "端口 $Port 暂无监听。" }
    $smi = Get-Command nvidia-smi.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($smi) {
        & $smi.Source '--query-gpu=name,driver_version,memory.total,memory.free' '--format=csv'
        if ($LASTEXITCODE -ne 0) { Write-Warning '无法读取 NVIDIA 显卡信息。' }
    } else { Write-Warning '未找到 nvidia-smi.exe，无法确认可用显存。' }
    return
}
if ($Action -eq 'Serve') {
    if ($busy.Count) { throw "端口 $Port 已有监听。请复用现有服务或另选空闲端口。" }
    if (-not $ollama) { throw 'PATH 中未找到 ollama.exe。' }
    Start-HeyBoxOllama
    return
}

Add-Type -AssemblyName System.Net.Http
$handler = [Net.Http.HttpClientHandler]::new()
$handler.UseProxy = $false
$handler.AllowAutoRedirect = $false
$client = [Net.Http.HttpClient]::new($handler)
$client.Timeout = [TimeSpan]::FromSeconds(60)
$mib = 1048576
$client.MaxResponseContentBufferSize = $mib
try {
    $tags = Invoke-HeyBoxJson '/api/tags'
    if ($tags.models -isnot [array]) { throw '模型清单格式无效，请核对 Ollama 地址。' }
    $local = @($tags.models | Where-Object {
        $_.name -is [string] -and $_.name -match '^[a-zA-Z0-9_./:-]+\z' -and
        $_.name -notmatch '[:-]cloud($|[:.-])' -and -not $_.remote_model -and -not $_.remote_host
    } | ForEach-Object { $_.name })
    if ($Action -eq 'Models') {
        if ($local.Count) { $local }
        else { Write-Warning '未找到本地模型。脚本不会下载模型。' }
        return
    }
    if (-not $Model -or -not ($local -ccontains $Model)) { throw '请用 -Model 指定 Models 中显示的完整本地模型名。' }
    # Match HeyBox's direct chat body. Never echo model output or HTTP error bodies.
    $system = '请用一句简短的中文回答。'
    $questions = @('请说你好。')
    if ($Action -eq 'Dialogue') {
        $catalog = Invoke-HeyBoxJson '/v1/models'
        if ($catalog.data -isnot [array] -or $Model -cnotin $catalog.data.id) {
            throw '模型未出现在 HeyBox 使用的 /v1/models 目录。'
        }
        Write-Host "模型目录包含  $Model"
        $system = '你是智能音箱 HeyBox，小名小飞。请用简短自然的中文回答，控制在一百字以内，避免表格和 Markdown。'
        $questions = @('我给小猫起名叫栗子。请只回答“记住了”。','我给小猫起了什么名字？只回答名字。')
    }
    $messages = @(@{ role = 'system'; content = $system })
    $turn = 0
    foreach ($question in $questions) {
        $turn++
        $messages += @{ role = 'user'; content = $question }
        $body = @{ model = $Model; messages = $messages }
        $timer = [Diagnostics.Stopwatch]::StartNew()
        $answer = Invoke-HeyBoxJson '/v1/chat/completions' $body
        $timer.Stop()
        if ($answer.choices -isnot [array] -or $answer.choices[0].message.content -isnot [string] -or
            [string]::IsNullOrWhiteSpace($answer.choices[0].message.content)) {
            throw '问答接口未返回 HeyBox 所需的文本。'
        }
        $content = $answer.choices[0].message.content.Trim()
        if ($Action -eq 'Dialogue' -and $content -match '<\s*/?\s*(think(ing)?|analysis|reasoning)\b') {
            throw '回答正文包含思考标签，已停止追问。请检查模型模板和推理参数。'
        }
        $messages += @{ role = 'assistant'; content = $content }
        Write-Host ("第 {0} 轮收到完整响应，用时 {1} 毫秒。" -f $turn, $timer.ElapsedMilliseconds)
    }
    if ($Action -eq 'Dialogue') {
        if ($content -notmatch '^栗子[。！.!]?$') { throw '已返回文本，但第二轮未按要求只回答小猫的名字。' }
        Write-Host '追问通过，第二轮复述了第一轮提供的名字。'
    }
    Write-Host "问答接口已返回文本  $BaseUrl/v1  $Model"
    try {
        $running = Invoke-HeyBoxJson '/api/ps'
        $loaded = $running.models | Where-Object { $_.name -ceq $Model } | Select-Object -First 1
        if ($null -eq $loaded.size_vram) { throw 'No VRAM data' }
        Write-Host ('Ollama 报告此模型使用 {0:N0} MiB 显存。' -f ($loaded.size_vram / $mib))
    } catch {
        Write-Warning '未能确认模型显存占用，请在同一服务上复核。'
    }
} finally {
    $client.Dispose()
}
