"""On-screen layers over the monitor Claude works on.

* board: an orange frame while Claude works, plus what Claude draws for you
  (boxes, markers, notes placed next to what they talk about, optional spotlight).
* fx: Claude's own pointer, which glides to where it acts, with click ripples,
  drag arrows and a tag saying what it is doing.
* hud: the status / answer card, placed where it covers nothing important.

Everything is drawn with Pillow into per-pixel-alpha layered windows
(UpdateLayeredWindow), so text is anti-aliased and shapes are translucent. The
windows are click-through, never take focus, stay out of the taskbar and are
excluded from screen capture (SetWindowDisplayAffinity), so Claude's screenshots
never contain them. Where Windows refuses that, they are hidden for a moment
around each screenshot instead.

All coordinates passed in are physical screen pixels.
"""
from __future__ import annotations

import ctypes
import math
import os
import queue
import re
import threading
import time
import traceback
from ctypes import wintypes
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ACCENT = (217, 119, 87)
CARD_BG = (28, 27, 25, 242)
TEXT = (240, 238, 230, 255)
MUTED = (165, 161, 152, 255)
TONES = {"busy": ACCENT, "listen": (127, 182, 133), "confirm": (232, 176, 75), "error": (229, 103, 90),
         "idle": (138, 135, 127), "done": (127, 182, 133)}

# --------------------------------------------------------------------- Win32
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_g32 = ctypes.WinDLL("gdi32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0004, 0x0010
WM_NCHITTEST, WM_MOUSEACTIVATE, WM_APP = 0x0084, 0x0021, 0x8000
WM_SETCURSOR, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN = 0x0020, 0x0200, 0x0201, 0x0202, 0x0204
HTTRANSPARENT, HTCLIENT, MA_NOACTIVATE = -1, 1, 3
GWL_EXSTYLE, IDC_CROSS, IDC_SIZEALL = -20, 32515, 32646
WM_RBUTTONUP, WM_CAPTURECHANGED = 0x0205, 0x0215
INK = (235, 64, 52)  # the user's pen
PM_REMOVE, QS_ALLINPUT = 0x0001, 0x04FF
ULW_ALPHA, AC_SRC_ALPHA = 0x02, 0x01


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]


def _sig(fn, args, res=wintypes.BOOL):
    fn.argtypes, fn.restype = args, res


_sig(_u32.DefWindowProcW, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], LRESULT)
_sig(_u32.RegisterClassExW, [ctypes.POINTER(_WNDCLASSEXW)], wintypes.ATOM)
_sig(_u32.CreateWindowExW, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                            wintypes.HINSTANCE, wintypes.LPVOID], wintypes.HWND)
_sig(_u32.ShowWindow, [wintypes.HWND, ctypes.c_int])
_sig(_u32.SetWindowPos, [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         wintypes.UINT])
_sig(_u32.UpdateLayeredWindow, [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                wintypes.COLORREF, ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD])
_sig(_u32.GetDC, [wintypes.HWND], wintypes.HDC)
_sig(_u32.ReleaseDC, [wintypes.HWND, wintypes.HDC], ctypes.c_int)
_sig(_u32.SetWindowDisplayAffinity, [wintypes.HWND, wintypes.DWORD])
_sig(_u32.PeekMessageW, [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT])
_sig(_u32.TranslateMessage, [ctypes.POINTER(wintypes.MSG)])
_sig(_u32.DispatchMessageW, [ctypes.POINTER(wintypes.MSG)], LRESULT)
_sig(_u32.MsgWaitForMultipleObjects, [wintypes.DWORD, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                                      wintypes.DWORD], wintypes.DWORD)
_sig(_u32.PostMessageW, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM])
_sig(_u32.MonitorFromPoint, [wintypes.POINT, wintypes.DWORD], wintypes.HMONITOR)
_sig(_u32.GetMonitorInfoW, [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)])
_sig(_g32.CreateCompatibleDC, [wintypes.HDC], wintypes.HDC)
_sig(_g32.CreateDIBSection, [wintypes.HDC, ctypes.POINTER(_BITMAPINFOHEADER), wintypes.UINT,
                             ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD], wintypes.HBITMAP)
