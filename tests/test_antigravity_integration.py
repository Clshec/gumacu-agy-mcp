"""Antigravity (AGY) integration manifest, skill, and end-to-end stdio bridge tests."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

REPO_ROOT = Path(__file__).resolve().parents[1]
AGY_DIR = REPO_ROOT / "integrations" / "antigravity"
BRIDGE_PATH = REPO_ROOT / "integrations" / "windows-mcp" / "bridge.py"

_probe_spec = importlib.util.spec_from_file_location("alf_control_probe_agy", AGY_DIR / "probe_agy.py")
assert _probe_spec and _probe_spec.loader
probe_agy = importlib.util.module_from_spec(_probe_spec)
_probe_spec.loader.exec_module(probe_agy)


def test_antigravity_plugin_and_skill_files_are_valid():
    manifest = json.loads((AGY_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "alf-control"
    assert manifest["displayName"] == "Alf Control"

    skill_text = (AGY_DIR / "skills" / "alf-control" / "SKILL.md").read_text(encoding="utf-8")
    assert skill_text.startswith("---\n")
    assert "name: alf-control" in skill_text
    for expected in ("alf_capabilities", "alf_dispatch", "alf_doctor", "ssh_catalog", "windows_catalog"):
        assert expected in skill_text

    example_mcp = json.loads((AGY_DIR / "mcp_config.example.json").read_text(encoding="utf-8"))
    assert "alf-control" in example_mcp["mcpServers"]

    installer = (AGY_DIR / "install-agy.ps1").read_text(encoding="utf-8")
    assert "param(" in installer
    assert "mcp_config.json" in installer
    # Guard against PowerShell 7-only null-coalescing syntax so Windows PowerShell 5.1 works.
    assert "??" not in installer


async def test_agy_bridge_end_to_end_supports_unstructured_image_and_offline_upstream(tmp_path):
    fake_windows = tmp_path / "fake_windows_mcp.py"
    fake_windows.write_text(
        "from mcp.server.lowlevel import Server\n"
        "from mcp.server.stdio import stdio_server\n"
        "from mcp import types\n"
        "import asyncio\n"
        "srv = Server('fake-windows')\n"
        "@srv.list_tools()\n"
        "async def list_tools():\n"
        "    return [\n"
        "        types.Tool(name='PowerShell', inputSchema={'type': 'object', 'properties': {'command': {'type': 'string'}}}),\n"
        "        types.Tool(name='Screenshot', inputSchema={'type': 'object', 'properties': {}}),\n"
        "    ]\n"
        "@srv.call_tool()\n"
        "async def call_tool(name, arguments):\n"
        "    if name == 'Screenshot':\n"
        "        return [types.ImageContent(type='image', data='eA==', mimeType='image/png')]\n"
        "    return [types.TextContent(type='text', text='Response: TESTHOST\\nStatus Code: 0')]\n"
        "async def main():\n"
        "    async with stdio_server() as (r, w):\n"
        "        await srv.run(r, w, srv.create_initialization_options())\n"
        "asyncio.run(main())\n",
        encoding="utf-8",
    )

    backends = tmp_path / "backends.json"
    backends.write_text(
        json.dumps(
            {
                "upstream": {
                    "command": sys.executable,
                    "args": ["-m", "alf_control"],
                    "env": {"ALF_CONTROL_SSH_SOCKET": str(tmp_path / "absent.sock")},
                },
                "windows": {
                    "command": sys.executable,
                    "args": [str(fake_windows)],
                },
            }
        ),
        encoding="utf-8",
    )

    gemini_cfg = tmp_path / "gemini_config"
    plugin_skill_dir = gemini_cfg / "plugins" / "alf-control" / "skills" / "alf-control"
    plugin_skill_dir.mkdir(parents=True)
    (gemini_cfg / "plugins" / "alf-control" / "plugin.json").write_text(
        (AGY_DIR / "plugin.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (plugin_skill_dir / "SKILL.md").write_text(
        (AGY_DIR / "skills" / "alf-control" / "SKILL.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    mcp_cfg = gemini_cfg / "mcp_config.json"
    mcp_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "alf-control": {
                        "command": sys.executable,
                        "args": [str(BRIDGE_PATH), "--config", str(backends)],
                        "disabled": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    # Verify unstructured ImageContent over real MCP ClientSession through alf_dispatch
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(BRIDGE_PATH), "--config", str(backends)],
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            assert initialized.serverInfo.name == "Alf Control"
            assert "The MCP client directs every operation" in (initialized.instructions or "")
            img_res = await session.call_tool(
                "alf_dispatch",
                {
                    "device_id": "windows-main",
                    "action": "windows_call",
                    "arguments": {"name": "Screenshot", "arguments": {}},
                },
            )
            assert not img_res.isError
            assert any(isinstance(c, types.ImageContent) for c in img_res.content)

    # Exercise probe_agy against the simulated ~/.gemini/config directory
    summary = await probe_agy.probe(mcp_cfg, gemini_cfg, "alf-control")
    assert summary["server_name"] == "Alf Control"
    assert summary["plugin"]["plugin_name"] == "alf-control"
    assert summary["device_checks"]["windows-main"]["online"] is True
    assert summary["device_checks"]["windows-main"]["read_only_powershell_ok"] is True
    # Linux socket is absent in this isolated unit test, so doctor accurately reports unhealthy.
    assert summary["device_checks"]["linux-netcup"]["online"] is False
    assert summary["success"] is False
