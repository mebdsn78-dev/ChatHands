# MCP Computer Use

**English** | [العربية](README.ar.md)

A local MCP server that lets a connected AI model see your screen, zoom into it, and control the mouse and keyboard, with OAuth 2.0 and a Cloudflare tunnel.

> **Warning:** Anyone who has the approval token has full control of your computer. Never share it, and stop the server when you are done.

## Getting started

Requires Python 3.10+ and `cloudflared`.

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\activate    |    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python mcp_tunnel_server.py
```

To read on-screen text (optional), install Tesseract, plus its Arabic data if you need Arabic.

## Options

- `--view-only`: no mouse or keyboard tools (does not disable `run_command`)
- `--no-tunnel`: run locally only
- `--transport sse`: for clients that need SSE

## Safety

Push the mouse into the top-left corner of the screen to block mouse and keyboard commands. The `--root` option does not restrict shell commands.

## Platforms

Tested on Linux (X11). Not tested on Windows or macOS.

## License

Copyright (c) 2026 mebdsn78-dev. Released under the [MIT License](LICENSE): you may use, modify and distribute it, as long as you keep the copyright notice.