_sig(_g32.SelectObject, [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ)
_sig(_g32.DeleteObject, [wintypes.HGDIOBJ])
_sig(_g32.DeleteDC, [wintypes.HDC])
_sig(_k32.GetModuleHandleW, [wintypes.LPCWSTR], wintypes.HMODULE)
_GetLong = getattr(_u32, "GetWindowLongPtrW", _u32.GetWindowLongW)
_SetLong = getattr(_u32, "SetWindowLongPtrW", _u32.SetWindowLongW)
_sig(_GetLong, [wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t)
_sig(_SetLong, [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t)
_sig(_u32.SetCapture, [wintypes.HWND], wintypes.HWND)
_sig(_u32.ReleaseCapture, [])
_sig(_u32.LoadCursorW, [wintypes.HINSTANCE, ctypes.c_void_p], wintypes.HANDLE)
_sig(_u32.GetCursorPos, [ctypes.POINTER(wintypes.POINT)])
_sig(_u32.SetCursor, [wintypes.HANDLE], wintypes.HANDLE)


def _monitor_info(x: int, y: int) -> tuple[tuple[int, int, int, int], float]:
    """Work area (without the taskbar) of the monitor at (x, y), and its scale factor."""
    hmon = _u32.MonitorFromPoint(wintypes.POINT(x, y), 2)  # MONITOR_DEFAULTTONEAREST
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    work = (x, y, x + 1920, y + 1040)
    if _u32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        r = info.rcWork
        work = (r.left, r.top, r.right, r.bottom)
    scale = 1.0
    try:
        dx, dy = wintypes.UINT(), wintypes.UINT()
        if ctypes.windll.shcore.GetDpiForMonitor(wintypes.HMONITOR(hmon), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
            scale = dx.value / 96
    except Exception:
        pass
    return work, max(1.0, scale)


def _monitor_work_at(x: int, y: int) -> Optional[tuple[int, int, int, int]]:
    """Work area of the monitor at (x, y), or None when no monitor is there (say it was unplugged)."""
    hmon = _u32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 0)  # MONITOR_DEFAULTTONULL
    if not hmon:
        return None
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not _u32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return None
    r = info.rcWork
    return (r.left, r.top, r.right, r.bottom)


_HANDLERS: dict = {}  # hwnd -> handler(hwnd, msg, lparam): the pen catcher and the two movable cards


def _wndproc(hwnd, msg, wparam, lparam):
    handler = _HANDLERS.get(hwnd)
    if handler is not None:
        r = handler(hwnd, msg, lparam)
        if r is not None:
            return r
    if msg == WM_NCHITTEST:
        return HTTRANSPARENT
    if msg == WM_MOUSEACTIVATE:
        return MA_NOACTIVATE
    return _u32.DefWindowProcW(hwnd, msg, wparam, lparam)


_WNDPROC_REF = WNDPROC(_wndproc)  # must outlive every window
_CLASS = "Claude4diveLayer"


def _register_class() -> wintypes.HINSTANCE:
    hinst = _k32.GetModuleHandleW(None)
    wc = _WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
    wc.lpfnWndProc = _WNDPROC_REF
    wc.hInstance = hinst
    wc.lpszClassName = _CLASS
    _u32.RegisterClassExW(ctypes.byref(wc))  # fails harmlessly if already registered
    return hinst


class _Layer:
    """One click-through, never-focused, per-pixel-alpha window."""

    def __init__(self, hinst, name: str):
        ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
        self.hwnd = _u32.CreateWindowExW(ex, _CLASS, name, WS_POPUP, 0, 0, 1, 1, None, None, hinst, None)
        if not self.hwnd:
            raise OSError(f"CreateWindowExW failed ({ctypes.get_last_error()})")
        try:
            self.excluded = bool(_u32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE))
        except Exception:
            self.excluded = False
        self.shown = False
        self.just_shown = False
        self.suppressed = False
        self.last: Optional[tuple[Image.Image, int, int]] = None

    def show(self, img: Image.Image, x: int, y: int) -> None:
        self.last = (img, x, y)
        if self.suppressed:
            return
        _update_layered(self.hwnd, img, x, y)
        if not self.shown:
            _u32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            self.shown = self.just_shown = True

    def hide(self) -> None:
        self.last = None
        if self.shown:
            _u32.ShowWindow(self.hwnd, SW_HIDE)
            self.shown = False

    def suppress(self, on: bool) -> None:
        self.suppressed = on
        if on and self.shown:
            _u32.ShowWindow(self.hwnd, SW_HIDE)
            self.shown = False
        elif not on and self.last is not None:
            self.show(*self.last)

    def raise_top(self) -> None:
        _u32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def set_click_through(self, on: bool) -> None:
        ex = _GetLong(self.hwnd, GWL_EXSTYLE)
        _SetLong(self.hwnd, GWL_EXSTYLE, (ex | WS_EX_TRANSPARENT) if on else (ex & ~WS_EX_TRANSPARENT))


def _update_layered(hwnd, img: Image.Image, x: int, y: int) -> None:
    w, h = img.size
    r, g, b, a = img.convert("RGBa").split()  # premultiplied, as UpdateLayeredWindow wants
    data = Image.merge("RGBA", (b, g, r, a)).tobytes()  # byte order BGRA
    screen = _u32.GetDC(None)
    mem = _g32.CreateCompatibleDC(screen)
    bmi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    hbmp = _g32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    try:
        if not hbmp or not bits:
            raise OSError("CreateDIBSection failed")
        ctypes.memmove(bits, data, len(data))
        old = _g32.SelectObject(mem, hbmp)
        blend = _BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
        ok = _u32.UpdateLayeredWindow(hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                                      ctypes.byref(wintypes.SIZE(w, h)), mem, ctypes.byref(wintypes.POINT(0, 0)),
                                      0, ctypes.byref(blend), ULW_ALPHA)
        _g32.SelectObject(mem, old)
        if not ok:
            raise OSError(f"UpdateLayeredWindow failed ({ctypes.get_last_error()})")
    finally:
        if hbmp:
            _g32.DeleteObject(hbmp)
        _g32.DeleteDC(mem)
        _u32.ReleaseDC(None, screen)


# ----------------------------------------------------------------- drawing
_FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
_fonts: dict = {}


def _font(size: float, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = (round(size), bold)
    if key not in _fonts:
        names = (["msyhbd.ttc", "msyh.ttc"] if bold else ["msyh.ttc"]) + ["simhei.ttf", "segoeui.ttf"]
        font = None
        for name in names:
            for index in (1, 0):  # 1 = Microsoft YaHei UI
                try:
                    font = ImageFont.truetype(os.path.join(_FONT_DIR, name), key[0], index=index)
                    break
                except Exception:
                    continue
            if font:
                break
        _fonts[key] = font or ImageFont.load_default(key[0])
    return _fonts[key]


_TOKEN = re.compile(r"[A-Za-z0-9_\-./:@#%&+=?~'’]+\s*|\s+|.")
_NO_LINE_START = set("，。、；：！？）》」』】,.;:!?)]%")


def _wrap(text: str, font, width: float, max_lines: int = 0) -> list[str]:
    lines: list[str] = []
    for para in (text or "").split("\n"):
        line = ""
        for tok in _TOKEN.findall(para):
            if not line and tok.isspace():
                continue
            if font.getlength(line + tok.rstrip()) <= width or tok in _NO_LINE_START or not line:
                if not line and font.getlength(tok) > width:  # one long word: break it anywhere
                    for ch in tok:
                        if line and font.getlength(line + ch) > width:
                            lines.append(line)
                            line = ""
                        line += ch
                    continue
                line += tok
            else:
                lines.append(line.rstrip())
                line = tok.lstrip()
        lines.append(line.rstrip())
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and font.getlength(last + "…") > width:
            last = last[:-1]
        lines[-1] = last + "…"
    return lines


def _rounded_mask(w: int, h: int, r: float, ss: int = 3) -> Image.Image:
    """Anti-aliased rounded-rectangle mask (drawn larger, then scaled down)."""
    m = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius=r * ss, fill=255)
    return m.resize((w, h), Image.Resampling.LANCZOS)


def _shadowed(w: int, h: int, r: float, s: float, fill=CARD_BG, border=(255, 255, 255, 28),
              border_w: float = 1.0) -> tuple[Image.Image, int]:
    """A card background with a soft drop shadow. Returns (image, margin around the card)."""
    m = round(30 * s)  # room for the blur below the card, which is shifted down
    img = Image.new("RGBA", (w + 2 * m, h + 2 * m), (0, 0, 0, 0))
    sh = Image.new("L", img.size, 0)
    ImageDraw.Draw(sh).rounded_rectangle((m, m + round(5 * s), m + w, m + h + round(5 * s)), radius=r, fill=110)
    sh = sh.filter(ImageFilter.GaussianBlur(10 * s))
    img.putalpha(sh)
    card = Image.new("RGBA", (w, h), fill)
    mask = _rounded_mask(w, h, r)
    card.putalpha(Image.eval(mask, lambda v: v * fill[3] // 255))
    if border:
        edge = Image.new("L", (w * 3, h * 3), 0)
        ImageDraw.Draw(edge).rounded_rectangle((0, 0, w * 3 - 1, h * 3 - 1), radius=r * 3, outline=255,
                                               width=max(3, round(3 * s * border_w)))
        edge = edge.resize((w, h), Image.Resampling.LANCZOS)
        line = Image.new("RGBA", (w, h), border[:3] + (0,))
        line.putalpha(Image.eval(edge, lambda v: v * border[3] // 255))
        card = Image.alpha_composite(card, line)
    img.alpha_composite(card, (m, m))
    return img, m


def _tag(text: str, s: float, color=ACCENT) -> Image.Image:
    """A small label in a shape's colour; dark letters on light colours."""
    color = tuple(color)[:3]
    lum = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
    return _pill(text, s, bg=color + (255,), fg=(25, 25, 25, 255) if lum > 170 else (255, 255, 255, 255), size=12.5)


def _pill(text: str, s: float, bg=ACCENT + (255,), fg=(255, 255, 255, 255), size: float = 13) -> Image.Image:
    font = _font(size * s, bold=True)
    pad_x, pad_y = round(9 * s), round(4 * s)
    tw = math.ceil(font.getlength(text))
    asc, desc = font.getmetrics()
    w, h = tw + 2 * pad_x, asc + desc + 2 * pad_y
    img = Image.new("RGBA", (w, h), bg[:3] + (0,))
    img.putalpha(Image.eval(_rounded_mask(w, h, h / 2), lambda v: v * bg[3] // 255))
    ImageDraw.Draw(img).text((pad_x, pad_y), text, font=font, fill=fg)
    return img


def _rect_overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _ease_out(t: float) -> float:
    return 1 - (1 - min(1.0, max(0.0, t))) ** 3


# ----------------------------------------------------------------- subtitles
SUBTITLE_SPOTS = ("bottom-center", "top-center")
SUBTITLE_BG = (14, 14, 13, 250)


def subtitle_image(v: dict, s: float, screen_w: int) -> tuple[Image.Image, int, int, int]:
    """Claude's line as a subtitle: centred text in a dark box with a coloured frame.

    Returns (image, shadow margin, box width, box height)."""
    tone = TONES.get(v.get("tone", "idle"), TONES["idle"])
    pad_x, pad_y = round(28 * s), round(14 * s)
    max_inner = min(round(980 * s), int(screen_w * 0.62)) - 2 * pad_x
    rows: list[tuple[str, ImageFont.FreeTypeFont, tuple, int]] = []
    status = v.get("status", "")
    if status:
        rows.append((status, _font(13 * s, bold=True), tone + (255,), 0))
    if v.get("heard"):
        f = _font(15 * s)
        rows += [(l, f, MUTED, round(6 * s) if i == 0 else 0)
                 for i, l in enumerate(_wrap(v["heard"], f, max_inner, max_lines=2))]
    if v.get("body"):
        f = _font(22 * s, bold=v.get("kind") == "confirm")
        color = TONES["error"] + (255,) if v.get("kind") == "error" else TEXT
        rows += [(l, f, color, round(8 * s) if i == 0 else 0)
                 for i, l in enumerate(_wrap(v["body"], f, max_inner, max_lines=6))]
    if v.get("hint"):
        f = _font(13.5 * s)
        rows += [(l, f, MUTED, round(8 * s) if i == 0 else 0) for i, l in enumerate(_wrap(v["hint"], f, max_inner))]
    widths = [math.ceil(f.getlength(text)) for text, f, _, _ in rows] or [0]
    heights = [gap + round(sum(f.getmetrics()) * 1.3) for _, f, _, gap in rows]
    w = max(widths) + 2 * pad_x
    if v.get("body"):
        w = max(w, round(360 * s))  # an answer gets a box of some presence, even when it is short
    h = sum(heights) + 2 * pad_y
    img, m = _shadowed(w, h, round(12 * s), s, fill=SUBTITLE_BG, border=tone + (235,), border_w=2.2)
    d = ImageDraw.Draw(img)
    y = m + pad_y
    for (text, f, color, gap), tw, hgt in zip(rows, widths, heights):
        d.text((m + (w - tw) // 2, y + gap), text, font=f, fill=color)
        y += hgt
    return img, m, w, h


# ----------------------------------------------------------------- notes board
NOTES_MAX_SHOWN = 12


def notes_image(title: str, items: list[str], s: float, jobs: Optional[list[str]] = None
                ) -> tuple[Image.Image, int, int, int]:
    """The pinned notes card, with background jobs at the bottom.
    Returns (image, shadow margin, card width, card height)."""
    jobs = jobs or []
    width = round(380 * s)
    pad_x, pad_y = round(16 * s), round(12 * s)
    inner = width - 2 * pad_x
    tf, f, nf = _font(13 * s, bold=True), _font(15 * s), _font(15 * s, bold=True)
    rows: list[tuple[str, str, int]] = []  # (number, text, gap above)
    shown = items[-NOTES_MAX_SHOWN:]
    first = len(items) - len(shown) + 1
    num_w = math.ceil(nf.getlength(f"{len(items)}."))+ round(6 * s)
    for i, item in enumerate(shown):
        for j, line in enumerate(_wrap(item, f, inner - num_w, max_lines=4)):
            rows.append((f"{first + i}." if j == 0 else "", line, round(6 * s) if j == 0 and i else 0))
    lh = round(sum(f.getmetrics()) * 1.3)
    th = round(sum(tf.getmetrics()) * 1.4) if items else 0
    more = len(items) - len(shown)
    jf = _font(13.5 * s)
    jlh = round(sum(jf.getmetrics()) * 1.35)
    job_lines: list[tuple[str, bool]] = []  # (text, is headline)
    for j in jobs[:3]:
        head, _, detail = j.partition("\n")
        job_lines += [(ln, True) for ln in _wrap(head, jf, inner - round(18 * s), max_lines=1)]
        job_lines += [(ln, False) for ln in _wrap(detail, jf, inner - round(18 * s), max_lines=1)]
    jh = (round(10 * s) if items else 0) + jlh * len(job_lines)
    h = 2 * pad_y + th + sum(lh + g for _, _, g in rows) + (lh if more else 0) + (jh if job_lines else 0)
    img, m = _shadowed(width, h, round(12 * s), s, border=ACCENT + (200,), border_w=1.6)
    d = ImageDraw.Draw(img)
    if items:
        d.text((m + pad_x, m + pad_y), title or "笔记", font=tf, fill=ACCENT + (255,))
    y = m + pad_y + th
    if more:
        d.text((m + pad_x, y), f"（前面还有 {more} 条）", font=_font(13 * s), fill=MUTED)
        y += lh
    for num, line, gap in rows:
        y += gap
        if num:
            d.text((m + pad_x, y), num, font=nf, fill=ACCENT + (255,))
        d.text((m + pad_x + num_w, y), line, font=f, fill=TEXT)
        y += lh
    if job_lines:
        if items:
            y += round(4 * s)
            d.line((m + pad_x, y, m + width - pad_x, y), fill=(255, 255, 255, 40), width=1)
            y += round(6 * s)
        dot = round(4 * s)
        for line, head in job_lines:
            d.text((m + pad_x + round(18 * s), y), line, font=jf, fill=TEXT if head else MUTED)
            if head:
                cy = y + jlh // 2 - round(2 * s)
                d.ellipse((m + pad_x + 2 * dot - dot, cy - dot, m + pad_x + 2 * dot + dot, cy + dot),
                          fill=TONES["busy"] + (255,))
            y += jlh
    return img, m, width, h


# ----------------------------------------------------------------- drawing helpers
HIGHLIGHT, HIGHLIGHT_EDGE = (255, 214, 10), (255, 196, 0)
MAX_DRAWN = 60  # items per layer when Claude keeps adding
_HOLE_KINDS = ("box", "highlight", "circle")  # what a spotlight leaves undimmed


def _dashes(pts: list, on: float, off: float) -> list[list[tuple[float, float]]]:
    """Split a polyline into dash pieces of length on, with gaps of length off."""
    out, cur, left, drawing = [], [pts[0]], on, True
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        seg = math.hypot(bx - ax, by - ay)
        pos = 0.0
        while seg - pos > left:
            pos += left
            t = pos / seg if seg else 0
            p = (ax + (bx - ax) * t, ay + (by - ay) * t)
            if drawing:
                cur.append(p)
                out.append(cur)
            cur = [p]
            drawing, left = not drawing, off if drawing else on
        left -= seg - pos
        if drawing:
            cur.append((bx, by))
        else:
            cur = [(bx, by)]
    if drawing and len(cur) >= 2:
        out.append(cur)
    return out


def _stroke(md: ImageDraw.ImageDraw, pts: list, width: float, dash: bool = False) -> None:
    """A line through pts on a mask, with round ends; dashed if asked."""
    width = max(1, round(width))
    pieces = _dashes(pts, on=width * 2.4, off=width * 2.6) if dash else [pts]
    r = width / 2
    for piece in pieces:
        if len(piece) < 2:
            continue
        md.line(piece, fill=255, width=width, joint="curve")
        for x, y in (piece[0], piece[-1]):
            md.ellipse((x - r, y - r, x + r, y + r), fill=255)


def _valid_place(place):
    """A remembered card position, or None if it does not look like one: (fx, fy, edge, monitor), where fx
    and fy are fractions of that monitor's work area and monitor is its work area when the card was dropped
    (None in places saved before cards could move to another monitor: the monitor Claude works on)."""
    try:
        fx, fy, edge, *rest = place
        mon = None
        if rest and rest[0] is not None:
            mon = tuple(int(v) for v in rest[0])
            if len(mon) != 4 or mon[2] <= mon[0] or mon[3] <= mon[1]:
                return None
        if len(rest) <= 1 and 0 <= float(fx) <= 1 and 0 <= float(fy) <= 1 and edge in ("top", "bottom"):
            return float(fx), float(fy), edge, mon
    except (TypeError, ValueError):
        pass
    return None


# ----------------------------------------------------------------- overlay
class Overlay:
    def __init__(self, left: int, top: int, width: int, height: int, hud: bool = True,
                 hud_pos: str = "bottom-center", places: Optional[dict] = None):
        self.left, self.top, self.width, self.height = left, top, width, height
        self.hud_enabled = hud
        self.hud_pos = hud_pos
        # Where you dragged the subtitle card ("card") and the notes card ("notes"), as fractions of the
        # work area: (x, y, edge). The subtitle keeps its centre x and its top or bottom edge; the notes
        # card its top-left corner. None: the default spot.
        places = places or {}
        self.places = {k: _valid_place(places.get(k)) for k in ("card", "notes")}
        self.on_moved = None  # callback(name, place or None) after you move or reset a card
        self.ok = False
        self.capture_safe = False  # True when Windows keeps every layer out of screenshots
        self.has_annotations = False
        self.has_kept = False
        self.pen_on = False
        self.on_pen = None  # callback(on) when pen mode changes
        self._ink_lock = threading.Lock()
        self._strokes: list[list[tuple[int, int]]] = []
        self.ink_gen = 0  # goes up whenever your strokes change
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._ready = threading.Event()
        self._wake_hwnd = None
        threading.Thread(target=self._run, name="overlay", daemon=True).start()
        self._ready.wait(5)

    # Thread-safe API ------------------------------------------------------
    def _put(self, *cmd) -> None:
        self._q.put(cmd)
        if self._wake_hwnd:
            _u32.PostMessageW(self._wake_hwnd, WM_APP, 0, 0)

    def set_active(self, active: bool) -> None:
        self._put("active", bool(active))

    def pointer(self, x: int, y: int) -> float:
        """Glide Claude's pointer to (x, y). Returns how long the glide takes, in seconds."""
        self._put("pointer", x, y)
        return 0.14 if self.ok else 0.0

    def ring(self, x: int, y: int) -> None:
        self._put("ring", x, y)

    def drag(self, x0: int, y0: int, x1: int, y1: int) -> None:
        self._put("drag", x0, y0, x1, y1)

    def set_action(self, text: str) -> None:
        """Tag next to Claude's pointer saying what it is doing."""
        self._put("action", text)

    def clear_marks(self) -> None:
        self._put("clear_marks")

    def annotate(self, items: list[dict], spotlight: bool = False, ttl: float = 120.0, keep: bool = False,
                 append: bool = False) -> None:
        """items: {"kind": one of KINDS, "region": (x0,y0,x1,y1), "point": (x,y), "from": (x,y),
        "points": [(x,y), ...], "text": str, and optional style: "color"/"fill": (r,g,b),
        "fill_opacity": 0..1, "width": 1..12, "dash": bool, "size": font size}, in screen pixels.
        keep: stays until cleared, instead of going away when Claude acts or you give a new instruction.
        append: add to what is drawn on that layer instead of replacing it."""
        if keep:
            self.has_kept = bool(items) or (append and self.has_kept)
        else:
            self.has_annotations = bool(items) or (append and self.has_annotations)
        self._put("annotate", list(items), bool(spotlight), float(ttl), bool(keep), bool(append))

    def clear_annotations(self, everything: bool = False) -> None:
        """The passing drawings; with everything, also the kept ones and your pen strokes.
        Always sent: the overlay thread checks whether anything is drawn, so a stale flag here
        can never leave a drawing on the screen."""
        self.has_annotations = False
        if everything:
            self.has_kept = False
            with self._ink_lock:
                self._strokes = []
            self.ink_gen += 1
        self._put("clear_ann", everything)

    # Notes board: a card pinned in a corner that keeps short notes until they are removed.
    def notes(self, title: str, items: list[str]) -> None:
        self._put("notes", title, list(items))

    def set_notes_visible(self, on: bool) -> None:
        self._put("notes_visible", bool(on))

    def board_jobs(self, lines: list[str]) -> None:
        """Background jobs, shown at the bottom of the notes card (first line of each is the headline)."""
        self._put("jobs", list(lines))

    # Your pen: in pen mode the mouse draws on the screen instead of clicking.
    def set_pen(self, on: bool) -> None:
        self.pen_on = bool(on)
        self._put("pen", self.pen_on)
        if self.on_pen:
            self.on_pen(self.pen_on)

    def toggle_pen(self) -> bool:
        self.set_pen(not self.pen_on)
        return self.pen_on

    def clear_ink(self) -> None:
        with self._ink_lock:
            had = bool(self._strokes)
            self._strokes = []
        if had:
            self.ink_gen += 1
            self._put("ink_changed")

    def has_ink(self) -> bool:
        with self._ink_lock:
            return any(len(st) > 1 for st in self._strokes)

    def ink_strokes(self) -> list[list[tuple[int, int]]]:
        """Your pen strokes in screen pixels, for drawing them onto Claude's screenshots."""
        with self._ink_lock:
            return [list(st) for st in self._strokes if len(st) > 1]

    def hud(self, view: dict) -> None:
        """view: status, tone, heard, body, kind, hint, visible."""
        self._put("hud", view)

    def set_hud_enabled(self, on: bool) -> None:
        self.hud_enabled = on
        self._put("hud_enabled")

    def hide_for_capture(self, hidden: bool) -> None:
        """Fallback when capture exclusion isn't available: hide everything around a screenshot."""
        if self.capture_safe or not self.ok:
            return
        done = threading.Event()
        self._put("capture_hide", hidden, done)
        done.wait(0.5)

    # Overlay thread ---------------------------------------------------------
    def _run(self) -> None:
        try:
            hinst = _register_class()
            self.board = _Layer(hinst, "Claude4dive board")
            self.catcher = _Layer(hinst, "Claude4dive pen")  # takes the mouse in pen mode
            self.ink = _Layer(hinst, "Claude4dive ink")
            self.note_card = _Layer(hinst, "Claude4dive notes")
            self.fx = _Layer(hinst, "Claude4dive pointer")
            self.card = _Layer(hinst, "Claude4dive HUD")
            self.layers = (self.board, self.catcher, self.ink, self.note_card, self.fx, self.card)  # bottom to top
            self.capture_safe = all(layer.excluded for layer in self.layers)
            self._cross = _u32.LoadCursorW(None, ctypes.c_void_p(IDC_CROSS))
            self._move_cursor = _u32.LoadCursorW(None, ctypes.c_void_p(IDC_SIZEALL))
            _HANDLERS[self.catcher.hwnd] = self._pen_event
            _HANDLERS[self.card.hwnd] = lambda h, m, lp: self._drag_event("card", h, m)
            _HANDLERS[self.note_card.hwnd] = lambda h, m, lp: self._drag_event("notes", h, m)
            self.work, self.s = _monitor_info(self.left + self.width // 2, self.top + self.height // 2)
            self._wake_hwnd = self.board.hwnd
        except Exception:
            traceback.print_exc()
            self._ready.set()
            return
        self.ok = True
        self._ready.set()

        self.active = False
        self.inactive_since = time.monotonic()
        self.ann: list[dict] = []
        self.ann_kept: list[dict] = []
        self.spot_pass = self.spot_kept = False  # spotlight asked for by the passing / kept drawing
        self.ann_until = 0.0
        # The two cards you can drag: on-screen (x, y, w, h, margin), whether they take the mouse
        # (only while Claude is not acting), and the grab offset during a drag.
        self.mv = {k: {"geom": None, "grab": False, "drag": None} for k in ("card", "notes")}
        self.ann_rects: list[tuple] = []
        self.notes_title, self.notes_items, self.notes_shown = "笔记", [], True
        self.jobs: list[str] = []
        self.notes_rect: Optional[tuple] = None
        self.drawing = False
        self.ink_dirty = False
        self.ptr: Optional[list[float]] = None  # current pointer position
        self.ptr_from = self.ptr_to = None
        self.ptr_t0 = 0.0
        self.ripples: list[tuple] = []  # (x, y, t0)
        self.drags: list[tuple] = []  # (x0, y0, x1, y1, t0)
        self.action, self.action_t = "", 0.0
        self.view: dict = {}
        self.timers: list[tuple] = []
        dirty = {"board", "fx", "card", "ink", "notes"}
        msg = wintypes.MSG()
        while True:
            try:
                while _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    _u32.TranslateMessage(ctypes.byref(msg))
                    _u32.DispatchMessageW(ctypes.byref(msg))
                now = time.monotonic()
                while True:
                    try:
                        dirty |= self._command(self._q.get_nowait(), now)
                    except queue.Empty:
                        break
                for t, fn in [t for t in self.timers if t[0] <= now]:
                    self.timers.remove((t, fn))
                    fn()
                if self.ann and now > self.ann_until:
                    self.ann, self.has_annotations, self.spot_pass = [], False, False
                    dirty |= {"board", "card"}
                if self.ink_dirty:
                    self.ink_dirty = False
                    dirty.add("ink")
                if self.action and now - self.action_t > 3.0:
                    self.action = ""
                    dirty.add("fx")
                animating = self._animating(now)
                if animating or (self.ptr and not self.active):
                    dirty.add("fx")
                if "board" in dirty:
                    self._render_board()
                if "fx" in dirty:
                    self._render_fx(now)
                if "ink" in dirty:
                    self._render_ink()
                if "notes" in dirty:
                    self._render_notes()
                if "card" in dirty:
                    self._render_card()
                if any(layer.just_shown for layer in self.layers):
                    for layer in self.layers:  # keep the stacking order, bottom to top
                        layer.just_shown = False
                        if layer.shown:
                            layer.raise_top()
                self._sync_card_grab()
                dirty = set()
                timeout = 16 if (animating or self.timers or self.drawing) else 250
                _u32.MsgWaitForMultipleObjects(0, None, False, timeout, QS_ALLINPUT)
            except Exception:
                traceback.print_exc()
                time.sleep(0.5)
                dirty = {"board", "fx", "card", "ink", "notes"}

    def _command(self, cmd: tuple, now: float) -> set:
        kind = cmd[0]
        if kind == "active":
            self.active = cmd[1]
            if not self.active:
                self.inactive_since = now
                self.ripples.clear()
                self.drags.clear()
            return {"board", "fx", "card"}
        if kind == "pointer":
            _, x, y = cmd
            if self.ptr is None:
                self.ptr = [float(x), float(y)]
                self.ptr_from = self.ptr_to = (x, y)
            else:
                self.ptr_from, self.ptr_to = tuple(self.ptr), (x, y)
            self.ptr_t0 = now
            return {"fx", "card"}
        if kind == "ring":
            self.ripples.append((cmd[1], cmd[2], now))
            return {"fx"}
        if kind == "drag":
            self.drags.append((*cmd[1:5], now))
            return {"fx"}
        if kind == "action":
            self.action, self.action_t = cmd[1], now
            return {"fx"}
        if kind == "clear_marks":
            self.ripples.clear()
            self.drags.clear()
            return {"fx"}
        if kind == "annotate":
            _, items, spotlight, ttl, keep, append = cmd
            spot = spotlight and any(i["kind"] in _HOLE_KINDS for i in items)
            if keep:
                self.ann_kept = (self.ann_kept + items)[-MAX_DRAWN:] if append else items
                self.spot_kept = spot or (append and self.spot_kept)
            else:
                self.ann = (self.ann + items)[-MAX_DRAWN:] if append else items
                self.ann_until = now + ttl
                self.spot_pass = spot or (append and self.spot_pass)
            return {"board", "card"}
        if kind == "clear_ann":
            everything = cmd[1]
            if everything:
                self.ann, self.ann_kept = [], []
                self.spot_pass = self.spot_kept = False
                return {"board", "card", "ink"}
            if not self.ann:
                return set()  # nothing passing on screen: no redraw
            self.ann, self.spot_pass = [], False
            return {"board", "card"}
        if kind == "place_reset":
            return {"card", "notes"}
        if kind == "notes":
            _, self.notes_title, self.notes_items = cmd
            return {"notes", "card"}
        if kind == "notes_visible":
            self.notes_shown = cmd[1]
            return {"notes", "card"}
        if kind == "jobs":
            self.jobs = cmd[1]
            return {"notes", "card"}
        if kind == "ink_changed":
            return {"ink"}
        if kind == "pen":
            if not cmd[1] and self.drawing:
                self.drawing = False
                _u32.ReleaseCapture()
            return {"ink", "card"}
        if kind == "hud":
            self.view = cmd[1] or {}
            return {"card"}
        if kind == "hud_enabled":
            return {"card"}
        if kind == "capture_hide":
            _, hidden, done = cmd
            for layer in self.layers:
                layer.suppress(hidden)
            self.timers.append((now + (0.04 if hidden else 0.0), done.set))  # let the compositor catch up
            return set()
        return set()

    def _animating(self, now: float) -> bool:
        self.ripples = [r for r in self.ripples if now - r[2] < 0.5]
        self.drags = [d for d in self.drags if now - d[4] < 0.9]
        gliding = self.ptr is not None and now - self.ptr_t0 < 0.16
        fading = self.ptr is not None and not self.active and now - self.inactive_since < 1.6
        return bool(self.ripples or self.drags or gliding or fading)

    # ----- board: frame, annotations, spotlight
    def _render_board(self) -> None:
        items = self.ann_kept + self.ann
        spotlight = (self.spot_kept and bool(self.ann_kept)) or (self.spot_pass and bool(self.ann))
        if not self.active and not items:
            self.ann_rects = []
            self.board.hide()
            return
        s = self.s
        w, h = self.width, self.height - 1  # one pixel short so Windows never treats it as a full-screen app
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        boxes = [self._local_rect(i["region"]) for i in items if i["kind"] in _HOLE_KINDS]
        if spotlight:
            d.rectangle((0, 0, w, h), fill=(0, 0, 0, 105))
            pad = round(6 * s)
            for x0, y0, x1, y1 in boxes:
                d.rounded_rectangle((x0 - pad, y0 - pad, x1 + pad, y1 + pad), radius=round(10 * s), fill=(0, 0, 0, 0))
        if self.active:  # soft orange frame
            depth = max(6, round(9 * s))
            for i in range(depth):
                alpha = round(230 * (1 - i / depth) ** 2)
                d.rectangle((i, i, w - 1 - i, h - 1 - i), outline=ACCENT + (alpha,))
        rects: list[tuple] = []
        for item in items:  # in the order drawn, so a later shape lies on top of an earlier one
            if item["kind"] != "note":
                try:
                    rects.append(self._draw_item(img, item))
                except Exception:
                    traceback.print_exc()
        for item in items:
            if item["kind"] == "note":
                rects.append(self._draw_note(img, item, rects))
        self.ann_rects = [(r[0] + self.left, r[1] + self.top, r[2] + self.left, r[3] + self.top) for r in rects if r]
        if self.active or spotlight:
            self.board.show(img, self.left, self.top)
            return
        bbox = img.getbbox()
        if not bbox:
            self.board.hide()
            return
        self.board.show(img.crop(bbox), self.left + bbox[0], self.top + bbox[1])

    def _local_rect(self, r) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = r
        return x0 - self.left, y0 - self.top, x1 - self.left, y1 - self.top

    def _local_pt(self, p) -> tuple[int, int]:
        return p[0] - self.left, p[1] - self.top

    # ----- drawing: one item
    def _draw_item(self, img: Image.Image, it: dict):
        k, label = it["kind"], it.get("text", "")
        if k == "box":
            return self._draw_box(img, self._local_rect(it["region"]), label, it)
        if k == "highlight":
            return self._draw_highlight(img, self._local_rect(it["region"]), label, it)
        if k == "circle":
            return self._draw_circle(img, self._local_rect(it["region"]), label, it)
        if k == "point":
            return self._draw_point(img, self._local_pt(it["point"]), label, it)
        if k == "arrow":
            return self._draw_arrow(img, self._local_pt(it["from"]), self._local_pt(it["point"]), label, it)
        if k == "line":
            return self._draw_line(img, self._local_pt(it["from"]), self._local_pt(it["point"]), label, it)
        if k in ("pen", "polygon"):
            return self._draw_path(img, [self._local_pt(p) for p in it["points"]], label, it, closed=k == "polygon")
        if k == "text":
            return self._draw_text(img, self._local_pt(it["point"]), it)
        return None

    def _style(self, it: dict, color=ACCENT, width: float = 3, fill_opacity: float = 1.0):
        """(line RGBA, line width in screen px, fill RGBA or None, dashed) for an item."""
        op = it.get("opacity")
        stroke = tuple(it.get("color") or color)[:3] + (255 if op is None else round(255 * float(op)),)
        w = max(1, round(float(it.get("width") or width) * self.s))
        fill = None
        if it.get("fill") is not None:
            a = it.get("fill_opacity")
            fill = tuple(it["fill"])[:3] + (round(255 * (fill_opacity if a is None else float(a))),)
        return stroke, w, fill, bool(it.get("dash"))

    def _paint(self, img: Image.Image, bounds, fill_rgba, fill_fn, stroke_rgba, stroke_fn) -> None:
        """Anti-aliased drawing: each function draws white on a supersampled mask covering
        bounds (local pixels); the masks are coloured and laid on img, fill first."""
        x0, y0 = max(0, math.floor(bounds[0])), max(0, math.floor(bounds[1]))
        x1, y1 = min(img.width, math.ceil(bounds[2])), min(img.height, math.ceil(bounds[3]))
        w, h = x1 - x0, y1 - y0
        if w <= 0 or h <= 0:
            return
        ss = 3 if w * h <= 1_000_000 else 2 if w * h <= 4_000_000 else 1
        tf = lambda p: ((p[0] - x0) * ss, (p[1] - y0) * ss)  # noqa: E731
        for rgba, fn in ((fill_rgba, fill_fn), (stroke_rgba, stroke_fn)):
            if rgba is None or fn is None or rgba[3] <= 0:
                continue
            m = Image.new("L", (w * ss, h * ss), 0)
            fn(ImageDraw.Draw(m), tf, ss)
            if ss > 1:
                m = m.resize((w, h), Image.Resampling.LANCZOS)
            if rgba[3] < 255:
                m = m.point(lambda v, a=rgba[3]: v * a // 255)
            layer = Image.new("RGBA", (w, h), tuple(rgba[:3]) + (0,))
            layer.putalpha(m)
            img.alpha_composite(layer, (x0, y0))

    def _label_above(self, img: Image.Image, rect, label: str, color=ACCENT):
        """A small label just above a shape (below it at the top edge); returns the bounds of both."""
        s = self.s
        x0, y0, x1, y1 = rect
        if not label:
            return rect
        p = _tag(label, s, color)
        px = max(0, min(x0, img.width - p.width))
        py = y0 - p.height - round(6 * s)
        if py < 0:
            py = y0 + round(6 * s)
            px = max(0, min(x0 + round(6 * s), img.width - p.width))
        img.alpha_composite(p, (px, py))
        return (min(x0, px), min(y0, py), max(x1, px + p.width), max(y1, py + p.height))

    def _draw_box(self, img: Image.Image, rect, label: str, it: dict):
        """A rectangle with a crisp line, optionally filled or dashed."""
        color, lw, fill, dash = self._style(it)
        x0, y0, x1, y1 = rect
        r = min(round(3 * self.s), (x1 - x0) // 2, (y1 - y0) // 2)
        pad = lw + 2

        def fill_fn(md, tf, ss):
            md.rounded_rectangle((*tf((x0, y0)), *tf((x1, y1))), radius=r * ss, fill=255)

        def stroke_fn(md, tf, ss):
            if dash:
                path = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
                _stroke(md, [tf(p) for p in path], lw * ss, dash=True)
            else:  # centre the line on the edge of region
                h = lw / 2
                md.rounded_rectangle((*tf((x0 - h, y0 - h)), *tf((x1 + h, y1 + h))), radius=(r + h) * ss,
                                     outline=255, width=lw * ss)
        self._paint(img, (x0 - pad, y0 - pad, x1 + pad, y1 + pad), fill, fill_fn, color, stroke_fn)
        return self._label_above(img, rect, label, color[:3])

    def _draw_circle(self, img: Image.Image, rect, label: str, it: dict):
        """An ellipse filling region (a circle when the region is square)."""
        color, lw, fill, dash = self._style(it)
        x0, y0, x1, y1 = rect
        pad = lw + 2

        def fill_fn(md, tf, ss):
            md.ellipse((*tf((x0, y0)), *tf((x1, y1))), fill=255)

        def stroke_fn(md, tf, ss):
            if dash:
                cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
                n = max(48, round((rx + ry) / 4))
                path = [(cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n))
                        for i in range(n + 1)]
                _stroke(md, [tf(p) for p in path], lw * ss, dash=True)
            else:  # centre the line on the edge of region
                h = lw / 2
                md.ellipse((*tf((x0 - h, y0 - h)), *tf((x1 + h, y1 + h))), outline=255, width=lw * ss)
        self._paint(img, (x0 - pad, y0 - pad, x1 + pad, y1 + pad), fill, fill_fn, color, stroke_fn)
        return self._label_above(img, rect, label, color[:3])

    def _draw_point(self, img: Image.Image, pt, label: str, it: dict):
        s = self.s
        color = tuple(it.get("color") or ACCENT)[:3]
        op = it.get("opacity")
        x, y = pt
        R = round(16 * s)
        ss = 3
        size = 2 * R + 2
        m = Image.new("L", (size * ss, size * ss), 0)
        md = ImageDraw.Draw(m)
        c = size * ss / 2
        md.ellipse((c - R * ss, c - R * ss, c + R * ss, c + R * ss), fill=40, outline=255, width=round(3 * s * ss))
        md.ellipse((c - 4 * s * ss, c - 4 * s * ss, c + 4 * s * ss, c + 4 * s * ss), fill=255)
        m = m.resize((size, size), Image.Resampling.LANCZOS)
        if op is not None:
            m = m.point(lambda v, a=round(255 * float(op)): v * a // 255)
        layer = Image.new("RGBA", (size, size), color + (0,))
        layer.putalpha(m)
        ox, oy = x - size // 2, y - size // 2
        img.alpha_composite(layer, (max(0, ox), max(0, oy)), (max(0, -ox), max(0, -oy)))
        rect = (x - R, y - R, x + R, y + R)
        if label:
            p = _tag(label, s, color)
            px = x + R + round(6 * s)
            if px + p.width > img.width:
                px = x - R - round(6 * s) - p.width
            py = max(0, min(y - p.height // 2, img.height - p.height))
            img.alpha_composite(p, (max(0, px), py))
            rect = (min(rect[0], px), min(rect[1], py), max(rect[2], px + p.width), max(rect[3], py + p.height))
        return rect

    def _label_at(self, img: Image.Image, x: int, y: int, label: str, rect: tuple, color=ACCENT) -> tuple:
        p = _tag(label, self.s, color)
        px = max(0, min(x, img.width - p.width))
        py = max(0, min(y, img.height - p.height))
        img.alpha_composite(p, (px, py))
        return (min(rect[0], px), min(rect[1], py), max(rect[2], px + p.width), max(rect[3], py + p.height))

    def _draw_highlight(self, img: Image.Image, rect, label: str, it: dict):
        s = self.s
        x0, y0, x1, y1 = rect
        fill = tuple(it.get("fill") or it.get("color") or HIGHLIGHT)[:3]
        a = it.get("fill_opacity", it.get("opacity"))
        alpha = round(255 * (0.3 if a is None else float(a)))
        edge = tuple(it.get("color") or (it.get("fill") or HIGHLIGHT_EDGE))[:3]
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle((x0, y0, x1, y1), radius=round(4 * s), fill=fill + (alpha,),
                                                outline=edge + (210,), width=max(1, round(1.5 * s)))
        img.alpha_composite(layer)
        out = (x0, y0, x1, y1)
        if label:  # after the end of the marked text, so it covers nothing
            tag = _tag(label, s, edge)
            if x1 + round(8 * s) + tag.width <= img.width:
                out = self._label_at(img, x1 + round(8 * s), (y0 + y1 - tag.height) // 2, label, out, edge)
            else:
                out = self._label_at(img, x0, y1 + round(6 * s), label, out, edge)
        return out

    def _draw_arrow(self, img: Image.Image, start, end, label: str, it: dict):
        """Like Snipaste's arrow: a shaft that widens from the tail to a solid head (uniform if dashed)."""
        s = self.s
        color, lw, _, dash = self._style(it, width=4)
        (x0, y0), (x1, y1) = start, end
        length = math.hypot(x1 - x0, y1 - y0) or 1.0
        ux, uy = (x1 - x0) / length, (y1 - y0) / length
        nx, ny = -uy, ux
        head = min(max(16 * s, lw * 3.6), length * 0.6)
        half = head * 0.42  # half the head's width
        bx, by = x1 - ux * head, y1 - uy * head  # where the head starts
        pad = head + lw

        def stroke_fn(md, tf, ss):
            if dash:
                _stroke(md, [tf((x0, y0)), tf((bx + ux * 2, by + uy * 2))], lw * ss, dash=True)
            else:
                t0, t1 = lw * 0.25, lw * 0.6
                md.polygon([tf((x0 + nx * t0, y0 + ny * t0)), tf((bx + nx * t1, by + ny * t1)),
                            tf((bx - nx * t1, by - ny * t1)), tf((x0 - nx * t0, y0 - ny * t0))], fill=255)
            md.polygon([tf((x1, y1)), tf((bx + nx * half, by + ny * half)), tf((bx + ux * head * 0.12, by + uy * head * 0.12)),
                        tf((bx - nx * half, by - ny * half))], fill=255)
        self._paint(img, (min(x0, x1) - pad, min(y0, y1) - pad, max(x0, x1) + pad, max(y0, y1) + pad),
                    None, None, color, stroke_fn)
        out = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if label:  # at the tail, away from what the arrow points at
            out = self._label_at(img, x0 - round(10 * s) if x0 <= x1 else x0 - round(60 * s),
                                 y0 - round(34 * s) if y0 >= y1 else y0 + round(8 * s), label, out, color[:3])
        return out

    def _draw_line(self, img: Image.Image, start, end, label: str, it: dict):
        s = self.s
        color, lw, _, dash = self._style(it, width=4)
        (x0, y0), (x1, y1) = start, end
        pad = lw + 2
        self._paint(img, (min(x0, x1) - pad, min(y0, y1) - pad, max(x0, x1) + pad, max(y0, y1) + pad), None, None,
                    color, lambda md, tf, ss: _stroke(md, [tf((x0, y0)), tf((x1, y1))], lw * ss, dash=dash))
        out = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if label:
            out = self._label_at(img, (x0 + x1) // 2 + round(8 * s), (y0 + y1) // 2 - round(30 * s), label, out,
                                 color[:3])
        return out

    def _draw_path(self, img: Image.Image, pts: list, label: str, it: dict, closed: bool = False):
        """pen: a freehand line (filled as a closed shape when it has a fill). polygon: closed."""
        s = self.s
        if len(pts) < 2:
            return None
        color, lw, fill, dash = self._style(it, width=3 if closed else 4)
        closed = closed or fill is not None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        pad = lw + 2
        path = pts + [pts[0]] if closed and pts[0] != pts[-1] else pts

        def fill_fn(md, tf, ss):
            md.polygon([tf(p) for p in pts], fill=255)
        self._paint(img, (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad), fill if len(pts) >= 3 else None,
                    fill_fn, color, lambda md, tf, ss: _stroke(md, [tf(p) for p in path], lw * ss, dash=dash))
        out = (min(xs), min(ys), max(xs), max(ys))
        if label:
            if closed:
                out = self._label_above(img, out, label, color[:3])
            else:
                out = self._label_at(img, pts[-1][0] + round(8 * s), pts[-1][1] - round(14 * s), label, out,
                                     color[:3])
        return out

    def _draw_text(self, img: Image.Image, pt, it: dict):
        """Words written straight on the screen like a Snipaste text box: pt is their top-left corner.
        A soft shadow (a light glow for dark text) keeps them readable on any background."""
        s = self.s
        color = tuple(it.get("color") or ACCENT)[:3]
        op = it.get("opacity")
        alpha = 255 if op is None else round(255 * float(op))
        size = float(it.get("size") or 24) * s
        font = _font(size, bold=bool(it.get("bold", True)))
        lines = str(it.get("text", "")).split("\n")[:12]
        asc, desc = font.getmetrics()
        lh = round((asc + desc) * 1.18)
        width = max((math.ceil(font.getlength(l)) for l in lines), default=0)
        height = lh * (len(lines) - 1) + asc + desc
        blur = max(1.5, size * 0.09)
        pad = math.ceil(blur * 3)
        x, y = pt
        local = Image.new("RGBA", (width + 2 * pad, height + 2 * pad), color + (0,))
        d = ImageDraw.Draw(local)
        for i, line in enumerate(lines):
            d.text((pad, pad + lh * i), line, font=font, fill=color + (255,))
        mask = local.getchannel("A")
        lum = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
        glow = (255, 255, 255) if lum < 90 else (0, 0, 0)
        shadow = Image.new("RGBA", local.size, glow + (0,))
        shadow.putalpha(mask.filter(ImageFilter.GaussianBlur(blur)).point(lambda v: min(255, v * 2) * 150 // 255))
        shadow.alpha_composite(local)
        if alpha < 255:
            shadow.putalpha(shadow.getchannel("A").point(lambda v: v * alpha // 255))
        ox, oy = x - pad, y - pad
        img.alpha_composite(shadow, (max(0, ox), max(0, oy)), (max(0, -ox), max(0, -oy)))
        return (x, y, x + width, y + height)

    def _draw_note(self, img: Image.Image, item: dict, taken: list):
        s = self.s
        font = _font(13.5 * s)
        width = round(280 * s)  # at most; a short note gets a card just as wide as its text
        px, py = round(10 * s), round(7 * s)
        lines = _wrap(item.get("text", ""), font, width - 2 * px, max_lines=8)
        asc, desc = font.getmetrics()
        lh = round((asc + desc) * 1.28)
        cw = min(width, max(round(font.getlength(l)) for l in lines) + 2 * px) if lines else width
        ch = lh * len(lines) + 2 * py - (lh - asc - desc)
        card, m = _shadowed(cw, ch, round(8 * s), s)
        cd = ImageDraw.Draw(card)
        for i, line in enumerate(lines):
            cd.text((m + px, m + py + i * lh), line, font=font, fill=TEXT)
        anchor = None
        if item.get("region"):
            anchor = self._local_rect(item["region"])
        elif item.get("point"):
            x, y = self._local_pt(item["point"])
            anchor = (x - 8, y - 8, x + 8, y + 8)
        W, H = img.width, img.height
        gap = round(12 * s)
        if anchor:
            ax0, ay0, ax1, ay1 = anchor
            cy, cx = (ay0 + ay1) // 2 - ch // 2, (ax0 + ax1) // 2 - cw // 2
            spots = [(ax1 + gap, cy), (ax0 - gap - cw, cy), (cx, ay1 + gap), (cx, ay0 - gap - ch)]
        else:
            spots = [((W - cw) // 2, round(70 * s))]
        best = None
        for sx, sy in spots:
            sx, sy = max(gap, min(sx, W - cw - gap)), max(gap, min(sy, H - ch - gap))
            r = (sx, sy, sx + cw, sy + ch)
            if anchor and _rect_overlap(r, anchor):
                continue
            if not any(t and _rect_overlap(r, t) for t in taken):
                best = r
                break
            best = best or r
        if best is None:
            sx, sy = spots[0]
            best = (max(gap, min(sx, W - cw - gap)), max(gap, min(sy, H - ch - gap)))
            best = (best[0], best[1], best[0] + cw, best[1] + ch)
        if anchor:  # leader line from the note to what it is about
            ax, ay = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
            nx = min(max(ax, best[0]), best[2])
            ny = min(max(ay, best[1]), best[3])
            tx = min(max(nx, anchor[0]), anchor[2])
            ty = min(max(ny, anchor[1]), anchor[3])
            d = ImageDraw.Draw(img)
            lead = tuple(item.get("color") or ACCENT)[:3]
            d.line((nx, ny, tx, ty), fill=lead + (230,), width=max(2, round(2 * s)))
            rr = round(4 * s)
            d.ellipse((tx - rr, ty - rr, tx + rr, ty + rr), fill=lead + (255,))
        img.alpha_composite(card, (best[0] - m, best[1] - m))
        return best

    # ----- moving the cards: drag the subtitle or notes card while Claude is not acting; right click resets
    def _clamp_card(self, x: int, y: int, w: int, h: int) -> tuple[int, int]:
        """Keep a card inside the monitor its centre is on, any monitor, so it can live on another screen."""
        l, t, r, b = _monitor_work_at(x + w // 2, y + h // 2) or _monitor_info(x + w // 2, y + h // 2)[0]
        return max(l, min(x, r - w)), max(t, min(y, b - h))

    def _placed(self, name: str, w: int, h: int) -> Optional[tuple[int, int]]:
        """Where a card goes if you are dragging it or dragged it before; None for its default spot."""
        mv = self.mv[name]
        if mv["drag"] is not None and mv["geom"]:
            return self._clamp_card(mv["geom"][0], mv["geom"][1], w, h)
        place = self.places.get(name)
        if not place:
            return None
        fx, fy, edge, mon = place
        l, t, r, b = self.work
        if mon is not None:  # dropped on some monitor: use that monitor as it is now, if it is still there
            l, t, r, b = _monitor_work_at((mon[0] + mon[2]) // 2, (mon[1] + mon[3]) // 2) or self.work
        if name == "card":  # keeps its centre and the edge nearer the screen's edge, as its height changes
            x, y = l + fx * (r - l) - w / 2, t + fy * (b - t) - (h if edge == "bottom" else 0)
        else:
            x, y = l + fx * (r - l), t + fy * (b - t)
        return self._clamp_card(round(x), round(y), w, h)

    def _sync_card_grab(self) -> None:
        """A card takes the mouse only while it is shown and Claude is not acting. Claude cannot see the
        cards in its screenshots, so while it works they must let every click through."""
        for name, layer in (("card", self.card), ("notes", self.note_card)):
            mv = self.mv[name]
            want = bool(layer.shown and mv["geom"] and not self.active and not self.pen_on) or mv["drag"] is not None
            if want != mv["grab"]:
                mv["grab"] = want
                layer.set_click_through(not want)

    def _drag_event(self, name: str, hwnd, msg):
        """Mouse messages for a movable card (overlay thread). None: default handling."""
        mv = self.mv[name]
        if msg == WM_NCHITTEST:
            return HTCLIENT if mv["grab"] else HTTRANSPARENT
        if not mv["grab"]:
            return None
        if msg == WM_SETCURSOR:
            _u32.SetCursor(self._move_cursor)
            return 1
        pt = wintypes.POINT()
        _u32.GetCursorPos(ctypes.byref(pt))
        if msg == WM_LBUTTONDOWN and mv["geom"]:
            mv["drag"] = (pt.x - mv["geom"][0], pt.y - mv["geom"][1])
            _u32.SetCapture(hwnd)
            return 0
        if msg == WM_MOUSEMOVE and mv["drag"] is not None and mv["geom"]:
            _, _, w, h, m = mv["geom"]
            x, y = self._clamp_card(pt.x - mv["drag"][0], pt.y - mv["drag"][1], w, h)
            mv["geom"] = (x, y, w, h, m)
            _u32.SetWindowPos(hwnd, None, x - m, y - m, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            if name == "notes":
                self.notes_rect = (x, y, x + w, y + h)
            return 0
        if msg in (WM_LBUTTONUP, WM_CAPTURECHANGED) and mv["drag"] is not None:
            mv["drag"] = None
            if msg == WM_LBUTTONUP:
                _u32.ReleaseCapture()
            if mv["geom"]:
                x, y, w, h, _ = mv["geom"]
                mon = _monitor_work_at(x + w // 2, y + h // 2) or self.work
                l, t, r, b = mon
                W, H = (r - l) or 1, (b - t) or 1
                if name == "card":
                    edge = "bottom" if y + h / 2 > (t + b) / 2 else "top"
                    place = ((x + w / 2 - l) / W, ((y + h) if edge == "bottom" else y) - t, edge)
                    place = (place[0], place[1] / H, edge)
                else:
                    place = ((x - l) / W, (y - t) / H, "top")
                self.places[name] = (round(place[0], 4), round(place[1], 4), place[2], tuple(mon))
                if self.on_moved:
                    self.on_moved(name, self.places[name])
            return 0
        if msg == WM_RBUTTONUP:
            self.places[name] = None
            if self.on_moved:
                self.on_moved(name, None)
            self._put("place_reset")
            return 0
        if msg in (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN, WM_MOUSEMOVE):
            return 0
        return None

    # ----- your pen
    def _pen_event(self, hwnd, msg, lparam):
        """Mouse messages for the catcher window (overlay thread). None: default handling."""
        if not self.pen_on:
            return None
        if msg == WM_NCHITTEST:
            return HTCLIENT
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_SETCURSOR:
            _u32.SetCursor(self._cross)
            return 1
        if msg not in (WM_LBUTTONDOWN, WM_MOUSEMOVE, WM_LBUTTONUP, WM_RBUTTONDOWN):
            return None
        x = ctypes.c_short(lparam & 0xFFFF).value + self.left
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value + self.top
        with self._ink_lock:
            if msg == WM_LBUTTONDOWN:
                _u32.SetCapture(hwnd)
                self.drawing = True
                self._strokes.append([(x, y)])
            elif msg == WM_MOUSEMOVE and self.drawing and self._strokes:
                lx, ly = self._strokes[-1][-1]
                if abs(x - lx) + abs(y - ly) >= 2:
                    self._strokes[-1].append((x, y))
            elif msg == WM_LBUTTONUP and self.drawing:
                self.drawing = False
                _u32.ReleaseCapture()
            elif msg == WM_RBUTTONDOWN:  # right click: wipe
                self._strokes = []
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
            self.ink_gen += 1
        self.ink_dirty = True
        return 0

    def _render_ink(self) -> None:
        s = self.s
        if self.pen_on and not self.catcher.shown:
            # A nearly invisible sheet over the whole screen: alpha 1 is enough for Windows to send it the mouse.
            self.catcher.set_click_through(False)
            self.catcher.show(Image.new("RGBA", (self.width, self.height - 1), (0, 0, 0, 1)), self.left, self.top)
        elif not self.pen_on and self.catcher.shown:
            self.catcher.hide()
            self.catcher.set_click_through(True)
        strokes = self.ink_strokes()
        if not strokes:
            self.ink.hide()
            return
        xs = [p[0] for st in strokes for p in st]
        ys = [p[1] for st in strokes for p in st]
        pad = round(8 * s)
        x0, y0 = min(xs) - pad, min(ys) - pad
        w, h = max(xs) - x0 + pad + 1, max(ys) - y0 + pad + 1
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        width = max(3, round(4 * s))
        for st in strokes:
            d.line([(px - x0, py - y0) for px, py in st], fill=INK + (240,), width=width, joint="curve")
            for px, py in (st[0], st[-1]):
                r = width / 2
                d.ellipse((px - x0 - r, py - y0 - r, px - x0 + r, py - y0 + r), fill=INK + (240,))
        self.ink.show(img, x0, y0)

    # ----- notes board
    def _render_notes(self) -> None:
        items = self.notes_items if self.notes_shown else []
        if not (items or self.jobs):
            self.notes_rect = None
            self.note_card.hide()
            self.mv["notes"]["geom"] = None
            return
        img, m, w, h = notes_image(self.notes_title, items, self.s, self.jobs)
        l, t, r, b = self.work
        gap = round(16 * self.s)
        x, y = self._placed("notes", w, h) or (l + gap, t + gap)
        self.notes_rect = (x, y, x + w, y + h)
        self.note_card.show(img, x - m, y - m)
        self.mv["notes"]["geom"] = (x, y, w, h, m)

    # ----- fx: Claude's pointer, ripples, drags, action tag
    def _render_fx(self, now: float) -> None:
        if self.ptr is None and not self.ripples and not self.drags:
            self.fx.hide()
            return
        s = self.s
        fade = 1.0
        if not self.active:
            fade = max(0.0, 1 - (now - self.inactive_since) / 1.5)
            if fade <= 0:
                self.ptr = None
                self.fx.hide()
                return
        if self.ptr is not None and self.ptr_to is not None:
            t = _ease_out((now - self.ptr_t0) / 0.14)
            fx0, fy0 = self.ptr_from
            tx, ty = self.ptr_to
            self.ptr = [fx0 + (tx - fx0) * t, fy0 + (ty - fy0) * t]
        parts: list[tuple[Image.Image, int, int]] = []
        for x, y, t0 in self.ripples:
            t = (now - t0) / 0.5
            R = round((8 + 22 * _ease_out(t)) * s)
            a = round(255 * (1 - t) * fade)
            size = 2 * R + 6
            ring = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            ImageDraw.Draw(ring).ellipse((3, 3, size - 3, size - 3), outline=ACCENT + (a,), width=max(2, round(3 * s)))
            parts.append((ring, x - size // 2, y - size // 2))
        for x0, y0, x1, y1, t0 in self.drags:
            a = round(255 * (1 - (now - t0) / 0.9) * fade)
            pad = round(14 * s)
            bx, by = min(x0, x1) - pad, min(y0, y1) - pad
            im = Image.new("RGBA", (abs(x1 - x0) + 2 * pad, abs(y1 - y0) + 2 * pad), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.line((x0 - bx, y0 - by, x1 - bx, y1 - by), fill=ACCENT + (a,), width=max(3, round(4 * s)))
            ang = math.atan2(y1 - y0, x1 - x0)
            L = 12 * s
            tip = (x1 - bx, y1 - by)
            d.polygon([tip, (tip[0] - L * math.cos(ang - 0.45), tip[1] - L * math.sin(ang - 0.45)),
                       (tip[0] - L * math.cos(ang + 0.45), tip[1] - L * math.sin(ang + 0.45))], fill=ACCENT + (a,))
            parts.append((im, bx, by))
        if self.ptr is not None:
            arrow = self._arrow(fade)
            px, py = round(self.ptr[0]), round(self.ptr[1])
            parts.append((arrow, px - round(4 * s), py - round(3 * s)))
            label = "Claude"
            if self.action:
                label = f"Claude · {self.action}"
            tag = _pill(label, s, size=12)
            if fade < 1:
                tag.putalpha(Image.eval(tag.getchannel("A"), lambda v: round(v * fade)))
            parts.append((tag, px + round(16 * s), py + round(20 * s)))
        x0 = min(p[1] for p in parts)
        y0 = min(p[2] for p in parts)
        x1 = max(p[1] + p[0].width for p in parts)
        y1 = max(p[2] + p[0].height for p in parts)
        img = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
        for part, px, py in parts:
            img.alpha_composite(part, (px - x0, py - y0))
        self.fx.show(img, x0, y0)

    def _arrow(self, fade: float) -> Image.Image:
        key = round(fade * 20)
        cache = getattr(self, "_arrow_cache", {})
        if key in cache:
            return cache[key]
        s = self.s
        ss = 4
        pts = [(0, 0), (0, 17), (4.2, 13.2), (7.2, 19.6), (9.8, 18.4), (6.9, 12.2), (12.4, 12.2)]
        size = (round(22 * s), round(26 * s))
        big = Image.new("RGBA", (size[0] * ss, size[1] * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        off = 4 * s * ss
        poly = [(off + x * s * ss, off + y * s * ss) for x, y in pts]
        shadow = [(x + 1.2 * s * ss, y + 1.8 * s * ss) for x, y in poly]
        d.polygon(shadow, fill=(0, 0, 0, round(80 * fade)))
        big = big.filter(ImageFilter.GaussianBlur(1.6 * s * ss))
        d = ImageDraw.Draw(big)
        d.polygon(poly, fill=ACCENT + (round(255 * fade),), outline=(255, 255, 255, round(255 * fade)),
                  width=round(1.6 * s * ss))
        img = big.resize(size, Image.Resampling.LANCZOS)
        cache[key] = img
        self._arrow_cache = cache
        return img

    # ----- hud card
    def _render_card(self) -> None:
        v = self.view
        if not (v.get("visible") and self.hud_enabled):
            self.card.hide()
            self.mv["card"]["geom"] = None
            return
        if self.hud_pos in SUBTITLE_SPOTS:
            l, t, r, b = self.work
            img, m, w, h = subtitle_image(v, self.s, r - l)
            x, y = self._card_position(w, h)
            self.card.show(img, x - m, y - m)
            self.mv["card"]["geom"] = (x, y, w, h, m)
            return
        s = self.s
        width = round(400 * s)
        pad_x, pad_y = round(16 * s), round(12 * s)
        inner = width - 2 * pad_x
        rows: list[tuple[str, ImageFont.FreeTypeFont, tuple, int]] = []
        tone = TONES.get(v.get("tone", "idle"), TONES["idle"])
        status_font = _font(13 * s, bold=True)
        rows.append((v.get("status", ""), status_font, tone + (255,), 0))
        if v.get("heard"):
            f = _font(13.5 * s)
            rows += [(l, f, MUTED, round(6 * s) if i == 0 else 0)
                     for i, l in enumerate(_wrap(v["heard"], f, inner, max_lines=2))]
        if v.get("body"):
            f = _font(15.5 * s)
            color = TONES["error"] + (255,) if v.get("kind") == "error" else TEXT
            rows += [(l, f, color, round(6 * s) if i == 0 else 0)
                     for i, l in enumerate(_wrap(v["body"], f, inner, max_lines=8))]
        if v.get("hint"):
            f = _font(12.5 * s)
            rows += [(l, f, MUTED, round(6 * s) if i == 0 else 0) for i, l in enumerate(_wrap(v["hint"], f, inner))]
        heights = []
        for text, f, _, gap in rows:
            asc, desc = f.getmetrics()
            heights.append(gap + round((asc + desc) * 1.25))
        height = sum(heights) + 2 * pad_y
        img, m = _shadowed(width, height, round(14 * s), s)
        d = ImageDraw.Draw(img)
        y = m + pad_y
        for (text, f, color, gap), hgt in zip(rows, heights):
            d.text((m + pad_x, y + gap), text, font=f, fill=color)
            y += hgt
        x, y = self._card_position(width, height)
        self.card.show(img, x - m, y - m)
        self.mv["card"]["geom"] = (x, y, width, height, m)

    def _card_position(self, w: int, h: int) -> tuple[int, int]:
        """Where you dragged it, else the preferred spot unless that covers Claude's drawings or pointer."""
        placed = self._placed("card", w, h)
        if placed:
            return placed
        l, t, r, b = self.work
        gap = round(16 * self.s)
        sub = round(56 * self.s)  # subtitles sit a little above the bottom edge, like film subtitles
        spots = {
            "bottom-center": ((l + r - w) // 2, b - h - sub), "top-center": ((l + r - w) // 2, t + sub),
            "bottom-right": (r - w - gap, b - h - gap), "bottom-left": (l + gap, b - h - gap),
            "top-right": (r - w - gap, t + gap), "top-left": (l + gap, t + gap),
        }
        first = self.hud_pos if self.hud_pos in spots else "bottom-center"
        fallback = (("bottom-center", "top-center") if first in SUBTITLE_SPOTS
                    else ("bottom-right", "bottom-left", "top-right", "top-left"))
        order = [first] + [k for k in fallback if k != first]
        avoid = list(self.ann_rects) + ([self.notes_rect] if self.notes_rect else [])
        if self.ptr is not None and self.active:
            px, py = self.ptr_to or self.ptr
            avoid.append((px - 60, py - 60, px + 60, py + 60))
        for key in order:
            x, y = spots[key]
            if not any(_rect_overlap((x, y, x + w, y + h), a) for a in avoid):
                return x, y
        return spots[order[0]]
