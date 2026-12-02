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
    # Local readiness does not prove control-plane authentication.
    $keyFile = Join-Path $runtime 'key.dpapi'
    if (-not (Test-Path -LiteralPath $keyFile -PathType Leaf)) { throw 'Dedicated tunnel key is missing.' }
    $keyItem = Get-Item -LiteralPath $keyFile
    $keyHash = (Get-FileHash -LiteralPath $keyFile -Algorithm SHA256).Hash
    $authMarker = Join-Path $logDirectory ($Alias + '.auth-paused')
    if (Test-Path -LiteralPath $authMarker) {
        if ((Get-Content -LiteralPath $authMarker -Raw).Trim() -eq $keyHash) {
            if ($status.process_running) {
                & $client runtimes stop $Alias --json | Out-Null
                if ($LASTEXITCODE -ne 0) { throw 'Failed to stop authentication-rejected runtime.' }
            }
            exit 0
        }
    }
    $keyCurrent = $true
    if ($status.process_running -and $status.process.started_at) {
        $started = [DateTimeOffset]::Parse($status.process.started_at)
        $keyCurrent = $keyItem.LastWriteTimeUtc -le $started.UtcDateTime
        # Only classify recent errors from the current managed instance.
        if ($keyCurrent -and $status.process.log_path -and (Test-Path -LiteralPath $status.process.log_path -PathType Leaf)) {
            $expired = $false
            $rows = @(Get-Content -LiteralPath $status.process.log_path -Tail 40)
            [array]::Reverse($rows)
            foreach ($row in $rows) {
                try { $event = $row | ConvertFrom-Json } catch { continue }
                if ($event.msg -notmatch '^poll failed') { continue }
                try { $when = [DateTimeOffset]::Parse($event.time) } catch { continue }
                if ($when -lt $started -or $when -lt [DateTimeOffset]::Now.AddSeconds(-35)) { break }
                if ($event.status_code -eq 401 -and $event.error_code -eq 'expired_secret_key') { $expired = $true }
                break
            }
            if ($expired -and (Get-FileHash -LiteralPath $keyFile -Algorithm SHA256).Hash -eq $keyHash) {
                Set-Content -LiteralPath $authMarker -Value $keyHash -Encoding ASCII
                Add-Content -LiteralPath $logFile -Value "$(Get-Date -Format o) AUTH_PAUSED: dedicated runtime key expired; replace key.dpapi to resume."
                & $client runtimes stop $Alias --json | Out-Null
                if ($LASTEXITCODE -ne 0) { throw 'Failed to stop authentication-rejected runtime.' }
                exit 0
            }
        }
    }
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
    if ($status.process_running -and $status.healthy -and $status.ready -and $protocolHealthy -and $targetCurrent -and $keyCurrent) { exit 0 }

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

    if (Test-Path -LiteralPath $authMarker) { Remove-Item -LiteralPath $authMarker -Force }
    Add-Content -LiteralPath $logFile -Value "$(Get-Date -Format o) restarted $Alias successfully (local readiness)"
} catch {
    Add-Content -LiteralPath $logFile -Value "$(Get-Date -Format o) restart failed: $($_.Exception.Message)"
    exit 1
}
finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
