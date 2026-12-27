#Requires -Version 5.1
<#
.SYNOPSIS
首次安装 Windows 自带的 OpenSSH Server。默认只检查，详见 docs/windows.md。
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory = $true)][string]$NasIP,
    [Parameter(Mandatory = $true)][string]$WindowsIP,
    [switch]$Install
)

$ErrorActionPreference = 'Stop'
$capability = 'OpenSSH.Server~~~~0.0.1.0'
$defaultRule = 'OpenSSH-Server-In-TCP'
$prefix = 'HeyBox-SSH-'
$guard = $prefix + 'Setup'
$allow = $prefix + 'From-NAS'
$sshd = Join-Path ([Environment]::SystemDirectory) 'OpenSSH\sshd.exe'
$sshDir = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'ssh'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = [Security.Principal.WindowsPrincipal]::new($identity).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)

function Assert-HeyBoxPrivateIP([string]$Value) {
    $ip = $null
    if ($Value -notmatch '^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)[0-9.]+\z' -or
        -not [Net.IPAddress]::TryParse($Value, [ref]$ip) -or $ip.ToString() -cne $Value) {
        throw '两端都必须使用完整的十进制私网 IPv4 地址。'
    }
}

function Get-HeyBoxOtherIPv4([string]$Value) {
    # RFC 1918 addresses cannot be at either end of the IPv4 space.
    $bytes = ([Net.IPAddress]::Parse($Value)).GetAddressBytes()
    [array]::Reverse($bytes)
    $n = [BitConverter]::ToUInt32($bytes, 0)
    foreach ($offset in -1, 1) {
        $adjacent = [BitConverter]::GetBytes([uint32]([long]$n + $offset))
        [array]::Reverse($adjacent)
        $ip = [Net.IPAddress]::new($adjacent).ToString()
        if ($offset -lt 0) { "0.0.0.1-$ip" } else { "$ip-255.255.255.254" }
    }
}

function Get-HeyBoxPrivateInterface {
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4)
    $local = @($addresses | Where-Object { $_.IPAddress -eq $WindowsIP })
    if ($NasIP -in $addresses.IPAddress -or $local.Count -ne 1 -or $local[0].AddressState -ne 'Preferred') {
        throw 'WindowsIP 必须是本机可用地址，NasIP 必须属于另一台设备。'
    }
    $network = @(Get-NetConnectionProfile -InterfaceIndex $local[0].InterfaceIndex)
    if ($network.Count -ne 1 -or $network[0].NetworkCategory -ne 'Private') {
        throw '所选网卡不是专用网络。请先在 Windows 本机确认网络可信。'
    }
    if ((Get-Service -Name MpsSvc).Status -ne 'Running') { throw 'Windows 防火墙未运行。' }
    $profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore)
    foreach ($name in 'Private','Public','Domain') {
        $p = @($profiles | Where-Object { $_.Name -eq $name })
        if ($p.Count -ne 1 -or $p[0].Enabled -ne 'True' -or $p[0].DefaultInboundAction -ne 'Block' -or
            ($p[0].DisabledInterfaceAliases | Where-Object { $_ -and $_ -ne 'NotConfigured' }) -or
            $p[0].AllowLocalFirewallRules -eq 'False' -or
            ($name -eq 'Private' -and $p[0].AllowInboundRules -eq 'False')) {
            throw "无法确认 $name 防火墙开启、默认阻止入站且接受本机规则。"
        }
    }
    return $local[0].InterfaceAlias
}

function Assert-HeyBoxPolicy([switch]$BeforeSetup) {
    $rules = @(Get-NetFirewallRule -PolicyStore ActiveStore)
    if (-not $rules.Count) { throw '无法读取生效的防火墙策略。' }
    if ($BeforeSetup) {
        $names = @($rules.Name) + @((Get-NetFirewallRule -PolicyStore PersistentStore).Name)
        if ($defaultRule -in $names -or ($names -like "$prefix*")) { throw '已有 OpenSSH 或 HeyBox 规则，未改动。' }
    }
    foreach ($rule in $rules) {
        if ($rule.Enabled -ne 'True' -or $rule.Direction -ne 'Inbound') { continue }
        if (-not $BeforeSetup -and $rule.Name -eq $guard) { continue }
        $filter = $rule | Get-NetFirewallPortFilter
        if ($filter.Protocol -notin 'TCP','6','Any','256') { continue }
        foreach ($port in $filter.LocalPort) {
            if ($port -eq '22' -or ($port -match '^(\d+)-(\d+)$' -and
                [int]$Matches[1] -le 22 -and [int]$Matches[2] -ge 22)) {
                throw "已有 TCP 22 规则，请先核对 $($rule.Name)。"
            }
            if ($port -ne 'Any') { continue }
            # Unrelated per-app and per-service rules with LocalPort=Any cannot cover sshd.
            $app = $rule | Get-NetFirewallApplicationFilter
            if (($app.Package -and $app.Package -ne 'Any') -or
                ($app.Program -and $app.Program -ne 'Any' -and $app.Program -notmatch '(^|\\)sshd\.exe$')) { continue }
            $service = ($rule | Get-NetFirewallServiceFilter).Service
            if ($service -and $service -notin 'Any','sshd') { continue }
            throw "已有可匹配 SSH 的全端口规则，请先核对 $($rule.Name)。"
        }
    }
}

