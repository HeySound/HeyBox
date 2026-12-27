#Requires -Version 5.1
# Load only the policy functions. No elevation, listener, network or firewall access.
$ErrorActionPreference = 'Stop'
$source = Join-Path $PSScriptRoot '../../scripts/windows/HeyBox-Lan.ps1'
$errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path $source).Path, [ref]$null, [ref]$errors)
if ($errors) { throw ($errors -join ' ') }
$actionParam = $tree.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'Action' }
if ($actionParam.DefaultValue.SafeGetValue() -ne 'Check') { throw 'Default must be read-only' }
$needed = 'Assert-HeyBoxLanAddresses','Get-HeyBoxLanAdapter','Assert-HeyBoxLanRule','Invoke-HeyBoxLan'
foreach ($item in $tree.EndBlock.Statements) {
    if ($item -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $item.Name -in $needed) {
        . ([scriptblock]::Create($item.Extent.Text))
    }
    if ($item -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $item.Left.VariablePath.UserPath -in 'name','label') {
        Set-Variable -Name $item.Left.VariablePath.UserPath -Value $item.Right.Expression.SafeGetValue()
    }
}
if ($name -ne 'HeyBox-AI-From-NAS' -or -not $label) { throw 'Unexpected rule identity' }
$gateway = 'C:\Test Apps\HeyBox\heybox-gateway.exe'
$pc = '192.168.1.20'
$nas = '192.168.1.10'
$nic = 'Ethernet 2'

function New-TestRule {
    [pscustomobject]@{
        Name = 'HeyBox-AI-From-NAS'; DisplayName = $label; Direction = 'Inbound'; Action = 'Allow'
        Enabled = 'True'; Profile = 'Private'; InterfaceAlias = $nic; EdgeTraversalPolicy = 'Block'
        Protocol = 'TCP'; LocalPort = '11435'; RemotePort = 'Any'; LocalAddress = $pc; RemoteAddress = $nas
        Program = $gateway; AppPath = $null; PrimaryStatus = 'OK'; EnforcementStatus = 'Enforced'
    }
}
function Assert-HeyBoxLanPrivileges {
    if (-not $mock.Admin) { throw 'Mock requires administrator' }
}
function Assert-HeyBoxLanPortFree {
    if ($mock.Busy) { throw 'Mock port busy' }
}
function Test-Path($LiteralPath, $PathType) {
    if ($LiteralPath -ne $gateway -or $PathType -ne 'Leaf') { throw 'Unexpected path check' }
    return $mock.FileExists
}
function Get-NetIPAddress($AddressFamily) {
    if ($AddressFamily -ne 'IPv4') { throw 'Unexpected address family' }
    $mock.Addresses
}
function Get-NetConnectionProfile($InterfaceIndex) {
    if ($InterfaceIndex -ne 7) { throw 'Unexpected adapter query' }
    [pscustomobject]@{ NetworkCategory = $mock.Category }
}
function Get-Service($Name) {
    if ($Name -ne 'MpsSvc') { throw 'Unexpected service query' }
    [pscustomobject]@{ Status = $mock.Service }
}
function Get-NetFirewallProfile($PolicyStore, $Name) {
    if ($PolicyStore -ne 'ActiveStore' -or $Name -ne 'Private') { throw 'Unexpected firewall profile' }
    $mock.Firewall
}
function Get-NetFirewallRule($PolicyStore, $Name) {
    if ($PolicyStore -notin 'ActiveStore','PersistentStore') { throw 'Unknown store' }
    $mock[$PolicyStore] | Where-Object { -not $Name -or $_.Name -eq $Name }
}
function Get-NetFirewallPortFilter { process { $_ } }
function Get-NetFirewallAddressFilter { process { $_ } }
function Get-NetFirewallInterfaceFilter { process { $_ } }
function Get-NetFirewallApplicationFilter { process { $_ } }
function New-NetFirewallRule($PolicyStore, $Name, $DisplayName, $Action, $Direction, $Profile, $Enabled,
    $Protocol, $LocalPort, $Program, $LocalAddress, $RemoteAddress, $InterfaceAlias, $EdgeTraversalPolicy) {
    $mock.Writes += 'create'
    $expected = New-TestRule
    if ($PolicyStore -ne 'PersistentStore' -or $args.Count) { throw 'Unexpected create options' }
    foreach ($key in 'Name','DisplayName','Action','Direction','Profile','Enabled','Protocol','LocalPort',
        'Program','LocalAddress','RemoteAddress','InterfaceAlias','EdgeTraversalPolicy') {
        if (($PSBoundParameters[$key] -join ',') -ne $expected.$key) { throw "Unexpected create scope $key" }
    }
    if ($mock.CreateFails) { throw 'Mock create failed' }
    $mock.PersistentStore = @($expected)
    $mock.ActiveStore = @((New-TestRule))
    if ($mock.Corrupt) { $mock[$mock.Corrupt][0].RemoteAddress = 'Any' }
}
function Remove-NetFirewallRule($PolicyStore, $Name) {
    $mock.Writes += 'remove'
    if ($Name -ne 'HeyBox-AI-From-NAS' -or $PolicyStore -ne 'PersistentStore' -or $args.Count) {
        throw 'Unexpected removal target'
    }
    $mock.PersistentStore = @()
}

