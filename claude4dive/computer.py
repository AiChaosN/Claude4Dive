"""Runs the 17 members of Claude's computer toolset on the local desktop.

Claude sees a scaled-down screenshot (e.g. 1280x720 of a 3840x2160 screen) and
answers in that pixel space; this module maps its coordinates back to physical
pixels, drives the mouse and keyboard, and returns tool_result content blocks.
It is shared by every system: the OS calls live in platforms/<system>/ (input for
the mouse and keyboard, screen for monitors and capture).
"""
from __future__ import annotations

import base64
import io
import math
import threading
import time
from contextlib import contextmanager
from typing import Callable, Optional

from .platforms import input as _input  # the platform package sets DPI awareness first
from .platforms import screen as _screen
from .errors import ActionError, Interrupted  # noqa: F401  (re-exported: agent.py imports them from here)

from PIL import Image, ImageDraw  # noqa: E402
from pynput.keyboard import Controller as KeyboardController  # noqa: E402
from pynput.keyboard import Key  # noqa: E402
from pynput.mouse import Button  # noqa: E402
from pynput.mouse import Controller as MouseController  # noqa: E402

list_monitors = _screen.list_monitors  # physical monitors, each with an is_primary flag


def pick_monitor(choice: str = "primary") -> dict:
    mons = list_monitors()
    if choice.strip().isdigit() and 1 <= int(choice) <= len(mons):
        return mons[int(choice) - 1]
    return next((m for m in mons if m["is_primary"]), mons[0])


# Image limits for models that take computer_toolset_20260801.
MAX_LONG_EDGE = 2576
MAX_VISUAL_TOKENS = 4784
# How far (physical px) the cursor may drift from where we left it before we
# treat it as the user taking over.
TAKEOVER_DISTANCE = 40


# --------------------------------------------------------------------------
# Key names: Claude uses xdotool-style names ("Return", "ctrl+s", "alt+Tab").
# --------------------------------------------------------------------------
_KEY_NAMES = {  # name Claude uses -> pynput Key member (left out where this system's keyboard has none)
    "return": "enter", "enter": "enter", "kp_enter": "enter",
    "tab": "tab", "escape": "esc", "esc": "esc",
    "backspace": "backspace", "back_space": "backspace",
    "delete": "delete", "del": "delete", "insert": "insert",
    "space": "space", "up": "up", "down": "down", "left": "left", "right": "right",
    "home": "home", "end": "end",
    "page_up": "page_up", "pageup": "page_up", "prior": "page_up",
    "page_down": "page_down", "pagedown": "page_down", "next": "page_down",
    "caps_lock": "caps_lock", "capslock": "caps_lock",
    "ctrl": "ctrl", "control": "ctrl", "ctrl_l": "ctrl_l", "ctrl_r": "ctrl_r",
    "control_l": "ctrl_l", "control_r": "ctrl_r",
    "alt": "alt", "alt_l": "alt_l", "alt_r": "alt_r", "option": "alt",
    "shift": "shift", "shift_l": "shift_l", "shift_r": "shift_r",
    "super": "cmd", "super_l": "cmd", "super_r": "cmd_r", "win": "cmd", "windows": "cmd",
    "cmd": "cmd", "command": "cmd", "meta": "cmd",
    "menu": "menu", "print": "print_screen", "printscreen": "print_screen",
    "print_screen": "print_screen", "pause": "pause",
    "num_lock": "num_lock", "scroll_lock": "scroll_lock",
    "audiovolumeup": "media_volume_up", "xf86audioraisevolume": "media_volume_up",
    "audiovolumedown": "media_volume_down", "xf86audiolowervolume": "media_volume_down",
    "audiomute": "media_volume_mute", "xf86audiomute": "media_volume_mute",
    "audioplay": "media_play_pause", "xf86audioplay": "media_play_pause",
    "audionext": "media_next", "xf86audionext": "media_next",
    "audioprev": "media_previous", "xf86audioprev": "media_previous",
}
_NAMED_KEYS: dict = {name: getattr(Key, member) for name, member in _KEY_NAMES.items() if hasattr(Key, member)}
for _i in range(1, 25):
    _k = getattr(Key, f"f{_i}", None)
    if _k is not None:
        _NAMED_KEYS[f"f{_i}"] = _k

