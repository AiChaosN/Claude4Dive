"""Windows-specific odds and ends: the panel's browser, running programs, the OS words in
Claude's prompt, and how the app's main loop runs."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

NAME = "Windows"

# Words in Claude's system prompt that depend on the OS.
PROMPT_COMPUTER = "Windows computer"
PROMPT_ROUTES = ("the Start menu search (press the Windows key, type the app name, press Enter), the browser "
                 "address bar, direct URLs, and Ctrl+L / Ctrl+T / Alt+Tab")


_FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")


def ui_fonts(bold: bool = False) -> list[tuple[str, int]]:
    """Font files (path, face index) for the canvas and cards, best first: Microsoft YaHei UI covers Chinese."""
    names = (["msyhbd.ttc", "msyh.ttc"] if bold else ["msyh.ttc"]) + ["simhei.ttf", "segoeui.ttf"]
    return [(os.path.join(_FONT_DIR, name), index) for name in names for index in (1, 0)]  # 1 = YaHei UI


def find_browser() -> str | None:
    """A Chromium browser that can open the panel as an app window (--app=URL), or None."""
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    return next((c for c in candidates if os.path.exists(c)), None)


def running_program_dirs(exe_name: str) -> list[Path]:
    """Folders of the running processes whose program file is exe_name (case-insensitive)."""
    import ctypes
    from ctypes import wintypes

    psapi, k32 = ctypes.WinDLL("psapi"), ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    pids = (wintypes.DWORD * 4096)()
    got = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(got)):
        return []
    found = []
    for pid in pids[: got.value // ctypes.sizeof(wintypes.DWORD)]:
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                exe = Path(buf.value)
                if exe.name.lower() == exe_name.lower():
                    found.append(exe.parent)
        finally:
            k32.CloseHandle(h)
    return found


def run_main(serve: Callable[[], None]) -> None:
    """Run the app. On Windows the overlay keeps its own thread, so the server simply runs here."""
    serve()
