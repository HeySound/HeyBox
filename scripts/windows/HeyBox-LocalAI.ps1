#Requires -Version 5.1
<#
.SYNOPSIS
以普通账号准备或启动独立的本机 Qwen3 4B 服务。默认仅检查，详见 docs/windows.md。
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [ValidateSet('Check','Prepare','Start','Lan')][string]$Action = 'Check',
    [string]$WindowsIP,
    [string]$NasIP
)

$ErrorActionPreference = 'Stop'
$helper = Join-Path $PSScriptRoot 'HeyBox-Ollama.ps1'
if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) { throw '同目录缺少 HeyBox-Ollama.ps1。' }
if ($env:OS -ne 'Windows_NT' -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -or
    -not [Environment]::Is64BitProcess) { throw '请在 x64 Windows 上使用 64 位 PowerShell。' }
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw '请用普通权限运行。'
}

$version = '0.40.26'
$archiveHash = '29af00634c3e9122d0c48bc4973b96b5a1fd62ce359b0a25043c36c522bfc891'
$archiveSize = 1812044673
$url = "https://github.com/ollama/ollama/releases/download/v$version/ollama-windows-amd64.zip"
$base = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'HeyBox'
$runtime = Join-Path $base "ollama-v$version"
$zip = Join-Path $base "ollama-v$version-amd64.zip"
$exe = Join-Path $runtime 'ollama.exe'
$models = Join-Path $base 'models'
$model = 'qwen3:4b'
if ($Action -eq 'Lan') {
    if (-not $WindowsIP -or -not $NasIP) { throw '局域网模式需要指定 WindowsIP 和 NasIP。' }
    & (Join-Path $PSScriptRoot 'HeyBox-Lan.ps1') -Action Check -WindowsIP $WindowsIP -NasIP $NasIP
} elseif ($WindowsIP -or $NasIP) {
    throw '请仅为 Lan 操作指定地址。'
}
if ($Action -eq 'Check') {
    Write-Host "便携版 v$version 程序存在  $(Test-Path -LiteralPath $exe -PathType Leaf)"
    & $helper -Action Check
    return
}

function Assert-HeyBoxPortFree {
    if ([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq 11434 }) { throw '已有程序监听 11434，未启动新服务。' }
}

function Assert-HeyBoxListener($Server, [int]$Port = 11434, [string]$Address = '127.0.0.1') {
    $listen = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($Server.HasExited -or $listen.Count -ne 1 -or $listen[0].LocalAddress -ne $Address -or
        $listen[0].OwningProcess -ne $Server.Id) { throw "无法确认本次服务独占指定地址和端口 $Port。" }
}

function Get-HeyBoxGatewayInfo {
    $info = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSScriptRoot 'heybox-gateway.exe'))
    $info.UseShellExecute = $false
    $info.WorkingDirectory = $PSScriptRoot
    $info.EnvironmentVariables['HEYBOX_WINDOWS_IP'] = $WindowsIP
    $info.EnvironmentVariables['HEYBOX_NAS_IP'] = $NasIP
    return $info
}

function Get-HeyBoxProcessInfo([string]$Arguments) {
    $info = [Diagnostics.ProcessStartInfo]::new($exe, $Arguments)
    $info.UseShellExecute = $false
    $info.WorkingDirectory = $runtime
    $info.CreateNoWindow = $Arguments -eq 'serve'
    $vars = $info.EnvironmentVariables
    foreach ($key in 'OLLAMA_ORIGINS','OLLAMA_DEBUG','OLLAMA_API_KEY','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY') {
        $vars.Remove($key)
    }
    $vars['OLLAMA_HOST'] = '127.0.0.1:11434'
    $vars['OLLAMA_NO_CLOUD'] = '1'
    $vars['OLLAMA_MODELS'] = $models
    $vars['OLLAMA_MAX_LOADED_MODELS'] = '1'
    $vars['OLLAMA_NUM_PARALLEL'] = '1'
    $vars['OLLAMA_NOPRUNE'] = '1'
    $vars['OLLAMA_CONTEXT_LENGTH'] = '2048'
    return $info
}

function New-HeyBoxProcess([string]$Arguments) {
    return [Diagnostics.Process]::Start((Get-HeyBoxProcessInfo $Arguments))
}

