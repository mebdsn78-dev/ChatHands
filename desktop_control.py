# screen capture, zoom, mouse/kb, and text fallbacks
# top-left corner of primary screen = kill switch

import base64
import functools
import hashlib
import io
import itertools
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional

from PIL import Image as PILImage
from PIL import ImageDraw

try:
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:
    try:
        from mcp.server.fastmcp.exceptions import ToolError
    except ImportError:
        ToolError = RuntimeError

MAX_WIDTH = 1280
MAX_VIEWS = 6
FAILSAFE_PX = 2

if sys.platform == "win32":
    # without this, screenshot coords and mouse coords drift badly with windows scaling
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


@dataclass
class View:
    id: int
    left: int
    top: int
    width: int
    height: int
    image: PILImage.Image

    def to_screen(self, x, y):
        w, h = self.image.size
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError(f"({x}, {y}) is outside view {self.id} ({w}x{h}).")
        return (self.left + int((x + 0.5) * self.width / w),
                self.top + int((y + 0.5) * self.height / h))


_lock = threading.RLock()
_views = OrderedDict()
_ids = itertools.count(1)


def _mss():
    import mss

    return getattr(mss, "MSS", None)() if hasattr(mss, "MSS") else mss.mss()


def _monitors():
    with _mss() as sct:
        return [dict(m) for m in sct.monitors]


def _primary():
    mons = _monitors()
    return mons[1] if len(mons) > 1 else mons[0]


def _mouse():
    from pynput.mouse import Controller

    return Controller()


def _capture(region):
    with _mss() as sct:
        raw = sct.grab(region)
        img = PILImage.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    out_w = MAX_WIDTH if region["width"] < MAX_WIDTH else min(img.width, MAX_WIDTH)
    out_h = max(1, round(out_w * region["height"] / region["width"]))
    img = img.resize((out_w, out_h), PILImage.LANCZOS)

    # mss doesn't capture the cursor so draw a rough red target where it is
    try:
        mx, my = _mouse().position
        cx = (mx - region["left"]) * out_w / region["width"]
        cy = (my - region["top"]) * out_h / region["height"]
        if 0 <= cx < out_w and 0 <= cy < out_h:
            d = ImageDraw.Draw(img)
            d.ellipse([cx - 9, cy - 9, cx + 9, cy + 9], outline=(255, 0, 0), width=2)
            d.line([cx - 14, cy, cx - 4, cy], fill=(255, 0, 0), width=2)
            d.line([cx, cy - 14, cx, cy - 4], fill=(255, 0, 0), width=2)
    except Exception:
        pass  # no mouse backend, still return the image

    view = View(next(_ids), region["left"], region["top"],
                region["width"], region["height"], img)
    _views[view.id] = view
    while len(_views) > MAX_VIEWS:
        _views.popitem(last=False)
    return view


def _view(view_id):
    if not _views:
        if view_id is None:
            return _capture(_primary())
        raise ValueError("No screenshot yet. Call take_screenshot first.")
    if view_id is None:
        return next(reversed(_views.values()))
    if view_id not in _views:
        raise ValueError(f"view_id {view_id} expired. Take a new screenshot.")
    return _views[view_id]


def _with_grid(img, step=100):
    out = img.copy()
    d = ImageDraw.Draw(out)
    for x in range(0, out.width, step):
        d.line([x, 0, x, out.height], fill=(255, 0, 255), width=1)
        d.text((x + 2, 2), str(x), fill=(255, 0, 255))
    for y in range(step, out.height, step):
        d.line([0, y, out.width, y], fill=(255, 0, 255), width=1)
        d.text((2, y + 2), str(y), fill=(255, 0, 255))
    return out


def _encode(img, fmt="jpeg", quality=80):
    buf = io.BytesIO()
    img.save(buf, format=fmt.upper(), quality=quality, optimize=True)
    return buf.getvalue()


def _describe(view):
    w, h = view.image.size
    return (f"view_id={view.id} image={w}x{h} "
            f"screen_region=(left={view.left}, top={view.top}, {view.width}x{view.height}). "
            "Mouse tools use pixel coordinates of this image.")


