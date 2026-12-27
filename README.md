# ChatHands

**Give your chat app eyes, hands, and any MCP server. Free.**

*Formerly MCP Computer Use.*

**English**

Turn your regular **Claude** or **Gemini** chat into a full desktop-controlling AI agent, **for free**, with no paid API keys, no Claude Code subscription, and no heavy IDE setup.

A lightweight, self-hosted Python MCP server that lets any MCP-compatible AI see your screen, zoom into details, read on-screen text (Arabic & English), control your mouse and keyboard, manage files, and run terminal commands. It is secured with **OAuth 2.0 (PKCE)** and exposed instantly via a **Cloudflare Quick Tunnel**.

> **Security Warning:** Anyone with your approval token has full control of your computer. Never share it, and stop the server as soon as you finish your session.

---

## Why This Project?

Most computer-use setups require paid developer tiers, API credits, or heavyweight coding agents. With this server, you can connect the **standard chat interface** of platforms that support custom remote MCP connectors directly to your own PC:

- **Tested on Claude** (standard web/chat interface, no Claude Code subscription required)
- **Tested on Gemini** (custom MCP connector on eligible 18+ accounts)
- **100% free & open source** (MIT licensed, 7 Python dependencies)

The main limits you'll hit are each platform's own free-tier message and usage windows.

## Key Features

- **Smart Coordinate Mapping (`view_id`):** Every screenshot or zoom (`zoom_screen`, default `3.0x`) creates a tracked view (up to 6 views, max width `1280px`). The server maps image pixel coordinates back to real screen coordinates, including zoom and display scaling.
- **Vision & Non-Vision Fallbacks:**
  - `take_screenshot` (with optional `grid` overlay for precise clicking)
  - `read_screen_text` via Tesseract OCR (defaults to `ara+eng` for Arabic & English text)
  - `screen_as_text_art` and `get_screenshot_data` for models or situations where images aren't ideal
- **Full Desktop Control:** `mouse_move`, `mouse_click`, `mouse_drag`, `mouse_scroll`, `keyboard_type` (with a non-ASCII helper on X11), and `keyboard_press`.
- **Files & Shell Tools:** `get_system_info`, `list_directory`, `read_file`, `write_file`, and `run_command` (30s default timeout).
- **One-Command Remote Setup:** Built-in **OAuth 2.0 (Authorization Code + PKCE)** and **Bearer Token** auth, plus an automatic **Cloudflare Quick Tunnel**.
- **MCP SDK Compatible:** Works with both MCP SDK v2 (`MCPServer`) and v1 (`FastMCP`).

## Getting Started

**Requirements:** Python 3.10+ and [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/).

```bash
git clone https://github.com/mebdsn78-dev/ChatHands.git
cd ChatHands

python -m venv .venv
# Windows:        .\.venv\Scripts\activate
# macOS / Linux:  source .venv/bin/activate

pip install -r requirements.txt
python mcp_tunnel_server.py
```

### Connect your AI

1. In your AI app, add a custom MCP connector.
2. Paste the **Public URL**, **Client ID** and **Client Secret** printed in the terminal.
3. When the approval page opens in your browser, enter the **Approval Token**.

The URL changes every time you restart the server. Credentials do too, unless you set `MCP_AUTH_TOKEN`, `MCP_CLIENT_ID` and `MCP_CLIENT_SECRET` (token and secret: 16+ characters).

**Optional OCR support:** Install [Tesseract OCR](https://github.com/tesseract-ocr/tesseract), plus the `ara` language data if you want to read Arabic text.

## Agent Skill

[`SKILL.md`](SKILL.md) teaches the AI to work like a real agent: look, act, check, save messages on free plans, and ask before risky actions.

 - **Claude:** put `SKILL.md` inside a folder, zip it, and upload it as a skill (code execution must be enabled).
- **Gemini and others:** paste the contents of `SKILL.md` into custom instructions, or attach it at the start of the chat.

## Control Other Apps (MCP Gateway)

The server can also connect to **other MCP servers** on your computer and expose them through the same URL, so your chat can drive Roblox Studio, Blender and more.

1. Prepare the app:
   - **Roblox Studio:** turn on the [built-in MCP server](https://create.roblox.com/docs/studio/mcp) (Assistant > ... > Manage MCP Servers).
   - **Blender:** install [MCP for Blender](https://github.com/ahujasid/mcp-for-blender) (needs `uv`), enable its add-on and click *Start MCP Server*.
2. Open the terminal app (below) and turn the app on.
3. Ask your chat: "list the MCP servers, then create a part in Roblox Studio".

### Terminal app

Double-click `start.bat` (Windows), or run `bash start.sh` (macOS / Linux). The first run installs the requirements. You can also run `python chathands.py` yourself.

```text
chathands (stopped)> start
chathands (running)> copy token
chathands (running)> only blender
chathands (running)> on roblox
chathands (running)> off blender
chathands (running)> quit
```

`help` lists every command. Secrets stay hidden unless you type `connect show`. Switching apps works while the server is running: same URL, no reconnecting. Turning an app off is a convenience, not a security boundary: in normal mode the shell and file tools can edit `mcp_servers.json`. `quit` stops the server and the tunnel.

Settings are stored in `mcp_servers.json` (created on first run, ignored by git). See `mcp_servers.example.json` for the format.

The chat sees three tools (`mcp_servers`, `mcp_tools`, `mcp_call`). Only add servers you trust: they run on your computer with your permissions, and approving `mcp_call` in your chat app approves every tool behind it.

## Command-Line Options

| Flag | Description |
|---|---|
| `--view-only` | Read-only: no mouse, keyboard, `run_command`, `write_file` or gateway. Screen and files under `--root` can still be read |
| `--no-tunnel` | Runs locally on `127.0.0.1:8765` without a Cloudflare tunnel |
| `--transport sse` | Enables SSE transport for clients that require it |
| `--mcp-config <file>` | Exposes other local MCP servers through this one |
| `--root <path>` | Sets a root path for file operations (does **not** restrict shell commands) |

## Safety

- **This gives an AI the same access to your computer as you have**, including shell commands. `--root` does not restrict the shell; use `--view-only` to remove it. Use it on a machine and account where that is acceptable.
- A web page, document or app output can contain instructions that try to trick the AI. Watch what it does and approve risky actions one by one.
- **Emergency Kill Switch:** Push your mouse cursor into the top-left corner of your primary screen to block mouse, keyboard, `run_command` (a running command is killed), `write_file` and new `mcp_call` requests. It does not block reading, or work already started inside another app; type `stop` for that. It needs a readable pointer position, so do not rely on it on Wayland or headless machines.
- Keep your Approval Token private, and stop the server when you're done.
- Only approve a connection page that you opened yourself. To lock it to your client, pass `--redirect-uri` with its exact callback address.
- Found a security problem? Please report it privately to the maintainer instead of opening a public issue.

## Tested Platforms

- **Tested:** Linux (X11), Windows 10
- **Not yet tested:** Windows 11, macOS, Linux (Wayland)

## Roadmap

- Option to disable `run_command` on its own while keeping mouse and keyboard
- Ready-to-copy connector guides

## License

Copyright (c) 2026 mebdsn78-dev. Released under the [MIT License](LICENSE): you may use, modify, and distribute this project as long as you keep the copyright notice.
