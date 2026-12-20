# Alf Control

**Alf Control** (`alf-control`, Python package `alf_control`) gives ChatGPT direct
MCP access to authorized servers and devices across hosting providers.
Linux control uses a private persistent [ssh-mcp](https://github.com/slepp/ssh-mcp)
service. The optional Windows bridge forwards native Windows-MCP tools.
ChatGPT chooses each action and receives its result directly.

## Tools

| Tool | Purpose | Compatibility name |
| --- | --- | --- |
| `alf_capabilities` | Discover configured devices, availability and actions | `agy_capabilities` |
| `alf_dispatch` | Call an advertised action on a selected device | `agy_dispatch` |
| `alf_doctor` | Probe direct transport readiness | `agy_doctor` |

The three compatibility names execute the same direct functions. Agent prompts,
Antigravity/Gemini execution, autonomous pipelines, model sessions, agent process
control, collaboration skills, and their Telegram notifications were removed.
SSH interactive sessions and native Windows tools remain available through their
upstream catalogs. The backend-independent checkpoint library remains in
`alf_control.interactive_operations`; its old model-backed MCP actions were removed.

## Install and connect

This branch is source-only until reviewed. Build/install from this checkout:

```sh
uv sync --locked
uv run alf-control
```

`alf-control` speaks MCP over stdio; it is not a public unauthenticated HTTP server.
Use an existing authenticated private tunnel/SSH connection for a remote host.
See [installation](docs/installation.md), [SSH configuration](docs/ssh-backend.md),
[Windows integration](integrations/windows-mcp/README.md),
[Antigravity integration](integrations/antigravity/README.md), and
[migration](docs/migration.md) before replacing an existing installation.

Typical call sequence:

```json
{"name":"alf_capabilities","arguments":{}}
{"name":"alf_dispatch","arguments":{"device_id":"linux-netcup","action":"ssh_catalog"}}
{"name":"alf_dispatch","arguments":{"device_id":"linux-netcup","action":"ssh_call","arguments":{"name":"ssh_exec","arguments":{"target":"root@127.0.0.1","command":"hostname"}}}}
```

Use the target and schemas returned by the configured device's catalog. A tool
transport success does not imply the remote command exited successfully: inspect
`upstream_error`, `result.ok`, `result.exit_code`, and `result.timed_out` when present.
An interrupted command may already have run; never blindly retry it.

## Multiple providers

No provider API or provider-specific executor is required. Configure one private
SSH sidecar per authorized target, each with its own key, known hosts, state and
socket, then set `ALF_CONTROL_DEVICES_FILE` to an operator-owned JSON registry.
The [example registry](deploy/devices.example.json) includes two providers; replace
the example sockets with real configured services. New devices do not change MCP
schemas. The existing `linux-netcup` and `windows-main` identities are preserved.

## Known connection issue: discovery probe times out

A running tunnel and Windows-MCP process can still fail to serve ChatGPT calls.
The incident verified on 2026-11-11 involved a newer client sending
`server/discover` to the Windows bridge's MCP 1.x server. The old parser rejected
the method, preventing usable protocol negotiation and causing connection timeouts.
`MCP server is not initialized` alone is a symptom, not proof of this cause.

The bridge now answers this unsupported probe with JSON-RPC `-32601`, preserving
the request ID and allowing compatible clients to fall back to the legacy
`initialize` handshake. It also recovers a failed Windows transport before
dispatch; an action that was already sent is never automatically replayed.

Deploy the updated bridge to the active tunnel command and restart that managed
runtime to load it. Verify `alf_capabilities`, the Windows catalog, a harmless
Windows command, and `alf_doctor` from the actual ChatGPT connection. Process
readiness alone is insufficient. See the [diagnosis and recovery runbook](docs/connection-diagnostics.md#discovery-probe-timeouts-2026-11-11)
for log signatures, safe recovery steps, regression checks and limitations.

## Development checks

```sh
uv sync --locked
uv run ruff check src tests scripts integrations/windows-mcp integrations/antigravity
uv run pytest -q
uv build
uv run python scripts/check_release_artifacts.py
```

POSIX sidecar and resumed-SSH tests are skipped on Windows and run on Linux/macOS.
The Windows bridge has separate transport and routing regression tests. Read
[connection diagnostics](docs/connection-diagnostics.md) for what each check proves.

Repository URLs retain the existing GitHub repository identity; no repository,
App ID, tunnel ID, secret, installed profile, or production deployment is renamed
by editing this branch. Original MIT attribution is preserved in LICENSE.
