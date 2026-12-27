"""Read and change mcp_servers.json. Shared by the terminal app and the server."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CONFIG = Path(__file__).resolve().with_name("mcp_servers.json")


def presets() -> dict:
    """Ready-made entries, all turned off until the user enables them."""
    roblox = None  # Roblox Studio has no Linux version
    if sys.platform == "darwin":
        roblox = {"command": "/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP"}
    elif sys.platform == "win32":
        roblox = {"command": "cmd.exe", "args": ["/c", "%LOCALAPPDATA%\\Roblox\\mcp.bat"]}
    blender = {"command": "uvx", "args": ["mcp-for-blender"],
               "env": {"DISABLE_TELEMETRY": "true"}}
    found = {"blender": blender, "roblox": roblox}
    return {name: {**spec, "disabled": True} for name, spec in found.items() if spec}


def load(path: str | Path = CONFIG) -> dict:
    data = json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise ValueError('The config needs an "mcpServers" object.')
    for name, spec in servers.items():
        if not isinstance(spec, dict) or not (spec.get("command") or spec.get("url")):
            raise ValueError(f'Server "{name}" needs "command" or "url".')
    return data


def save(data: dict, path: str | Path = CONFIG) -> None:
    path = Path(path)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, path)  # the running server never sees a half-written file


def ensure(path: str | Path = CONFIG) -> None:
    if not Path(path).exists():
        save({"mcpServers": presets()}, path)


def servers(path: str | Path = CONFIG) -> dict[str, dict]:
    ensure(path)
    return load(path)["mcpServers"]


def is_enabled(spec: dict) -> bool:
    return not spec.get("disabled", False)


def set_enabled(names: list[str], enabled: bool, path: str | Path = CONFIG,
                only: bool = False) -> None:
    """Turn servers on or off. With only=True every other server is turned off."""
    ensure(path)
    data = load(path)
    table = data["mcpServers"]
    unknown = [n for n in names if n not in table]
    if unknown:
        raise ValueError(f"Unknown server: {', '.join(unknown)}. Known: {', '.join(table)}")
    for name, spec in table.items():
        if name in names:
            spec["disabled"] = not enabled
        elif only:
            spec["disabled"] = True
    save(data, path)


def add(name: str, spec: dict, path: str | Path = CONFIG) -> None:
    ensure(path)
    data = load(path)
    if not name.strip() or name in data["mcpServers"]:
        raise ValueError(f"Choose a new, non-empty name (got '{name}').")
    data["mcpServers"][name] = {**spec, "disabled": True}
    save(data, path)


def remove(name: str, path: str | Path = CONFIG) -> None:
    ensure(path)
    data = load(path)
    if data["mcpServers"].pop(name, None) is None:
        raise ValueError(f"Unknown server: {name}")
    save(data, path)
