#Requires -Version 5.1
<#
.SYNOPSIS
首次安装 Windows 自带的 OpenSSH Server。默认只检查，详见 docs/windows.md。
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory = $true)][string]$NasIP,
    [Parameter(Mandatory = $true)][string]$WindowsIP,
    [switch]$Install,
    [string]$ResumeFrom,
    [string]$CabHash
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
        if ($p.Count -ne 1 -or [string]$p[0].Enabled -ne 'True' -or $p[0].DefaultInboundAction -ne 'Block' -or
            ($p[0].DisabledInterfaceAliases | Where-Object { $_ -and $_ -ne 'NotConfigured' }) -or
            [string]$p[0].AllowLocalFirewallRules -eq 'False' -or
            ($name -eq 'Private' -and [string]$p[0].AllowInboundRules -eq 'False')) {
            throw "无法确认 $name 防火墙开启、默认阻止入站且接受本机规则。"
        }
    }
    return $local[0].InterfaceAlias
}

function Get-HeyBoxProgram($Rule) {
    $apps = @($Rule | Get-NetFirewallApplicationFilter)
    if ($apps.Count -ne 1) { throw "无法核实防火墙应用筛选器 $($Rule.Name)。" }
    # Windows PowerShell exposes Program as an alias for the CIM field AppPath.
    $path = $apps[0].AppPath
    if (-not $path) { $path = $apps[0].Program }
    if ($path) { return [Environment]::ExpandEnvironmentVariables($path.Trim().Trim('"')) }
}

function Assert-HeyBoxPolicy([switch]$BeforeSetup, [string[]]$InstalledRules = @()) {
    $rules = @(Get-NetFirewallRule -PolicyStore ActiveStore)
    if (-not $rules.Count) { throw '无法读取生效的防火墙策略。' }
    if ($BeforeSetup) {
        $persistent = @(Get-NetFirewallRule -PolicyStore PersistentStore)
        $names = @($rules.Name) + @($persistent.Name)
        if ($ResumeFrom) {
            Assert-HeyBoxGuard
            $names = @($names | Where-Object { $_ -ne $guard })
        }
        if ($defaultRule -in $names -or ($names -like "$prefix*")) { throw '已有 OpenSSH 或 HeyBox 规则，未改动。' }
    }
    $conflicts = @()
    foreach ($rule in $rules) {
        if ([string]$rule.Enabled -ne 'True' -or $rule.Direction -ne 'Inbound') { continue }
        if ((-not $BeforeSetup -or $ResumeFrom) -and $rule.Name -eq $guard) { continue }
        if (-not $BeforeSetup -and $rule.Name -in $InstalledRules) { continue }
        $filters = @($rule | Get-NetFirewallPortFilter)
        if ($filters.Count -ne 1 -or -not $filters[0].Protocol) {
            throw "无法核实防火墙端口筛选器 $($rule.Name)。"
        }
        $filter = $filters[0]
        if ($filter.Protocol -notin 'TCP','6','Any','256') { continue }
        $ports = @(($filter.LocalPort -join ',') -split ',\s*')
        $allPorts = $ports -contains 'Any' -or $ports -contains ''
        $explicit = $false
        foreach ($port in $ports) {
            if ($port -eq '22' -or ($port -match '^(\d+)-(\d+)$' -and
                [int]$Matches[1] -le 22 -and [int]$Matches[2] -ge 22)) {
                $explicit = $true
            }
        }
        if ($explicit) { $conflicts += "TCP 22 端口或范围  $($rule.Name)"; continue }
        if (-not $allPorts) { continue }

        # A package capability can appear as Any even in the application filter.
        # Never whitelist a display name. Explicit sshd blocks take precedence over
        # ordinary allows, but not over authenticated IPsec exceptions.
        $security = @($rule | Get-NetFirewallSecurityFilter)
        if ($security.Count -ne 1 -or [string]$security[0].OverrideBlockRules -notin 'False','0' -or
            [string]$rule.Action -notin 'Allow','Block','2','4') {
            $conflicts += "规则可能覆盖阻断  $($rule.Name)"
            continue
        }
        $program = Get-HeyBoxProgram $rule
        $service = ($rule | Get-NetFirewallServiceFilter).Service
        if ($program -match '(^|\\)sshd\.exe$' -or $service -eq 'sshd') {
            $conflicts += "已有 sshd 规则  $($rule.Name)"
        } elseif ([string]$rule.Action -in 'Block','4' -and
            (-not $program -or $program -eq 'Any') -and (-not $service -or $service -eq 'Any')) {
            $conflicts += "已有全端口阻断  $($rule.Name)"
        }
    }
    if ($conflicts.Count) {
        foreach ($description in $conflicts) { Write-Warning $description }
        throw "发现 $($conflicts.Count) 条需核对的防火墙规则。请保留现有规则。"
    }
}

