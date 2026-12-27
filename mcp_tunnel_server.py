#!/usr/bin/env python3
"""
Local MCP Server with automatic Cloudflare Quick Tunnel, built-in OAuth 2.0
(Authorization Code + PKCE) for Gemini / web MCP connectors, and direct Bearer
Token auth for API-key clients.

Compatible with both MCP Python SDK v2 (mcp.server.mcpserver.MCPServer)
and v1 (mcp.server.fastmcp.FastMCP).

Capabilities exposed to authorized MCP agents:
  - run_command: Execute shell commands (stdout, stderr, return code)
  - list_directory: List files and folders with sizes and types
  - read_file: Read text files
  - write_file: Create, overwrite, or append to text files
  - take_screenshot / zoom_screen: See the screen, with a model-driven zoom
  - read_screen_text / screen_as_text_art / get_screenshot_data: Screen as text
  - mouse_move / mouse_click / mouse_drag / mouse_scroll: Mouse control
  - keyboard_type / keyboard_press: Keyboard control
  - get_system_info: Return OS, user home, cwd, and Python details

Security note:
  This server grants full command execution, filesystem access, and screen viewing.
  Every MCP request requires either a valid OAuth 2.0 access token or the Bearer
  token printed in the terminal. Browser OAuth approval also requires entering
  that Approval Token so unauthorized visitors cannot approve access.

Requirements:
  pip install "mcp[cli]" uvicorn starlette mss pillow pynput pytesseract
  Optional, for read_screen_text: the Tesseract OCR program (+ Arabic data).
  Plus `cloudflared` installed and available in PATH.

Usage:
  python mcp_tunnel_server.py
  python mcp_tunnel_server.py --transport sse
  python mcp_tunnel_server.py --root none
  python mcp_tunnel_server.py --redirect-uri "https://..."
  python mcp_tunnel_server.py --no-tunnel
  python mcp_tunnel_server.py --view-only   (no control, shell, writes or gateway)

Keep desktop_control.py in the same folder as this file.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import inspect
import json
import locale
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

try:
    import uvicorn
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
    from starlette.types import ASGIApp, Receive, Scope, Send
except ImportError as exc:
    missing = getattr(exc, "name", str(exc))
    print(
        f"[ERROR] Missing required dependency: {missing}\n"
        'Install all required packages with:\n'
        '  pip install "mcp[cli]" uvicorn starlette mss pillow pynput pytesseract\n',
        file=sys.stderr,
    )
    sys.exit(1)

try:
    # MCP Python SDK v2.x
    from mcp.server.mcpserver import Image, MCPServer
except ImportError:
    try:
        # MCP Python SDK v1.x fallback
        from mcp.server.fastmcp import FastMCP as MCPServer
        from mcp.server.fastmcp import Image
    except ImportError as exc:
        missing = getattr(exc, "name", str(exc))
        print(
            f"[ERROR] Missing required MCP SDK dependency: {missing}\n"
            'Install it with:\n'
            '  pip install "mcp[cli]" uvicorn starlette mss pillow pynput pytesseract\n',
            file=sys.stderr,
        )
        sys.exit(1)

try:
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:
    TransportSecuritySettings = None  # type: ignore[assignment]

import desktop_control  # noqa: E402  (screen, zoom, mouse and keyboard tools)
import mcp_gateway  # noqa: E402  (bridge to other MCP servers)

TRY_CLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
PAGE_HEADERS = {
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}
MAX_OAUTH_BODY = 64 * 1024  # the OAuth endpoints are reachable without a token
MIN_SECRET_LENGTH = 16
ACCESS_TOKEN_TTL = 3600  # 1 hour
AUTH_CODE_TTL = 300      # 5 minutes


def same_secret(a: str, b: str) -> bool:
    """Constant-time comparison that also accepts non-ASCII input."""
    return secrets.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


def clean_log(text: str) -> str:
    """Strip control characters so requests cannot forge or hide terminal output."""
    return "".join(c if c.isprintable() else "?" for c in text)[:200]


def is_valid_redirect_uri(uri: str, allowed_redirect_uris: set[str]) -> bool:
    """Validate redirect_uri against optional allowlist and basic scheme safety."""
    if not uri:
        return False
    if allowed_redirect_uris:
        return uri in allowed_redirect_uris
    parsed = urlparse(uri)
    if parsed.scheme == "https" and bool(parsed.netloc):
        return True
    if parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        return True
    return False


def append_query_params(url: str, params: dict[str, str]) -> str:
    """Append query parameters to a URL preserving existing query params."""
    parsed = urlparse(url)
    existing = parse_qs(parsed.query, keep_blank_values=True)
    for k, v in params.items():
        existing[k] = [v]
    new_query = urlencode(existing, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def render_approval_page(
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    error_message: str = "",
) -> str:
    """Minimal HTML consent page requiring the terminal Approval Token."""
    err_html = (
        f'<div class="err">{html.escape(error_message)}</div>' if error_message else ""
    )
    redirect_host = urlparse(redirect_uri).netloc or redirect_uri
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Authorize ChatHands</title>
  <style>
    body {{
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      background: #0f1115;
      color: #f3f4f6;
      font-family: system-ui, -apple-system, sans-serif;
      padding: 16px;
    }}
    .card {{
      width: 100%;
      max-width: 420px;
      background: #171a21;
      border: 1px solid #2a2f3a;
      border-radius: 14px;
      padding: 24px;
      box-sizing: border-box;
    }}
    h1 {{ font-size: 1.2rem; margin: 0 0 8px; }}
    p {{ font-size: 0.9rem; color: #a1a8b5; line-height: 1.5; margin: 0 0 16px; }}
    .meta {{
      font-size: 0.82rem;
      background: #0f1115;
      border: 1px solid #2a2f3a;
      border-radius: 8px;
      padding: 10px 12px;
      margin-bottom: 16px;
      word-break: break-all;
      color: #c8ced8;
    }}
    label {{ display: block; font-size: 0.85rem; margin-bottom: 6px; color: #d1d5db; }}
    input[type="password"] {{
      width: 100%;
      box-sizing: border-box;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid #374151;
      background: #0f1115;
      color: #fff;
      font-size: 0.95rem;
      margin-bottom: 14px;
    }}
    button {{
      width: 100%;
      padding: 11px;
      border: none;
      border-radius: 8px;
      background: #3b82f6;
      color: #fff;
      font-size: 0.95rem;
      font-weight: 600;
      cursor: pointer;
    }}
    button:hover {{ background: #2563eb; }}
    .err {{
      background: #3b171b;
      border: 1px solid #7f1d1d;
      color: #fecaca;
      font-size: 0.85rem;
      padding: 10px 12px;
      border-radius: 8px;
      margin-bottom: 14px;
    }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Authorize MCP Access</h1>
    <p>An agent is requesting full access to your local MCP server (shell commands, files, screen viewing, mouse and keyboard control).</p>
    <div class="meta">
      <div><strong>Client ID:</strong> {html.escape(client_id)}</div>
      <div><strong>Redirect to:</strong> {html.escape(redirect_host)}</div>
    </div>
    {err_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
      <input type="hidden" name="state" value="{html.escape(state)}" />
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}" />
      <label for="approval_token">Enter the Approval Token shown in your terminal</label>
      <input id="approval_token" name="approval_token" type="password" autocomplete="off" required autofocus />
      <button type="submit">Approve &amp; Connect</button>
    </form>
  </div>
</body>
</html>"""


