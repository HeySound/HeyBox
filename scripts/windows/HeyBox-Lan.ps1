#Requires -Version 5.1
<#
.SYNOPSIS
核对、添加或撤销一条仅供 NAS 访问 HeyBox 网关的 Windows 入站规则。
仅 Install 与 Remove 需要提升权限。本脚本不会启动程序或更改其他规则。
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory = $true)][string]$WindowsIP,
    [Parameter(Mandatory = $true)][string]$NasIP,
    [ValidateSet('Check','Install','Remove')][string]$Action = 'Check'
)
$ErrorActionPreference = 'Stop'
$name = 'HeyBox-AI-From-NAS'
$label = 'HeyBox AI - one NAS on private LAN'
$gateway = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'heybox-gateway.exe'))

function Assert-HeyBoxLanAddresses {
    foreach ($value in $WindowsIP, $NasIP) {
        $ip = $null
        if ($value -notmatch '^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)[0-9.]+\z' -or
            -not [Net.IPAddress]::TryParse($value, [ref]$ip) -or $ip.ToString() -cne $value) {
            throw '请填写两个完整的十进制私网 IPv4 地址。'
        }
    }
    if ($WindowsIP -eq $NasIP) { throw '两台设备的地址必须不同。' }
}

function Get-HeyBoxLanAdapter {
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4)
    $local = @($addresses | Where-Object { $_.IPAddress -eq $WindowsIP })
    if ($NasIP -in $addresses.IPAddress -or $local.Count -ne 1 -or $local[0].AddressState -ne 'Preferred') {
        throw '请核对本机与 NAS 的地址。'
    }
    $network = @(Get-NetConnectionProfile -InterfaceIndex $local[0].InterfaceIndex)
    $alias = $local[0].InterfaceAlias
    if ($network.Count -ne 1 -or $network[0].NetworkCategory -ne 'Private' -or
        -not $alias -or [Management.Automation.WildcardPattern]::ContainsWildcardCharacters($alias)) {
        throw '无法确认唯一的专用网络接口。'
    }
    $profile = @(Get-NetFirewallProfile -PolicyStore ActiveStore -Name Private)
    if ((Get-Service -Name MpsSvc).Status -ne 'Running' -or $profile.Count -ne 1 -or
        [string]$profile[0].Enabled -ne 'True' -or $profile[0].DefaultInboundAction -ne 'Block' -or
        [string]$profile[0].AllowLocalFirewallRules -eq 'False' -or [string]$profile[0].AllowInboundRules -eq 'False' -or
        ($profile[0].DisabledInterfaceAliases | Where-Object { $_ -and $_ -ne 'NotConfigured' })) {
        throw '请核对专用网络防火墙、默认入站阻止和本机规则策略。'
    }
    return $alias
}

function Assert-HeyBoxLanRule([string]$Store, [string]$Adapter) {
    $rules = @(Get-NetFirewallRule -PolicyStore $Store -Name $name)
    if ($rules.Count -ne 1) { throw "无法核实唯一的 $name 规则。" }
    $rule = $rules[0]
    if ($rule.DisplayName -ne $label -or $rule.Direction -ne 'Inbound' -or $rule.Action -ne 'Allow' -or
        [string]$rule.Enabled -ne 'True' -or ($rule.Profile -join ',') -ne 'Private' -or
        [string]$rule.EdgeTraversalPolicy -ne 'Block') {
        throw "同名规则用途或配置不符 $Store。"
    }
    $port = $rule | Get-NetFirewallPortFilter
    $scope = $rule | Get-NetFirewallAddressFilter
    $nic = $rule | Get-NetFirewallInterfaceFilter
    $app = $rule | Get-NetFirewallApplicationFilter
    $program = $app.AppPath
    if (-not $program) { $program = $app.Program }
    $mask = '/(32|255\.255\.255\.255)$'
    if ($port.Protocol -notin 'TCP','6' -or ($port.LocalPort -join ',') -ne '11435' -or
        (($scope.LocalAddress -join ',') -replace $mask,'') -ne $WindowsIP -or
        (($scope.RemoteAddress -join ',') -replace $mask,'') -ne $NasIP -or
        @($nic.InterfaceAlias).Count -ne 1 -or -not $nic.InterfaceAlias -or $nic.InterfaceAlias -contains 'Any' -or
        [Management.Automation.WildcardPattern]::ContainsWildcardCharacters(($nic.InterfaceAlias -join ',')) -or
        ($Adapter -and ($nic.InterfaceAlias -join ',') -ne $Adapter) -or
        -not $program -or [Environment]::ExpandEnvironmentVariables($program.Trim('"')) -ne $gateway) {
        throw "请核对 $Store 的网关路径、网卡、端口和两端地址。"
    }
    if ($Store -eq 'ActiveStore') {
        $statuses = @(($rule.EnforcementStatus -join ',') -split '[,\s]+')
        if ($rule.PrimaryStatus -ne 'OK' -or -not ($statuses | Where-Object { $_ -in 'Enforced','Full','1' }) -or
            ($statuses | Where-Object { $_ -notin 'Enforced','Full','1','ProfileInactive','InactiveProfile','5' })) {
            throw "规则未生效 $($rule.PrimaryStatus) / $($statuses -join ',')。"
        }
    }
}

function Assert-HeyBoxLanPrivileges {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw '添加或撤销防火墙规则需要管理员权限。'
    }
}

function Assert-HeyBoxLanPortFree {
    if ([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq 11435 }) { throw '请先停止已占用 TCP 11435 的服务。' }
}

function Invoke-HeyBoxLan {
    Assert-HeyBoxLanAddresses
    if ($Action -ne 'Check') { Assert-HeyBoxLanPrivileges }
    Assert-HeyBoxLanPortFree
    if ($Action -eq 'Remove') {
        # Removal must still work after a DHCP change or an unplugged cable.
        Assert-HeyBoxLanRule 'PersistentStore' ''
        Remove-NetFirewallRule -PolicyStore PersistentStore -Name $name
        Write-Host "已移除 $name。"
        return
    }
    if (-not (Test-Path -LiteralPath $gateway -PathType Leaf)) { throw '同目录缺少 heybox-gateway.exe。' }
    $adapter = Get-HeyBoxLanAdapter
    $created = $false
    try {
        if ($Action -eq 'Install') {
            foreach ($store in 'PersistentStore','ActiveStore') {
                if (Get-NetFirewallRule -PolicyStore $store | Where-Object { $_.Name -eq $name }) {
                    throw '已有同名规则，请先检查。未覆盖现有规则。'
                }
            }
            $settings = @{
                Name = $name; DisplayName = $label; PolicyStore = 'PersistentStore'
                Direction = 'Inbound'; Action = 'Allow'; Enabled = 'True'; Profile = 'Private'
                Program = $gateway; Protocol = 'TCP'; LocalPort = '11435'; InterfaceAlias = $adapter
                LocalAddress = $WindowsIP; RemoteAddress = $NasIP; EdgeTraversalPolicy = 'Block'
            }
            New-NetFirewallRule @settings | Out-Null
            $created = $true
        }
        Assert-HeyBoxLanRule 'PersistentStore' $adapter
        Assert-HeyBoxLanRule 'ActiveStore' $adapter
        Write-Host "网关入站规则已核实  $adapter  $NasIP -> $WindowsIP TCP 11435  Private"
    } catch {
        if ($created) {
            Write-Warning "校验失败，正在撤销本次添加的 $name。"
            Remove-NetFirewallRule -PolicyStore PersistentStore -Name $name
        }
        throw
    }
}

Invoke-HeyBoxLan
