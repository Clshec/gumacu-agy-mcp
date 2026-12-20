"""End-to-end Antigravity (AGY) MCP compatibility and live readiness probe for Alf Control."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _load_agy_server_entry(mcp_config_path: Path, server_name: str) -> dict[str, Any]:
    raw = json.loads(mcp_config_path.read_text(encoding="utf-8-sig"))
    servers = raw.get("mcpServers") if isinstance(raw, dict) else None
    if not isinstance(servers, dict) or server_name not in servers:
        raise ValueError(f"MCP server '{server_name}' is not configured in {mcp_config_path}")
    entry = servers[server_name]
    if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
        raise ValueError(f"MCP server '{server_name}' must define a stdio command")
    if entry.get("disabled") is True:
        raise ValueError(f"MCP server '{server_name}' is disabled in {mcp_config_path}")
    return entry


def _verify_plugin_files(gemini_config_dir: Path) -> dict[str, Any]:
    plugin_dir = gemini_config_dir / "plugins" / "alf-control"
    manifest_path = plugin_dir / "plugin.json"
    skill_path = plugin_dir / "skills" / "alf-control" / "SKILL.md"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing AGY plugin manifest: {manifest_path}")
    if not skill_path.is_file():
        raise FileNotFoundError(f"Missing AGY skill file: {skill_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    skill_text = skill_path.read_text(encoding="utf-8")
    if manifest.get("name") != "alf-control":
        raise ValueError("Invalid AGY plugin manifest name")
    if "name: alf-control" not in skill_text or "alf_capabilities" not in skill_text:
        raise ValueError("Invalid AGY skill frontmatter or instructions")
    return {
        "plugin_dir": str(plugin_dir),
        "plugin_name": manifest["name"],
        "skill_present": True,
    }


def _extract_dict(result: Any) -> dict[str, Any]:
    if getattr(result, "isError", False):
        raise RuntimeError(f"MCP tool returned error: {result}")
    if isinstance(getattr(result, "structuredContent", None), dict):
        return result.structuredContent
    for block in getattr(result, "content", []):
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("Tool result did not contain a JSON object")


async def probe(
    mcp_config_path: Path,
    gemini_config_dir: Path,
    server_name: str = "alf-control",
    output_path: Path | None = None,
) -> dict[str, Any]:
    plugin_info = _verify_plugin_files(gemini_config_dir)
    entry = _load_agy_server_entry(mcp_config_path, server_name)
    env = dict(entry.get("env") or {})
    if "PROGRAMDATA" in os.environ:
        env.setdefault("PROGRAMDATA", os.environ["PROGRAMDATA"])

    params = StdioServerParameters(
        command=entry["command"],
        args=list(entry.get("args") or []),
        env=env,
    )
    t0 = time.monotonic()
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            t_init = round(time.monotonic() - t0, 2)
            tools = (await session.list_tools()).tools
            t_list = round(time.monotonic() - t0, 2)

            by_name = {t.name: t for t in tools}
            required_tools = {
                "alf_capabilities",
                "alf_dispatch",
                "alf_doctor",
                "agy_capabilities",
                "agy_dispatch",
                "agy_doctor",
            }
            missing = sorted(required_tools - set(by_name))
            if missing:
                raise AssertionError(f"Missing required Alf Control tools: {missing}")

            # Ensure bridged dispatch does not carry an outputSchema that breaks ImageContent returns.
            for dispatch_name in ("alf_dispatch", "agy_dispatch"):
                if getattr(by_name[dispatch_name], "outputSchema", None) is not None and (
                    "windows_PowerShell" in by_name
                ):
                    raise AssertionError(f"{dispatch_name} must not enforce outputSchema on bridged Windows calls")

            capabilities = _extract_dict(await session.call_tool("alf_capabilities", {}))
            doctor = _extract_dict(await session.call_tool("alf_doctor", {}))

            device_checks: dict[str, Any] = {}
            for device in capabilities.get("devices", []):
                dev_id = device.get("id")
                actions = set(device.get("actions") or [])
                if not device.get("online"):
                    device_checks[dev_id] = {"online": False}
                    continue
                if "ssh_catalog" in actions and "ssh_call" in actions:
                    cat = _extract_dict(
                        await session.call_tool(
                            "alf_dispatch",
                            {"device_id": dev_id, "action": "ssh_catalog"},
                        )
                    )
                    target = cat.get("target")
                    ssh_tools = [t.get("name") for t in cat.get("tools", [])]
                    check_entry: dict[str, Any] = {
                        "online": True,
                        "catalog_count": len(ssh_tools),
                        "target": target,
                    }
                    if "ssh_exec" in ssh_tools and isinstance(target, str):
                        exec_res = _extract_dict(
                            await session.call_tool(
                                "alf_dispatch",
                                {
                                    "device_id": dev_id,
                                    "action": "ssh_call",
                                    "arguments": {
                                        "name": "ssh_exec",
                                        "arguments": {"target": target, "command": "hostname"},
                                    },
                                },
                            )
                        )
                        inner = exec_res.get("result") or {}
                        check_entry["read_only_exec_ok"] = bool(
                            exec_res.get("success")
                            and not exec_res.get("upstream_error")
                            and inner.get("exit_code") == 0
                        )
                        check_entry["hostname"] = (inner.get("stdout") or "").strip()
                    device_checks[dev_id] = check_entry
                elif "windows_catalog" in actions and "windows_call" in actions:
                    cat = _extract_dict(
                        await session.call_tool(
                            "alf_dispatch",
                            {"device_id": dev_id, "action": "windows_catalog"},
                        )
                    )
                    win_tools = cat.get("tools", [])
                    ps_tool = next((t for t in win_tools if t.get("name") == "PowerShell"), None)
                    check_entry = {
                        "online": True,
                        "catalog_count": len(win_tools),
                    }
                    if ps_tool is not None:
                        props = ps_tool.get("inputSchema", {}).get("properties", {})
                        field = next((k for k in ("command", "script") if k in props), "command")
                        ps_res = await session.call_tool(
                            "alf_dispatch",
                            {
                                "device_id": dev_id,
                                "action": "windows_call",
                                "arguments": {
                                    "name": "PowerShell",
                                    "arguments": {field: "$env:COMPUTERNAME"},
                                },
                            },
                        )
                        dumped = json.dumps(ps_res.model_dump(exclude_none=True))
                        check_entry["read_only_powershell_ok"] = (
                            not ps_res.isError and "Status Code: 0" in dumped
                        )
                    device_checks[dev_id] = check_entry

            summary = {
                "success": bool(doctor.get("success")),
                "server_name": initialized.serverInfo.name,
                "server_version": initialized.serverInfo.version,
                "init_seconds": t_init,
                "list_tools_seconds": t_list,
                "tool_count": len(tools),
                "plugin": plugin_info,
                "doctor": doctor,
                "device_checks": device_checks,
            }
            if output_path is not None:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(
                    json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            return summary


def main() -> int:
    default_config_dir = Path.home() / ".gemini" / "config"
    parser = argparse.ArgumentParser(description="Verify Alf Control integration for Antigravity (AGY)")
    parser.add_argument("--gemini-config-dir", type=Path, default=default_config_dir)
    parser.add_argument("--mcp-config", type=Path, default=None)
    parser.add_argument("--server-name", default="alf-control")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    mcp_config = args.mcp_config or (args.gemini_config_dir / "mcp_config.json")
    summary = asyncio.run(probe(mcp_config, args.gemini_config_dir, args.server_name, args.output))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if summary["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
