#Requires -Version 5.1
# Run with pwsh -NoProfile -File tests/windows/test-ssh.ps1. Never run the installer.
$ErrorActionPreference = 'Stop'
$source = Join-Path $PSScriptRoot '../../scripts/windows/HeyBox-Ssh.ps1'
$errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path $source).Path, [ref]$null, [ref]$errors)
if ($errors) { throw ($errors -join ' ') }
$needed = 'Get-HeyBoxOtherIPv4','Get-HeyBoxProgram','Assert-HeyBoxPolicy','Assert-HeyBoxRule','Disable-HeyBoxGeneratedRule'
$needed += 'Assert-HeyBoxGuard','Get-HeyBoxOfflineSource','Assert-HeyBoxCapabilityState'
foreach ($item in $tree.EndBlock.Statements) {
    if ($item -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $item.Name -in $needed) {
        . ([scriptblock]::Create($item.Extent.Text))
    }
}

$prefix = 'HeyBox-SSH-'
$guard = $prefix + 'Setup'
$allow = $prefix + 'From-NAS'
$defaultRule = 'OpenSSH-Server-In-TCP'
$sshd = 'C:\Windows\System32\OpenSSH\sshd.exe'
$adapter = 'LAN'
$pc = '192.168.1.20'
$nas = '192.168.1.10'
function New-TestRule([string]$Name = 'Example.Package-In-Allow-ServerCapability') {
    [pscustomobject]@{
        Name = $Name; Action = 'Allow'; Profile = 'Any'; Direction = 'Inbound'
        Enabled = 'True'; PrimaryStatus = 'OK'; EnforcementStatus = 'Full'
        Protocol = 'TCP'; LocalPort = 'Any'; OverrideBlockRules = $false
        AppPath = 'Any'; Program = $null; Service = 'Any'; Package = 'Any'
        LocalAddress = 'Any'; RemoteAddress = 'Any'; InterfaceAlias = 'Any'
    }
}
function Get-NetFirewallRule($PolicyStore, $Name) {
    if ($Name) { $script:rules | Where-Object { $_.Name -eq $Name } }
    else { $script:rules }
}
function Get-NetFirewallPortFilter { process { $_ } }
function Get-NetFirewallSecurityFilter { process { $_ } }
function Get-NetFirewallApplicationFilter { process { $_ } }
function Get-NetFirewallServiceFilter { process { $_ } }
function Get-NetFirewallAddressFilter { process { $_ } }
function Get-NetFirewallInterfaceFilter { process { $_ } }
function Disable-NetFirewallRule($Name, $PolicyStore) {
    if ($Name -ne $defaultRule -or $PolicyStore -ne 'PersistentStore') { throw 'Unexpected change' }
    $script:disabled += $Name
    $script:rules | Where-Object { $_.Name -eq $Name } | ForEach-Object { $_.Enabled = 'False' }
}
$passed = 0
function Test-Case($Label, [scriptblock]$Run, [string]$Failure) {
    $WarningPreference = 'SilentlyContinue'
    try { & $Run }
    catch {
        if (-not $Failure -or $_.Exception.Message -notmatch $Failure) { throw }
        $script:passed++
        return
    }
    if ($Failure) { throw "Missed conflict in $Label" }
    $script:passed++
}
function Test-Existing($Label, [hashtable]$Fields, [switch]$Reject) {
    $r = New-TestRule
    foreach ($key in $Fields.Keys) { $r.$key = $Fields[$key] }
    $script:rules = @($r)
    $failure = if ($Reject) { '发现 1 条' }
    Test-Case $Label { Assert-HeyBoxPolicy -BeforeSetup } $failure
}
Test-Existing 'App capability, no visible package metadata' @{ Protocol = 'Any' }
Test-Existing 'Named application' @{ AppPath = 'C:\Windows\other.exe' }
Test-Existing 'Port 22 on the same capability name' @{ LocalPort = 22 } -Reject
Test-Existing 'Port range includes 22' @{ LocalPort = @('21-23','443'); Protocol = '6' } -Reject
Test-Existing 'Comma separated' @{ LocalPort = '443, 22' } -Reject
Test-Existing 'Other ports' @{ LocalPort = @('1-21','23-400') }
Test-Existing 'Disabled' @{ LocalPort = 22; Enabled = 'False' }
Test-Existing 'UDP' @{ LocalPort = 22; Protocol = 'UDP' }
Test-Existing 'Outbound' @{ LocalPort = 22; Direction = 'Outbound' }
Test-Existing 'Authenticated exception' @{ OverrideBlockRules = $true; Protocol = '256' } -Reject
Test-Existing 'Missing override data' @{ OverrideBlockRules = $null } -Reject
Test-Existing 'Exception action' @{ Action = 'AllowBypass' } -Reject
Test-Existing 'All programs blocked' @{ Action = 'Block' } -Reject
Test-Existing 'Different application blocked' @{ Action = 'Block'; AppPath = 'C:\Windows\other.exe' }
Test-Existing 'Existing sshd service' @{ Service = 'sshd' } -Reject
Test-Existing 'CIM AppPath' @{ AppPath = $sshd } -Reject
Test-Existing 'Program alias' @{ AppPath = $null; Program = $sshd } -Reject
$rules = @((New-TestRule 'first'),(New-TestRule 'second'))
$rules[0].LocalPort = '1-65535'
$rules[1].OverrideBlockRules = 'True'
Test-Case 'Report multiple conflicts together' { Assert-HeyBoxPolicy -BeforeSetup } '发现 2 条'
$rules = @((New-TestRule $defaultRule))
$rules[0].Enabled = $true
Test-Case 'No changes to a preexisting default' { Assert-HeyBoxPolicy -BeforeSetup } '已有 OpenSSH'
$disabled = @()
Test-Case 'Disable only generated default' { Disable-HeyBoxGeneratedRule }
$rules = @((New-TestRule))
Test-Case 'Missing optional default' { Disable-HeyBoxGeneratedRule }
if (($disabled -join ',') -ne $defaultRule) { throw 'Incorrect default rule handling' }
$other = @(Get-HeyBoxOtherIPv4 $nas)
if (($other -join ',') -ne '0.0.0.1-192.168.1.9,192.168.1.11-255.255.255.254') { throw 'Bad source bounds' }
if (((Get-HeyBoxOtherIPv4 '10.1.2.0') -join ',') -ne '0.0.0.1-10.1.1.255,10.1.2.1-255.255.255.254') {
    throw 'Octet rollover'
}
$r = New-TestRule $guard
$rules = @($r)
$r.Action = 'Block'
$r.LocalPort = '22'
$scope = @{ Profile = 'Any' }
$verify = { Assert-HeyBoxRule $guard 'Block' $scope }
$r.EnforcementStatus = @('ProfileInactive','Enforced')
Test-Case 'Windows 11 mixed status on setup guard' $verify
$r.EnforcementStatus = @('Enforced','ProfileInactive','Enforced')
Test-Case 'Reordered and repeated statuses' $verify
$r.EnforcementStatus = [uint16[]]@(5,1)
Test-Case 'CIM numeric statuses' $verify
$r.EnforcementStatus = 'ProfileInactive Enforced'
Test-Case 'Rendered status list' $verify
$r.EnforcementStatus = 'InactiveProfile, Full'
Test-Case 'CIM status names' $verify
$r.EnforcementStatus = 'Enforced'
Test-Case 'Enforced guard' $verify
$r.EnforcementStatus = 'ProfileInactive'
Test-Case 'Guard must be active' $verify '未能确认规则生效'
$r.EnforcementStatus = $null
Test-Case 'Missing guard status' $verify '未能确认规则生效'
foreach ($bad in 'NotApplicable','LocalFirewallRulesDisallowed','InterfaceResolutionEmpty',
    'ApplicationResolutionEmpty','OptimizedOut','Unknown',0,2,4,16,24) {
    $r.EnforcementStatus = @('ProfileInactive','Enforced',$bad)
    Test-Case "Reject mixed status with $bad" $verify '未能确认规则生效'
}
$r.EnforcementStatus = @('ProfileInactive','Enforced')
$r.Profile = 'Private'
Test-Case 'Private alone cannot protect installation' $verify '网络范围不符'
$r.Profile = 'Any'
$r.Name = $prefix + 'OtherSources'
$r.AppPath = $sshd
$r.RemoteAddress = @($other[1],$other[0])
$scope = @{ Profile = 'Any'; Program = $sshd; RemoteAddress = $other }
$verify = { Assert-HeyBoxRule $r.Name 'Block' $scope }
Test-Case 'Reordered effective ranges' $verify
$r.RemoteAddress = ($other -join ', ') -replace '-', ' - '
Test-Case 'Equivalent range spacing' $verify
$r.RemoteAddress = $other[0]
Test-Case 'Missing high block range' $verify '地址范围'
$r.RemoteAddress = $other
$r.EnforcementStatus = 'InterfaceResolutionEmpty'
Test-Case 'OK status without full enforcement' $verify '未能确认规则生效'
$r.EnforcementStatus = 'Full'
$r.PrimaryStatus = 'Inactive'
Test-Case 'Dormant restriction' $verify '未能确认规则生效'
$r.Name = $prefix + 'OtherNetworks'
$r.Profile = 'Public, Domain'
$r.EnforcementStatus = 'ProfileInactive'
$r.RemoteAddress = 'Any'
$scope = @{ Profile = @('Domain','Public'); Program = $sshd }
Test-Case 'Private LAN only' $verify
$r.Profile = @('Domain','Public')
Test-Case 'Profile array' $verify
$r.PrimaryStatus = 'OK'
$r.EnforcementStatus = @('ProfileInactive','Enforced')
Test-Case 'One other profile active' $verify
$r.PrimaryStatus = 'Inactive'
$r.EnforcementStatus = 'InactiveProfile'
Test-Case 'CIM inactive profile' $verify
$r.EnforcementStatus = @('ProfileInactive','InterfaceResolutionEmpty')
Test-Case 'Multiple inactivity reasons' $verify '未能确认规则生效'
$r.EnforcementStatus = 'LocalFirewallRulesDisallowed'
Test-Case 'Blocked by policy' $verify '未能确认规则生效'
$r.Name = $prefix + 'IPv6'
$r.PrimaryStatus = 'OK'
$r.EnforcementStatus = 'Full'
$r.Profile = 'Any'
$r.RemoteAddress = '0:0:0:0:0:0:0:2-FFFF:FFFF:FFFF:FFFF:FFFF:FFFF:FFFF:FFFF'
$scope = @{ Profile = 'Any'; Program = $sshd; RemoteAddress = '::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff' }
Test-Case 'IPv6 range' $verify
$r.RemoteAddress = '::3-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'
Test-Case 'Partial IPv6 range' $verify '地址范围'
$r.Name = $allow
$r.Action = 'Allow'
$r.Profile = 'Private'
$r.LocalAddress = $pc
$r.RemoteAddress = $nas
$r.InterfaceAlias = $adapter
$scope = @{ Profile = 'Private'; Program = $sshd; LocalAddress = $pc; RemoteAddress = $nas; InterfaceAlias = $adapter }
$verify = { Assert-HeyBoxRule $allow 'Allow' $scope }
Test-Case 'Exact allow' $verify
$r.EnforcementStatus = 'Enforced'
$r.LocalAddress = "$pc/32"
$r.RemoteAddress = "$nas/255.255.255.255"
Test-Case 'Equivalent single host addresses' $verify
$r.LocalAddress = $pc
$r.RemoteAddress = "$nas/24"
Test-Case 'Larger network is never a single host' $verify '地址范围'
$r.RemoteAddress = $nas
$r.EnforcementStatus = 'ProfileInactive'
Test-Case 'Private allow must be active' $verify '未能确认规则生效'
$r.EnforcementStatus = 'Enforced'
$r.RemoteAddress = 'Any'
Test-Case 'Broader source' $verify '地址范围'
$r.RemoteAddress = $nas
$r.InterfaceAlias = 'Other'
Test-Case 'Wrong adapter' $verify '网卡不符'
$r.InterfaceAlias = $adapter
$r.AppPath = 'Any'
Test-Case 'Missing app binding' $verify '应用程序范围'

