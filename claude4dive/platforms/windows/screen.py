"""Monitors, scale factors and screen capture on Windows.

Importing this module makes the process per-monitor DPI-aware, so screenshots,
cursor positions and the overlay all use physical pixels. It must be imported
before anything reads screen metrics.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Optional


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_enable_dpi_awareness()

import mss  # noqa: E402
from PIL import Image  # noqa: E402

_MSS = getattr(mss, "MSS", None) or mss.mss  # mss >= 10 renamed the class

_u32 = ctypes.WinDLL("user32", use_last_error=True)


class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]


_u32.MonitorFromPoint.argtypes, _u32.MonitorFromPoint.restype = [wintypes.POINT, wintypes.DWORD], wintypes.HMONITOR
_u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
_u32.GetMonitorInfoW.restype = wintypes.BOOL


def list_monitors() -> list[dict]:
    """Physical monitors (mss order, index 1..n), each with an is_primary flag."""
    with _MSS() as sct:
        mons = [dict(m) for m in sct.monitors[1:]]
    for m in mons:
        if "is_primary" not in m:
            m["is_primary"] = m["left"] == 0 and m["top"] == 0
    return mons


def grab(region: dict) -> Image.Image:
    """Capture {left, top, width, height} (physical pixels) as an RGB image."""
    with _MSS() as sct:  # one instance per call: mss handles are per-thread on Windows
        raw = sct.grab(region)
    return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def monitor_info(x: int, y: int) -> tuple[tuple[int, int, int, int], float]:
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


def monitor_work_at(x: int, y: int) -> Optional[tuple[int, int, int, int]]:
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


def system_scale() -> float:
    """How many physical pixels a browser (logical) pixel takes: the system DPI / 96."""
    try:
        return (ctypes.windll.user32.GetDpiForSystem() or 96) / 96
    except Exception:
        return 1.0