function Assert-HeyBoxGuard {
    foreach ($store in 'PersistentStore','ActiveStore') {
        Assert-HeyBoxRule $guard 'Block' @{ Profile = 'Any' } $store
    }
}

function Assert-HeyBoxRule([string]$Name, [string]$Action, [hashtable]$Scope, [string]$Store = 'ActiveStore') {
    $rule = @(Get-NetFirewallRule -PolicyStore $Store -Name $Name)
    if ($rule.Count -ne 1 -or [string]$rule[0].Enabled -ne 'True' -or $rule[0].Direction -ne 'Inbound' -or
        $rule[0].Action -ne $Action) {
        throw "未能确认规则生效 $Name。"
    }
    $profiles = @(($rule[0].Profile -join ',') -split '[,\s]+' | Sort-Object -Unique)
    $expectedProfiles = @($Scope.Profile | Sort-Object -Unique)
    if (($profiles -join ',') -ne ($expectedProfiles -join ',')) {
        throw "规则的网络范围不符 $Name。实际 $($profiles -join ',')"
    }
    # ActiveStore returns an array. On a private LAN an Any-profile rule can
    # simultaneously be Enforced (CIM Full) and ProfileInactive (InactiveProfile).
    $statuses = @(($rule[0].EnforcementStatus -join ',') -split '[,\s]+')
    $enforced = $false
    $inactive = $false
    foreach ($status in $statuses) {
        # PersistentStore describes configuration only. Always verify ActiveStore separately.
        if ($Store -ne 'ActiveStore') { break }
        if ($status -in 'Enforced','Full','1') { $enforced = $true }
        elseif ($status -in 'ProfileInactive','InactiveProfile','5') { $inactive = $true }
        else { throw "未能确认规则生效 $Name。未知或异常状态 [$($statuses -join ',')]" }
    }
    # Only the dedicated Domain/Public block can be entirely inactive.
    $dormant = $Name -eq ($prefix + 'OtherNetworks') -and $Action -eq 'Block' -and
        ($profiles -join ',') -eq 'Domain,Public' -and $inactive -and -not $enforced -and
        [string]$rule[0].PrimaryStatus -in 'OK','Inactive'
    if ($Store -eq 'ActiveStore' -and -not $dormant -and ($rule[0].PrimaryStatus -ne 'OK' -or -not $enforced)) {
        throw "未能确认规则生效 $Name。状态 $($rule[0].PrimaryStatus) / $($statuses -join ',')"
    }
    $port = $rule | Get-NetFirewallPortFilter
    if ($port.Protocol -notin 'TCP','6' -or ($port.LocalPort -join ',') -ne '22') {
        throw "防火墙端口不符 $Name。"
    }
    $program = Get-HeyBoxProgram $rule[0]
    if ($Name -eq $guard -and $ResumeFrom) {
        $serviceFilter = $rule | Get-NetFirewallServiceFilter
        $interfaceFilter = $rule | Get-NetFirewallInterfaceFilter
        if ($serviceFilter.Service -ne 'Any' -or ($interfaceFilter.InterfaceAlias -join ',') -ne 'Any' -or
            ($port.RemotePort -join ',') -ne 'Any') { throw '临时阻断的范围已变化。' }
    }
    if (($Scope.Program -and $program -ne $Scope.Program) -or
        (-not $Scope.Program -and $program -and $program -ne 'Any')) {
        throw "规则的应用程序范围不符 $Name。"
    }
    $addresses = @($rule | Get-NetFirewallAddressFilter)
    if ($addresses.Count -ne 1) { throw "无法核实防火墙地址筛选器 $Name。" }
    foreach ($field in 'LocalAddress','RemoteAddress') {
        $expected = @('Any')
        if ($Scope[$field]) { $expected = @($Scope[$field] | Sort-Object) }
        $actual = @(($addresses[0].$field -join ',') -split ',' | ForEach-Object {
            # Only normalize equivalent single-host masks and range spacing.
            $value = $_.Trim() -replace '\s*-\s*','-'
            $value -replace '^(\d+\.\d+\.\d+\.\d+)/(?:32|255\.255\.255\.255)$','$1'
        } | Sort-Object)
        if ($Name -eq ($prefix + 'IPv6') -and $field -eq 'RemoteAddress') {
            $ends = ($actual -join ',') -split '-'
            if ($ends.Count -eq 2 -and [ipaddress]$ends[0] -eq [ipaddress]'::2' -and
                [ipaddress]$ends[1] -eq [ipaddress]'ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff') { continue }
        }
        if (($actual -join ',') -ne ($expected -join ',')) {
            throw "防火墙地址范围不符 $Name / $field。实际 $($actual -join ',')"
        }
    }
    if ($Action -eq 'Allow') {
        $interface = $rule | Get-NetFirewallInterfaceFilter
        if (($interface.InterfaceAlias -join ',') -ne $adapter) {
            throw '实际放行网卡不符。'
        }
    }
}