# Use separate mocks for persistent configuration and effective enforcement.
& {
    $ResumeFrom = 'C:\offline\OpenSSH-Server-Package~31bf3856ad364e35~amd64~~.cab'
    function New-TestGuard {
        $item = New-TestRule $guard
        $item.Action = 'Block'
        $item.LocalPort = '22'
        $item | Add-Member -NotePropertyName RemotePort -NotePropertyValue 'Any'
        return $item
    }
    function Get-NetFirewallRule($PolicyStore, $Name) {
        if (-not $policy.ContainsKey($PolicyStore)) { throw 'Unexpected policy store' }
        $policy[$PolicyStore] | Where-Object { -not $Name -or $_.Name -eq $Name }
    }
    $policy = @{ PersistentStore = @((New-TestGuard)); ActiveStore = @((New-TestGuard)) }
    $policy.PersistentStore[0].EnforcementStatus = 'NotApplicable'
    $policy.ActiveStore[0].EnforcementStatus = @('ProfileInactive', 'Enforced')
    $check = { Assert-HeyBoxGuard }
    $preflight = { Assert-HeyBoxPolicy -BeforeSetup }
    Test-Case 'Resume after failed online install' $check
    Test-Case 'Resume tolerates only the previous guard' $preflight
    foreach ($store in 'PersistentStore','ActiveStore') {
        $savedRules = $policy[$store]
        $policy[$store] = @()
        Test-Case "Missing guard in $store" $check '未能确认规则生效'
        $policy[$store] = @((New-TestGuard), (New-TestGuard))
        Test-Case "Duplicate guard in $store" $check '未能确认规则生效'
        foreach ($extraName in $defaultRule,$allow,($prefix + 'OtherSources')) {
            $policy[$store] = $savedRules + @((New-TestRule $extraName))
            Test-Case "Unexpected $extraName in $store" $preflight '已有 OpenSSH'
        }
        foreach ($case in @(
            @('Direction','Outbound','未能确认规则生效'),
            @('Enabled','False','未能确认规则生效'),
            @('Action','Allow','未能确认规则生效'),
            @('Protocol','UDP','防火墙端口不符'),
            @('LocalPort','2222','防火墙端口不符'),
            @('Profile','Private','网络范围不符'),
            @('Service','sshd','临时阻断的范围'),
            @('InterfaceAlias',$adapter,'临时阻断的范围'),
            @('RemotePort','22','临时阻断的范围'),
            @('AppPath',$sshd,'应用程序范围'),
            @('LocalAddress',$pc,'地址范围'),
            @('RemoteAddress',$nas,'地址范围')
        )) {
            $changed = New-TestGuard
            $field = $case[0]
            $changed.$field = $case[1]
            $policy[$store] = @($changed)
            Test-Case "Changed guard $field in $store" $check $case[2]
        }
        $policy[$store] = $savedRules
    }
    $policy.ActiveStore[0].EnforcementStatus = 'ProfileInactive'
    Test-Case 'Resume rejects a dormant effective block' $preflight '未能确认规则生效'
    $policy.ActiveStore[0].EnforcementStatus = 'Enforced'
    $otherRule = New-TestRule 'other inbound rule'
    $otherRule.LocalPort = '22'
    $policy.ActiveStore += $otherRule
    Test-Case 'The guard never hides another port 22 rule' $preflight '发现 1 条'
    $ResumeFrom = ''
    Test-Case 'Normal installation cannot reuse a guard' $preflight '已有 OpenSSH'
}

