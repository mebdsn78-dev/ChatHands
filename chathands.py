#!/usr/bin/env python3
# interactive terminal wrapper for mcp_tunnel_server.py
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
# match the exact lines printed by mcp_tunnel_server.py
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
    def __init__(self):
        self.proc = None
        self.log = collections.deque(maxlen=500)
        self.info = {}

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def _read(self, proc):
        for line in proc.stdout:
            text = line.strip()
            for prefix, key in FIELDS.items():
                if text.startswith(prefix):
                    val = text[len(prefix):].strip()
                    if not val.startswith("("):
                        self.info[key] = val
                    break
            else:
                if "Authorization: Bearer" not in text:
                    self.log.append(text)

    def _watch(self, proc):
        proc.wait()
        if os.name != "nt":  # don't leave cloudflared hanging around if server dies
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass

    def start(self, flags):
        config_store.ensure()
        self.log.clear()
        self.info = {}
        # separate proc group so Ctrl+C kills cleanly
        opts = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                else {"start_new_session": True})
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(SERVER), "--mcp-config", str(config_store.CONFIG), *flags],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"}, **opts)
        reader = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
        reader.start()
        threading.Thread(target=self._watch, args=(self.proc,), daemon=True).start()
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
    def _signal(proc, sig):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            pass

    def stop(self):
        proc = self.proc
        if proc is None:
            return
        if proc.poll() is None:
            if os.name == "nt":  # /T kills the child tree (cloudflared etc)
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                self._signal(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    proc.kill()
                else:
                    self._signal(proc, signal.SIGKILL)
        self.proc = None


def apps():
    for i, (name, spec) in enumerate(config_store.servers().items(), 1):
        state = "ON " if config_store.is_enabled(spec) else "off"
        target = spec.get("url") or " ".join([spec["command"], *spec.get("args", [])])
        print(f"  {i}. [{state}] {name:<12} {target}")


def resolve(words):
    names = list(config_store.servers())
    return [names[int(w) - 1] if w.isdigit() and 0 < int(w) <= len(names) else w for w in words]


def copy(text):
    for tool in (["clip"], ["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(tool[0]):
            return subprocess.run(tool, input=text, text=True).returncode == 0
    return False


def connect(server, reveal):
    for key, label in LABELS.items():
        if key in server.info:
            val = server.info[key]
            if key in ("secret", "token") and not reveal:
                val = "********  (copy " + key + ")"
            print(f"  {label:<15}: {val}")


def run_cmd(server, words):
    cmd, rest = words[0].lower(), words[1:]
    if cmd in ("quit", "exit", "q"):
        return False
    if cmd in ("help", "?"):
        print(HELP)
    elif cmd == "start":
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
    elif cmd == "stop":
        server.stop()
        print("  Stopped.")
    elif cmd == "status":
        print("  Server: " + ("running" if server.running else "stopped"))
        apps()
    elif cmd == "connect":
        if server.running:
            connect(server, rest == ["show"])
        else:
            print("  Start the server first.")
    elif cmd == "copy" and len(rest) == 1:
        val = server.info.get(rest[0]) if server.running else None
        if not val:
            print("  Nothing to copy. Use url, id, secret or token while running.")
        else:
            print("  Copied." if copy(val) else "  No clipboard tool found; use 'connect show'.")
    elif cmd == "logs":
        n = int(rest[0]) if rest and rest[0].isdigit() else 20
        print("\n".join(f"  {line}" for line in list(server.log)[-n:]) or "  (empty)")
    elif cmd == "apps":
        apps()
    elif cmd in ("on", "off") and rest:
        config_store.set_enabled(resolve(rest), cmd == "on")
        apps()
    elif cmd == "only" and len(rest) == 1:
        config_store.set_enabled(resolve(rest), True, only=True)
        apps()
    elif cmd == "add" and len(rest) >= 3 and rest[1] == "--":
        config_store.add(rest[0], {"command": rest[2], "args": rest[3:]})
        apps()
    elif cmd == "add" and len(rest) == 3 and rest[1] == "--url":
        config_store.add(rest[0], {"url": rest[2]})
        apps()
    elif cmd == "remove" and len(rest) == 1:
        config_store.remove(resolve(rest)[0])
        apps()
    else:
        print("  Unknown command. Type 'help'.")
    return True


def split(line):
    win = os.name == "nt"  # keep backslashes on windows
    words = shlex.split(line, posix=not win)
    return [w.strip('"') for w in words] if win else words


def main():
    server = Server()
    atexit.register(server.stop)

    def leave(*_args):
        sys.exit(0)

    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), leave)

    print("\n  ChatHands\n  Type 'start' to run the server, 'help' for all commands.\n")
    try:
        config_store.ensure()
        apps()
    except (OSError, ValueError) as exc:
        print(f"  Error in {config_store.CONFIG.name}: {exc}")
    while True:
        was_running = server.running
        try:
            line = input(f"\nchathands ({'running' if server.running else 'stopped'})> ")
            if was_running and not server.running:
                print("  The server had stopped. Type 'logs' to see why.")
            words = split(line)
            if words and not run_cmd(server, words):
                break
        except (KeyboardInterrupt, EOFError):
            print()
            break
        except (OSError, ValueError) as exc:
            print(f"  Error: {exc}")
    server.stop()


if __name__ == "__main__":
    main()