function Add-HeyBoxRule([string]$Name, [string]$Action, [hashtable]$Scope) {
    New-NetFirewallRule -Name $Name -DisplayName $Name -Direction Inbound -Enabled True -Action $Action -Protocol TCP -LocalPort 22 @Scope | Out-Null
    try {
        # Allow the policy store to converge. Never repeat a write on a retry.
        for ($read = 1; $read -le 4; $read++) {
            try {
                Assert-HeyBoxRule $Name $Action $Scope
                return
            } catch {
                if ($read -eq 4) { throw }
                Start-Sleep -Milliseconds 300
            }
        }
    } catch {
        if ($Name -eq $guard) {
            # No component installation has started. Undo only our new temporary rule.
            Write-Warning "临时阻断校验失败，未开始安装。正在撤销 $guard。"
            Remove-NetFirewallRule -Name $guard -PolicyStore PersistentStore
        }
        throw
    }
}

function Disable-HeyBoxGeneratedRule {
    # No rule of this name existed before we installed the Microsoft capability.
    $createdRules = @(Get-NetFirewallRule -PolicyStore PersistentStore |
        Where-Object { $_.Name -eq $defaultRule })
    if ($createdRules.Count -gt 1) { throw '发现多个同名 OpenSSH 规则。' }
    if ($createdRules.Count -eq 1 -and [string]$createdRules[0].Enabled -ne 'False') {
        Disable-NetFirewallRule -Name $defaultRule -PolicyStore PersistentStore
    }
    if (Get-NetFirewallRule -PolicyStore ActiveStore |
        Where-Object { $_.Name -eq $defaultRule -and [string]$_.Enabled -ne 'False' }) {
        throw '系统的 OpenSSH 通用放行规则仍然生效。'
    }
}

function Assert-HeyBoxCapabilityState([string]$State) {
    if ($State -eq 'NotPresent') { return }
    # A failed online download can stage manifests without installing sshd.
    if ($ResumeFrom -and $State -in 'Staged','Removed') { return }
    throw "服务器组件不满足安装条件。状态 [$State]"
}

