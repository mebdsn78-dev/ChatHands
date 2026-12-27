#!/usr/bin/env python3
"""ChatHands: interactive terminal app (python chathands.py, or start.bat)."""

from __future__ import annotations

import atexit
import collections
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import config_store

SERVER = Path(__file__).resolve().with_name("mcp_tunnel_server.py")
# Banner lines that carry connection details. They are stored, never logged.
FIELDS = {
    "Public URL      :": "url",
    "Local URL       :": "local",
    "ID client (Client ID)          :": "id",
    "Code secret (Client Secret)    :": "secret",
    "Approval Token (consent page)  :": "token",
}
LABELS = {"url": "Public URL", "local": "Local URL", "id": "Client ID",
          "secret": "Client Secret", "token": "Approval Token"}

HELP = """
  Server
    start [view-only] [local]   view-only: look only (no control, shell, writes or apps); local: no tunnel
    stop                        stop the server and the tunnel
    status                      is it running, which apps are on
    connect [show]              connection details (secrets hidden unless 'show')
    copy url|id|secret|token    copy a value to the clipboard
    logs [N]                    last N server messages

  Apps (switching works while the server runs)
    apps                        list apps
    on 1 2 | off blender        turn apps on or off (number or name)
    only roblox                 this app on, all others off
    add NAME -- COMMAND ARGS    add an MCP server
    add NAME --url URL          add an MCP server running over HTTP
    remove NAME

    help    quit
"""


