"""Settings, read from .env next to run.py."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# Models that take the computer_toolset_20260801 toolset, and what each accepts.
#   fast      : fast mode (speed="fast", 2x price)
#   fallbacks : server-side fallback when a safety classifier declines a request
#   updates   : thinking display "updates" (short progress notes between actions)
#   no_think  : how to switch thinking off for the quick modes (None: it can't be)
MODELS: dict[str, dict] = {
    "claude-opus-5-5": {"label": "Opus 5.5", "hint": "最稳，复杂任务", "fast": True, "fallbacks": True,
                        "updates": True, "no_think": None},
    "claude-sonnet-5-5": {"label": "Sonnet 5.5", "hint": "均衡，日常操作", "fast": False, "fallbacks": True,
                          "updates": True, "no_think": {"type": "between_tools"}},
    "claude-haiku-5-5": {"label": "Haiku 5.5", "hint": "最快最便宜，简单点击和打开网页", "fast": False,
                         "fallbacks": False, "updates": False, "no_think": {"type": "disabled"}},
}
DEFAULT_MODEL = "claude-opus-5-5"

# Speed modes shown in the panel. "speed": "fast" is fast mode (Opus 5.5 only:
# up to ~2.5x faster output, billed at 2x). think "off" turns thinking off where
# the model allows it.
MODES: dict[str, dict] = {
    "quick": {"label": "快速", "effort": "low", "think": "off", "speed": None},
    "turbo": {"label": "极速", "effort": "low", "think": "off", "speed": "fast"},
    "standard": {"label": "标准", "effort": "medium", "think": "on", "speed": None},
}

# USD per million tokens: input, output, cache read, cache write (5 min).
# Haiku 5.5's cache prices are estimates (0.1x / 1.25x input).
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    model: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_MODEL", DEFAULT_MODEL))
    port: int = field(default_factory=lambda: int(os.getenv("CLAUDE4DIVE_PORT", "8766")))  # 8765 is 说说's
    # Long edge of the screenshots Claude sees. 1280 on a 3840x2160 screen means 1280x720.
    long_edge: int = field(default_factory=lambda: int(os.getenv("CLAUDE4DIVE_SCREEN_LONG_EDGE", "1280")))
    image_format: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_IMAGE_FORMAT", "jpeg"))
    # Seconds to let the UI settle before the automatic screenshot after each batch of actions.
    settle: float = field(default_factory=lambda: float(os.getenv("CLAUDE4DIVE_SETTLE_SECONDS", "0.4")))
    mode: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_MODE", "quick"))
    open_panel: bool = field(default_factory=lambda: _env_bool("CLAUDE4DIVE_OPEN_PANEL", True))
    overlay: bool = field(default_factory=lambda: _env_bool("CLAUDE4DIVE_OVERLAY", True))
    # "own": Claude has its own pointer and never moves yours. "shared": it moves your
    # mouse, and moving the mouse yourself pauses it.
    cursor: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_CURSOR", "own").lower())
    # "relaxed": a clear, specific request is the go-ahead; Claude asks only when it chose the
    # target or wrote the words, or for money, permanent deletion, security and installs.
    # "strict": it asks before every message, form, deletion or settings change.
    confirm: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_CONFIRM", "relaxed").lower())
    # Monitor Claude works on: "primary" or a 1-based index in Windows' monitor order.
    monitor: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_MONITOR", "primary"))

    # Speech in: "auto" (说说 when it can be found, local Whisper as backup), "shuoshuo",
    # "whisper" (local only) or "browser" (the panel's Web Speech API).
    stt: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_STT", "auto").lower())
    # 说说 server. Leave empty to read it from the 说说 client's config.ini (SHUOSHUO_CONFIG,
    # a running shuoshuo.exe, or a shuoshuo folder next to this one).
    shuoshuo_server: str = field(default_factory=lambda: os.getenv("SHUOSHUO_SERVER", ""))
    shuoshuo_token: str = field(default_factory=lambda: os.getenv("SHUOSHUO_TOKEN", ""))
    shuoshuo_config: str = field(default_factory=lambda: os.getenv("SHUOSHUO_CONFIG", ""))
    voice_model: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_VOICE_MODEL", "large-v3-turbo"))
    voice_lang: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_VOICE_LANG", "zh"))
    # Seconds of silence that end a sentence.
    voice_silence: float = field(default_factory=lambda: float(os.getenv("CLAUDE4DIVE_VOICE_SILENCE", "1.0")))
    # After a pause, wait this much longer before sending, in case you keep talking (0 = send at once).
    voice_hold: float = field(default_factory=lambda: float(os.getenv("CLAUDE4DIVE_VOICE_HOLD", "1.0")))
    # Keep listening while Claude reads aloud (its echo is filtered out, and talking over it stops it).
    # 0: mute the microphone while it reads, for speakers in a room where the filter isn't enough.
    listen_while_speaking: bool = field(default_factory=lambda: _env_bool("CLAUDE4DIVE_LISTEN_WHILE_SPEAKING", True))
    # Keep a local log of each conversation in logs/ (text and timings only, no screenshots).
    log: bool = field(default_factory=lambda: _env_bool("CLAUDE4DIVE_LOG", True))
    mic: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_MIC", ""))  # device name or index
    mic_on_start: bool = field(default_factory=lambda: _env_bool("CLAUDE4DIVE_MIC_ON_START", True))
    # Speech out (read Claude's answers aloud) and the floating HUD.
    tts: bool = field(default_factory=lambda: _env_bool("CLAUDE4DIVE_TTS", True))
    hud: bool = field(default_factory=lambda: _env_bool("CLAUDE4DIVE_HUD", True))
    hud_pos: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_HUD_POS", "bottom-center"))
    # Background Claude Code (thinker/server.py on another machine): its address and token.
    thinker_url: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_THINKER", "").strip())
    thinker_token: str = field(default_factory=lambda: os.getenv("CLAUDE4DIVE_THINKER_TOKEN", "").strip())

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            self.mode = "quick"


def _running_shuoshuo_dirs() -> list[Path]:
    """Folders of running shuoshuo.exe processes (the packaged 说说 client keeps config.ini there)."""
    if os.name != "nt":
        return []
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
                if exe.name.lower() == "shuoshuo.exe":
                    found.append(exe.parent)
        finally:
            k32.CloseHandle(h)
    return found


def find_shuoshuo(settings: "Settings") -> tuple[str, str, str] | None:
    """(server, token, where it came from) for the 说说 recognition server, or None."""
    if settings.shuoshuo_server:
        return settings.shuoshuo_server.rstrip("/"), settings.shuoshuo_token, ".env"
    import configparser

    if settings.shuoshuo_config:
        candidates = [Path(settings.shuoshuo_config)]
    else:
        candidates = [d / "config.ini" for d in _running_shuoshuo_dirs()]
        for base in (ROOT.parent / "shuoshuo", Path.home() / "shuoshuo"):
            candidates += [base / "client" / "config.ini", base / "config.ini",
                           base / "client" / "dist" / "shuoshuo" / "config.ini"]
    for path in candidates:
        if not path.is_file():
            continue
        cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)
        try:
            cp.read(path, encoding="utf-8-sig")
            server = cp.get("shuoshuo", "server", fallback="").strip()
        except Exception:
            continue
        if server:
            return server.rstrip("/"), cp.get("shuoshuo", "token", fallback="").strip(), str(path)
    return None