_PUNCT_NAMES = {
    "minus": "-", "plus": "+", "equal": "=", "comma": ",", "period": ".", "slash": "/",
    "backslash": "\\", "semicolon": ";", "apostrophe": "'", "quote": "'", "grave": "`",
    "bracketleft": "[", "bracketright": "]",
}


def _to_key(name: str):
    low = name.lower()
    if low in _NAMED_KEYS:
        return _NAMED_KEYS[low]
    if low in _PUNCT_NAMES:
        name = _PUNCT_NAMES[low]
    if len(name) == 1:
        return _input.char_key(name)
    raise ActionError(f"Unknown key name: {name!r}")


def parse_combo(text: str) -> list:
    text = (text or "").strip()
    if not text:
        raise ActionError("No key given")
    if text == "+":
        return [_to_key("+")]
    if text.endswith("++"):  # e.g. "ctrl++"
        parts = text[:-2].split("+") + ["+"]
    else:
        parts = text.split("+")
    keys = [_to_key(p.strip()) for p in parts if p.strip()]
    if not keys:
        raise ActionError(f"Could not read key combination {text!r}")
    return keys


def _image_block(b64: str, media_type: str) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}}


def _text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def _draw_pointer(img: Image.Image, x: int, y: int) -> None:
    """Draw the user's mouse pointer (screen captures leave it out) as a classic white arrow."""

    k = max(1.0, img.width / 1280)
    pts = [(0, 0), (0, 17), (4.2, 13.2), (7.2, 19.6), (9.8, 18.4), (6.9, 12.2), (12.4, 12.2)]
    poly = [(x + px * k, y + py * k) for px, py in pts]
    ImageDraw.Draw(img).polygon(poly, fill=(255, 255, 255), outline=(0, 0, 0), width=max(1, round(1.4 * k)))


