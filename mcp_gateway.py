"""
MCP gateway: connect to other MCP servers on this computer (Roblox Studio,
Blender, ...) and make their tools reachable through this server's secured URL.

The config file uses the same "mcpServers" format as most MCP clients, plus an
optional "disabled": true to turn a server off (see config_store.py):
  {"mcpServers": {"blender": {"command": "uvx", "args": ["mcp-for-blender"]},
                  "other":   {"url": "http://127.0.0.1:3000/mcp", "headers": {}}}}

Instead of exposing hundreds of tools at once, three tools are registered
(mcp_servers, mcp_tools, mcp_call) so the chat model only loads what it needs.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client

import config_store
import desktop_control

try:
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:
    from mcp.server.fastmcp.exceptions import ToolError

CONNECT_TIMEOUT = 90   # first start may download packages (uvx / npx)
CALL_TIMEOUT = 180
CONNECTION_CLOSED = -32000


@asynccontextmanager
async def _transport(spec: dict):
    if spec.get("command"):
        params = StdioServerParameters(
            command=os.path.expandvars(spec["command"]),
            args=[os.path.expandvars(str(a)) for a in spec.get("args", [])],
            # Only basic variables, so your API keys are not handed to third-party servers.
            env={**get_default_environment(), **spec.get("env", {})},
            cwd=spec.get("cwd"),
        )
        async with stdio_client(params) as streams:
            yield streams[0], streams[1]
        return

    headers = spec.get("headers", {})
    if spec.get("type") == "sse":
        from mcp.client.sse import sse_client

        async with sse_client(spec["url"], headers=headers) as streams:
            yield streams[0], streams[1]
        return

    # Decide by the SDK itself: late v1 releases also have streamable_http_client,
    # but it expects an httpx client, not httpx2.
    if importlib.util.find_spec("mcp.server.mcpserver") is None:  # SDK v1
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(spec["url"], headers=headers) as streams:
            yield streams[0], streams[1]
        return

    import httpx2  # installed by SDK v2
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(headers=headers, timeout=CALL_TIMEOUT) as http:
        async with streamable_http_client(spec["url"], http_client=http) as streams:
            yield streams[0], streams[1]


def _explain(exc: BaseException) -> str:
    while getattr(exc, "exceptions", None):  # unwrap ExceptionGroup
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


def _is_protocol_error(exc: Exception) -> bool:
    """An error answer from a server that is still alive (bad tool name, etc.)."""
    code = getattr(getattr(exc, "error", None), "code", None)
    return code is not None and code != CONNECTION_CLOSED


class _Downstream:
    """One persistent connection, owned by one task on the gateway loop."""

    def __init__(self, name: str, spec: dict) -> None:
        self.name, self.spec = name, spec
        self.queue: Optional[asyncio.Queue] = None
        self.task: Optional[asyncio.Task] = None

    async def request(self, method: str, *args):
        if self.task is None or self.task.done():
            self.queue = asyncio.Queue()
            self.task = asyncio.create_task(self._run(self.queue))
        future = asyncio.get_running_loop().create_future()
        await self.queue.put((method, args, future))
        return await future

    async def _run(self, queue: asyncio.Queue) -> None:
        current = None
        reason = "connection closed"
        try:
            async with _transport(self.spec) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), CONNECT_TIMEOUT)
                    print(f"[GATEWAY] Connected to '{self.name}'", flush=True)
                    while True:
                        method, args, current = await queue.get()
                        try:
                            result = await asyncio.wait_for(
                                getattr(session, method)(*args), CALL_TIMEOUT)
                        except Exception as exc:
                            if not _is_protocol_error(exc):
                                raise  # broken or stuck: reconnect next time
                            current.set_exception(RuntimeError(_explain(exc)))
                        else:
                            current.set_result(result)
                        current = None
        except asyncio.CancelledError:
            reason = "the user turned it off"
            raise
        except Exception as exc:
            reason = _explain(exc)
            print(f"[GATEWAY] '{self.name}' failed: {reason}", flush=True)
        finally:
            error = RuntimeError(
                f"MCP server '{self.name}' is not available: {reason}. "
                "Make sure its app is open, then try again.")
            pending = [current] if current else []
            while not queue.empty():
                pending.append(queue.get_nowait()[2])
            for future in pending:
                if not future.done():
                    future.set_exception(error)


class Gateway:
    """Connections to the servers that are turned on in the config file. The file
    is watched, so turning a server on or off needs no restart."""

    def __init__(self, config_path: str) -> None:
        self.path = Path(config_path).expanduser()
        self.servers: dict[str, _Downstream] = {}  # enabled ones only
        self._stamp = None
        self._reload()  # raises on a bad config, so startup fails loudly
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        asyncio.run_coroutine_threadsafe(self._watch(), self.loop)

    def _reload(self) -> None:
        stat = self.path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        table = config_store.load(self.path)["mcpServers"]
        wanted = {n: s for n, s in table.items() if config_store.is_enabled(s)}
        for name in list(self.servers):
            if wanted.get(name) != self.servers[name].spec:
                old = self.servers.pop(name)
                if old.task and not old.task.done():
                    old.task.cancel()  # also closes the child process
                print(f"[GATEWAY] '{name}' turned off", flush=True)
        for name, spec in wanted.items():
            if name not in self.servers:
                self.servers[name] = _Downstream(name, spec)
                print(f"[GATEWAY] '{name}' turned on", flush=True)

    def _refresh(self) -> None:
        try:
            self._reload()
        except (OSError, ValueError) as exc:  # keep the last good settings
            print(f"[GATEWAY] config ignored: {exc}", flush=True)

    async def _watch(self) -> None:
        while True:
            self._refresh()
            await asyncio.sleep(1)

    async def _on_loop(self, server: str, method: str, args: tuple):
        self._refresh()
        if server not in self.servers:
            raise RuntimeError(
                f"Server '{server}' is turned off or unknown. Turned on: "
                f"{', '.join(self.servers) or 'none'}. Only the user turns servers on; "
                "ask them and do not edit the config yourself.")
        return await self.servers[server].request(method, *args)

    async def names(self) -> list[str]:
        async def read() -> list[str]:
            self._refresh()
            return list(self.servers)

        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(read(), self.loop))

    async def request(self, server: str, method: str, *args):
        future = asyncio.run_coroutine_threadsafe(
            self._on_loop(server, method, args), self.loop)
        try:
            return await asyncio.wrap_future(future)
        except Exception as exc:
            raise ToolError(_explain(exc)) from exc

    def close(self) -> None:
        """Stop connections so child processes exit with the server."""
        async def stop() -> None:
            tasks = [s.task for s in self.servers.values() if s.task and not s.task.done()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(timeout=10)
        except Exception:
            pass

    async def all_tools(self, server: str) -> list:
        tools, cursor = [], None
        while True:
            page = await self.request(server, "list_tools", *([] if cursor is None else [cursor]))
            tools += page.tools
            cursor = getattr(page, "next_cursor", None) or getattr(page, "nextCursor", None)
            if not cursor:
                return tools


def _schema(tool) -> dict:
    return getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}


def register(mcp, gateway: Gateway) -> None:
    def tool(fn):
        return mcp.tool(structured_output=False)(fn)

    @tool
    async def mcp_servers() -> str:
        """List the other MCP servers (apps such as Roblox Studio or Blender) that
        can be controlled from here. Then call mcp_tools for one of them."""
        return "\n".join(await gateway.names()) or (
            "No server is turned on. Ask the user to turn one on in the app or terminal.")

    @tool
    async def mcp_tools(server: str, tool: Optional[str] = None) -> str:
        """List a server's tools (name, parameters, summary). Pass tool=<name> to get
        its full description and JSON schema before calling it with mcp_call."""
        tools = await gateway.all_tools(server)
        if tool is not None:
            for t in tools:
                if t.name == tool:
                    return json.dumps({"name": t.name, "description": t.description,
                                       "input_schema": _schema(t)}, ensure_ascii=False)
            raise ToolError(f"'{server}' has no tool '{tool}'.")
        lines = []
        for t in tools:
            required = set(_schema(t).get("required", []))
            params = ", ".join(p if p in required else f"{p}?"
                               for p in _schema(t).get("properties", {}))
            summary = (t.description or "").strip().split("\n")[0][:120]
            lines.append(f"{t.name}({params}) - {summary}")
        return "\n".join(lines) or "(this server has no tools)"

    @tool
    async def mcp_call(server: str, tool: str, arguments: Optional[dict] = None) -> list:
        """Run a tool of another MCP server. Check its parameters with mcp_tools first."""
        if desktop_control.failsafe_engaged():
            raise ToolError(desktop_control.FAILSAFE_MESSAGE)
        print(f"[GATEWAY] {server}.{tool}", flush=True)
        result = await gateway.request(server, "call_tool", tool, arguments or {})
        content = list(result.content)
        if getattr(result, "is_error", False) or getattr(result, "isError", False):
            raise ToolError("\n".join(getattr(c, "text", "") for c in content) or "Tool failed.")
        return content or ["(done, no output)"]