function Add-HeyBoxRule([string]$Name, [string]$Action, [hashtable]$Scope) {
    New-NetFirewallRule -Name $Name -DisplayName $Name -Direction Inbound -Enabled True -Action $Action -Protocol TCP -LocalPort 22 @Scope | Out-Null
    $rule = @(Get-NetFirewallRule -PolicyStore ActiveStore -Name $Name)
    if ($rule.Count -ne 1 -or $rule[0].Enabled -ne 'True' -or $rule[0].Direction -ne 'Inbound' -or
        $rule[0].Action -ne $Action) {
        throw "未能确认规则生效 $Name。"
    }
    # A block for Domain and Public can legitimately be dormant on a private LAN.
    # Never accept an inactive installation guard, source restriction or allow rule.
    $inactiveBlock = $false
    if ($Name -eq ($prefix + 'OtherNetworks') -and $Action -eq 'Block') {
        $profiles = @(([string]$rule[0].Profile -split ',\s*') | Sort-Object)
        if (($profiles -join ',') -ne 'Domain,Public') { throw "阻断规则的网络范围不符 $Name。" }
        $reasons = @($rule[0].EnforcementStatus | Select-Object -Unique)
        $inactiveBlock = $rule[0].PrimaryStatus -eq 'Inactive' -and ($reasons -join ',') -eq 'ProfileInactive'
    }
    if ($rule[0].PrimaryStatus -ne 'OK' -and -not $inactiveBlock) {
        throw "未能确认规则生效 $Name。状态 $($rule[0].PrimaryStatus) / $($rule[0].EnforcementStatus)"
    }
    $port = $rule | Get-NetFirewallPortFilter
    if ($port.Protocol -notin 'TCP','6' -or ($port.LocalPort -join ',') -ne '22') {
        throw "防火墙端口不符 $Name。"
    }
    if ($Action -eq 'Allow') {
        $address = $rule | Get-NetFirewallAddressFilter
        $interface = $rule | Get-NetFirewallInterfaceFilter
        if ($rule[0].Profile -ne 'Private' -or ($address.LocalAddress -join ',') -ne $WindowsIP -or
            ($address.RemoteAddress -join ',') -ne $NasIP -or ($interface.InterfaceAlias -join ',') -ne $adapter) {
            throw '实际放行范围与指定的两端地址或网卡不一致。'
        }
    }
}

Assert-HeyBoxPrivateIP $WindowsIP
Assert-HeyBoxPrivateIP $NasIP
if ($NasIP -eq $WindowsIP) { throw '两端地址不能相同。' }
if ($Install -and -not $admin) { throw '安装需要在 Windows 本机以管理员身份运行。' }
if (-not [Environment]::Is64BitProcess) { throw '请使用 64 位 Windows PowerShell。' }
Write-Host "当前 Windows 终端身份  $($identity.Name)"
$adapter = Get-HeyBoxPrivateInterface
Write-Host "专用网卡  $adapter    NAS $NasIP -> Windows $WindowsIP TCP 22"
$servers = Get-CimInstance -ClassName Win32_Service | Where-Object {
    $_.Name -eq 'sshd' -or $_.DisplayName -match 'SSH Server' -or $_.PathName -match '\\(sshd|dropbear)\.exe'
}
if ($servers -or (Test-Path -LiteralPath $sshd) -or (Test-Path -LiteralPath "$sshDir\sshd_config") -or
    (Test-Path -Path "$sshDir\ssh_host_*")) { throw '已存在 SSH 服务、程序或主机配置，停止首次安装。' }
if (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -eq 22 }) {
    throw 'TCP 22 已有监听，未改动。'
}
Write-Host '正在核对现有的防火墙规则，请稍候。'
Assert-HeyBoxPolicy -BeforeSetup
if ($admin) {
    if ((Get-WindowsCapability -Online -Name $capability).State -ne 'NotPresent') {
        throw '服务器组件不是首次安装状态。'
    }
} else { Write-Warning '当前未提升权限，组件状态将在管理员运行时复核。' }
if (-not $Install) {
    Write-Host '只读检查结束。未安装组件、启动服务或修改防火墙。'
    return
}