$passed = 0
function Test-Lan($Title, $Action = 'Check', [scriptblock]$Arrange = {}, $Failure = '', $Writes = '') {
    $WindowsIP = $pc
    $NasIP = $nas
    $mock = @{
        Admin = $Action -ne 'Check'; FileExists = $true; Service = 'Running'; Category = 'Private'
        Addresses = @([pscustomobject]@{ IPAddress = $pc; AddressState = 'Preferred'; InterfaceIndex = 7; InterfaceAlias = $nic })
        Firewall = [pscustomobject]@{
            Enabled = 'True'; DefaultInboundAction = 'Block'; AllowLocalFirewallRules = 'True'
            AllowInboundRules = 'True'; DisabledInterfaceAliases = @('NotConfigured')
        }
        ActiveStore = @(); PersistentStore = @(); Writes = @()
    }
    if ($Action -ne 'Install') {
        $mock.ActiveStore = @((New-TestRule))
        $mock.PersistentStore = @((New-TestRule))
        $mock.PersistentStore[0].EnforcementStatus = 'NotApplicable'
    }
    . $Arrange
    $failureSeen = $false
    try { Invoke-HeyBoxLan 3>$null 6>$null }
    catch {
        if (-not $Failure -or $_.Exception.Message -notmatch $Failure) { throw "Unexpected failure in $Title - $_" }
        $failureSeen = $true
    }
    if ($Failure -and -not $failureSeen) { throw "Missing rejection in $Title" }
    if (($mock.Writes -join ',') -ne $Writes) { throw "Unexpected writes in $Title - $($mock.Writes)" }
    $script:passed++
}