def _zoom_region(view, x, y, factor):
    factor = max(1.0, min(float(factor), 10.0))
    sx, sy = view.to_screen(x, y)
    w = max(32, int(view.width / factor))
    h = max(32, int(view.height / factor))
    w, h = min(w, view.width), min(h, view.height)
    left = min(max(sx - w // 2, view.left), view.left + view.width - w)
    top = min(max(sy - h // 2, view.top), view.top + view.height - h)
    return {"left": left, "top": top, "width": w, "height": h}


def _ocr(view, languages):
    try:
        import pytesseract

        installed = set(pytesseract.get_languages(config=""))
    except Exception as exc:
        raise RuntimeError(
            "OCR needs the Tesseract program plus `pip install pytesseract`. "
            f"Details: {exc}"
        ) from exc
    use = "+".join(l for l in languages.split("+") if l in installed) or "eng"

    scale = 2  # 2x upscale helps a lot on tiny UI text
    big = view.image.convert("L").resize(
        (view.image.width * scale, view.image.height * scale), PILImage.LANCZOS)
    data = pytesseract.image_to_data(
        big, lang=use, config="--psm 11", output_type=pytesseract.Output.DICT)

    # glue nearby words back together so buttons show up as one line
    phrases = []
    for i, word in enumerate(data["text"]):
        if not word.strip() or float(data["conf"][i]) < 40:
            continue
        x0, y0 = data["left"][i], data["top"][i]
        x1, y1 = x0 + data["width"][i], y0 + data["height"][i]
        line = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        last = phrases[-1] if phrases else None
        if last and last["line"] == line and \
                max(x0 - last["x1"], last["x0"] - x1) < (y1 - y0):
            last["words"].append(word)
            last.update(x0=min(x0, last["x0"]), y0=min(y0, last["y0"]),
                        x1=max(x1, last["x1"]), y1=max(y1, last["y1"]))
        else:
            phrases.append(dict(words=[word], line=line, x0=x0, y0=y0, x1=x1, y1=y1))

    return [f"({(p['x0'] + p['x1']) // (2 * scale)},{(p['y0'] + p['y1']) // (2 * scale)}) "
            + " ".join(p["words"]) for p in phrases]


def _brightness_map(img, cols=96):
    rows = max(1, round(cols * img.height / img.width / 2))
    small = img.convert("L").resize((cols, rows), PILImage.BOX)
    ramp = " .:-=+*#%@"
    px = small.load()
    return "\n".join(
        "".join(ramp[px[c, r] * (len(ramp) - 1) // 255] for c in range(cols))
        for r in range(rows))


FAILSAFE_MESSAGE = ("FAILSAFE: the user parked the mouse in the top-left corner. "
                    "Stop and wait; do not retry until the user moves it.")


def _in_corner(mx, my, p):
    return 0 <= mx - p["left"] <= FAILSAFE_PX and 0 <= my - p["top"] <= FAILSAFE_PX


def _check_failsafe():
    if _in_corner(*_mouse().position, _primary()):
        raise RuntimeError(FAILSAFE_MESSAGE)


def failsafe_engaged():
    try:
        return _in_corner(*_mouse().position, _primary())
    except Exception:
        return False


def _contains(m, x, y):
    return (m["left"] <= x < m["left"] + m["width"]
            and m["top"] <= y < m["top"] + m["height"])


def _monitor_at(x, y):
    for m in _monitors()[1:]:
        if _contains(m, x, y):
            return m
    return _primary()


def _current_monitor():
    if _views:
        v = next(reversed(_views.values()))
        for m in _monitors()[1:]:
            if _contains(m, v.left, v.top) and \
                    _contains(m, v.left + v.width - 1, v.top + v.height - 1):
                return m
    try:
        return _monitor_at(*_mouse().position)
    except Exception:
        return _primary()


def _safe_point(view, x, y):
    sx, sy = view.to_screen(x, y)
    p = _primary()
    if abs(sx - p["left"]) <= FAILSAFE_PX and abs(sy - p["top"]) <= FAILSAFE_PX:
        sx, sy = p["left"] + FAILSAFE_PX + 1, p["top"] + FAILSAFE_PX + 1
    return sx, sy


def _button(name):
    from pynput.mouse import Button

    try:
        return {"left": Button.left, "right": Button.right, "middle": Button.middle}[name.lower()]
    except KeyError:
        raise ValueError("button must be 'left', 'right' or 'middle'.") from None


def _key(name):
    from pynput.keyboard import Key

    aliases = {"control": "ctrl", "win": "cmd", "super": "cmd", "meta": "cmd",
               "command": "cmd", "option": "alt", "return": "enter",
               "escape": "esc", "del": "delete", "pageup": "page_up",
               "pagedown": "page_down", "plus": "+"}
    low = name.strip().lower()
    low = aliases.get(low, low)
    if len(low) == 1:
        return low
    if hasattr(Key, low):
        return getattr(Key, low)
    raise ValueError(f"Unknown key: {name!r}")


def _type_text(text):
    if sys.platform.startswith("linux"):
        _type_x11(text)
        return
    from pynput.keyboard import Controller

    kb = Controller()
    for i, ch in enumerate(text):
        if i % 20 == 0:
            _check_failsafe()
        kb.type(ch)
        time.sleep(0.01)


def _type_x11(text):
    # bind all needed keycodes before sending events; pynput remaps one at a time
    # and apps read the mapping too late, which scrambles Arabic/non-ASCII
    from Xlib import X, display
    from Xlib.ext import xtest

    dpy = display.Display()
    first = dpy.display.info.min_keycode
    rows = dpy.get_keyboard_mapping(first, dpy.display.info.max_keycode - first + 1)
    spare = [first + i for i, row in enumerate(rows) if not any(row)]
    if not spare:
        dpy.close()
        raise RuntimeError("No unused keycode available for typing.")

    def keysym(c):
        special = {"\n": 0xFF0D, "\t": 0xFF09}
        return special.get(c) or (ord(c) if ord(c) < 256 else 0x01000000 | ord(c))

    pos = 0
    try:
        while pos < len(text):
            _check_failsafe()
            keys = {}
            end = pos
            while end < len(text) and end - pos < 100:
                if text[end] not in keys:
                    if len(keys) == len(spare):
                        break
                    keys[text[end]] = spare[len(keys)]
                end += 1
            for ch, code in keys.items():
                dpy.change_keyboard_mapping(code, [(keysym(ch), keysym(ch))])
            dpy.sync()
            time.sleep(0.3)
            for ch in text[pos:end]:
                xtest.fake_input(dpy, X.KeyPress, keys[ch])
                xtest.fake_input(dpy, X.KeyRelease, keys[ch])
                dpy.sync()
                time.sleep(0.01)
            time.sleep(0.3)  # give the app a moment before reusing keycodes
            pos = end
    finally:
        for code in spare:
            dpy.change_keyboard_mapping(code, [(0, 0)])
        dpy.sync()
        dpy.close()


def register(mcp, image_cls, allow_control=True):
    def tool(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                raise ToolError(str(exc)) from exc

        return mcp.tool(structured_output=False)(wrapper)

    def shot(view, grid=False):
        img = _with_grid(view.image) if grid else view.image
        return [_describe(view), image_cls(data=_encode(img), format="jpeg")]

    @tool
    def take_screenshot(monitor: int = 1, grid: bool = False) -> list:
        """See the screen. monitor: 1 = primary, 2+ = others, 0 = all. grid=True
        draws labelled coordinate lines. Use zoom_screen to read small details."""
        with _lock:
            mons = _monitors()
            if not 0 <= monitor < len(mons):
                raise ValueError(f"monitor must be between 0 and {len(mons) - 1}.")
            return shot(_capture(mons[monitor]), grid)

    @tool
    def zoom_screen(x: int, y: int, zoom: float = 3.0,
                    view_id: Optional[int] = None, grid: bool = False) -> list:
        """Zoom in (1-10x) around pixel (x, y) of a view and return a fresh, sharp
        capture of that area. Mouse coordinates then refer to the zoomed image.
        Call take_screenshot to zoom back out."""
        with _lock:
            return shot(_capture(_zoom_region(_view(view_id), x, y, zoom)), grid)

    @tool
    def read_screen_text(view_id: Optional[int] = None, languages: str = "ara+eng") -> str:
        """For models WITHOUT image input (or to locate text): OCR a view and list
        each phrase as '(x,y) text', where (x,y) is its centre, ready to click."""
        with _lock:
            view = _view(view_id) if view_id else _capture(_current_monitor())
        words = _ocr(view, languages)
        return _describe(view) + "\n" + ("\n".join(words) or "(no readable text found)")

    @tool
    def screen_as_text_art(view_id: Optional[int] = None, columns: int = 96) -> str:
        """Rough character map of screen brightness, showing layout (windows,
        panels) to models without image input. Too coarse to read text."""
        with _lock:
            view = _view(view_id) if view_id else _capture(_current_monitor())
        cols = max(32, min(columns, 200))
        cell = view.image.width / cols
        return (f"{_describe(view)}\nEach column = {cell:.1f}px, each row = {2 * cell:.1f}px.\n"
                + _brightness_map(view.image, cols))

    @tool
    def get_screenshot_data(view_id: Optional[int] = None, chunk: int = 0,
                            chunk_size: int = 20000, width: int = 640) -> dict:
        """Screenshot as plain base64 JPEG text, split into chunks. Join the chunks
        in order and decode to rebuild the image (verify with sha256). Start with
        chunk=0 and no view_id, then pass the returned view_id for the rest."""
        with _lock:
            view = _view(view_id) if view_id else _capture(_current_monitor())
        width = max(160, min(width, view.image.width))
        img = view.image.resize(
            (width, round(view.image.height * width / view.image.width)), PILImage.LANCZOS)
        data = _encode(img, quality=60)
        b64 = base64.b64encode(data).decode("ascii")
        size = max(1000, min(chunk_size, 100000))
        total = (len(b64) + size - 1) // size
        if not 0 <= chunk < total:
            raise ValueError(f"chunk must be between 0 and {total - 1}.")
        return {"view_id": view.id, "mime_type": "image/jpeg", "width": img.width,
                "height": img.height, "chunk": chunk, "total_chunks": total,
                "sha256": hashlib.sha256(data).hexdigest(),
                "data": b64[chunk * size:(chunk + 1) * size]}

    if not allow_control:
        return

    def done(msg, screenshot, point=None):
        print(f"[CONTROL] {msg}", flush=True)
        if not screenshot:
            return [msg]
        time.sleep(0.5)
        region = _monitor_at(*point) if point else _current_monitor()
        return [msg, *shot(_capture(region))]

    @tool
    def mouse_move(x: int, y: int, view_id: Optional[int] = None,
                   screenshot: bool = False) -> list:
        """Move the mouse to pixel (x, y) of a view."""
        with _lock:
            _check_failsafe()
            target = _safe_point(_view(view_id), x, y)
            _mouse().position = target
            return done(f"Moved to view ({x},{y}).", screenshot, target)

    @tool
    def mouse_click(x: int, y: int, button: str = "left", clicks: int = 1,
                    view_id: Optional[int] = None, screenshot: bool = True) -> list:
        """Click at pixel (x, y) of a view. button: left/right/middle; clicks=2
        double-clicks. Returns a new full screenshot unless screenshot=False."""
        with _lock:
            _check_failsafe()
            target, btn = _safe_point(_view(view_id), x, y), _button(button)
            mouse = _mouse()
            mouse.position = target
            time.sleep(0.05)
            mouse.click(btn, max(1, min(clicks, 3)))
            return done(f"Clicked {button} x{clicks} at view ({x},{y}).", screenshot, target)

    @tool
    def mouse_drag(x1: int, y1: int, x2: int, y2: int, view_id: Optional[int] = None,
                   screenshot: bool = True) -> list:
        """Drag with the left button from (x1, y1) to (x2, y2) within one view."""
        with _lock:
            _check_failsafe()
            view = _view(view_id)
            (ax, ay), (bx, by) = _safe_point(view, x1, y1), _safe_point(view, x2, y2)
            mouse, btn = _mouse(), _button("left")
            mouse.position = (ax, ay)
            time.sleep(0.05)
            mouse.press(btn)
            try:
                for i in range(1, 21):
                    _check_failsafe()
                    mouse.position = (ax + (bx - ax) * i // 20, ay + (by - ay) * i // 20)
                    time.sleep(0.015)
            finally:
                mouse.release(btn)
            return done(f"Dragged ({x1},{y1}) -> ({x2},{y2}).", screenshot, (bx, by))

    @tool
    def mouse_scroll(amount: int, x: Optional[int] = None, y: Optional[int] = None,
                     view_id: Optional[int] = None, screenshot: bool = True) -> list:
        """Scroll: positive amount = up, negative = down. Optionally move to (x, y) first."""
        with _lock:
            _check_failsafe()
            mouse = _mouse()
            if x is not None and y is not None:
                mouse.position = _safe_point(_view(view_id), x, y)
                time.sleep(0.05)
            mouse.scroll(0, max(-30, min(amount, 30)))
            return done(f"Scrolled {amount}.", screenshot, mouse.position)

    @tool
    def keyboard_type(text: str, screenshot: bool = True) -> list:
        """Type text (any language) into the focused window. Click the field first."""
        if len(text) > 5000:
            raise ValueError("Text too long (max 5000 characters per call).")
        with _lock:
            _type_text(text.replace("\r\n", "\n"))
            return done(f"Typed {len(text)} characters.", screenshot)

    @tool
    def keyboard_press(keys: str, screenshot: bool = True) -> list:
        """Press a key or shortcut, e.g. 'enter', 'ctrl+c', 'alt+tab', 'cmd+space'."""
        from pynput.keyboard import Controller

        parsed = [_key(part) for part in keys.split("+")]
        with _lock:
            _check_failsafe()
            kb, held = Controller(), []
            try:
                for k in parsed:
                    kb.press(k)
                    held.append(k)
                    time.sleep(0.02)
            finally:
                for k in reversed(held):
                    kb.release(k)
            return done(f"Pressed {keys}.", screenshot)