# No file system calls. Validate literal paths, source isolation and digest checking.
& {
    $directory = 'C:\offline'
    $filename = 'OpenSSH-Server-Package~31bf3856ad364e35~amd64~~.cab'
    $ResumeFrom = "$directory\$filename"
    $CabHash = 'a' * 64
    $file = [pscustomobject]@{
        Name = $filename; FullName = $ResumeFrom; DirectoryName = $directory
        PSIsContainer = $false; Attributes = [IO.FileAttributes]::Normal
    }
    $cabCount = 1
    function Get-Item($LiteralPath, [switch]$Force) {
        if ($LiteralPath -ne $file.FullName -or -not $Force) { throw 'Unexpected source path' }
        $file
    }
    function Get-ChildItem($LiteralPath, [switch]$File, $Filter, [switch]$Force) {
        if ($LiteralPath -ne $directory -or -not $File -or $Filter -ne '*.cab' -or -not $Force) {
            throw 'Unexpected directory scan'
        }
        for ($index = 0; $index -lt $cabCount; $index++) { "mock-$index.cab" }
    }
    function Get-FileHash($LiteralPath, $Algorithm) {
        if ($LiteralPath -ne $file.FullName -or $Algorithm -ne 'SHA256') { throw 'Unexpected digest request' }
        [pscustomobject]@{ Hash = 'A' * 64 }
    }
    $verifySource = {
        if ((Get-HeyBoxOfflineSource) -ne $directory) { throw 'Expected source directory' }
    }
    Test-Case 'One local server CAB with a matching SHA256' $verifySource
    $badInput = '恢复安装需要'
    $badCab = '请单独存放'
    $CabHash = 'b' * 64
    Test-Case 'Reject digest mismatch' $verifySource $badCab
    $CabHash = 'a' * 63
    Test-Case 'Reject truncated digest' $verifySource $badInput
    $CabHash = 'a' * 64
    foreach ($ResumeFrom in $filename, "\\server\share\$filename") {
        Test-Case 'Reject non-local or relative source before lookup' $verifySource $badInput
    }
    $ResumeFrom = $file.FullName
    $file.Name = 'other.cab'
    Test-Case 'Reject a different package' $verifySource $badCab
    $file.Name = $filename
    $file.PSIsContainer = $true
    Test-Case 'Reject a directory' $verifySource $badCab
    $file.PSIsContainer = $false
    $file.Attributes = [IO.FileAttributes]::ReparsePoint
    Test-Case 'Reject a reparse point' $verifySource $badCab
    $file.Attributes = [IO.FileAttributes]::Normal
    $cabCount = 2
    Test-Case 'Reject an extra CAB' $verifySource $badCab
}

& {
    foreach ($ResumeFrom in '', 'C:\offline\package.cab') {
        foreach ($state in 'NotPresent','Staged','Removed','Installed','InstallPending',
            'UninstallPending','PartiallyInstalled','Superseded','Unknown','') {
            $allowed = $state -eq 'NotPresent' -or ($ResumeFrom -and $state -in 'Staged','Removed')
            $failure = if (-not $allowed) { '服务器组件不满足安装条件。状态' }
            Test-Case "Capability $state with resume=$([bool]$ResumeFrom)" { Assert-HeyBoxCapabilityState $state } $failure
        }
    }
}
Write-Host "$passed policy cases and IPv4 range checks passed"
