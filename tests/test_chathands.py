"""Run with: python -m unittest discover tests"""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config_store
import desktop_control
import mcp_tunnel_server as server


class FakeMCP:
    def __init__(self, *args, **kwargs):
        self.tools = {}

    def tool(self, *args, **kwargs):
        def add(fn):
            self.tools[fn.__name__] = fn
            return fn
        return add


def build(root, allow_control=True):
    with mock.patch.object(server, "MCPServer", FakeMCP):
        return server.build_mcp_server(root, allow_control=allow_control).tools


SCREENS = [{"left": 0, "top": 0, "width": 3840, "height": 1080},
           {"left": 0, "top": 0, "width": 1920, "height": 1080},
           {"left": 1920, "top": 0, "width": 1920, "height": 1080}]


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_view_only_cannot_change_anything(self):
        tools = build(self.root, allow_control=False)
        for name in ("run_command", "write_file", "mouse_click", "keyboard_type"):
            self.assertNotIn(name, tools)
        self.assertIn("read_file", tools)
        self.assertIn("take_screenshot", tools)

    def test_kill_switch_blocks_shell_and_writes(self):
        tools = build(self.root)
        with mock.patch.object(desktop_control, "failsafe_engaged", return_value=True):
            with self.assertRaises(desktop_control.ToolError):
                tools["run_command"]("echo hi")
            with self.assertRaises(desktop_control.ToolError):
                tools["write_file"]("a.txt", "x")
        self.assertFalse((self.root / "a.txt").exists())

    def test_kill_switch_stops_a_running_command(self):
        tools = build(self.root)
        command = f'"{sys.executable}" -c "import time; time.sleep(30)"'
        with mock.patch.object(desktop_control, "failsafe_engaged",
                               side_effect=[False, False, True]):
            with self.assertRaises(desktop_control.ToolError):
                tools["run_command"](command)

    def test_run_command_and_timeout(self):
        tools = build(self.root)
        with mock.patch.object(desktop_control, "failsafe_engaged", return_value=False):
            self.assertEqual(tools["run_command"]("echo hi")["stdout"].strip(), "hi")
            slow = f'"{sys.executable}" -c "import time; time.sleep(30)"'
            self.assertEqual(tools["run_command"](slow, timeout=1)["exit_code"], -1)

    def test_root_is_enforced_for_files(self):
        with self.assertRaises(PermissionError):
            server.resolve_safe_path("../outside", self.root)

    def test_screenshot_follows_the_monitor(self):
        with mock.patch.object(desktop_control, "_monitors", return_value=SCREENS):
            self.assertEqual(desktop_control._monitor_at(2500, 10), SCREENS[2])
            view = types.SimpleNamespace(left=1920, top=0, width=1920, height=1080)
            with mock.patch.dict(desktop_control._views, {1: view}, clear=True):
                self.assertEqual(desktop_control._current_monitor(), SCREENS[2])

    def test_presets_per_platform(self):
        for platform, has_roblox in (("linux", False), ("win32", True), ("darwin", True)):
            with mock.patch.object(config_store.sys, "platform", platform):
                self.assertEqual("roblox" in config_store.presets(), has_roblox, platform)


if __name__ == "__main__":
    unittest.main()
