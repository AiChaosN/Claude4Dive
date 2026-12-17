"""Transparent on-screen layers on Windows.

Each layer is a per-pixel-alpha layered window (UpdateLayeredWindow), so what
Pillow draws keeps its anti-aliasing and translucency. The windows never take
focus, stay out of the taskbar, are excluded from screen capture
(SetWindowDisplayAffinity) and let clicks through, unless their handler says
otherwise.

A handler is called on the thread that owns the layers as handler(event, x, y):

    "hittest"            True: this layer takes the mouse here; False or None: clicks go through
    "setcursor"          a cursor name ("cross", "move") to show over this layer, or None
    "ldown" "move" "lup" "rdown" "rup"
                         mouse events at screen pixel (x, y); return True when handled
    "capture_lost"       the mouse capture was taken away (x and y are None)
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Callable, Optional

from PIL import Image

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
WM_RBUTTONUP, WM_CAPTURECHANGED = 0x0205, 0x0215
HTTRANSPARENT, HTCLIENT, MA_NOACTIVATE = -1, 1, 3
GWL_EXSTYLE, IDC_CROSS, IDC_SIZEALL = -20, 32515, 32646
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

_LAYERS: dict = {}  # hwnd -> Layer that has a handler (the pen catcher and the movable cards)
_MOUSE_EVENTS = {WM_LBUTTONDOWN: "ldown", WM_MOUSEMOVE: "move", WM_LBUTTONUP: "lup",
                 WM_RBUTTONDOWN: "rdown", WM_RBUTTONUP: "rup", WM_CAPTURECHANGED: "capture_lost"}
_CURSORS: dict = {}  # name -> HCURSOR


def _cursor(name: str):
    if name not in _CURSORS:
        _CURSORS[name] = _u32.LoadCursorW(None, ctypes.c_void_p({"cross": IDC_CROSS, "move": IDC_SIZEALL}[name]))
    return _CURSORS[name]


def _wndproc(hwnd, msg, wparam, lparam):
    layer = _LAYERS.get(hwnd)
    if layer is not None and layer.handler is not None:
        r = layer._message(msg, lparam)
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


class Layer:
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
        self.x = self.y = 0  # where the window's top-left corner is on the screen
        self._handler: Optional[Callable] = None

    @property
    def handler(self) -> Optional[Callable]:
        return self._handler

    @handler.setter
    def handler(self, fn: Optional[Callable]) -> None:
        self._handler = fn
        if fn is None:
            _LAYERS.pop(self.hwnd, None)
        else:
            _LAYERS[self.hwnd] = self

    def _message(self, msg: int, lparam: int):
        """Turn a window message into a handler event; None: default handling."""
        h = self._handler
        if msg == WM_NCHITTEST:
            took = h("hittest", None, None)
            return None if took is None else (HTCLIENT if took else HTTRANSPARENT)
        if msg == WM_SETCURSOR:
            name = h("setcursor", None, None)
            if not name:
                return None
            _u32.SetCursor(_cursor(name))
            return 1
        event = _MOUSE_EVENTS.get(msg)
        if event is None:
            return None
        if event == "capture_lost":
            x = y = None
        else:  # lparam holds client coordinates
            x = ctypes.c_short(lparam & 0xFFFF).value + self.x
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value + self.y
        return 0 if h(event, x, y) else None

    def show(self, img: Image.Image, x: int, y: int) -> None:
        self.last = (img, x, y)
        if self.suppressed:
            return
        _update_layered(self.hwnd, img, x, y)
        self.x, self.y = x, y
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

    def move(self, x: int, y: int) -> None:
        """Move the window without redrawing it (dragging a card)."""
        _u32.SetWindowPos(self.hwnd, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        self.x, self.y = x, y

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


class Host:
    """The layers of one thread and its message loop. Create it, and every layer, on that thread;
    wake() may be called from any thread."""

    def __init__(self):
        self._hinst = _register_class()
        self._wake_hwnd = None

    def layer(self, name: str) -> Layer:
        layer = Layer(self._hinst, name)
        if self._wake_hwnd is None:
            self._wake_hwnd = layer.hwnd
        return layer

    def pump(self) -> None:
        """Handle every pending window message (handlers run here, on the owning thread)."""
        msg = wintypes.MSG()
        while _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            _u32.TranslateMessage(ctypes.byref(msg))
            _u32.DispatchMessageW(ctypes.byref(msg))

    def wait(self, timeout_ms: int) -> None:
        """Sleep until input arrives, wake() is called, or timeout_ms passes."""
        _u32.MsgWaitForMultipleObjects(0, None, False, timeout_ms, QS_ALLINPUT)

    def wake(self) -> None:
        if self._wake_hwnd:
            _u32.PostMessageW(self._wake_hwnd, WM_APP, 0, 0)

    def capture_mouse(self, layer: Layer) -> None:
        """Keep sending the mouse to this layer until release_mouse(), even outside it (drawing, dragging)."""
        _u32.SetCapture(layer.hwnd)

    def release_mouse(self) -> None:
        _u32.ReleaseCapture()

    def cursor_pos(self) -> tuple[int, int]:
        pt = wintypes.POINT()
        _u32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y
