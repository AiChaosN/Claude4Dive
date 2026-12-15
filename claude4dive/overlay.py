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
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
WM_NCHITTEST, WM_MOUSEACTIVATE, WM_APP = 0x0084, 0x0021, 0x8000
HTTRANSPARENT, MA_NOACTIVATE = -1, 3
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


def _wndproc(hwnd, msg, wparam, lparam):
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
    m = round(16 * s)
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


# ----------------------------------------------------------------- overlay
class Overlay:
    def __init__(self, left: int, top: int, width: int, height: int, hud: bool = True,
                 hud_pos: str = "bottom-center"):
        self.left, self.top, self.width, self.height = left, top, width, height
        self.hud_enabled = hud
        self.hud_pos = hud_pos
        self.ok = False
        self.capture_safe = False  # True when Windows keeps every layer out of screenshots
        self.has_annotations = False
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

    def annotate(self, items: list[dict], spotlight: bool = False, ttl: float = 120.0) -> None:
        """items: {"kind": "box"|"point"|"note", "region": (x0,y0,x1,y1), "point": (x,y), "text": str}."""
        self.has_annotations = bool(items)
        self._put("annotate", list(items), bool(spotlight), float(ttl))

    def clear_annotations(self) -> None:
        if self.has_annotations:
            self.has_annotations = False
            self._put("annotate", [], False, 0.0)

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
            self.fx = _Layer(hinst, "Claude4dive pointer")
            self.card = _Layer(hinst, "Claude4dive HUD")
            self.capture_safe = self.board.excluded and self.fx.excluded and self.card.excluded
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
        self.spotlight = False
        self.ann_until = 0.0
        self.ann_rects: list[tuple] = []
        self.ptr: Optional[list[float]] = None  # current pointer position
        self.ptr_from = self.ptr_to = None
        self.ptr_t0 = 0.0
        self.ripples: list[tuple] = []  # (x, y, t0)
        self.drags: list[tuple] = []  # (x0, y0, x1, y1, t0)
        self.action, self.action_t = "", 0.0
        self.view: dict = {}
        self.timers: list[tuple] = []
        dirty = {"board", "fx", "card"}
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
                    self.ann, self.ann_rects, self.has_annotations = [], [], False
                    dirty |= {"board", "card"}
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
                if "card" in dirty:
                    self._render_card()
                layers = (self.board, self.fx, self.card)
                if any(layer.just_shown for layer in layers):
                    for layer in layers:  # keep the stacking order: board, pointer, card
                        layer.just_shown = False
                        if layer.shown:
                            layer.raise_top()
                dirty = set()
                timeout = 16 if (animating or self.timers) else 250
                _u32.MsgWaitForMultipleObjects(0, None, False, timeout, QS_ALLINPUT)
            except Exception:
                traceback.print_exc()
                time.sleep(0.5)
                dirty = {"board", "fx", "card"}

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
            _, items, spotlight, ttl = cmd
            self.ann, self.spotlight = items, spotlight and any(i["kind"] == "box" for i in items)
            self.ann_until = now + ttl
            return {"board", "card"}
        if kind == "hud":
            self.view = cmd[1] or {}
            return {"card"}
        if kind == "hud_enabled":
            return {"card"}
        if kind == "capture_hide":
            _, hidden, done = cmd
            for layer in (self.board, self.fx, self.card):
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
        if not self.active and not self.ann:
            self.ann_rects = []
            self.board.hide()
            return
        s = self.s
        w, h = self.width, self.height - 1  # one pixel short so Windows never treats it as a full-screen app
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        boxes = [self._local_rect(i["region"]) for i in self.ann if i["kind"] == "box"]
        if self.spotlight:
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
        for item in self.ann:
            if item["kind"] == "box":
                rects.append(self._draw_box(img, self._local_rect(item["region"]), item.get("text", "")))
            elif item["kind"] == "point":
                rects.append(self._draw_point(img, self._local_pt(item["point"]), item.get("text", "")))
        for item in self.ann:
            if item["kind"] == "note":
                rects.append(self._draw_note(img, item, rects))
        self.ann_rects = [(r[0] + self.left, r[1] + self.top, r[2] + self.left, r[3] + self.top) for r in rects if r]
        if self.active or self.spotlight:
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

    def _draw_box(self, img: Image.Image, rect, label: str):
        s = self.s
        x0, y0, x1, y1 = rect
        g = round(10 * s)  # room for the glow
        bw, bh = x1 - x0 + 2 * g, y1 - y0 + 2 * g
        ss = 2
        mask = Image.new("L", (bw * ss, bh * ss), 0)
        md = ImageDraw.Draw(mask)
        inner = (g * ss, g * ss, (bw - g) * ss - 1, (bh - g) * ss - 1)
        r = min(round(8 * s) * ss, (inner[2] - inner[0]) // 2, (inner[3] - inner[1]) // 2)
        md.rounded_rectangle(inner, radius=r, fill=34)
        glow = (inner[0] - 4 * s * ss, inner[1] - 4 * s * ss, inner[2] + 4 * s * ss, inner[3] + 4 * s * ss)
        md.rounded_rectangle(glow, radius=r + 4 * s * ss, outline=70, width=round(6 * s * ss))
        md.rounded_rectangle(inner, radius=r, outline=255, width=round(3 * s * ss))
        mask = mask.resize((bw, bh), Image.Resampling.LANCZOS)
        layer = Image.new("RGBA", (bw, bh), ACCENT + (0,))
        layer.putalpha(mask)
        img.alpha_composite(layer, (max(0, x0 - g), max(0, y0 - g)), (max(0, g - x0), max(0, g - y0)))
        rect_out = (x0, y0, x1, y1)
        if label:
            p = _pill(label, s)
            px = max(0, min(x0, img.width - p.width))
            py = y0 - p.height - round(6 * s)
            if py < 0:
                py = y0 + round(6 * s)
                px = max(0, min(x0 + round(6 * s), img.width - p.width))
            img.alpha_composite(p, (px, py))
            rect_out = (min(x0, px), min(y0, py), max(x1, px + p.width), max(y1, py + p.height))
        return rect_out

    def _draw_point(self, img: Image.Image, pt, label: str):
        s = self.s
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
        layer = Image.new("RGBA", (size, size), ACCENT + (0,))
        layer.putalpha(m)
        ox, oy = x - size // 2, y - size // 2
        img.alpha_composite(layer, (max(0, ox), max(0, oy)), (max(0, -ox), max(0, -oy)))
        rect = (x - R, y - R, x + R, y + R)
        if label:
            p = _pill(label, s)
            px = x + R + round(6 * s)
            if px + p.width > img.width:
                px = x - R - round(6 * s) - p.width
            py = max(0, min(y - p.height // 2, img.height - p.height))
            img.alpha_composite(p, (max(0, px), py))
            rect = (min(rect[0], px), min(rect[1], py), max(rect[2], px + p.width), max(rect[3], py + p.height))
        return rect

    def _draw_note(self, img: Image.Image, item: dict, taken: list):
        s = self.s
        font = _font(15.5 * s)
        width = round(340 * s)
        pad = round(14 * s)
        lines = _wrap(item.get("text", ""), font, width - 2 * pad, max_lines=10)
        asc, desc = font.getmetrics()
        lh = round((asc + desc) * 1.32)
        cw = min(width, max(round(font.getlength(l)) for l in lines) + 2 * pad) if lines else width
        ch = lh * len(lines) + 2 * pad - (lh - asc - desc)
        card, m = _shadowed(cw, ch, round(12 * s), s)
        cd = ImageDraw.Draw(card)
        for i, line in enumerate(lines):
            cd.text((m + pad, m + pad + i * lh), line, font=font, fill=TEXT)
        anchor = None
        if item.get("region"):
            anchor = self._local_rect(item["region"])
        elif item.get("point"):
            x, y = self._local_pt(item["point"])
            anchor = (x - 8, y - 8, x + 8, y + 8)
        W, H = img.width, img.height
        gap = round(18 * s)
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
            d.line((nx, ny, tx, ty), fill=ACCENT + (230,), width=max(2, round(2 * s)))
            rr = round(4 * s)
            d.ellipse((tx - rr, ty - rr, tx + rr, ty + rr), fill=ACCENT + (255,))
        img.alpha_composite(card, (best[0] - m, best[1] - m))
        return best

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
            return
        if self.hud_pos in SUBTITLE_SPOTS:
            l, t, r, b = self.work
            img, m, w, h = subtitle_image(v, self.s, r - l)
            x, y = self._card_position(w, h)
            self.card.show(img, x - m, y - m)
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

    def _card_position(self, w: int, h: int) -> tuple[int, int]:
        """The preferred spot, unless that covers Claude's drawings or pointer."""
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
        avoid = list(self.ann_rects)
        if self.ptr is not None and self.active:
            px, py = self.ptr_to or self.ptr
            avoid.append((px - 60, py - 60, px + 60, py + 60))
        for key in order:
            x, y = spots[key]
            if not any(_rect_overlap((x, y, x + w, y + h), a) for a in avoid):
                return x, y
        return spots[order[0]]
