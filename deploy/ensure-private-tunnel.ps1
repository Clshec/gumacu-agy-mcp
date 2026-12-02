param(
    [Parameter(Mandatory=$true)][string]$RuntimeDirectory,
    [Parameter(Mandatory=$true)][string]$TunnelId,
    [string]$Alias = 'gumacu-netcup',
    [string]$StarterScript = ''
)

$ErrorActionPreference = 'Stop'
$runtime = [IO.Path]::GetFullPath($RuntimeDirectory)
$StarterScript = if ([string]::IsNullOrWhiteSpace($StarterScript)) {
    Join-Path $runtime 'start-private-tunnel.ps1'
} else {
    [IO.Path]::GetFullPath($StarterScript)
}
$client = Join-Path $runtime 'bin\tunnel-client.exe'
$logDirectory = Join-Path $runtime 'watchdog'
$logFile = Join-Path $logDirectory 'watchdog.log'

if ($TunnelId -notmatch '^tunnel_[a-zA-Z0-9_-]+$') { throw 'Invalid tunnel ID' }
if ($Alias -notmatch '^[a-zA-Z0-9_-]+$') { throw 'Invalid runtime alias' }
if (-not (Test-Path -LiteralPath $client)) { throw 'tunnel-client.exe was not found.' }
if (-not (Test-Path -LiteralPath $StarterScript)) { throw 'Tunnel starter script was not found.' }

New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null

# A detached launcher can outlive Task Scheduler's IgnoreNew policy.
# Serialize the actual watchdog body across concurrent invocations.
$mutex = New-Object System.Threading.Mutex($false, ('Local\AlfControlTunnelWatchdog-' + $Alias))
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { exit 0 }
    $statusText = & $client runtimes status $Alias --json 2>$null
    $status = $statusText | ConvertFrom-Json
    $protocolHealthy = $true
    if ($status.mcp_health_url) {
        try {
            $mcpHealth = Invoke-RestMethod -Uri $status.mcp_health_url -TimeoutSec 5
            # not_observed is normal before the first client call. A dead child
            # or explicit protocol failure must not be hidden by readyz.
            if ($mcpHealth.status -in @('unhealthy', 'failed', 'error') -or
                ($mcpHealth.details.child_state -and $mcpHealth.details.child_state -ne 'running')) {
                $protocolHealthy = $false
            }
        } catch { $protocolHealthy = $false }
    }
    # A healthy old child can still use the previous interpreter after a profile upgrade.
    $profileText = Get-Content -LiteralPath (Join-Path $runtime ('profiles\' + $Alias + '.yaml')) -Raw
    $match = [regex]::Match($profileText, '(?m)^\s+"?command"?:\s+(".*")\s*$')
    if (-not $match.Success) { throw 'Reviewed stdio command is missing.' }
    $expected = $match.Groups[1].Value | ConvertFrom-Json
    $targetCurrent = $status.process -and ($status.process.target_value -eq $expected)
    if ($status.process_running -and $status.healthy -and $status.ready -and $protocolHealthy -and $targetCurrent) { exit 0 }

    if ($status.process_running) {
        & $client runtimes stop $Alias --json | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Failed to stop the unhealthy managed runtime.' }
    }

    & $StarterScript -RuntimeDirectory $runtime -TunnelId $TunnelId | Out-Null
    $statusText = & $client runtimes status $Alias --json 2>$null
    $status = $statusText | ConvertFrom-Json
    if (-not ($status.process_running -and $status.healthy -and $status.ready)) {
        throw 'Tunnel runtime did not become healthy and ready.'
    }

    Add-Content -LiteralPath $logFile -Value "$(Get-Date -Format o) restarted $Alias successfully"
} catch {
    Add-Content -LiteralPath $logFile -Value "$(Get-Date -Format o) restart failed: $($_.Exception.Message)"
    exit 1
}
finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