function Install-HeyBoxRuntime {
    if ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($base)).AvailableFreeSpace -lt 12GB) {
        throw '首次下载前请预留至少 12 GiB 磁盘空间。'
    }
    [void][IO.Directory]::CreateDirectory($base)
    if (-not (Test-Path -LiteralPath $zip) -or (Get-Item -LiteralPath $zip).Length -lt $archiveSize) {
        Write-Host "下载 Ollama v$version 的 Windows x64 官方包。"
        $curl = Join-Path ([Environment]::SystemDirectory) 'curl.exe'
        & $curl -q --proto '=https' --proto-redir '=https' --fail --location --connect-timeout 25 --retry 3 --speed-time 120 --speed-limit 1024 --continue-at - --output $zip $url
        if ($LASTEXITCODE -ne 0) { throw '下载未完成。可重新运行 Prepare 继续。' }
    }
    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $archiveHash) {
        throw '压缩包摘要不符，未解压或运行。请核对来源和本机文件。'
    }
    Write-Host 'SHA256 校验通过，正在解压。'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $stage = Join-Path $base ('extract-' + [guid]::NewGuid().ToString('N'))
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $stage)
    $hash = (Get-FileHash -LiteralPath (Join-Path $stage 'ollama.exe') -Algorithm SHA256).Hash
    Set-Content -LiteralPath (Join-Path $stage 'heybox.sha256') -Value $hash -Encoding ASCII
    [IO.Directory]::Move($stage, $runtime)
}

Assert-HeyBoxPortFree
$receipt = Join-Path $runtime 'heybox.sha256'
foreach ($path in $base, $runtime, $zip, $models, $exe, $receipt) {
    if ((Test-Path -LiteralPath $path) -and ((Get-Item -Force -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'HeyBox 目录存在链接，请先核对本机文件。'
    }
}
if (-not (Test-Path -LiteralPath $runtime)) {
    if ($Action -ne 'Prepare') { throw '尚无便携版。首次联网准备请使用 Prepare。' }
    Install-HeyBoxRuntime
}
# Detect accidental changes between runs. The receipt is local to the same user.
if ((Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -ne (Get-Content -LiteralPath $receipt -TotalCount 1)) {
    throw '程序与安装时不一致，请核对便携目录。'
}

Assert-HeyBoxPortFree
$gatewayProcess = $null
$server = New-HeyBoxProcess 'serve'
try {
    for ($i = 0; $i -lt 40; $i++) {
        if ($server.HasExited) { throw 'Ollama 启动失败。' }
        if (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue) { break }
        Start-Sleep -Milliseconds 500
    }
    Assert-HeyBoxListener $server
    if ($Action -eq 'Prepare' -and $model -cnotin @(& $helper -Action Models)) {
        Write-Host "首次准备 $model，下载约 2.5 GB。"
        $client = New-HeyBoxProcess "pull $model"
        try {
            while (-not $client.WaitForExit(500)) {
                if ($server.HasExited) { throw '下载期间服务已退出。' }
            }
            if ($client.ExitCode -ne 0) { throw '下载未完成。请检查网络，再运行 Prepare。' }
        } finally {
            if (-not $client.HasExited) { $client.Kill() }
            $client.Dispose()
        }
    }
    Assert-HeyBoxListener $server
    & $helper -Action Test -Model $model
    Assert-HeyBoxListener $server
    if ($Action -eq 'Lan') {
        $gatewayProcess = [Diagnostics.Process]::Start((Get-HeyBoxGatewayInfo))
        for ($i = 0; $i -lt 20; $i++) {
            if ($gatewayProcess.HasExited -or $server.HasExited) { throw '网关或本机服务已退出。' }
            if (Get-NetTCPConnection -LocalPort 11435 -State Listen -ErrorAction SilentlyContinue) { break }
            Start-Sleep -Milliseconds 250
        }
        Assert-HeyBoxListener $gatewayProcess 11435 $WindowsIP
        Assert-HeyBoxListener $server
        Write-Host "HeyBox  http://$($WindowsIP):11435/v1  $model  仅限 $NasIP"
    }
    Write-Host '服务已就绪。请保留窗口，按 Ctrl+C 停止本次服务。'
    while (-not $server.WaitForExit(500)) {
        if ($gatewayProcess -and $gatewayProcess.HasExited) { throw '局域网网关已退出。' }
    }
    throw "本机服务已退出，退出码 $($server.ExitCode)。"
} finally {
    try {
        if ($gatewayProcess) {
            if (-not $gatewayProcess.HasExited) { $gatewayProcess.Kill() }
            $gatewayProcess.Dispose()
        }
    } finally {
        if (-not $server.HasExited) { $server.Kill() }
        $server.Dispose()
    }
}
