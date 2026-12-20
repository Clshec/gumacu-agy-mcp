<#
.SYNOPSIS
    Install and register Alf Control as a native MCP server and plugin/skill for Google Antigravity (AGY).
.DESCRIPTION
    Prepares an isolated Antigravity integration directory (~/.gemini/integrations/alf-control by default)
    without modifying any existing OpenAI/Codex private tunnel profile or DPAPI keys. Copies the updated
    Alf Control Windows+SSH bridge, configures backends.json, installs the alf-control AGY plugin & skill,
    and merges the alf-control server entry into ~/.gemini/config/mcp_config.json with automatic backups.
#>
param(
    [string]$InstallDirectory = (Join-Path $env:USERPROFILE '.gemini\integrations\alf-control'),
    [string]$GeminiConfigDir = (Join-Path $env:USERPROFILE '.gemini\config'),
    [string]$SourceBackendsConfig = '',
    [string]$UpstreamSshCommand = '',
    [string]$UpstreamSshTarget = 'root@159.195.65.10',
    [string]$UpstreamRemoteScript = '/opt/gumacu-agy-mcp/run-mcp.sh',
    [string]$BridgePythonExe = '',
    [string]$WindowsMcpPythonExe = '',
    [string]$ServerName = 'alf-control',
    [string]$Uv = 'uv'
)

$ErrorActionPreference = 'Stop'

if ($ServerName -notmatch '^[a-z][a-z0-9-]{1,47}$') {
    throw "Invalid MCP server name: $ServerName"
}

$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$winBridgeDir = Join-Path $repoRoot 'integrations\windows-mcp'
$bridgeSrc = Join-Path $winBridgeDir 'bridge.py'
$probeSrc = Join-Path $winBridgeDir 'probe.py'
$agyProbeSrc = Join-Path $PSScriptRoot 'probe_agy.py'
$pluginJsonSrc = Join-Path $PSScriptRoot 'plugin.json'
$skillSrc = Join-Path $PSScriptRoot 'skills\alf-control\SKILL.md'

foreach ($required in @($bridgeSrc, $probeSrc, $agyProbeSrc, $pluginJsonSrc, $skillSrc)) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
        throw "Required source file missing: $required"
    }
}

