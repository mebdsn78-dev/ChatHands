#!/usr/bin/env python3
"""Check what ChatHands can really do in this desktop session (made for Wayland).

Run it from a terminal inside the session, in the project folder:
    .venv/bin/python wayland_check.py
It moves the pointer and types one short line, only after you press Enter.
"""
import os
import time

import desktop_control as dc

results = {}


def ask(question: str) -> bool:
    return input(f"{question} [y/n] ").strip().lower().startswith("y")


def step(name: str, check) -> None:
    print(f"\n== {name} ==")
    try:
        results[name] = "PASS" if check() else "FAIL"
    except Exception as exc:
        results[name] = f"FAIL ({type(exc).__name__}: {exc})"
    print(results[name])


def capture() -> bool:
    image = dc._capture(dc._primary()).image
    image.save("wayland_capture.png")  # stays on this computer
    histogram = image.convert("L").histogram()
    if sum(histogram[:5]) > 0.99 * sum(histogram):
        print("The capture is (almost) completely black.")
        return False
    return ask("Open wayland_capture.png. Does it show your real screen, "
               "including apps that are open?")


def watch(seconds: int = 6) -> list:
    seen = []
    for _ in range(seconds * 5):
        seen.append(dc.failsafe_engaged())
        time.sleep(0.2)
    return seen


def kill_switch() -> bool:
    print("Keep a native Wayland app (for example the file manager) maximized.")
    input("Press Enter, switch to it, and push the pointer into the top-left corner. Hold it there.")
    in_corner = watch()[-10:]
    input("Now press Enter and keep the pointer in the MIDDLE of that app.")
    in_middle = watch()[-10:]
    print(f"corner detected: {all(in_corner)}, false alarm in middle: {any(in_middle)}")
    return all(in_corner) and not any(in_middle)


def move() -> bool:
    screen = dc._primary()
    input("Press Enter and watch the pointer.")
    dc._mouse().position = (screen["left"] + screen["width"] // 2,
                            screen["top"] + screen["height"] // 2)
    return ask("Did it jump to the middle of the screen?")


def typing() -> bool:
    input("Press Enter, then within 5 seconds click in an EMPTY document of a native text editor.")
    time.sleep(5)
    dc._type_text("ChatHands test مرحبا 123")
    return ask("Does the editor show exactly: ChatHands test مرحبا 123 ?")


print("Session:", os.environ.get("XDG_SESSION_TYPE"),
      "| WAYLAND_DISPLAY:", os.environ.get("WAYLAND_DISPLAY"),
      "| DISPLAY:", os.environ.get("DISPLAY"))
for name, check in (("Screen capture", capture), ("Emergency stop", kill_switch),
                    ("Mouse move", move), ("Typing", typing)):
    step(name, check)

print("\nSummary")
for name, result in results.items():
    print(f"  {name:<15} {result}")
