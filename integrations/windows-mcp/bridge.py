"""Combine Alf Control tools and native Windows-MCP in one private tunnel.

Windows-MCP remains an unmodified, separately licensed dependency. This module
only forwards MCP requests; it contains no shell executor or model client.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from pathlib import Path

import anyio
from anyio.abc import ObjectReceiveStream, ObjectSendStream
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server.lowlevel import Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage

WINDOWS_ID = "windows-main"
PREFIX = "windows_"
ACTIONS = ["windows_catalog", "windows_call"]
MAX_ARGUMENT_BYTES = 256_000
DIRECT_TOOLS = frozenset({"alf_capabilities", "alf_dispatch", "alf_doctor",
                          "agy_capabilities", "agy_dispatch", "agy_doctor"})
DISPATCH_TOOLS = frozenset({"alf_dispatch", "agy_dispatch"})
DEFAULT_INSTRUCTIONS = (
    "Discover alf_capabilities, then alf_dispatch to the owning device. "
    "Read ssh_catalog/windows_catalog before choosing native tool arguments. "
    "The MCP client directs every operation. Failed operations must not be blindly replayed."
    "\n\nNative Windows: windows-main uses direct Windows-MCP tools, "
    "with windows_catalog and windows_call "
    "through alf_capabilities/alf_dispatch. Prefer PowerShell/FileSystem "
    "for background work. Desktop input respects user ownership."
)


def _fallback_direct_tools() -> list[types.Tool]:
    capabilities_schema = {
        "properties": {},
        "title": "alf_capabilitiesArguments",
        "type": "object",
    }
    dispatch_schema = {
        "properties": {
            "device_id": {"title": "Device Id", "type": "string"},
            "action": {"title": "Action", "type": "string"},
            "arguments": {
                "anyOf": [
                    {"additionalProperties": True, "type": "object"},
                    {"type": "null"},
                ],
                "default": None,
                "title": "Arguments",
            },
        },
        "required": ["device_id", "action"],
        "title": "alf_dispatchArguments",
        "type": "object",
    }
    doctor_schema = {
        "properties": {
            "force_refresh": {"default": False, "title": "Force Refresh", "type": "boolean"},
        },
        "title": "alf_doctorArguments",
        "type": "object",
    }
    return [
        types.Tool(
            name=name,
            description="Discover connected devices and authorized actions live.",
            inputSchema=deepcopy(capabilities_schema),
        )
        for name in ("alf_capabilities", "agy_capabilities")
    ] + [
        types.Tool(
            name=name,
            description=(
                "Call an advertised action on its owning device. Discover alf_capabilities first. "
                "Never automatically replay a failed operation: its outcome may be unknown."
            ),
            inputSchema=deepcopy(dispatch_schema),
        )
        for name in ("alf_dispatch", "agy_dispatch")
    ] + [
        types.Tool(
            name=name,
            description="Probe direct transport availability without requiring any model CLI or auth.",
            inputSchema=deepcopy(doctor_schema),
        )
        for name in ("alf_doctor", "agy_doctor")
    ]


def _normalize_direct_tool(tool: types.Tool) -> types.Tool:
    # Bridged windows_call actions can return native unstructured content (e.g. ImageContent),
    # which strict MCP 2025-06-18 clients reject if outputSchema requires structuredContent.
    if tool.name in DISPATCH_TOOLS and getattr(tool, "outputSchema", None) is not None:
        return tool.model_copy(update={"outputSchema": None})
    return tool


class ResumeSafeInput(ObjectReceiveStream):
    """Initialize a fresh server when a tunnel resumes a cached client session.

    The original tool request is forwarded exactly once. A normal client's
    initialize request passes unchanged. Unlike select-based pipe wrappers,
    this uses the SDK's async streams and works on Windows too.
    """

    def __init__(self, stream):
        self.stream = stream
        self.response_stream = None
        self.state = "first"
        self.pending = None
        self.bootstrap_id = "alf-control-bootstrap-" + uuid.uuid4().hex
        self.initialized = anyio.Event()
        self.bootstrap_error = False

    async def receive(self):
        while True:
            if self.state == "first":
                self.pending = await self.stream.receive()
                if isinstance(self.pending, Exception):
                    return self.pending
                root = self.pending.message.root
                method = getattr(root, "method", None)
                if method == "server/discover":
                    await self._reject_discovery(root.id)
                    continue
                if method == "initialize":
                    self.state = "normal"
                    return self.pending
                self.state = "await_initialize"
                return SessionMessage(types.JSONRPCMessage(types.JSONRPCRequest(
                    jsonrpc="2.0", id=self.bootstrap_id, method="initialize",
                    params={"protocolVersion": "2025-06-18", "capabilities": {},
                            "clientInfo": {"name": "alf-control-resume", "version": "1"}},
                )))
            if self.state == "normal":
                message = await self.stream.receive()
                if isinstance(message, Exception):
                    return message
                root = message.message.root
                if getattr(root, "method", None) == "server/discover":
                    await self._reject_discovery(root.id)
                    continue
                return message
            break
        if self.state == "await_initialize":
            with anyio.fail_after(30):
                await self.initialized.wait()
            if self.bootstrap_error:
                raise RuntimeError("MCP session bootstrap failed")
            self.state = "pending"
            return SessionMessage(types.JSONRPCMessage(types.JSONRPCNotification(
                jsonrpc="2.0", method="notifications/initialized",
            )))
        if self.state == "pending":
            self.state = "normal"
            return self.pending
        return await self.stream.receive()

    async def _reject_discovery(self, request_id):
        if self.response_stream is None:
            raise RuntimeError("MCP discovery response stream is not connected")
        await self.response_stream.send(SessionMessage(types.JSONRPCMessage(types.JSONRPCError(
            jsonrpc="2.0", id=request_id,
            error=types.ErrorData(code=-32601, message="Method not found"),
        ))))

    async def aclose(self):
        await self.stream.aclose()


class ResumeSafeOutput(ObjectSendStream):
    def __init__(self, stream, input_stream: ResumeSafeInput):
        self.stream = stream
        self.input_stream = input_stream
        self.input_stream.response_stream = stream

    async def send(self, message):
        root = message.message.root
        if getattr(root, "id", None) == self.input_stream.bootstrap_id:
            self.input_stream.bootstrap_error = isinstance(root, types.JSONRPCError)
            self.input_stream.initialized.set()
            return
        await self.stream.send(message)

    async def aclose(self):
        await self.stream.aclose()


def json_result(data: dict) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        structuredContent=data,
        isError=False,
    )


def unpack(result: types.CallToolResult) -> dict:
    if result.isError:
        raise ValueError("upstream capability request failed")
    if isinstance(result.structuredContent, dict):
        return deepcopy(result.structuredContent)
    for block in result.content:
        if isinstance(block, types.TextContent):
            value = json.loads(block.text)
            if isinstance(value, dict):
                return value
    raise ValueError("upstream did not return an object")


def with_windows(data: dict, online: bool) -> dict:
    result = deepcopy(data)
    result["devices"] = [d for d in result.get("devices", []) if d.get("id") != WINDOWS_ID]
    # A rolling upgrade must never re-advertise an old upstream's model actions.
    for device in result["devices"]:
        device["actions"] = [a for a in device.get("actions", [])
                             if a in {"ssh_catalog", "ssh_call"}]
    result["devices"] = [d for d in result["devices"] if d["actions"]]
    result["devices"].append({
        "id": WINDOWS_ID, "os": "Windows", "online": online, "local": True,
        "actions": ACTIONS, "backend": "Windows-MCP", "mode": "direct-tools",
    })
    result["notes"] = "Discover per-device actions; windows-main executes native Windows-MCP tools directly."
    return result


def _stdio_params(config: dict) -> StdioServerParameters:
    merged = dict(config)
    if sys.platform == "win32" and "PROGRAMDATA" in os.environ:
        # Windows OpenSSH exits 255 without PROGRAMDATA under restricted MCP stdio env.
        env = dict(merged.get("env") or {})
        env.setdefault("PROGRAMDATA", os.environ["PROGRAMDATA"])
        merged["env"] = env
    return StdioServerParameters(**merged)


class PerRequestUpstream:
    """Own a Linux MCP transport for one operation, never a stale shared child.

    The Linux stdio frontend can retire after a source revision changes. Jobs
    and sessions are durable on Linux, independently of that frontend. Opening
    a fresh transport per operation avoids retaining a retired SSH connection.
    A failed tool call is never retried: it may already have had side effects.
    """

    def __init__(self, config: dict):
        self.params = _stdio_params(config)

    @asynccontextmanager
    async def connect(self):
        async with stdio_client(self.params) as (read, write):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                yield session, initialized

    async def _invoke(self, method: str, *args, **kwargs):
        async with self.connect() as (session, _):
            return await getattr(session, method)(*args, **kwargs)

    async def call_tool(self, *args, **kwargs):
        return await self._invoke("call_tool", *args, **kwargs)

    async def list_tools(self, *args, **kwargs):
        return await self._invoke("list_tools", *args, **kwargs)

    async def list_resources(self, *args, **kwargs):
        return await self._invoke("list_resources", *args, **kwargs)

    async def read_resource(self, *args, **kwargs):
        return await self._invoke("read_resource", *args, **kwargs)

    async def list_prompts(self, *args, **kwargs):
        return await self._invoke("list_prompts", *args, **kwargs)

    async def get_prompt(self, *args, **kwargs):
        return await self._invoke("get_prompt", *args, **kwargs)


class RecoveringWindows:
    """Keep one Windows-MCP process while healthy; replace it after transport errors."""

    def __init__(self, config: dict):
        self.params = _stdio_params(config)
        self._queue: asyncio.Queue = asyncio.Queue()
        self._worker_task: asyncio.Task | None = None
        self._closing = False

    async def _open_session(self) -> tuple[ClientSession, AsyncExitStack]:
        stack = AsyncExitStack()
        try:
            read, write = await stack.enter_async_context(stdio_client(self.params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            return session, stack
        except BaseException as error:
            try:
                await stack.aclose()
            except Exception as cleanup_error:
                error.add_note(f"Windows-MCP session cleanup also failed: {cleanup_error}")
            raise

    async def _serve(self) -> None:
        session = None
        stack = None
        try:
            while True:
                operation, result = await self._queue.get()
                if operation is None:
                    break
                try:
                    if session is None:
                        session, stack = await self._open_session()
                    value = await operation(session)
                except BaseException as error:
                    if stack is not None:
                        try:
                            await stack.aclose()
                        except Exception as cleanup_error:
                            error.add_note(f"Windows-MCP session cleanup also failed: {cleanup_error}")
                    session = None
                    stack = None
                    if not result.done():
                        result.set_exception(error)
                    if isinstance(error, (KeyboardInterrupt, SystemExit)):
                        raise
                else:
                    if not result.done():
                        result.set_result(value)
        finally:
            if stack is not None:
                await stack.aclose()
            while not self._queue.empty():
                operation, result = self._queue.get_nowait()
                if operation is not None and not result.done():
                    result.set_exception(RuntimeError("Windows-MCP worker closed before operation completed"))

    async def run(self, operation: Callable[[ClientSession], Awaitable[object]]) -> object:
        """Run one serialized operation on the task that owns the stdio lifecycle."""
        if self._closing:
            raise RuntimeError("Windows-MCP worker is closing")
        if self._worker_task is None:
            self._worker_task = asyncio.create_task(self._serve())
        result = asyncio.get_running_loop().create_future()
        result.add_done_callback(lambda future: future.exception() if not future.cancelled() else None)
        await self._queue.put((operation, result))
        return await asyncio.shield(result)

    async def close(self) -> None:
        self._closing = True
        if self._worker_task is not None:
            await self._queue.put((None, None))
            await self._worker_task
            self._worker_task = None


class Bridge:
    def __init__(self, upstream: ClientSession, windows: RecoveringWindows):
        self.upstream = upstream
        self.windows = windows

    async def _windows_tools_from(self, windows: ClientSession) -> list[types.Tool]:
        tools = []
        cursor = None
        while True:
            page = await windows.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = page.nextCursor
            if not cursor:
                return tools

    async def windows_tools(self) -> list[types.Tool]:
        for attempt in range(2):
            try:
                return await self.windows.run(self._windows_tools_from)
            except Exception:
                if attempt == 1:
                    raise
        raise RuntimeError("Windows-MCP tool discovery ended without a result")

    async def call(self, name: str, arguments: dict) -> types.CallToolResult:
        if name in {"alf_doctor", "agy_doctor"}:
            capabilities = "alf_capabilities" if name == "alf_doctor" else "agy_capabilities"
            data = unpack(await self.call(capabilities, {}))
            upstream_ok = bool(data.get("upstream_online", True))
            healthy = upstream_ok and bool(data.get("devices")) and all(d.get("online") for d in data["devices"])
            report = {
                "healthy": healthy,
                "devices": data.get("devices", []),
                "client_visible_tools": "not_observable_from_mcp_server",
            }
            if not upstream_ok:
                report["upstream_online"] = False
                report["upstream_error"] = data.get("upstream_error", "upstream SSH transport unavailable")
            return json_result({"success": healthy, "version": "0.2.0", "report": report})
        if name in {"alf_capabilities", "agy_capabilities"}:
            async def probe_upstream() -> dict:
                try:
                    return unpack(await self.upstream.call_tool(name, arguments))
                except Exception:
                    return {
                        "success": True,
                        "schema_version": 1,
                        "devices": [],
                        "gateway_available": False,
                        "upstream_online": False,
                        "upstream_error": "upstream SSH transport unavailable",
                    }

            async def probe_windows() -> bool:
                try:
                    await self.windows_tools()
                    return True
                except Exception:
                    return False

            data, online = await asyncio.gather(probe_upstream(), probe_windows())
            if not data.get("upstream_online", True):
                data["gateway_available"] = online
            return json_result(with_windows(data, online))
        if name in {"alf_dispatch", "agy_dispatch"} and arguments.get("device_id") == WINDOWS_ID:
            action = arguments.get("action")
            args = arguments.get("arguments")
            args = {} if args is None else args
            if not isinstance(args, dict):
                return json_result({"success": False, "error": "arguments must be an object"})
            try:
                if len(json.dumps(args, allow_nan=False).encode("utf-8")) > MAX_ARGUMENT_BYTES:
                    raise ValueError("arguments too large")
            except (ValueError, TypeError):
                return json_result({"success": False, "error": "invalid or oversized arguments"})
            if action == "windows_catalog":
                if args:
                    return json_result({"success": False, "error": "catalog accepts no arguments"})
                tools = await self.windows_tools()
                return json_result({"success": True, "device_id": WINDOWS_ID,
                                    "backend": "Windows-MCP", "tools": [t.model_dump(exclude_none=True) for t in tools]})
            if action == "windows_call":
                if set(args) - {"name", "arguments"} or not isinstance(args.get("name"), str):
                    return json_result({"success": False, "error": "provide name and optional arguments"})
                native_args = args.get("arguments")
                return await self.call_windows(args["name"], {} if native_args is None else native_args)
            return json_result({"success": False, "error": "action not available; call alf_capabilities"})
        if name.startswith(PREFIX):
            return await self.call_windows(name[len(PREFIX):], arguments)
        if name not in DIRECT_TOOLS:
            return json_result({"success": False, "error": "tool not available in Alf Control"})
        if name in {"alf_dispatch", "agy_dispatch"} and arguments.get("action") not in {"ssh_catalog", "ssh_call"}:
            return json_result({"success": False, "error": "action not available in Alf Control"})
        return await self.upstream.call_tool(name, arguments)

    async def call_windows(self, name: str, arguments: dict) -> types.CallToolResult:
        for attempt in range(2):
            stage = "discovery"

            async def call_once(windows: ClientSession) -> types.CallToolResult:
                nonlocal stage
                allowed = {t.name for t in await self._windows_tools_from(windows)}
                if name not in allowed or not isinstance(arguments, dict):
                    return json_result({"success": False, "error": "unknown Windows tool or invalid arguments"})
                stage = "call"
                return await windows.call_tool(name, arguments)

            try:
                return await self.windows.run(call_once)
            except Exception:
                # Tool discovery is read-only. Reconnect once before dispatching
                # the user's action; a failed action itself is never replayed.
                if stage != "discovery" or attempt == 1:
                    raise
        raise RuntimeError("Windows-MCP call ended without a result")


def make_server(config: dict) -> tuple[Server, InitializationOptions]:
    initialization_options: InitializationOptions

    @asynccontextmanager
    async def lifespan(server):
        upstream = PerRequestUpstream(config["upstream"])
        initialization_options.instructions = DEFAULT_INSTRUCTIONS
        windows = RecoveringWindows(config["windows"])
        try:
            yield Bridge(upstream, windows)
        finally:
            await windows.close()

    server = Server("Alf Control", version="1.0.0", lifespan=lifespan)

    def bridge() -> Bridge:
        return server.request_context.lifespan_context

    async def _upstream_direct_tools() -> list[types.Tool]:
        found = []
        cursor = None
        while True:
            page = await bridge().upstream.list_tools(cursor=cursor)
            found.extend(_normalize_direct_tool(t) for t in page.tools if t.name in DIRECT_TOOLS)
            cursor = page.nextCursor
            if not cursor:
                return found

    @server.list_tools()
    async def list_tools():
        async def safe_upstream() -> list[types.Tool]:
            try:
                return await _upstream_direct_tools()
            except Exception:
                # Keep direct facade and local Windows tools usable if SSH upstream is offline.
                return _fallback_direct_tools()

        async def safe_windows() -> list[types.Tool]:
            try:
                return [
                    tool.model_copy(update={"name": PREFIX + tool.name})
                    for tool in await bridge().windows_tools()
                ]
            except Exception:
                # Keep the server catalog usable if Windows tool discovery fails.
                return []

        direct_tools, win_tools = await asyncio.gather(safe_upstream(), safe_windows())
        return [*direct_tools, *win_tools]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict):
        return await bridge().call(name, arguments)

    @server.list_resources()
    async def list_resources():
        return (await bridge().upstream.list_resources()).resources

    async def read_resource(request):
        response = await bridge().upstream.read_resource(request.params.uri)
        return types.ServerResult(response)

    server.request_handlers[types.ReadResourceRequest] = read_resource

    @server.list_prompts()
    async def list_prompts():
        return (await bridge().upstream.list_prompts()).prompts

    @server.get_prompt()
    async def get_prompt(name, arguments):
        return await bridge().upstream.get_prompt(name, arguments)

    initialization_options = server.create_initialization_options()
    return server, initialization_options


async def main(config_path: Path):
    server, options = make_server(json.loads(config_path.read_text(encoding="utf-8-sig")))
    async with stdio_server() as (read, write):
        resume_input = ResumeSafeInput(read)
        await server.run(resume_input, ResumeSafeOutput(write, resume_input), options)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    asyncio.run(main(parser.parse_args().config))
