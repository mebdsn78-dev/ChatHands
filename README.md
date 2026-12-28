# ChatHands

Let your normal Claude or Gemini chat control your PC. Free, no API keys, no Claude Code subscription.

*(formerly MCP Computer Use)*

A small Python MCP server running on your machine that gives an AI chat access to your screen, mouse, keyboard, files and shell through a Cloudflare quick tunnel. Secured with OAuth 2.0 (PKCE) and a bearer token printed in the terminal.

Anyone who gets your approval token can run commands on your PC. Keep it private and stop the server when you're done.

## Demo

![ChatHands demo: Claude makes a ball in Blender and draws a sun in Paint](docs/demo.gif)

## Why I built this

Most computer-use setups expect paid API credits or heavy coding agents. Regular Claude chat and Gemini custom MCP connectors (18+ accounts) both support remote MCP servers, so I hooked one up directly to localhost.

- Works with Claude web/chat (no Claude Code required)
- Works with Gemini custom MCP connectors
- MIT licensed, free

The only limits are whatever message caps your platform already has.

## Features

- Screen and zoom: `take_screenshot` (with optional `grid`), `zoom_screen` (default `3.0x`). Tracks the last 6 views via `view_id` and maps image pixels back to real screen coordinates even with zoom or display scaling.
- Non-vision fallbacks: `read_screen_text` using Tesseract OCR (`ara+eng` by default for Arabic and English), plus `screen_as_text_art` and `get_screenshot_data` when images aren't usable.
- Mouse and keyboard: `mouse_move`, `mouse_click`, `mouse_drag`, `mouse_scroll`, `keyboard_type` (with an X11 keycode workaround for Arabic/non-ASCII), `keyboard_press`.
- Files and shell: `get_system_info`, `list_directory`, `read_file`, `write_file`, `run_command` (30s default timeout).
- Remote access: built-in OAuth 2.0 (PKCE), Bearer token auth, and automatic Cloudflare Quick Tunnel.
- Supports both MCP SDK v2 (`MCPServer`) and v1 (`FastMCP`).

## Setup

Requirements: Python 3.10+ and [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/).

```bash
git clone https://github.com/mebdsn78-dev/ChatHands.git
cd ChatHands

python -m venv .venv
# Windows:        .\.venv\Scripts\activate
# macOS / Linux:  source .venv/bin/activate

pip install -r requirements.txt
python mcp_tunnel_server.py
```

Add a custom MCP connector in your chat app, paste the Public URL, Client ID and Client Secret from the terminal, and enter the Approval Token when the approval page opens.

The URL and credentials rotate on every restart unless you set `MCP_AUTH_TOKEN`, `MCP_CLIENT_ID`, and `MCP_CLIENT_SECRET` (token and secret must be at least 16 characters).

For OCR, install [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) and add the `ara` language data if you need Arabic text.

### Step by step (Claude on Windows)

On macOS / Linux, run `bash start.sh` in step 1. The other steps are the same.

<p><img src="docs/setup/step1_startbat.png" alt="Step 1: Double-click start.bat" width="600"></p>

<p><img src="docs/setup/step2_start.png" alt="Step 2: Type start and press Enter" width="600"></p>

<p><img src="docs/setup/step3_values.png" alt="Step 3: Connection values in the terminal" width="600"></p>

<p><img src="docs/setup/step4_plugins.png" alt="Step 4: Open Plugins in Claude" width="600"></p>

<p><img src="docs/setup/step5_add.png" alt="Step 5: Click Add" width="600"></p>

<p><img src="docs/setup/step6_custom.png" alt="Step 6: Choose Add custom connector" width="600"></p>

<p><img src="docs/setup/step7_url.png" alt="Step 7: Paste the Public URL" width="600"></p>

<p><img src="docs/setup/step8_oauth.png" alt="Step 8: Paste Client ID and Client Secret" width="600"></p>

<p><img src="docs/setup/step9_approve.png" alt="Step 9: Paste the Approval Token" width="600"></p>

## SKILL.md

Attach [`SKILL.md`](SKILL.md) to help the model avoid wasted screenshots and check its clicks:
- Claude: put `SKILL.md` in a folder, zip it, and upload it as a skill (requires code execution enabled).
- Gemini and others: paste it into custom instructions or attach it at the start of the chat.

## Connecting other MCP apps (Roblox Studio, Blender, etc.)

You can proxy other local MCP servers through the same tunnel URL:

1. Turn on the app's MCP server:
   - Roblox Studio: enable the [built-in MCP server](https://create.roblox.com/docs/studio/mcp) (`Assistant > ... > Manage MCP Servers`).
   - Blender: install [MCP for Blender](https://github.com/ahujasid/mcp-for-blender) (needs `uv`), enable the add-on and click *Start MCP Server*.
2. Start the terminal wrapper (`start.bat` on Windows, `bash start.sh` on macOS/Linux, or `python chathands.py`).
3. Turn the app on and ask your chat: "list the MCP servers, then create a part in Roblox Studio".

```text
chathands (stopped)> start
chathands (running)> copy token
chathands (running)> only blender
chathands (running)> on roblox
chathands (running)> off blender
chathands (running)> quit
```

Run `help` for all commands. Secrets stay hidden unless you run `connect show`. Toggling apps takes effect while the server is running without reconnecting. Settings live in `mcp_servers.json` (gitignored; see `mcp_servers.example.json`).

Turning an app off is only for convenience, not a security boundary: in normal mode the AI can still edit `mcp_servers.json` via shell/file tools. Only add MCP servers you trust, since they run with your permissions.

The chat sees three gateway tools: `mcp_servers`, `mcp_tools`, `mcp_call`.

## Flags

| Flag | Description |
|---|---|
| `--view-only` | Read-only mode: disables mouse, keyboard, `run_command`, `write_file`, and gateway |
| `--no-tunnel` | Local only on `127.0.0.1:8765`, without `cloudflared` |
| `--transport sse` | Use SSE instead of streamable HTTP |
| `--mcp-config <file>` | Expose other local MCP servers through this server |
| `--root <path>` | Restrict file tools to this directory (does **not** restrict shell commands) |

## Safety

- The AI gets the same access to your PC as you do. `--root` does not sandbox `run_command`; use `--view-only` to disable shell access.
- Kill switch: move your mouse into the top-left corner of the primary monitor to block mouse, keyboard, `run_command` (kills running commands too), `write_file`, and new `mcp_call` requests. It does not block reading or work already running inside another app (type `stop` for that), and it shouldn't be relied on under Wayland or headless setups where pointer position isn't available.
- Web pages and files can contain prompt injections, so keep an eye on risky actions before approving them.
- Keep your Approval Token private and only approve consent pages you opened yourself. Use `--redirect-uri` to pin the callback URL.
- If you find a security issue, report it privately instead of opening a public issue.

## Tested platforms

- Tested: Linux (X11), Windows 10
- Untested: Windows 11, macOS, Linux (Wayland); see `wayland_check.py` if you want to test Wayland

## TODO

- Option to disable only `run_command` while keeping mouse/keyboard
- Ready-to-copy connector setup guides

## License

MIT, Copyright (c) 2026 mebdsn78-dev. See [LICENSE](LICENSE).