class Computer:
    """Works on one monitor (the primary one unless configured otherwise)."""

    def __init__(
        self,
        long_edge: int = 1280,
        image_format: str = "jpeg",
        overlay=None,
        on_screenshot: Optional[Callable[[str, str, int, int], None]] = None,
        monitor: str = "primary",
        cursor: str = "own",
    ):
        self.mouse = MouseController()
        self.keyboard = KeyboardController()
        mon = pick_monitor(monitor)
        self.monitor_name = mon.get("name", "")
        self.left, self.top = mon["left"], mon["top"]
        self.width, self.height = mon["width"], mon["height"]
        self.scale = self._compute_scale(long_edge)
        self.shot_w = max(1, round(self.width * self.scale))
        self.shot_h = max(1, round(self.height * self.scale))
        self.image_format = "png" if image_format.lower() == "png" else "jpeg"
        self.overlay = overlay
        self.on_screenshot = on_screenshot
        self.stop_event = threading.Event()
        self._expected_pos: Optional[tuple[int, int]] = None
        # "own": Claude has its own pointer. Each click borrows the system cursor for a
        # few milliseconds in one atomic batch of input events and puts it back, so the user's
        # pointer stays where it was. "shared": Claude moves the real cursor, and the
        # user moving the mouse pauses it (takeover).
        self.own_cursor = cursor != "shared"
        self._claude_pos: Optional[tuple[int, int]] = None  # where Claude's pointer is (physical px)
        self._parked: Optional[tuple[tuple[int, int], tuple[int, int]]] = None  # (user pos, where we left it)
        self._held_keys: list = []
        self._mouse_down = False
        self._injecting = 0
        self._last_injection = 0.0
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- scaling
    def _compute_scale(self, long_edge: int) -> float:
        long_edge = max(320, min(long_edge, MAX_LONG_EDGE))
        s = min(1.0, long_edge / max(self.width, self.height))
        while math.ceil(self.width * s / 28) * math.ceil(self.height * s / 28) > MAX_VISUAL_TOKENS:
            s *= 0.95
        return s

    def _model_xy(self, coord, field: str = "coordinate") -> tuple[float, float]:
        if not isinstance(coord, (list, tuple)) or len(coord) != 2:
            raise ActionError(f"{field} must be [x, y]")
        x, y = coord
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y)):
            raise ActionError(f"{field} must contain two numbers")
        if not (0 <= x <= self.shot_w and 0 <= y <= self.shot_h):
            raise ActionError(f"{field} {list(coord)} is outside the screenshot ({self.shot_w}x{self.shot_h})")
        return float(x), float(y)

    def to_screen(self, coord, field: str = "coordinate") -> tuple[int, int]:
        x, y = self._model_xy(coord, field)
        px = self.left + min(self.width - 1, max(0, round(x / self.scale)))
        py = self.top + min(self.height - 1, max(0, round(y / self.scale)))
        return px, py

    def to_model(self, px: float, py: float) -> tuple[int, int]:
        return round((px - self.left) * self.scale), round((py - self.top) * self.scale)

    # ------------------------------------------------------------ screenshots
    def _grab(self, box: Optional[dict] = None) -> Image.Image:
        region = box or {"left": self.left, "top": self.top, "width": self.width, "height": self.height}
        return _screen.grab(region)

    def _encode(self, img: Image.Image, quality: int = 82) -> tuple[str, str]:
        buf = io.BytesIO()
        if self.image_format == "png":
            img.save(buf, "PNG")
            media_type = "image/png"
        else:
            img.convert("RGB").save(buf, "JPEG", quality=quality)
            media_type = "image/jpeg"
        return base64.b64encode(buf.getvalue()).decode("ascii"), media_type

    def _grab_clean(self, box: Optional[dict] = None) -> Image.Image:
        """Grab without our own overlay in the picture."""
        ov = self.overlay
        if ov is None or ov.capture_safe:  # the system already keeps the overlay out of captures
            return self._grab(box)
        ov.hide_for_capture(True)
        try:
            return self._grab(box)
        finally:
            ov.hide_for_capture(False)

    def user_pointer(self) -> Optional[tuple[int, int]]:
        """The user's own mouse pointer in screenshot coordinates, or None if it is on another monitor."""
        x, y = self._parked[0] if self._parked else _input.cursor_pos()
        if not (self.left <= x < self.left + self.width and self.top <= y < self.top + self.height):
            return None
        return self.to_model(x, y)

    def screenshot_blocks(self, mark_pointer: Optional[tuple[int, int]] = None) -> list[dict]:
        img = self._grab_clean().resize((self.shot_w, self.shot_h), Image.Resampling.LANCZOS, reducing_gap=3.0)
        if mark_pointer is not None:
            _draw_pointer(img, *mark_pointer)
        ov = self.overlay
        if ov is not None and ov.has_ink():  # the user's pen strokes, which are kept out of the capture
            sx, sy = self.shot_w / self.width, self.shot_h / self.height
            d = ImageDraw.Draw(img)
            for stroke in ov.ink_strokes():
                d.line([((x - self.left) * sx, (y - self.top) * sy) for x, y in stroke],
                       fill=(235, 40, 40), width=3, joint="curve")
        b64, media_type = self._encode(img)
        if self.on_screenshot:
            self.on_screenshot(b64, media_type, self.shot_w, self.shot_h)
        return [_image_block(b64, media_type)]

    # ---------------------------------------------------------- interruption
    def reset_takeover(self) -> None:
        self._expected_pos = None

    def _check(self) -> None:
        if self.stop_event.is_set():
            raise Interrupted("stopped")
        if self._expected_pos is not None and not self.own_cursor:
            x, y = self.mouse.position
            ex, ey = self._expected_pos
            if math.hypot(x - ex, y - ey) > TAKEOVER_DISTANCE:
                raise Interrupted("takeover")

    def _sleep(self, seconds: float) -> None:
        if self.stop_event.wait(max(0.0, seconds)):
            raise Interrupted("stopped")

    def _remember_cursor(self) -> None:
        self._expected_pos = tuple(self.mouse.position)

    def is_injecting(self) -> bool:
        """True while we are sending keys (so the Esc-Esc listener ignores them)."""
        return self._injecting > 0 or time.monotonic() - self._last_injection < 0.35

    @contextmanager
    def _injecting_keys(self):
        self._injecting += 1
        try:
            yield
        finally:
            self._injecting -= 1
            self._last_injection = time.monotonic()

    @contextmanager
    def _holding(self, keys: list):
        pressed = []
        try:
            for k in keys:
                self.keyboard.press(k)
                pressed.append(k)
                self._held_keys.append(k)
            yield
        finally:
            for k in reversed(pressed):
                try:
                    self.keyboard.release(k)
                finally:
                    if k in self._held_keys:
                        self._held_keys.remove(k)

    def release_all(self) -> None:
        """Let go of anything still pressed (after a stop or a takeover)."""
        with self._injecting_keys():
            for k in list(self._held_keys):
                try:
                    self.keyboard.release(k)
                except Exception:
                    pass
            self._held_keys.clear()
        if self._mouse_down:
            try:
                if self.own_cursor:
                    _input.send_mouse([("up", "left")])
                else:
                    self.mouse.release(Button.left)
            except Exception:
                pass
            self._mouse_down = False
        self.give_back_pointer()

    def give_back_pointer(self) -> None:
        """If Claude left the system cursor somewhere (to hover), put it back where the user had it,
        unless the user has moved it since."""
        if self._parked is None:
            return
        (ux, uy), (px, py) = self._parked
        self._parked = None
        cx, cy = _input.cursor_pos()
        if abs(cx - px) <= 2 and abs(cy - py) <= 2:
            try:
                _input.send_mouse([("move", ux, uy)])
            except ActionError:
                pass

    # ---------------------------------------------------------------- actions
    def run(self, name: str, params) -> list[dict]:
        """Run one toolset member; return the tool_result content blocks."""
        if not isinstance(params, dict):
            params = {}
        handler = getattr(self, f"_do_{name}", None)
        if handler is None:
            raise ActionError(f"Unsupported action: {name}")
        with self._lock:
            self._check()
            return handler(params)

    def _modifiers(self, params) -> list:
        text = params.get("text")
        if not text:
            return []
        if not isinstance(text, str):
            raise ActionError("text (modifier keys) must be a string")
        return parse_combo(text)

    def _glide(self, px: int, py: int) -> None:
        """Show Claude's pointer moving to (px, py) before it acts there."""
        self._claude_pos = (px, py)
        if self.overlay:
            wait = self.overlay.pointer(px, py)
            if wait:
                self._sleep(wait)

    def _borrow(self, events: list, px: int, py: int, keep: bool = False) -> None:
        """Move the system cursor to (px, py), run events, and put it back, all in one batch of input events.
        keep=True leaves it there (for hovering) until Claude's next pointer action."""
        user = self._parked[0] if self._parked else _input.cursor_pos()
        seq = [("move", px, py)] + events
        if keep:
            self._parked = (user, (px, py))
        else:
            seq.append(("move", *user))
            self._parked = None
        _input.send_mouse(seq)

    def _target(self, params) -> tuple[int, int]:
        """Where a pointer action happens: its coordinate, else where Claude's pointer already is."""
        if params.get("coordinate") is not None:
            return self.to_screen(params["coordinate"])
        if self._claude_pos is not None:
            return self._claude_pos
        return _input.cursor_pos()

    def _move(self, coord, field: str = "coordinate") -> tuple[int, int]:
        px, py = self.to_screen(coord, field)
        self.mouse.position = (px, py)
        time.sleep(0.015)
        self._remember_cursor()
        return px, py

    def _click(self, button: Button, count: int, params) -> list[dict]:
        if self.own_cursor:
            px, py = self._target(params)
            mods = self._modifiers(params)
            self._glide(px, py)
            if self.overlay:
                self.overlay.ring(px, py)
            name = {Button.left: "left", Button.right: "right", Button.middle: "middle"}[button]
            events = []
            for _ in range(count):
                events += [("down", name), ("up", name)]
            with self._injecting_keys(), self._holding(mods):
                self._borrow(events, px, py)
            return [_text_block("OK")]
        if params.get("coordinate") is not None:
            px, py = self._move(params["coordinate"])
        else:
            px, py = self.mouse.position
        mods = self._modifiers(params)
        if self.overlay:
            self.overlay.ring(px, py)
        with self._injecting_keys(), self._holding(mods):
            self.mouse.click(button, count)
        self._remember_cursor()
        return [_text_block("OK")]

    def _do_screenshot(self, params) -> list[dict]:
        return self.screenshot_blocks()

    def _do_zoom(self, params) -> list[dict]:
        region = params.get("region")
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise ActionError("region must be [x0, y0, x1, y1]")
        x0, y0 = self.to_screen(region[:2], "region")
        x1, y1 = self.to_screen(region[2:], "region")
        if x1 - x0 < 4 or y1 - y0 < 4:
            raise ActionError("region must have a positive width and height (x1 > x0, y1 > y0)")
        img = self._grab_clean({"left": x0, "top": y0, "width": x1 - x0, "height": y1 - y0})
        fit = min(self.shot_w / img.width, self.shot_h / img.height)
        size = (max(1, round(img.width * fit)), max(1, round(img.height * fit)))
        img = img.resize(size, Image.Resampling.LANCZOS)
        b64, media_type = self._encode(img, quality=90)
        return [_image_block(b64, media_type)]

    def _do_left_click(self, params):
        return self._click(Button.left, 1, params)

    def _do_right_click(self, params):
        return self._click(Button.right, 1, params)

    def _do_middle_click(self, params):
        return self._click(Button.middle, 1, params)

    def _do_double_click(self, params):
        return self._click(Button.left, 2, params)

    def _do_triple_click(self, params):
        return self._click(Button.left, 3, params)

    def _do_left_click_drag(self, params):
        sx, sy = self.to_screen(params.get("start_coordinate"), "start_coordinate")
        ex, ey = self.to_screen(params.get("coordinate"), "coordinate")
        mods = self._modifiers(params)
        if self.own_cursor:
            self._glide(sx, sy)
            if self.overlay:
                self.overlay.drag(sx, sy, ex, ey)
            user = self._parked[0] if self._parked else _input.cursor_pos()
            self._parked = None
            with self._injecting_keys(), self._holding(mods):
                _input.send_mouse([("move", sx, sy), ("down", "left")])
                self._mouse_down = True
                try:
                    steps = 16
                    for i in range(1, steps + 1):
                        x = round(sx + (ex - sx) * i / steps)
                        y = round(sy + (ey - sy) * i / steps)
                        _input.send_mouse([("move", x, y)])
                        if self.overlay:
                            self.overlay.pointer(x, y)
                        time.sleep(0.012)
                finally:
                    _input.send_mouse([("up", "left"), ("move", *user)])
                    self._mouse_down = False
            self._claude_pos = (ex, ey)
            return [_text_block("OK")]
        if self.overlay:
            self.overlay.drag(sx, sy, ex, ey)
        with self._injecting_keys(), self._holding(mods):
            self.mouse.position = (sx, sy)
            time.sleep(0.03)
            self.mouse.press(Button.left)
            self._mouse_down = True
            try:
                steps = 16
                for i in range(1, steps + 1):
                    self.mouse.position = (round(sx + (ex - sx) * i / steps), round(sy + (ey - sy) * i / steps))
                    time.sleep(0.012)
            finally:
                self.mouse.release(Button.left)
                self._mouse_down = False
        self._remember_cursor()
        return [_text_block("OK")]

    def _do_mouse_move(self, params):
        if self.own_cursor:
            px, py = self.to_screen(params.get("coordinate"))
            self._glide(px, py)
            self._borrow([], px, py, keep=True)  # hovering needs the real cursor there
            return [_text_block("OK")]
        self._move(params.get("coordinate"))
        return [_text_block("OK")]

    def _do_left_mouse_down(self, params):
        if self.own_cursor:
            px, py = self._target(params)
            self._glide(px, py)
            self._borrow([("down", "left")], px, py, keep=True)
            self._mouse_down = True
            return [_text_block("OK")]
        self.mouse.press(Button.left)
        self._mouse_down = True
        self._remember_cursor()
        return [_text_block("OK")]

    def _do_left_mouse_up(self, params):
        if self.own_cursor:
            px, py = self._target(params)
            self._glide(px, py)
            self._borrow([("up", "left")], px, py)
            self._mouse_down = False
            return [_text_block("OK")]
        self.mouse.release(Button.left)
        self._mouse_down = False
        self._remember_cursor()
        return [_text_block("OK")]

    def _do_cursor_position(self, params):
        if self.own_cursor and self._claude_pos is not None:
            x, y = self.to_model(*self._claude_pos)
            return [_text_block(f"Your pointer is at [{x}, {y}]")]
        x, y = self.to_model(*self.mouse.position)
        return [_text_block(f"Cursor position: [{x}, {y}]")]

    def _do_scroll(self, params):
        direction = params.get("scroll_direction")
        amount = params.get("scroll_amount", 3)
        if direction not in ("up", "down", "left", "right"):
            raise ActionError("scroll_direction must be up, down, left or right")
        if not isinstance(amount, int) or isinstance(amount, bool):
            raise ActionError("scroll_amount must be an integer")
        amount = max(1, min(amount, 50))
        dx = {"left": -amount, "right": amount}.get(direction, 0)
        dy = {"up": amount, "down": -amount}.get(direction, 0)
        mods = self._modifiers(params)
        if self.own_cursor:
            px, py = self._target(params)
            self._glide(px, py)
            wheel = ("wheel", dx, 0) if dx else ("wheel", 0, dy)
            with self._injecting_keys(), self._holding(mods):
                self._borrow([wheel], px, py)
            return [_text_block("OK")]
        if params.get("coordinate") is not None:
            self._move(params["coordinate"])
        with self._injecting_keys(), self._holding(mods):
            self.mouse.scroll(dx, dy)
        self._remember_cursor()
        return [_text_block("OK")]

    def _do_type(self, params):
        text = params.get("text")
        if not isinstance(text, str):
            raise ActionError("text must be a string")
        with self._injecting_keys():
            # Newlines and tabs as real keys; everything else as Unicode.
            chunk = ""
            for ch in text:
                if ch in "\r\n\t":
                    if chunk:
                        _input.type_text(chunk)
                        chunk = ""
                    if ch == "\r":
                        continue
                    k = Key.enter if ch == "\n" else Key.tab
                    self.keyboard.press(k)
                    self.keyboard.release(k)
                    time.sleep(0.01)
                    continue
                chunk += ch
                if len(chunk) >= 24:
                    _input.type_text(chunk)
                    chunk = ""
                    self._sleep(0.004)
            if chunk:
                _input.type_text(chunk)
        return [_text_block("OK")]

    def _do_key(self, params):
        keys = parse_combo(params.get("text") if isinstance(params.get("text"), str) else "")
        repeat = params.get("repeat", 1)
        if not isinstance(repeat, int) or isinstance(repeat, bool):
            raise ActionError("repeat must be an integer")
        repeat = max(1, min(repeat, 100))
        with self._injecting_keys():
            for i in range(repeat):
                with self._holding(keys):
                    time.sleep(0.01)
                if i + 1 < repeat:
                    self._sleep(0.02)
        return [_text_block("OK")]

    def _do_hold_key(self, params):
        keys = parse_combo(params.get("text") if isinstance(params.get("text"), str) else "")
        duration = params.get("duration", 1)
        if not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration < 0:
            raise ActionError("duration must be a non-negative number of seconds")
        with self._injecting_keys(), self._holding(keys):
            self._sleep(min(float(duration), 300.0))
        return [_text_block("OK")]

    def _do_wait(self, params):
        duration = params.get("duration", 1)
        if not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration < 0:
            raise ActionError("duration must be a non-negative number of seconds")
        self._sleep(min(float(duration), 300.0))
        return [_text_block("OK")]


WindowsComputer = Computer  # the old name, kept for anything that still imports it
