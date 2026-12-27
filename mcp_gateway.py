# bridge to other local MCP servers (roblox studio, blender, etc)
# exposes 3 tools (mcp_servers, mcp_tools, mcp_call) so we don't dump 200 schemas into chat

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

CONNECT_TIMEOUT = 90  # uvx/npx downloads take a bit on first run
CALL_TIMEOUT = 180
CONNECTION_CLOSED = -32000


@asynccontextmanager
async def _transport(spec):
    if spec.get("command"):
        params = StdioServerParameters(
            command=os.path.expandvars(spec["command"]),
            args=[os.path.expandvars(str(a)) for a in spec.get("args", [])],
            # pass minimal env so third-party servers don't inherit API keys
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

    # late v1 also ships streamable_http_client, but it expects httpx instead of httpx2
    if importlib.util.find_spec("mcp.server.mcpserver") is None:
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(spec["url"], headers=headers) as streams:
            yield streams[0], streams[1]
        return

    import httpx2
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(headers=headers, timeout=CALL_TIMEOUT) as http:
        async with streamable_http_client(spec["url"], http_client=http) as streams:
            yield streams[0], streams[1]


def _explain(exc):
    while getattr(exc, "exceptions", None):
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


def _is_protocol_error(exc):
    code = getattr(getattr(exc, "error", None), "code", None)
    return code is not None and code != CONNECTION_CLOSED


class _Downstream:
    def __init__(self, name, spec):
        self.name, self.spec = name, spec
        self.queue = None
        self.task = None

    async def request(self, method, *args):
        if self.task is None or self.task.done():
            self.queue = asyncio.Queue()
            self.task = asyncio.create_task(self._run(self.queue))
        fut = asyncio.get_running_loop().create_future()
        await self.queue.put((method, args, fut))
        return await fut

    async def _run(self, queue):
        cur = None
        reason = "connection closed"
        try:
            async with _transport(self.spec) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), CONNECT_TIMEOUT)
                    print(f"[GATEWAY] Connected to '{self.name}'", flush=True)
                    while True:
                        method, args, cur = await queue.get()
                        try:
                            res = await asyncio.wait_for(
                                getattr(session, method)(*args), CALL_TIMEOUT)
                        except Exception as exc:
                            if not _is_protocol_error(exc):
                                raise  # dead/stuck, just reconnect next call
                            cur.set_exception(RuntimeError(_explain(exc)))
                        else:
                            cur.set_result(res)
                        cur = None
        except asyncio.CancelledError:
            reason = "the user turned it off"
            raise
        except Exception as exc:
            reason = _explain(exc)
            print(f"[GATEWAY] '{self.name}' failed: {reason}", flush=True)
        finally:
            err = RuntimeError(
                f"MCP server '{self.name}' is not available: {reason}. "
                "Make sure its app is open, then try again.")
            pending = [cur] if cur else []
            while not queue.empty():
                pending.append(queue.get_nowait()[2])
            for fut in pending:
                if not fut.done():
                    fut.set_exception(err)


class Gateway:
    def __init__(self, config_path):
        self.path = Path(config_path).expanduser()
        self.servers = {}
        self._stamp = None
        self._reload()  # fail early if config is broken
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        asyncio.run_coroutine_threadsafe(self._watch(), self.loop)

    def _reload(self):
        st = self.path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        table = config_store.load(self.path)["mcpServers"]
        wanted = {n: s for n, s in table.items() if config_store.is_enabled(s)}
        for name in list(self.servers):
            if wanted.get(name) != self.servers[name].spec:
                old = self.servers.pop(name)
                if old.task and not old.task.done():
                    old.task.cancel()
                print(f"[GATEWAY] '{name}' turned off", flush=True)
        for name, spec in wanted.items():
            if name not in self.servers:
                self.servers[name] = _Downstream(name, spec)
                print(f"[GATEWAY] '{name}' turned on", flush=True)

    def _refresh(self):
        try:
            self._reload()
        except (OSError, ValueError) as exc:
            print(f"[GATEWAY] config ignored: {exc}", flush=True)

    async def _watch(self):
        while True:
            self._refresh()
            await asyncio.sleep(1)

    async def _on_loop(self, server, method, args):
        self._refresh()
        if server not in self.servers:
            raise RuntimeError(
                f"Server '{server}' is turned off or unknown. Turned on: "
                f"{', '.join(self.servers) or 'none'}. Only the user turns servers on; "
                "ask them and do not edit the config yourself.")
        return await self.servers[server].request(method, *args)

    async def names(self):
        async def read():
            self._refresh()
            return list(self.servers)

        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(read(), self.loop))

    async def request(self, server, method, *args):
        fut = asyncio.run_coroutine_threadsafe(
            self._on_loop(server, method, args), self.loop)
        try:
            return await asyncio.wrap_future(fut)
        except Exception as exc:
            raise ToolError(_explain(exc)) from exc

    def close(self):
        async def stop():
            tasks = [s.task for s in self.servers.values() if s.task and not s.task.done()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(timeout=10)
        except Exception:
            pass

    async def all_tools(self, server):
        tools, cursor = [], None
        while True:
            page = await self.request(server, "list_tools", *([] if cursor is None else [cursor]))
            tools += page.tools
            cursor = getattr(page, "next_cursor", None) or getattr(page, "nextCursor", None)
            if not cursor:
                return tools


def _schema(tool):
    return getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}


def register(mcp, gateway):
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
            req = set(_schema(t).get("required", []))
            params = ", ".join(p if p in req else f"{p}?"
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
        res = await gateway.request(server, "call_tool", tool, arguments or {})
        content = list(res.content)
        if getattr(res, "is_error", False) or getattr(res, "isError", False):
            raise ToolError("\n".join(getattr(c, "text", "") for c in content) or "Tool failed.")
        return content or ["(done, no output)"]