class OAuthAndBearerMiddleware:
    """ASGI middleware providing OAuth 2.0 (Auth Code + PKCE) + Bearer token auth."""

    def __init__(
        self,
        app: ASGIApp,
        base_url: str,
        endpoint_path: str,
        approval_token: str,
        client_id: str,
        client_secret: str,
        allowed_redirect_uris: Optional[set[str]] = None,
    ) -> None:
        self.app = app
        self.base_url = base_url.rstrip("/")
        self.endpoint_path = endpoint_path
        self.approval_token = approval_token
        self.client_id = client_id
        self.client_secret = client_secret
        self.allowed_redirect_uris = allowed_redirect_uris or set()

        self._lock = threading.Lock()
        self._auth_codes: dict[str, dict] = {}
        self._access_tokens: dict[str, float] = {}   # token -> expires_at
        self._refresh_tokens: dict[str, float] = {}  # token -> expires_at

    def _effective_base_url(self, scope: Scope) -> str:
        """Use configured base_url, or infer from Host header when running locally."""
        if self.base_url:
            return self.base_url
        headers = dict(scope.get("headers", []))
        host = headers.get(b"host", b"127.0.0.1").decode("utf-8", errors="ignore")
        scheme = headers.get(b"x-forwarded-proto", b"").decode("utf-8", errors="ignore") or scope.get("scheme", "http")
        return f"{scheme}://{host}"

    async def _read_body(self, receive: Receive) -> Optional[bytes]:
        """Return the request body, or None if it is larger than MAX_OAUTH_BODY."""
        size = 0
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunks.append(message.get("body", b""))
            size += len(chunks[-1])
            if size > MAX_OAUTH_BODY:
                return None
            if not message.get("more_body", False):
                break
        return b"".join(chunks)

    def _protected_resource_metadata(self, issuer: str) -> dict:
        return {
            "resource": f"{issuer}{self.endpoint_path}",
            "authorization_servers": [issuer],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp"],
        }

    def _auth_server_metadata(self, issuer: str) -> dict:
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/oauth/authorize",
            "token_endpoint": f"{issuer}/oauth/token",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["mcp"],
        }

    def _is_valid_bearer(self, provided: str) -> bool:
        if not provided:
            return False
        if same_secret(provided, self.approval_token):
            return True
        now = time.time()
        with self._lock:
            # Prune expired tokens lazily
            expired = [t for t, exp in self._access_tokens.items() if exp < now]
            for t in expired:
                self._access_tokens.pop(t, None)
            for t, exp in self._access_tokens.items():
                if exp >= now and same_secret(provided, t):
                    return True
        return False

    def _verify_client(self, headers: dict[bytes, bytes], form: dict[str, str]) -> bool:
        cid = form.get("client_id", "")
        csec = form.get("client_secret", "")

        auth_header = headers.get(b"authorization", b"").decode("utf-8", errors="ignore")
        if auth_header.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
                if ":" in decoded:
                    cid, csec = decoded.split(":", 1)
            except Exception:
                return False

        return (
            bool(cid)
            and bool(csec)
            and same_secret(cid, self.client_id)
            and same_secret(csec, self.client_secret)
        )

    def _verify_pkce(self, code_verifier: str, challenge: str, method: str) -> bool:
        if not challenge:
            return True
        if not code_verifier:
            return False
        if method.upper() != "S256":
            return False
        digest = hashlib.sha256(code_verifier.encode("utf-8")).digest()
        computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return same_secret(computed, challenge)

    def _issue_tokens(self) -> dict:
        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._access_tokens[access_token] = now + ACCESS_TOKEN_TTL
            self._refresh_tokens[refresh_token] = now + (ACCESS_TOKEN_TTL * 24 * 7)
        return {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_TTL,
            "refresh_token": refresh_token,
            "scope": "mcp",
        }

    async def _handle_authorize(
        self, scope: Scope, receive: Receive, send: Send, method: str
    ) -> None:
        if method == "GET":
            qs = parse_qs(scope.get("query_string", b"").decode("utf-8", errors="ignore"))
            response_type = (qs.get("response_type", [""])[0]).strip()
            client_id = (qs.get("client_id", [""])[0]).strip()
            redirect_uri = (qs.get("redirect_uri", [""])[0]).strip()
            state = qs.get("state", [""])[0]
            code_challenge = (qs.get("code_challenge", [""])[0]).strip()
            code_challenge_method = (qs.get("code_challenge_method", ["plain"])[0]).strip()

            if response_type != "code":
                resp = JSONResponse({"error": "unsupported_response_type"}, status_code=400)
                await resp(scope, receive, send)
                return
            if not same_secret(client_id, self.client_id):
                resp = JSONResponse({"error": "invalid_client"}, status_code=400)
                await resp(scope, receive, send)
                return
            if code_challenge and code_challenge_method.upper() != "S256":
                resp = JSONResponse({"error": "invalid_request",
                                     "error_description": "Only S256 PKCE is supported"}, status_code=400)
                await resp(scope, receive, send)
                return
            if not is_valid_redirect_uri(redirect_uri, self.allowed_redirect_uris):
                print(f"[OAUTH] Rejected redirect_uri: {clean_log(redirect_uri)}", flush=True)
                resp = JSONResponse({"error": "invalid_redirect_uri"}, status_code=400)
                await resp(scope, receive, send)
                return

            print(f"[OAUTH] Showing consent page for client={client_id}, redirect={clean_log(redirect_uri)}", flush=True)
            page = render_approval_page(
                client_id, redirect_uri, state, code_challenge, code_challenge_method
            )
            resp = HTMLResponse(page, headers=PAGE_HEADERS)
            await resp(scope, receive, send)
            return

        if method == "POST":
            body = await self._read_body(receive)
            if body is None:
                await JSONResponse({"error": "request_too_large"}, status_code=413)(scope, receive, send)
                return
            parsed = parse_qs(body.decode("utf-8", errors="ignore"), keep_blank_values=True)
            form = {k: v[0] for k, v in parsed.items()}

            client_id = form.get("client_id", "").strip()
            redirect_uri = form.get("redirect_uri", "").strip()
            state = form.get("state", "")
            code_challenge = form.get("code_challenge", "").strip()
            code_challenge_method = form.get("code_challenge_method", "plain").strip()
            entered = form.get("approval_token", "").strip()

            if not same_secret(client_id, self.client_id) or not is_valid_redirect_uri(
                redirect_uri, self.allowed_redirect_uris
            ):
                resp = JSONResponse({"error": "invalid_request"}, status_code=400)
                await resp(scope, receive, send)
                return

            if not entered or not same_secret(entered, self.approval_token):
                print("[OAUTH] Denied approval attempt (invalid Approval Token)", flush=True)
                page = render_approval_page(
                    client_id,
                    redirect_uri,
                    state,
                    code_challenge,
                    code_challenge_method,
                    error_message="Invalid Approval Token. Check your terminal and try again.",
                )
                resp = HTMLResponse(page, status_code=403, headers=PAGE_HEADERS)
                await resp(scope, receive, send)
                return

            code = secrets.token_urlsafe(32)
            with self._lock:
                self._auth_codes[code] = {
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "code_challenge": code_challenge,
                    "code_challenge_method": code_challenge_method,
                    "expires_at": time.time() + AUTH_CODE_TTL,
                }

            params = {"code": code}
            if state:
                params["state"] = state
            target = append_query_params(redirect_uri, params)
            print(f"[OAUTH] Approved! Redirecting back to {clean_log(urlparse(redirect_uri).netloc)}", flush=True)
            resp = RedirectResponse(url=target, status_code=302)
            await resp(scope, receive, send)
            return

        resp = JSONResponse({"error": "method_not_allowed"}, status_code=405)
        await resp(scope, receive, send)

    async def _handle_token(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = dict(scope.get("headers", []))
        body = await self._read_body(receive)
        if body is None:
            await JSONResponse({"error": "request_too_large"}, status_code=413)(scope, receive, send)
            return
        content_type = headers.get(b"content-type", b"").decode("utf-8", errors="ignore").lower()

        if "application/json" in content_type:
            try:
                raw_json = json.loads(body.decode("utf-8", errors="ignore"))
                form = {str(k): str(v) for k, v in raw_json.items()}
            except Exception:
                resp = JSONResponse({"error": "invalid_request"}, status_code=400)
                await resp(scope, receive, send)
                return
        else:
            parsed = parse_qs(body.decode("utf-8", errors="ignore"), keep_blank_values=True)
            form = {k: v[0] for k, v in parsed.items()}

        if not self._verify_client(headers, form):
            print("[OAUTH] Token request rejected (invalid client credentials)", flush=True)
            resp = JSONResponse({"error": "invalid_client"}, status_code=401)
            await resp(scope, receive, send)
            return

        grant_type = form.get("grant_type", "")

        if grant_type == "authorization_code":
            code = form.get("code", "")
            redirect_uri = form.get("redirect_uri", "")
            code_verifier = form.get("code_verifier", "")

            with self._lock:
                record = self._auth_codes.pop(code, None)

            if not record or record["expires_at"] < time.time():
                resp = JSONResponse({"error": "invalid_grant", "error_description": "Invalid or expired code"}, status_code=400)
                await resp(scope, receive, send)
                return

            if redirect_uri and record["redirect_uri"] != redirect_uri:
                resp = JSONResponse({"error": "invalid_grant", "error_description": "redirect_uri mismatch"}, status_code=400)
                await resp(scope, receive, send)
                return

            if not self._verify_pkce(
                code_verifier, record["code_challenge"], record["code_challenge_method"]
            ):
                resp = JSONResponse({"error": "invalid_grant", "error_description": "PKCE verification failed"}, status_code=400)
                await resp(scope, receive, send)
                return

            print("[OAUTH] Issued access_token via authorization_code", flush=True)
            resp = JSONResponse(self._issue_tokens())
            await resp(scope, receive, send)
            return

        if grant_type == "refresh_token":
            refresh_token = form.get("refresh_token", "")
            now = time.time()
            with self._lock:
                exp = self._refresh_tokens.pop(refresh_token, None)
            if not exp or exp < now:
                resp = JSONResponse({"error": "invalid_grant", "error_description": "Invalid or expired refresh_token"}, status_code=400)
                await resp(scope, receive, send)
                return

            print("[OAUTH] Refreshed access_token via refresh_token", flush=True)
            resp = JSONResponse(self._issue_tokens())
            await resp(scope, receive, send)
            return

        resp = JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
        await resp(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "")
        issuer = self._effective_base_url(scope)

        # Public health endpoint
        if path == "/health":
            resp = JSONResponse({"status": "ok"})
            await resp(scope, receive, send)
            return

        # RFC 9728 OAuth Protected Resource Metadata
        if path == "/.well-known/oauth-protected-resource" or path.startswith(
            "/.well-known/oauth-protected-resource/"
        ):
            resp = JSONResponse(self._protected_resource_metadata(issuer))
            await resp(scope, receive, send)
            return

        # RFC 8414 OAuth Authorization Server Metadata
        if path in {
            "/.well-known/oauth-authorization-server",
            "/.well-known/openid-configuration",
        }:
            resp = JSONResponse(self._auth_server_metadata(issuer))
            await resp(scope, receive, send)
            return

        # OAuth 2.0 endpoints
        if path == "/oauth/authorize":
            await self._handle_authorize(scope, receive, send, method)
            return

        if path == "/oauth/token" and method == "POST":
            await self._handle_token(scope, receive, send)
            return

        # Protected MCP endpoints
        headers = dict(scope.get("headers", []))
        auth_header = headers.get(b"authorization", b"").decode("utf-8", errors="ignore")
        provided = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""

        if not self._is_valid_bearer(provided):
            reason = "missing Bearer header" if not provided else "invalid or expired token"
            print(f"[AUTH] Rejected {clean_log(method)} {clean_log(path)} ({reason})", flush=True)
            resp = JSONResponse(
                {"error": "Unauthorized. Authenticate via OAuth 2.0 or Authorization: Bearer <token>."},
                status_code=401,
                headers={
                    "WWW-Authenticate": (
                        f'Bearer resource_metadata="{issuer}/.well-known/oauth-protected-resource"'
                    )
                },
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


def resolve_safe_path(raw_path: str, root_dir: Optional[Path]) -> Path:
    """Resolve a path and optionally enforce it stays within root_dir."""
    target = Path(raw_path).expanduser()
    if root_dir is not None and not target.is_absolute():
        target = root_dir / target
    target = target.resolve()
    if root_dir is not None:
        root_resolved = root_dir.resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError as exc:
            raise PermissionError(
                f"Access denied: '{target}' is outside the allowed root '{root_resolved}'."
            ) from exc
    return target


def build_transport_security(public_url: Optional[str]):
    """Build TransportSecuritySettings allowing localhost and the Cloudflare tunnel host."""
    if TransportSecuritySettings is None:
        return None

    allowed_hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"]
    if public_url:
        host = urlparse(public_url).hostname
        if host:
            allowed_hosts.extend([host, f"{host}:*"])
            return TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=allowed_hosts,
            )

    return TransportSecuritySettings(enable_dns_rebinding_protection=False)


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a shell command together with everything it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def bind_port(host: str, port: int) -> socket.socket:
    """Own the port before any tunnel exists. If another program has it, the tunnel
    would otherwise publish that program without authentication."""
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    return sock


def build_mcp_server(
    root_dir: Optional[Path], transport_security=None, allow_control: bool = True
) -> MCPServer:
    """Create and register tools on the MCP server."""
    init_kwargs: dict = {}
    if transport_security is not None:
        try:
            if "transport_security" in inspect.signature(MCPServer.__init__).parameters:
                init_kwargs["transport_security"] = transport_security
        except (ValueError, TypeError):
            pass

    mcp = MCPServer("ChatHands", **init_kwargs)

    def control_tool(fn):
        """Register a tool that can change the computer; skipped in view-only."""
        return mcp.tool()(fn) if allow_control else fn

    def check_stop() -> None:
        if desktop_control.failsafe_engaged():
            raise desktop_control.ToolError(desktop_control.FAILSAFE_MESSAGE)

    @mcp.tool()
    def get_system_info() -> dict:
        """Return basic information about the host device and server configuration."""
        return {
            "os": platform.system(),
            "os_release": platform.release(),
            "architecture": platform.machine(),
            "hostname": platform.node(),
            "python_version": platform.python_version(),
            "home_dir": str(Path.home()),
            "cwd": str(Path.cwd()),
            "allowed_root": str(root_dir.resolve()) if root_dir else "unrestricted",
            "view_only": not allow_control,
        }

    @control_tool
    def run_command(command: str, cwd: Optional[str] = None, timeout: int = 30) -> dict:
        """
        Execute a shell command on the host machine and return stdout, stderr, and exit code.
        """
        check_stop()
        work_dir = resolve_safe_path(cwd, root_dir) if cwd else (root_dir or Path.cwd())
        if not work_dir.is_dir():
            raise NotADirectoryError(f"Working directory does not exist: {work_dir}")

        clamped_timeout = max(1, min(timeout, 300))
        # Capture into temp files, not pipes: a program the command launches
        # (e.g. a GUI app) inherits the pipes and would keep this call waiting.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                command, shell=True, cwd=str(work_dir),
                stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                start_new_session=os.name != "nt",
            )
            timed_out = stopped = False
            deadline = time.monotonic() + clamped_timeout
            while proc.poll() is None:
                timed_out = time.monotonic() >= deadline
                stopped = desktop_control.failsafe_engaged()
                if timed_out or stopped:
                    kill_tree(proc)
                    proc.wait()
                    break
                try:
                    proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
            if stopped:
                raise desktop_control.ToolError(desktop_control.FAILSAFE_MESSAGE)

            def tail(fh, limit: int) -> str:
                fh.seek(max(0, fh.seek(0, os.SEEK_END) - limit))
                data = fh.read().decode(locale.getpreferredencoding(False), errors="replace")
                return data.replace("\r\n", "\n")

            stderr = tail(err, 20000)
            if timed_out:
                stderr += f"\nCommand timed out after {clamped_timeout}s."
            return {
                "exit_code": -1 if timed_out else proc.returncode,
                "stdout": tail(out, 50000),
                "stderr": stderr,
                "cwd": str(work_dir),
            }

    @mcp.tool()
    def list_directory(path: str = ".") -> list[dict]:
        """List files and folders inside the given directory path."""
        base = resolve_safe_path(path, root_dir)
        if not base.exists():
            raise FileNotFoundError(f"Path does not exist: {base}")
        if not base.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {base}")

        entries: list[dict] = []
        for item in sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            try:
                stat = item.stat()
                entries.append(
                    {
                        "name": item.name,
                        "path": str(item),
                        "type": "dir" if item.is_dir() else "file",
                        "size_bytes": None if item.is_dir() else stat.st_size,
                    }
                )
            except OSError as exc:
                entries.append({"name": item.name, "path": str(item), "error": str(exc)})
        return entries

    @mcp.tool()
    def read_file(path: str, max_bytes: int = 100_000) -> str:
        """Read a UTF-8 text file up to max_bytes."""
        target = resolve_safe_path(path, root_dir)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {target}")
        limit = max(1, min(max_bytes, 2_000_000))
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            data = fh.read(limit + 1)
        if len(data) > limit:
            return data[:limit] + f"\n\n[Truncated at {limit} characters]"
        return data

    @control_tool
    def write_file(path: str, content: str, append: bool = False) -> str:
        """Write or append UTF-8 text content to a file (creates parent directories)."""
        check_stop()
        target = resolve_safe_path(path, root_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with target.open(mode, encoding="utf-8") as fh:
            fh.write(content)
        return f"Successfully wrote {len(content)} characters to {target}"

    desktop_control.register(mcp, Image, allow_control=allow_control)

    return mcp


def build_asgi_app(mcp: MCPServer, transport: str, transport_security=None) -> tuple[ASGIApp, str]:
    """Create the Starlette/ASGI app with transport security configured for tunnel hosts."""
    if transport == "sse":
        method = mcp.sse_app
        endpoint_path = "/sse"
    else:
        method = mcp.streamable_http_app
        endpoint_path = "/mcp"

    kwargs: dict = {}
    try:
        params = inspect.signature(method).parameters
        if transport_security is not None and "transport_security" in params:
            kwargs["transport_security"] = transport_security
        if transport == "streamable-http" and "stateless_http" in params:
            kwargs["stateless_http"] = True
    except (ValueError, TypeError):
        pass

    return method(**kwargs), endpoint_path


def start_cloudflared(port: int, host: str = "127.0.0.1") -> tuple[subprocess.Popen, Optional[str]]:
    """Start a Cloudflare Quick Tunnel pointing at localhost:<port>."""
    if shutil.which("cloudflared") is None:
        print(
            "[ERROR] `cloudflared` was not found in PATH.\n"
            "Install it first:\n"
            "  Windows: winget install --id Cloudflare.cloudflared\n"
            "  macOS:   brew install cloudflared\n"
            "  Linux:   https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/\n"
            "Or run locally with --no-tunnel.\n",
            file=sys.stderr,
        )
        sys.exit(1)

    cmd = ["cloudflared", "tunnel", "--url", f"http://{host}:{port}", "--no-autoupdate"]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    public_url_holder: dict[str, Optional[str]] = {"url": None}
    found_event = threading.Event()

    def _watch_stream(stream) -> None:
        for line in stream:
            match = TRY_CLOUDFLARE_RE.search(line)
            if match and not public_url_holder["url"]:
                public_url_holder["url"] = match.group(0)
                found_event.set()

    for s in (proc.stdout, proc.stderr):
        if s is not None:
            threading.Thread(target=_watch_stream, args=(s,), daemon=True).start()

    found_event.wait(timeout=20)
    return proc, public_url_holder["url"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a secured local MCP server (OAuth 2.0 + Bearer) via Cloudflare Quick Tunnel."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Local bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Local port (default: 8765)")
    parser.add_argument(
        "--transport",
        choices=["sse", "streamable-http"],
        default="streamable-http",
        help="MCP HTTP transport (default: streamable-http)",
    )
    parser.add_argument(
        "--root",
        default=os.environ.get("MCP_ROOT_DIR", str(Path.home())),
        help="Restrict file tools to this directory (pass 'none' for unrestricted access).",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("MCP_AUTH_TOKEN", ""),
        help="Approval / Bearer token (auto-generated if omitted).",
    )
    parser.add_argument(
        "--client-id",
        default=os.environ.get("MCP_CLIENT_ID", ""),
        help="OAuth Client ID (auto-generated if omitted).",
    )
    parser.add_argument(
        "--client-secret",
        default=os.environ.get("MCP_CLIENT_SECRET", ""),
        help="OAuth Client Secret (auto-generated if omitted).",
    )
    parser.add_argument(
        "--redirect-uri",
        action="append",
        default=[],
        help="Optional exact OAuth redirect URI allowlist (can be passed multiple times).",
    )
    parser.add_argument(
        "--no-tunnel",
        action="store_true",
        help="Run locally without launching cloudflared.",
    )
    parser.add_argument(
        "--view-only",
        action="store_true",
        help="Read-only: no mouse, keyboard, shell, file writing or gateway.",
    )
    parser.add_argument(
        "--mcp-config",
        default="",
        help="JSON file of other MCP servers to expose through this one (see mcp_servers.example.json).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    approval_token = args.token.strip() or secrets.token_urlsafe(24)
    client_id = args.client_id.strip() or f"mcp-{secrets.token_hex(8)}"
    client_secret = args.client_secret.strip() or secrets.token_urlsafe(32)
    root_dir: Optional[Path] = None if args.root.lower() == "none" else Path(args.root).expanduser()
    allowed_redirect_uris = {u.strip() for u in args.redirect_uri if u.strip()}

    for label, value in (("--token", approval_token), ("--client-secret", client_secret)):
        if len(value) < MIN_SECRET_LENGTH:
            print(f"[ERROR] {label} must be at least {MIN_SECRET_LENGTH} characters.", file=sys.stderr)
            sys.exit(1)
    # Commands run by the AI must not inherit the server's own secrets.
    for variable in ("MCP_AUTH_TOKEN", "MCP_CLIENT_ID", "MCP_CLIENT_SECRET"):
        os.environ.pop(variable, None)

    cf_proc: Optional[subprocess.Popen] = None
    gateway = None
    # A gateway tool can do anything, so view-only never connects one.
    if args.mcp_config and not args.view_only:
        try:
            gateway = mcp_gateway.Gateway(args.mcp_config)
        except (OSError, ValueError) as exc:
            print(f"[ERROR] --mcp-config: {exc}", file=sys.stderr)
            sys.exit(1)

    def _cleanup(*_args, code: int = 0) -> None:
        if gateway is not None:
            gateway.close()
        if cf_proc is not None and cf_proc.poll() is None:
            print("\n[INFO] Shutting down Cloudflare tunnel...")
            cf_proc.terminate()
            try:
                cf_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cf_proc.kill()
        sys.exit(code)

    signal.signal(signal.SIGINT, _cleanup)
    signal.signal(signal.SIGTERM, _cleanup)

    try:
        listener = bind_port(args.host, args.port)
    except OSError as exc:
        print(f"[ERROR] Cannot use port {args.port}: {exc}. "
              "Another program may be using it; try --port.", file=sys.stderr)
        _cleanup(code=1)

    public_url: Optional[str] = None
    if not args.no_tunnel:
        print("[INFO] Opening Cloudflare Quick Tunnel...")
        target = {"0.0.0.0": "127.0.0.1", "::": "[::1]", "::1": "[::1]"}.get(args.host, args.host)
        cf_proc, public_url = start_cloudflared(args.port, target)
        if not public_url:
            print("[ERROR] No tunnel URL received from cloudflared. Stopping.", file=sys.stderr)
            _cleanup(code=1)

    base_url = (public_url or f"http://{args.host}:{args.port}").rstrip("/")
    transport_security = build_transport_security(public_url)
    mcp = build_mcp_server(
        root_dir, transport_security=transport_security, allow_control=not args.view_only
    )
    if gateway is not None:
        mcp_gateway.register(mcp, gateway)
    asgi_app, endpoint_path = build_asgi_app(
        mcp, args.transport, transport_security=transport_security
    )
    protected_app = OAuthAndBearerMiddleware(
        asgi_app,
        base_url=public_url or "",
        endpoint_path=endpoint_path,
        approval_token=approval_token,
        client_id=client_id,
        client_secret=client_secret,
        allowed_redirect_uris=allowed_redirect_uris,
    )

    server = uvicorn.Server(uvicorn.Config(protected_app, host=args.host, port=args.port, log_level="info"))
    server_thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    server_thread.start()
    while not server.started and server_thread.is_alive():
        time.sleep(0.05)
    if not server.started:
        print("[ERROR] The web server could not start.", file=sys.stderr)
        _cleanup(code=1)

    full_url = f"{base_url}{endpoint_path}"

    print("\n" + "=" * 72)
    print("  MCP SERVER IS RUNNING (OAUTH 2.0 + BEARER TOKEN PROTECTED)")
    print("=" * 72)
    print(f"  Transport       : {args.transport}")
    print(f"  Local URL       : http://{args.host}:{args.port}{endpoint_path}")
    print(f"  Public URL      : {full_url}" if public_url else "  Public URL      : (tunnel disabled / not detected)")
    print(f"  Allowed Root    : {root_dir.resolve() if root_dir else 'UNRESTRICTED'}")
    print("-" * 72)
    print("  For Gemini (OAuth 2.0):")
    print(f"    ID client (Client ID)          : {client_id}")
    print(f"    Code secret (Client Secret)    : {client_secret}")
    print(f"    Approval Token (consent page)  : {approval_token}")
    print("-" * 72)
    print("  For API-key MCP clients (direct Bearer header):")
    print(f"    Authorization: Bearer {approval_token}")
    print("  Incoming HTTP requests & OAuth events will appear below.")
    print("  Press Ctrl+C to stop both the server and tunnel.")
    if gateway is not None:
        print(f"  Gateway         : {', '.join(gateway.servers) or 'all servers are off'}")
    if not args.view_only:
        print("  EMERGENCY STOP: push the mouse into the top-left screen corner.")
    print("=" * 72 + "\n")

    exit_code = 0
    try:
        while True:
            time.sleep(1)
            if not server_thread.is_alive():
                print("[ERROR] The web server stopped unexpectedly.", file=sys.stderr)
                exit_code = 1
                break
            if cf_proc is not None and cf_proc.poll() is not None:
                print("[ERROR] cloudflared exited unexpectedly.", file=sys.stderr)
                exit_code = 1
                break
    except KeyboardInterrupt:
        pass
    finally:
        _cleanup(code=exit_code)


if __name__ == "__main__":
    main()