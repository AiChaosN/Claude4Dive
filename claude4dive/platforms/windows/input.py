"""Mouse and keyboard events on Windows, through SendInput.

Mouse events come as a list of plain tuples, sent in one SendInput call, so
Windows never interleaves the user's own input with them:

    ("move", x, y)      move the system cursor to physical pixel (x, y)
    ("down", button)    press "left", "right" or "middle"
    ("up", button)      release it
    ("wheel", dx, dy)   scroll by notches: dx right, dy up (one of them non-zero)

Text is typed as Unicode, so it lands as-is even when a Chinese IME is active
(sending virtual-key codes would go through the IME instead).
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from pynput.keyboard import KeyCode

from ...errors import ActionError

_ULONG_PTR = ctypes.c_size_t


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
_user32.SendInput.restype = wintypes.UINT

_INPUT_MOUSE = 0
_MOUSE_MOVE_ABS = 0x0001 | 0x8000 | 0x4000  # MOVE | ABSOLUTE | VIRTUALDESK
_MOUSE_FLAGS = {  # button -> (down, up)
    "left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040),
}
_MOUSE_WHEEL, _MOUSE_HWHEEL = 0x0800, 0x1000
_user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
_user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)


def cursor_pos() -> tuple[int, int]:
    """Where the system cursor is, in physical pixels."""
    pt = wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def _mouse_event(flags: int, x: int = 0, y: int = 0, data: int = 0) -> _INPUT:
    ev = _INPUT()
    ev.type = _INPUT_MOUSE
    if flags & 0x8000:  # absolute: normalise to 0..65535 over the virtual desktop
        vx, vy = _user32.GetSystemMetrics(76), _user32.GetSystemMetrics(77)
        vw, vh = max(1, _user32.GetSystemMetrics(78)), max(1, _user32.GetSystemMetrics(79))
        x = int((x - vx + 0.5) * 65536 / vw)
        y = int((y - vy + 0.5) * 65536 / vh)
    ev.mi = _MOUSEINPUT(x, y, ctypes.c_uint32(data).value, flags, 0, 0)
    return ev


def _to_input(ev: tuple) -> _INPUT:
    kind = ev[0]
    if kind == "move":
        return _mouse_event(_MOUSE_MOVE_ABS, ev[1], ev[2])
    if kind == "down":
        return _mouse_event(_MOUSE_FLAGS[ev[1]][0])
    if kind == "up":
        return _mouse_event(_MOUSE_FLAGS[ev[1]][1])
    if kind == "wheel":
        dx, dy = ev[1], ev[2]
        return _mouse_event(_MOUSE_HWHEEL, data=dx * 120) if dx else _mouse_event(_MOUSE_WHEEL, data=dy * 120)
    raise ValueError(f"unknown mouse event {ev!r}")


def send_mouse(events: list) -> None:
    """Send mouse events in one go (see the module docstring for their form)."""
    batch = [_to_input(ev) for ev in events]
    arr = (_INPUT * len(batch))(*batch)
    if _user32.SendInput(len(batch), arr, ctypes.sizeof(_INPUT)) != len(batch):
        raise ActionError("Windows blocked the mouse input (is an elevated window under the pointer?)")


def type_text(text: str) -> None:
    """Type text as Unicode characters (newlines and tabs are pressed as keys by the caller)."""
    raw = text.encode("utf-16-le")
    units = [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]
    events = []
    for unit in units:
        for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
            ev = _INPUT()
            ev.type = _INPUT_KEYBOARD
            ev.ki = _KEYBDINPUT(0, unit, flags, 0, 0)
            events.append(ev)
    if not events:
        return
    arr = (_INPUT * len(events))(*events)
    sent = _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    if sent != len(events):
        raise ActionError("Windows blocked the keyboard input (is an elevated window focused?)")


# US-layout virtual-key codes, so shortcuts such as ctrl+minus work.
_OEM_VK = {
    ";": 0xBA, "=": 0xBB, "+": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
    "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}


def char_key(ch: str):
    """The pynput key for one character in a shortcut such as ctrl+s or ctrl+minus."""
    if ch.isascii() and ch.isalnum():
        return KeyCode.from_vk(ord(ch.upper()))
    if ch in _OEM_VK:
        return KeyCode.from_vk(_OEM_VK[ch])
    return KeyCode.from_char(ch)
