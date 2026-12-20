# Google Antigravity (AGY) Integration for Alf Control

This integration connects **Google Antigravity** (AGY CLI, Antigravity IDE, and
Antigravity 2.0) directly to **Alf Control** so the agent can discover and control
your authorized Linux servers and Windows devices over MCP stdio.

It reuses the existing Alf Control server (`alf_capabilities`, `alf_dispatch`,
`alf_doctor`, plus legacy `agy_*` wire aliases) and the optional Windows+SSH
bridge without modifying any OpenAI/ChatGPT private tunnel profile, App ID, or
saved DPAPI tunnel keys.

## What Gets Installed

Running `install-agy.ps1` sets up three isolated components:

1. **Isolated Bridge Runtime** (`~/.gemini/integrations/alf-control/`):
   Copies the updated `bridge.py`, `probe.py`, `probe_agy.py`, and operator
   `backends.json` (preserving `PROGRAMDATA` required by Windows OpenSSH).
2. **Global AGY MCP Entry** (`~/.gemini/config/mcp_config.json`):
   Merges the `"alf-control"` stdio server entry while backing up and preserving
   all other configured MCP servers.
3. **AGY Plugin & Skill** (`~/.gemini/config/plugins/alf-control/`):
   Installs `plugin.json` and `skills/alf-control/SKILL.md` so Antigravity
   automatically knows the discovery → catalog → dispatch workflow and non-replay
   safety rules.

## Install on Windows

```powershell
powershell -ExecutionPolicy Bypass -File .\integrations\antigravity\install-agy.ps1
```

To point at a specific SSH upstream host or existing backend config explicitly:

```powershell
powershell -ExecutionPolicy Bypass -File .\integrations\antigravity\install-agy.ps1 `
  -UpstreamSshTarget root@159.195.65.10 `
  -UpstreamRemoteScript /opt/gumacu-agy-mcp/run-mcp.sh
```

## Verify End-to-End Readiness

Run the Antigravity compatibility probe against the live `mcp_config.json` entry:

```powershell
uv run python .\integrations\antigravity\probe_agy.py
```

The probe validates:
- `~/.gemini/config/plugins/alf-control` manifest and `SKILL.md`
- `~/.gemini/config/mcp_config.json` stdio configuration
- Fast MCP `initialize` + concurrent `tools/list` startup
- `outputSchema` compatibility for unstructured/image Windows tool results
- Live `alf_capabilities`, `alf_doctor`, `ssh_catalog` + read-only `hostname` on
  online Linux servers, and `windows_catalog` + read-only `PowerShell` on
  `windows-main`

After installing or updating `mcp_config.json`, start a new Antigravity session
(or reload MCP servers in the UI under **Additional Options (...) > MCP Servers**)
so the active conversation refreshes its `<mcp_servers>` tool manifest.

## Enrolling Additional Servers or Providers

To add more servers (from any provider), start an additional `alf_control.ssh_sidecar`
instance with its own fixed target, key, state directory, and private Unix socket on
your gateway Linux host, and list all sockets in the JSON file pointed to by
`ALF_CONTROL_DEVICES_FILE` (see [`deploy/devices.example.json`](../../deploy/devices.example.json)
and [`docs/ssh-backend.md`](../../docs/ssh-backend.md)). New devices appear
automatically in `alf_capabilities` with no AGY schema changes required.