function Get-HeyBoxOfflineSource {
    if ($ResumeFrom -notmatch '^[a-z]:\\' -or $CabHash -notmatch '^[0-9a-f]{64}\z') {
        throw '恢复安装需要本地安装包的完整路径和独立核对过的 SHA256。'
    }
    $cab = Get-Item -LiteralPath $ResumeFrom -Force
    if ($cab.PSIsContainer -or $cab.Name -ne 'OpenSSH-Server-Package~31bf3856ad364e35~amd64~~.cab' -or
        ($cab.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        @(Get-ChildItem -LiteralPath $cab.DirectoryName -File -Filter '*.cab' -Force).Count -ne 1 -or
        (Get-FileHash -LiteralPath $cab.FullName -Algorithm SHA256).Hash -ne $CabHash) {
        throw '请单独存放匹配当前系统版本的微软 OpenSSH Server x64 安装包并核对文件摘要。'
    }
    return $cab.DirectoryName
}

Assert-HeyBoxPrivateIP $WindowsIP
Assert-HeyBoxPrivateIP $NasIP
if ($NasIP -eq $WindowsIP) { throw '两端地址不能相同。' }
if ($Install -and -not $admin) { throw '安装需要在 Windows 本机以管理员身份运行。' }
if (-not [Environment]::Is64BitProcess) { throw '请使用 64 位 Windows PowerShell。' }
if ($ResumeFrom -or $CabHash) { $null = Get-HeyBoxOfflineSource }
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
    $feature = @(Get-WindowsCapability -Online -Name $capability)
    if ($feature.Count -ne 1 -or $feature[0].Name -ne $capability) { throw '无法识别 OpenSSH Server 组件。' }
    Write-Host "OpenSSH Server 组件状态  $($feature[0].State)"
    Assert-HeyBoxCapabilityState $feature[0].State
    if ($ResumeFrom) {
        $packages = @(Get-WindowsPackage -Online | Where-Object { $_.PackageName -match '^(OpenSSH-Server|Microsoft-OneCore-OpenSSH-ServerOnly)-Package~' })
        foreach ($package in $packages) {
            Write-Host "$($package.PackageName)  $($package.PackageState)"
            Assert-HeyBoxCapabilityState $package.PackageState
        }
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
    if ($ResumeFrom) {
        $sourceDir = Get-HeyBoxOfflineSource
        Assert-HeyBoxGuard
    } else {
        Add-HeyBoxRule $guard 'Block' @{ Profile = 'Any' }
    }
    $attempted = $true
    Write-Host '正在通过 Windows 可选功能安装 OpenSSH Server。'
    if ($ResumeFrom) {
        Write-Host '已核对临时阻断和本地安装包，使用离线源。'
        $result = Add-WindowsCapability -Online -Name $capability -Source $sourceDir -LimitAccess
    } else {
        $result = Add-WindowsCapability -Online -Name $capability
    }
    Disable-HeyBoxGeneratedRule
    if ($result.RestartNeeded) { throw 'Windows 要求重启。先保留临时阻断，复核安装状态。' }
    $service = Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'"
    if ([Environment]::ExpandEnvironmentVariables($service.PathName.Trim('"')) -ne $sshd -or $service.StartMode -ne 'Manual' -or
        $service.State -ne 'Stopped') { throw '新服务的程序路径、启动类型或状态异常。' }
    Assert-HeyBoxPolicy
    if ((Get-HeyBoxPrivateInterface) -ne $adapter) { throw '网卡已变更。' }

    Write-Host '正在核实仅允许 NAS 访问的 SSH 规则。'
    $scopes = [ordered]@{
        OtherNetworks = @{ Profile = @('Domain','Public'); Program = $sshd }
        IPv6 = @{
            Profile = 'Any'; Program = $sshd
            RemoteAddress = '::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'
        }
        OtherSources = @{
            Profile = 'Any'; Program = $sshd; RemoteAddress = @(Get-HeyBoxOtherIPv4 $NasIP)
        }
        OtherDestinations = @{
            Profile = 'Any'; Program = $sshd; LocalAddress = @(Get-HeyBoxOtherIPv4 $WindowsIP)
        }
    }
    $nasScope = @{
        Profile = 'Private'; Program = $sshd; InterfaceAlias = $adapter
        LocalAddress = $WindowsIP; RemoteAddress = $NasIP
    }
    foreach ($key in $scopes.Keys) { Add-HeyBoxRule ($prefix + $key) 'Block' $scopes[$key] }
    Add-HeyBoxRule $allow 'Allow' $nasScope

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
    $installed = @($allow) + @($scopes.Keys | ForEach-Object { $prefix + $_ })
    Assert-HeyBoxPolicy -InstalledRules $installed
    foreach ($key in $scopes.Keys) { Assert-HeyBoxRule ($prefix + $key) 'Block' $scopes[$key] }
    Assert-HeyBoxRule $allow 'Allow' $nasScope
    if ((Get-HeyBoxPrivateInterface) -ne $adapter) { throw '网络状态已变化。' }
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
        Disable-NetFirewallRule -Name $defaultRule -PolicyStore PersistentStore -ErrorAction SilentlyContinue
        Disable-NetFirewallRule -Name $allow -ErrorAction SilentlyContinue
    }
}