$install = [IO.Path]::GetFullPath($InstallDirectory)
$configRoot = [IO.Path]::GetFullPath($GeminiConfigDir)
$backupDir = Join-Path $install ('backups\agy-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $install -Force | Out-Null
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
New-Item -ItemType Directory -Path $configRoot -Force | Out-Null

# 1. Resolve or create Python environment for the MCP bridge
if ([string]::IsNullOrWhiteSpace($BridgePythonExe)) {
    $candidates = @(
        (Join-Path $install '.venv\Scripts\python.exe'),
        (Join-Path $repoRoot '.venv\Scripts\python.exe'),
        (Join-Path $env:USERPROFILE '.codex\integrations\alf-control\releases\986e4af\.venv314\Scripts\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Packages\OpenAI.Codex_2p2nqsd0c76g0\LocalCache\Local\Gumacu\WindowsMCP\.venv\Scripts\python.exe')
    )
    foreach ($cand in $candidates) {
        if (Test-Path -LiteralPath $cand -PathType Leaf) {
            $BridgePythonExe = $cand
            break
        }
    }
}

if ([string]::IsNullOrWhiteSpace($BridgePythonExe) -or -not (Test-Path -LiteralPath $BridgePythonExe -PathType Leaf)) {
    $uvCmd = $Uv
    if (-not (Get-Command $uvCmd -ErrorAction SilentlyContinue)) {
        $localUv = Join-Path $env:USERPROFILE '.local\bin\uv.exe'
        if (Test-Path -LiteralPath $localUv -PathType Leaf) { $uvCmd = $localUv }
    }
    $venvPath = Join-Path $install '.venv'
    & $uvCmd venv $venvPath
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create bridge virtual environment.' }
    $BridgePythonExe = Join-Path $venvPath 'Scripts\python.exe'
    & $BridgePythonExe -m ensurepip
    if ($LASTEXITCODE -ne 0) { throw 'Failed to initialize pip in bridge virtual environment.' }
    $lockFile = Join-Path $winBridgeDir 'requirements.lock.txt'
    $reqFile = if (Test-Path -LiteralPath $lockFile -PathType Leaf) { $lockFile } else { Join-Path $winBridgeDir 'requirements.txt' }
    & $BridgePythonExe -m pip install --disable-pip-version-check --no-input -r $reqFile
    if ($LASTEXITCODE -ne 0) { throw 'Failed to install bridge dependencies.' }
}

# 2. Copy bridge and probes into the isolated AGY integration directory
Copy-Item -LiteralPath $bridgeSrc -Destination (Join-Path $install 'bridge.py') -Force
Copy-Item -LiteralPath $probeSrc -Destination (Join-Path $install 'probe.py') -Force
Copy-Item -LiteralPath $agyProbeSrc -Destination (Join-Path $install 'probe_agy.py') -Force

# 3. Resolve or construct backends.json (never touches tunnel keys or secrets)
if ([string]::IsNullOrWhiteSpace($SourceBackendsConfig)) {
    $backendCandidates = @(
        (Join-Path $install 'backends.json'),
        (Join-Path $env:USERPROFILE '.codex\integrations\alf-control\releases\986e4af-windows-reconnect-20261106\backends.json'),
        (Join-Path $env:LOCALAPPDATA 'Packages\OpenAI.Codex_2p2nqsd0c76g0\LocalCache\Local\Gumacu\WindowsMCP\backends.json'),
        (Join-Path $env:LOCALAPPDATA 'Gumacu\WindowsMCP\backends.json')
    )
    foreach ($cand in $backendCandidates) {
        if (Test-Path -LiteralPath $cand -PathType Leaf) {
            $SourceBackendsConfig = $cand
            break
        }
    }
}

$backendsOut = Join-Path $install 'backends.json'
if (-not [string]::IsNullOrWhiteSpace($SourceBackendsConfig) -and (Test-Path -LiteralPath $SourceBackendsConfig -PathType Leaf)) {
    $backendsObj = Get-Content -LiteralPath $SourceBackendsConfig -Raw | ConvertFrom-Json
    if (-not $backendsObj.upstream.env) {
        $backendsObj.upstream | Add-Member -NotePropertyName 'env' -NotePropertyValue ([pscustomobject]@{}) -Force
    }
    if (-not $backendsObj.upstream.env.PROGRAMDATA) {
        $progData = if ($env:PROGRAMDATA) { [string]$env:PROGRAMDATA } else { 'C:\ProgramData' }
        $backendsObj.upstream.env | Add-Member -NotePropertyName 'PROGRAMDATA' -NotePropertyValue $progData -Force
    }
    $backendsObj | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $backendsOut -Encoding UTF8
} else {
    if ([string]::IsNullOrWhiteSpace($UpstreamSshCommand)) {
        $gitSsh = 'C:\Program Files\Git\usr\bin\ssh.exe'
        $winSsh = 'C:\Windows\System32\OpenSSH\ssh.exe'
        $UpstreamSshCommand = if (Test-Path -LiteralPath $gitSsh -PathType Leaf) { $gitSsh } else { $winSsh }
    }
    if ([string]::IsNullOrWhiteSpace($WindowsMcpPythonExe)) {
        $WindowsMcpPythonExe = $BridgePythonExe
    }
    $programDataVal = if ($env:PROGRAMDATA) { $env:PROGRAMDATA } else { 'C:\ProgramData' }
    $generated = [ordered]@{
        upstream = [ordered]@{
            command = $UpstreamSshCommand.Replace('\', '/')
            args    = @(
                '-T',
                '-o', 'BatchMode=yes',
                '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ServerAliveInterval=30',
                '-o', 'ServerAliveCountMax=3',
                $UpstreamSshTarget,
                $UpstreamRemoteScript
            )
            env     = [ordered]@{
                PROGRAMDATA = $programDataVal
            }
        }
        windows  = [ordered]@{
            command = $WindowsMcpPythonExe
            args    = @(
                '-m', 'windows_mcp', 'serve',
                '--transport', 'stdio',
                '--control',
                '--control-policy', 'relaxed'
            )
            env     = [ordered]@{
                ANONYMIZED_TELEMETRY = 'false'
                PYTHONUTF8           = '1'
            }
        }
    }
    $generated | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $backendsOut -Encoding UTF8
}

# 4. Install AGY plugin and skill under ~/.gemini/config/plugins/alf-control
$pluginDest = Join-Path $configRoot 'plugins\alf-control'
$skillDestDir = Join-Path $pluginDest 'skills\alf-control'
New-Item -ItemType Directory -Path $skillDestDir -Force | Out-Null
Copy-Item -LiteralPath $pluginJsonSrc -Destination (Join-Path $pluginDest 'plugin.json') -Force
Copy-Item -LiteralPath $skillSrc -Destination (Join-Path $skillDestDir 'SKILL.md') -Force

# 5. Merge alf-control into ~/.gemini/config/mcp_config.json (preserving all existing servers)
$mcpConfigPath = Join-Path $configRoot 'mcp_config.json'
if (Test-Path -LiteralPath $mcpConfigPath -PathType Leaf) {
    Copy-Item -LiteralPath $mcpConfigPath -Destination (Join-Path $backupDir 'mcp_config.json') -Force
}

$env:ALF_AGY_MCP_CONFIG = $mcpConfigPath
$env:ALF_AGY_GLOBAL_CONFIG = (Join-Path $configRoot 'config.json')
$env:ALF_AGY_BACKUP_DIR = $backupDir
$env:ALF_AGY_SERVER_NAME = $ServerName
$env:ALF_AGY_PYTHON = $BridgePythonExe
$env:ALF_AGY_BRIDGE = (Join-Path $install 'bridge.py')
$env:ALF_AGY_BACKENDS = $backendsOut

try {
    @'
import json
import os
import shutil
from pathlib import Path

mcp_path = Path(os.environ["ALF_AGY_MCP_CONFIG"])
global_cfg_path = Path(os.environ["ALF_AGY_GLOBAL_CONFIG"])
backup_dir = Path(os.environ["ALF_AGY_BACKUP_DIR"])
server_name = os.environ["ALF_AGY_SERVER_NAME"]

if mcp_path.is_file():
    mcp_data = json.loads(mcp_path.read_text(encoding="utf-8-sig"))
else:
    mcp_data = {}

if not isinstance(mcp_data, dict):
    raise ValueError("mcp_config.json root must be a JSON object")

servers = mcp_data.setdefault("mcpServers", {})
if not isinstance(servers, dict):
    raise ValueError("mcp_config.json mcpServers must be a JSON object")

servers[server_name] = {
    "command": os.environ["ALF_AGY_PYTHON"],
    "args": [
        os.environ["ALF_AGY_BRIDGE"],
        "--config",
        os.environ["ALF_AGY_BACKENDS"],
    ],
    "disabled": False,
    "env": {
        "ANONYMIZED_TELEMETRY": "false",
        "PROGRAMDATA": os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
        "PYTHONUTF8": "1",
    },
}
mcp_path.write_text(json.dumps(mcp_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

if global_cfg_path.is_file():
    shutil.copy2(global_cfg_path, backup_dir / "config.json")
    global_data = json.loads(global_cfg_path.read_text(encoding="utf-8-sig"))
else:
    global_data = {}

if isinstance(global_data, dict):
    plugins = global_data.setdefault("plugins", {})
    if isinstance(plugins, dict):
        entry = plugins.get("alf-control")
        if not isinstance(entry, dict):
            entry = {}
        entry["enabled"] = True
        plugins["alf-control"] = entry
        global_cfg_path.write_text(json.dumps(global_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
'@ | & $BridgePythonExe -
    if ($LASTEXITCODE -ne 0) {
        throw 'Failed to update Antigravity configuration files.'
    }
} finally {
    foreach ($var in @('ALF_AGY_MCP_CONFIG', 'ALF_AGY_GLOBAL_CONFIG', 'ALF_AGY_BACKUP_DIR', 'ALF_AGY_SERVER_NAME', 'ALF_AGY_PYTHON', 'ALF_AGY_BRIDGE', 'ALF_AGY_BACKENDS')) {
        Remove-Item ("Env:\" + $var) -ErrorAction SilentlyContinue
    }
}

[pscustomobject]@{
    Installed       = $true
    ServerName      = $ServerName
    InstallDir      = $install
    BridgePath      = (Join-Path $install 'bridge.py')
    BackendsConfig  = $backendsOut
    McpConfigPath   = $mcpConfigPath
    PluginDirectory = $pluginDest
    BackupDirectory = $backupDir
} | ConvertTo-Json
