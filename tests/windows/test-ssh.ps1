#Requires -Version 5.1
# Run with pwsh -NoProfile -File tests/windows/test-ssh.ps1. Never run the installer.
$ErrorActionPreference = 'Stop'
$source = Join-Path $PSScriptRoot '../../scripts/windows/HeyBox-Ssh.ps1'
$errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path $source).Path, [ref]$null, [ref]$errors)
if ($errors) { throw ($errors -join ' ') }
$needed = 'Get-HeyBoxOtherIPv4','Get-HeyBoxProgram','Assert-HeyBoxPolicy','Assert-HeyBoxRule','Disable-HeyBoxGeneratedRule'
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
Write-Host "$passed policy cases and IPv4 range checks passed"