# Keep the port closed even while Windows creates its automatic allow rule.
$attempted = $false
$starting = $false
$finished = $false
try {
    Add-HeyBoxRule $guard 'Block' @{ Profile = 'Any' }
    $attempted = $true
    Write-Host '正在通过 Windows 可选功能安装 OpenSSH Server。'
    $result = Add-WindowsCapability -Online -Name $capability
    Disable-NetFirewallRule -Name $defaultRule
    if ($result.RestartNeeded) { throw 'Windows 要求重启。先保留临时阻断，复核安装状态。' }
    $service = Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'"
    if ([Environment]::ExpandEnvironmentVariables($service.PathName.Trim('"')) -ne $sshd -or $service.StartMode -ne 'Manual' -or
        $service.State -ne 'Stopped') { throw '新服务的程序路径、启动类型或状态异常。' }
    Assert-HeyBoxPolicy
    if ((Get-HeyBoxPrivateInterface) -ne $adapter) { throw '网卡已变更。' }

    Add-HeyBoxRule ($prefix + 'OtherNetworks') 'Block' @{ Profile = @('Domain','Public'); Program = $sshd }
    Add-HeyBoxRule ($prefix + 'IPv6') 'Block' @{ Profile = 'Any'; Program = $sshd; RemoteAddress = 'Any6' }
    Add-HeyBoxRule ($prefix + 'OtherSources') 'Block' @{
        Profile = 'Any'; Program = $sshd; RemoteAddress = @(Get-HeyBoxOtherIPv4 $NasIP)
    }
    Add-HeyBoxRule ($prefix + 'OtherDestinations') 'Block' @{
        Profile = 'Any'; Program = $sshd; LocalAddress = @(Get-HeyBoxOtherIPv4 $WindowsIP)
    }
    Add-HeyBoxRule $allow 'Allow' @{
        Profile = 'Private'; Program = $sshd; InterfaceAlias = $adapter
        LocalAddress = $WindowsIP; RemoteAddress = $NasIP
    }

    $starting = $true
    Start-Service -Name sshd
    $service = Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'"
    # A new server may still be generating host keys when Start-Service returns.
    for ($i = 0; $i -lt 20; $i++) {
        $listeners = @(Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -eq 22 })
        if ($listeners.Count) { break }
        Start-Sleep -Milliseconds 250
    }
    if ($service.State -ne 'Running' -or -not ($listeners | Where-Object { $_.LocalAddress -in '0.0.0.0',$WindowsIP }) -or
        ($listeners | Where-Object { $_.OwningProcess -ne $service.ProcessId })) {
        throw '未能确认 TCP 22 由新服务独占。'
    }
    # Only read the generated public host key. No user keys or credentials are accessed.
    $pub = Get-Content -LiteralPath "$sshDir\ssh_host_ed25519_key.pub" -TotalCount 1
    if (-not ($pub -match '^ssh-ed25519\s+([A-Za-z0-9+/=]+)(?:\s|$)')) { throw '无法读取 ED25519 主机公钥。' }
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $fingerprint = [Convert]::ToBase64String($hash.ComputeHash([Convert]::FromBase64String($Matches[1]))).TrimEnd('=') }
    finally { $hash.Dispose() }
    if ((Get-HeyBoxPrivateInterface) -ne $adapter -or
        (Get-NetFirewallRule -PolicyStore ActiveStore -Name $defaultRule).Enabled -ne 'False') {
        throw '网络或 OpenSSH 默认规则状态已变化。'
    }
    Write-Host "首次登录请在本机核对 ED25519 指纹  SHA256:$fingerprint"
    Remove-NetFirewallRule -Name $guard
    $finished = $true
    Write-Host '服务已启动，未设开机自启。请用普通 Windows 本地账号从 NAS 登录。'
} finally {
    if ($attempted -and -not $finished) {
        Write-Warning '安装未完成，保留临时阻断。请按文档核对组件状态并撤销本次规则。'
        if ($starting) {
            Stop-Service -Name sshd -ErrorAction Continue
        } else {
            $created = Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'" -ErrorAction Continue
            if ($created -and [Environment]::ExpandEnvironmentVariables($created.PathName.Trim('"')) -eq $sshd) {
                Stop-Service -Name sshd -ErrorAction Continue
            }
        }
        Disable-NetFirewallRule -Name $defaultRule -ErrorAction Continue
        Disable-NetFirewallRule -Name $allow -ErrorAction SilentlyContinue
    }
}
