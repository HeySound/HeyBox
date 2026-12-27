# Exercise the launcher without invoking any programs, opening sockets or downloading files.
$ErrorActionPreference = 'Stop'
$path = Join-Path $PSScriptRoot '../../scripts/windows/HeyBox-LocalAI.ps1'
$errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path $path).Path, [ref]$null, [ref]$errors)
if ($errors) { throw ($errors -join ' ') }
foreach ($node in $tree.EndBlock.Statements) {
    if ($node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -in 'Get-HeyBoxProcessInfo','Assert-HeyBoxListener') {
        . ([scriptblock]::Create($node.Extent.Text))
    }
}
$runtime = 'C:\Example\HeyBox'
$exe = "$runtime\ollama.exe"
$models = "$runtime\models"
$previousHost = $env:OLLAMA_HOST
try {
    $env:OLLAMA_HOST = 'example.invalid'
    foreach ($command in 'serve','pull qwen3:4b') {
        $info = Get-HeyBoxProcessInfo $command
        $vars = $info.EnvironmentVariables
        if ($info.FileName -ne $exe -or $info.Arguments -ne $command -or $info.UseShellExecute -or
            $info.WorkingDirectory -ne $runtime -or $vars['OLLAMA_HOST'] -ne '127.0.0.1:11434' -or
            $vars['OLLAMA_MODELS'] -ne $models -or $vars['OLLAMA_NO_CLOUD'] -ne '1' -or
            $vars['OLLAMA_NUM_PARALLEL'] -ne '1' -or $vars['OLLAMA_MAX_LOADED_MODELS'] -ne '1' -or
            $vars['OLLAMA_CONTEXT_LENGTH'] -ne '2048' -or $vars['OLLAMA_NOPRUNE'] -ne '1' -or
            $env:OLLAMA_HOST -ne 'example.invalid') { throw 'Unexpected process configuration' }
        foreach ($key in 'OLLAMA_ORIGINS','OLLAMA_DEBUG','OLLAMA_API_KEY','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY') {
            if ($vars.ContainsKey($key)) { throw 'Unexpected inherited variable' }
        }
    }
} finally { $env:OLLAMA_HOST = $previousHost }

$expectedPort = 11434
function Get-NetTCPConnection($LocalPort, $State) {
    if ($LocalPort -ne $expectedPort -or $State -ne 'Listen') { throw 'Unexpected socket query' }
    $sockets
}
$server = @{ Id = 47; HasExited = $false }
$loopback = @{ LocalAddress = '127.0.0.1'; OwningProcess = 47 }
$sockets = @($loopback)
Assert-HeyBoxListener $server
foreach ($case in 'missing','additional','wrong-process','wildcard','exited') {
    $sockets = @($loopback)
    switch ($case) {
        'missing' { $sockets = @() }
        'additional' { $sockets += @{ LocalAddress = '::'; OwningProcess = 47 } }
        'wrong-process' { $sockets = @(@{ LocalAddress = '127.0.0.1'; OwningProcess = 100 }) }
        'wildcard' { $sockets = @(@{ LocalAddress = '0.0.0.0'; OwningProcess = 47 }) }
        'exited' { $server.HasExited = $true }
    }
    $rejected = $false
    try { Assert-HeyBoxListener $server }
    catch { if ($_.Exception.Message -eq 'Unexpected socket query') { throw }; $rejected = $true }
    if (-not $rejected) { throw "Unexpected listener accepted for $case" }
}
$expectedPort = 11435
$WindowsIP = '192.168.1.20'
$NasIP = '192.168.1.10'
$gatewayInfo = ($tree.EndBlock.Statements | Where-Object Name -eq 'Get-HeyBoxGatewayInfo').Body.GetScriptBlock()
$launch = & $gatewayInfo
$directory = Split-Path (Resolve-Path $path).Path -Parent
if ($launch.UseShellExecute -or $launch.CreateNoWindow -or $launch.Arguments -or
    $launch.FileName -ne (Join-Path $directory 'heybox-gateway.exe') -or
    $launch.WorkingDirectory -ne $directory -or
    $launch.EnvironmentVariables['HEYBOX_WINDOWS_IP'] -ne $WindowsIP -or
    $launch.EnvironmentVariables['HEYBOX_NAS_IP'] -ne $NasIP) {
    throw 'Unexpected gateway executable, console or network environment'
}
$server.HasExited = $false
$sockets = @(@{ LocalAddress = $WindowsIP; OwningProcess = $server.Id })
Assert-HeyBoxListener $server 11435 $WindowsIP
foreach ($address in '::','0.0.0.0','127.0.0.1',$NasIP) {
    $sockets[0].LocalAddress = $address
    $rejected = $false
    try { Assert-HeyBoxListener $server 11435 $WindowsIP }
    catch { if ($_.Exception.Message -eq 'Unexpected socket query') { throw }; $rejected = $true }
    if (-not $rejected) { throw "Unexpected gateway listener accepted for $address" }
}
Write-Host 'Portable launch settings and listener checks passed'
