"""A local log of each conversation: what you said, what Claude did, and how long each part took.

One JSON object per line in logs/YYYY-MM-DD.jsonl next to the program. Nothing is uploaded; send a
file to whoever helps you debug. Screenshots are not kept. CLAUDE4DIVE_LOG=0 turns it off.
"""
from __future__ import annotations

import datetime
import json
import threading
from pathlib import Path

DIR = Path(__file__).resolve().parent.parent / "logs"
KEEP_DAYS = 14

_lock = threading.Lock()
_enabled = True

# Panel events worth keeping. The rest are high-rate (levels, streaming text, frames) or repeat what
# the agent logs itself in more detail ("turn").
_EVENTS = {"user", "final", "notice", "error", "confirm", "confirm_done", "action", "action_error", "state",
           "model", "mode", "cleared", "mic_state", "voice_status", "tts_state", "tts_stop"}


def configure(enabled: bool) -> None:
    global _enabled
    _enabled = enabled
    if enabled:
        _prune()


def write(ev: str, **fields) -> None:
    if not _enabled:
        return
    now = datetime.datetime.now()
    rec = {"t": now.strftime("%H:%M:%S.%f")[:-3], "ev": ev, **fields}
    try:
        with _lock:
            DIR.mkdir(exist_ok=True)
            with (DIR / f"{now:%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass  # a log must never break the app


def event(msg: dict) -> None:
    """A message on its way to the panel."""
    kind = msg.get("type")
    if kind not in _EVENTS:
        return
    if kind == "state" and msg.get("state") == "thinking" and msg.get("quiet"):
        return
    write(kind, **{k: v for k, v in msg.items() if k != "type"})


def _prune() -> None:
    cutoff = datetime.date.today() - datetime.timedelta(days=KEEP_DAYS)
    try:
        for p in DIR.glob("*.jsonl"):
            try:
                if datetime.date.fromisoformat(p.stem) < cutoff:
                    p.unlink()
            except ValueError:
                continue
    except OSError:
        pass
