#!/usr/bin/env python3
# quick manual test script for wayland sessions
# run: .venv/bin/python wayland_check.py
import os
import time

import desktop_control as dc

results = {}


def ask(q):
    return input(f"{q} [y/n] ").strip().lower().startswith("y")


def step(name, fn):
    print(f"\n== {name} ==")
    try:
        results[name] = "PASS" if fn() else "FAIL"
    except Exception as exc:
        results[name] = f"FAIL ({type(exc).__name__}: {exc})"
    print(results[name])


def capture():
    img = dc._capture(dc._primary()).image
    img.save("wayland_capture.png")
    hist = img.convert("L").histogram()
    if sum(hist[:5]) > 0.99 * sum(hist):
        print("capture came out almost completely black")
        return False
    return ask("Open wayland_capture.png - does it actually show your screen + open apps?")


def watch(secs=6):
    seen = []
    for _ in range(secs * 5):
        seen.append(dc.failsafe_engaged())
        time.sleep(0.2)
    return seen


def kill_switch():
    print("Maximize a native Wayland app (like the file manager).")
    input("Hit Enter, switch to it, shove cursor into top-left corner and hold.")
    in_corner = watch()[-10:]
    input("Now hit Enter and leave cursor in the middle of that app.")
    in_middle = watch()[-10:]
    print(f"corner detected: {all(in_corner)}, false alarm in middle: {any(in_middle)}")
    return all(in_corner) and not any(in_middle)


def move():
    scr = dc._primary()
    input("Hit Enter and watch the cursor.")
    dc._mouse().position = (scr["left"] + scr["width"] // 2,
                            scr["top"] + scr["height"] // 2)
    return ask("Did it jump to the middle?")


def typing():
    input("Hit Enter, then within 5s click inside an empty native text editor.")
    time.sleep(5)
    dc._type_text("ChatHands test مرحبا 123")
    return ask("Does it say exactly: ChatHands test مرحبا 123 ?")


print("Session:", os.environ.get("XDG_SESSION_TYPE"),
      "| WAYLAND_DISPLAY:", os.environ.get("WAYLAND_DISPLAY"),
      "| DISPLAY:", os.environ.get("DISPLAY"))
for name, fn in (("Screen capture", capture), ("Emergency stop", kill_switch),
                 ("Mouse move", move), ("Typing", typing)):
    step(name, fn)

print("\nSummary")
for name, res in results.items():
    print(f"  {name:<15} {res}")
