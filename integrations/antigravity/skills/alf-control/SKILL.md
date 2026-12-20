---
name: alf-control
description: >-
  Direct MCP control and inspection of authorized remote Linux servers (such as Netcup VPS and
  other enrolled SSH providers) and local/connected Windows devices through the alf-control MCP
  server. Activate this skill whenever the user asks to access, inspect, run commands on, transfer
  or edit files on, manage persistent SSH terminal sessions on, or verify health of their servers
  and devices.
---

# Alf Control — Server & Device Operations in Antigravity

Use the **`alf-control`** MCP server (via `call_mcp_tool` with `ServerName: "alf-control"` or eager `mcp_alf-control_*` tools) to discover and operate authorized servers and devices across providers.

## Core Tools

| Tool | Purpose | Legacy wire alias |
| :--- | :--- | :--- |
| `alf_capabilities` | Discover registered devices, provider labels, online status, and allowed actions | `agy_capabilities` |
| `alf_dispatch` | Execute an advertised catalog or tool call on a selected `device_id` | `agy_dispatch` |
| `alf_doctor` | Probe end-to-end transport readiness across all configured devices | `agy_doctor` |

Before calling lazy-loaded `alf-control` tools for the first time in a session, read their schema files under `<appDataDir>/mcp/alf-control/<toolName>.json` if needed.

## Standard Workflow

1. **Discover Devices (`alf_capabilities`)**
   Call `alf_capabilities` with `{}` to inspect `devices` (for example `linux-netcup`, `windows-main`, or additional enrolled provider IDs), confirm `"online": true`, and check advertised `actions`.

2. **Inspect the Device Catalog (`ssh_catalog` / `windows_catalog`)**
   - For a Linux SSH device:
     ```json
     {
       "device_id": "linux-netcup",
       "action": "ssh_catalog"
     }
     ```
     Record the returned fixed `"target"` (for example `"root@127.0.0.1"`) and available `ssh_*` tool schemas (`ssh_exec`, `ssh_view`, `ssh_create`, `ssh_edit`, `ssh_grep`, `ssh_glob`, `ssh_scp`, `ssh_sync`, `ssh_start_session`, `ssh_ensure_session`, `ssh_read_session`, `ssh_write_session`, `ssh_stop_session`, `ssh_list_sessions`).
   - For `windows-main`:
     ```json
     {
       "device_id": "windows-main",
       "action": "windows_catalog"
     }
     ```

3. **Dispatch Native Tool Calls (`ssh_call` / `windows_call`)**
   - Linux command execution example:
     ```json
     {
       "device_id": "linux-netcup",
       "action": "ssh_call",
       "arguments": {
         "name": "ssh_exec",
         "arguments": {
           "target": "root@127.0.0.1",
           "command": "hostname && uptime"
         }
       }
     }
     ```
   - Windows command execution example:
     ```json
     {
       "device_id": "windows-main",
       "action": "windows_call",
       "arguments": {
         "name": "PowerShell",
         "arguments": {
           "command": "[Environment]::OSVersion.VersionString"
         }
       }
     }
     ```

4. **Verify Health (`alf_doctor`)**
   Call `alf_doctor` with `{}` when diagnosing connectivity across Linux SSH sidecars and the Windows bridge.

## Critical Safety Rules

- **Verify Command Exit Status**: MCP transport success does not mean the remote command succeeded. Always inspect `upstream_error`, `result.ok`, `result.exit_code`, and `result.timed_out` when present.
- **Never Blindly Replay Uncertain Commands**: If a transport error or timeout occurs after dispatching a mutating command, its remote outcome may be unknown. Inspect remote state with a read-only check before retrying.
- **Respect Operator-Fixed SSH Policy**: Never pass `identity_file`, `known_hosts_file`, `strict_host_key_checking`, `port`, or `extra_ssh_args` in `ssh_call` arguments, and always use the exact `target` advertised by `ssh_catalog`.