Test-Lan 'Read-only non-admin check'
Test-Lan 'CIM aliases and single-host masks' -Arrange {
    $r = $mock.ActiveStore[0]
    $r.Program = $null
    $r.AppPath = '"' + $gateway + '"'
    $r.LocalAddress = "$pc/32"
    $r.RemoteAddress = "$nas/255.255.255.255"
    $r.Protocol = '6'
    $r.EnforcementStatus = @('ProfileInactive','Enforced')
}
Test-Lan 'Numeric statuses' -Arrange { $mock.ActiveStore[0].EnforcementStatus = [uint16[]]@(5,1) }
foreach ($bad in 'ProfileInactive','NotApplicable','LocalFirewallRulesDisallowed',0,2,16) {
    Test-Lan "Ineffective rule $bad" -Arrange {
        $mock.ActiveStore[0].EnforcementStatus = if ($bad -eq 'ProfileInactive') { $bad } else { @('Full',$bad) }
    } -Failure '规则未生效'
}
foreach ($badIP in '0.0.0.0','127.0.0.1','192.168.1.999','172.32.0.1','192.168.1','::1','8.8.8.8') {
    Test-Lan "Invalid NAS $badIP" Install { $NasIP = $badIP } '私网 IPv4'
}
Test-Lan 'Public Windows address' Install { $WindowsIP = '8.8.8.8' } '私网 IPv4'
Test-Lan 'Identical endpoints' Install { $NasIP = $pc } '必须不同'
foreach ($alternative in '10.2.3.4','172.16.0.1','172.31.255.254') {
    Test-Lan "RFC 1918 address $alternative" Check {
        $NasIP = $alternative
        $mock.ActiveStore[0].RemoteAddress = $NasIP
        $mock.PersistentStore[0].RemoteAddress = $NasIP
    }
}
Test-Lan 'Local NAS alias' Install { $mock.Addresses += @{ IPAddress = $nas } } '本机与 NAS'
Test-Lan 'Missing local address' Install { $mock.Addresses = @() } '本机与 NAS'
Test-Lan 'Public network' Install { $mock.Category = 'Public' } '专用网络接口'
Test-Lan 'Wildcard adapter' Install { $mock.Addresses[0].InterfaceAlias = 'LAN*' } '专用网络接口'
Test-Lan 'Missing executable' Install { $mock.FileExists = $false } '缺少'
Test-Lan 'Firewall stopped' Install { $mock.Service = 'Stopped' } '防火墙'
Test-Lan 'Firewall disabled' Install { $mock.Firewall.Enabled = 'False' } '防火墙'
Test-Lan 'Default inbound allow' Install { $mock.Firewall.DefaultInboundAction = 'Allow' } '防火墙'
Test-Lan 'Local rules disabled' Install { $mock.Firewall.AllowLocalFirewallRules = 'False' } '防火墙'
Test-Lan 'Inbound rules disabled' Install { $mock.Firewall.AllowInboundRules = 'False' } '防火墙'
Test-Lan 'Excluded adapter' Install { $mock.Firewall.DisabledInterfaceAliases = @($nic) } '防火墙'

foreach ($operation in 'Install','Remove') {
    Test-Lan "$operation requires elevation" $operation { $mock.Admin = $false } 'Mock requires administrator'
    Test-Lan "$operation refuses busy port" $operation { $mock.Busy = $true } 'Mock port busy'
}
Test-Lan 'Exact install' Install -Writes 'create'
Test-Lan 'Failed creation never removes a rule' Install { $mock.CreateFails = $true } 'Mock create failed' 'create'
foreach ($store in 'PersistentStore','ActiveStore') {
    Test-Lan "Check missing $store" Check { $mock[$store] = @() } '无法核实唯一'
    Test-Lan "Check duplicate $store" Check { $mock[$store] += New-TestRule } '无法核实唯一'
    Test-Lan "No overwrite in $store" Install { $mock[$store] = @((New-TestRule)) } '已有同名'
    Test-Lan "Roll back failed $store verification" Install { $mock.Corrupt = $store } '两端地址' 'create,remove'
    Test-Lan "Wrong adapter in $store" Check { $mock[$store][0].InterfaceAlias = 'Other' } '网卡'
    Test-Lan "Edge traversal enabled in $store" Check { $mock[$store][0].EdgeTraversalPolicy = 'Allow' } '配置不符'
}
Test-Lan 'Remove with disconnected adapter' Remove {
    $mock.Addresses = @()
    $mock.FileExists = $false
    $mock.ActiveStore = @()
} -Writes 'remove'
Test-Lan 'Remove cannot target a missing rule' Remove { $mock.PersistentStore = @() } '无法核实唯一'
Test-Lan 'Remove cannot target duplicates' Remove { $mock.PersistentStore += New-TestRule } '无法核实唯一'
foreach ($case in @(
    @('DisplayName','Different owner'), @('Profile','Any'), @('Action','Block'),
    @('Direction','Outbound'), @('Enabled','False'), @('LocalPort','11434'),
    @('EdgeTraversalPolicy','Allow'), @('InterfaceAlias','Any'), @('InterfaceAlias','Ethernet*'),
    @('InterfaceAlias',@($nic,'Other')), @('InterfaceAlias',$null),
    @('Protocol','UDP'), @('Program','C:\other.exe'), @('LocalAddress','Any'),
    @('RemoteAddress',"$nas/24"), @('RemoteAddress',@($nas,'192.168.1.99'))
)) {
    Test-Lan "Refuse removal after $($case[0]) change" Remove {
        $field = $case[0]
        $mock.PersistentStore[0].$field = $case[1]
    } '不符|核对'
}
Write-Host "$passed simulated gateway firewall checks passed"