class Server:
    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.log: collections.deque[str] = collections.deque(maxlen=500)
        self.info: dict[str, str] = {}

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def _read(self, process: subprocess.Popen) -> None:
        for line in process.stdout:
            text = line.strip()
            for prefix, key in FIELDS.items():
                if text.startswith(prefix):
                    value = text[len(prefix):].strip()
                    if not value.startswith("("):
                        self.info[key] = value
                    break
            else:
                if "Authorization: Bearer" not in text:
                    self.log.append(text)

    def _watch(self, process: subprocess.Popen) -> None:
        process.wait()
        if os.name != "nt":  # the tunnel must not outlive a crashed server
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                pass

    def start(self, flags: list[str]) -> bool:
        config_store.ensure()
        self.log.clear()
        self.info = {}
        # Its own process group: Ctrl+C at the prompt is handled by this app.
        options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                   else {"start_new_session": True})
        self.process = subprocess.Popen(
            [sys.executable, "-u", str(SERVER), "--mcp-config", str(config_store.CONFIG), *flags],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"}, **options)
        reader = threading.Thread(target=self._read, args=(self.process,), daemon=True)
        reader.start()
        threading.Thread(target=self._watch, args=(self.process,), daemon=True).start()
        deadline = time.time() + 60
        while time.time() < deadline and self.running:
            if "token" in self.info:
                return True
            time.sleep(0.2)
        if not self.running:
            reader.join(timeout=2)
        self.stop()
        return False

    @staticmethod
    def _signal(process: subprocess.Popen, number: int) -> None:
        try:
            os.killpg(process.pid, number)
        except OSError:  # it ended on its own meanwhile
            pass

    def stop(self) -> None:
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            if os.name == "nt":  # /T also ends cloudflared and the app servers
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
            else:
                self._signal(process, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    process.kill()
                else:
                    self._signal(process, signal.SIGKILL)
        self.process = None


def apps() -> None:
    for number, (name, spec) in enumerate(config_store.servers().items(), 1):
        state = "ON " if config_store.is_enabled(spec) else "off"
        target = spec.get("url") or " ".join([spec["command"], *spec.get("args", [])])
        print(f"  {number}. [{state}] {name:<12} {target}")


def resolve(words: list[str]) -> list[str]:
    """Accept app numbers from the list as well as names."""
    names = list(config_store.servers())
    return [names[int(w) - 1] if w.isdigit() and 0 < int(w) <= len(names) else w for w in words]


def copy(text: str) -> bool:
    for tool in (["clip"], ["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(tool[0]):
            return subprocess.run(tool, input=text, text=True).returncode == 0
    return False


def connect(server: Server, reveal: bool) -> None:
    for key, label in LABELS.items():
        if key in server.info:
            value = server.info[key]
            if key in ("secret", "token") and not reveal:
                value = "********  (copy " + key + ")"
            print(f"  {label:<15}: {value}")


def run_command(server: Server, words: list[str]) -> bool:
    """Run one command. Returns False when the user wants to quit."""
    command, rest = words[0].lower(), words[1:]
    if command in ("quit", "exit", "q"):
        return False
    if command in ("help", "?"):
        print(HELP)
    elif command == "start":
        if server.running:
            print("  Already running.")
        elif set(rest) - {"view-only", "local"}:
            print("  Usage: start [view-only] [local]")
        else:
            flags = [f for word, f in (("view-only", "--view-only"), ("local", "--no-tunnel")) if word in rest]
            print("  Starting...")
            if server.start(flags):
                connect(server, False)
                if "view-only" in rest:
                    print("  View-only: apps are not connected, even if listed as ON.")
            else:
                print("\n".join(f"  {line}" for line in list(server.log)[-15:]))
                print("  The server did not start.")
    elif command == "stop":
        server.stop()
        print("  Stopped.")
    elif command == "status":
        print("  Server: " + ("running" if server.running else "stopped"))
        apps()
    elif command == "connect":
        if server.running:
            connect(server, rest == ["show"])
        else:
            print("  Start the server first.")
    elif command == "copy" and len(rest) == 1:
        value = server.info.get(rest[0]) if server.running else None
        if not value:
            print("  Nothing to copy. Use url, id, secret or token while running.")
        else:
            print("  Copied." if copy(value) else "  No clipboard tool found; use 'connect show'.")
    elif command == "logs":
        count = int(rest[0]) if rest and rest[0].isdigit() else 20
        print("\n".join(f"  {line}" for line in list(server.log)[-count:]) or "  (empty)")
    elif command == "apps":
        apps()
    elif command in ("on", "off") and rest:
        config_store.set_enabled(resolve(rest), command == "on")
        apps()
    elif command == "only" and len(rest) == 1:
        config_store.set_enabled(resolve(rest), True, only=True)
        apps()
    elif command == "add" and len(rest) >= 3 and rest[1] == "--":
        config_store.add(rest[0], {"command": rest[2], "args": rest[3:]})
        apps()
    elif command == "add" and len(rest) == 3 and rest[1] == "--url":
        config_store.add(rest[0], {"url": rest[2]})
        apps()
    elif command == "remove" and len(rest) == 1:
        config_store.remove(resolve(rest)[0])
        apps()
    else:
        print("  Unknown command. Type 'help'.")
    return True


def split(line: str) -> list[str]:
    windows = os.name == "nt"  # keep backslashes in Windows paths
    words = shlex.split(line, posix=not windows)
    return [w.strip('"') for w in words] if windows else words


def main() -> None:
    server = Server()
    atexit.register(server.stop)

    def leave(*_args) -> None:
        sys.exit(0)

    for name in ("SIGTERM", "SIGHUP"):  # closing the terminal must close the tunnel
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), leave)

    print("\n  ChatHands\n  Type 'start' to run the server, 'help' for all commands.\n")
    try:
        config_store.ensure()
        apps()
    except (OSError, ValueError) as exc:
        print(f"  Error in {config_store.CONFIG.name}: {exc}")
    was_running = False
    while True:
        was_running = server.running
        try:
            line = input(f"\nchathands ({'running' if server.running else 'stopped'})> ")
            if was_running and not server.running:
                print("  The server had stopped. Type 'logs' to see why.")
            words = split(line)
            if words and not run_command(server, words):
                break
            was_running = server.running
        except (KeyboardInterrupt, EOFError):
            print()
            break
        except (OSError, ValueError) as exc:
            print(f"  Error: {exc}")
    server.stop()


if __name__ == "__main__":
    main()
