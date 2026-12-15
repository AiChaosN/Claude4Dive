"""The notes card: short notes pinned at the top-left of the screen that stay until removed.

Saved in .claude4dive-notes.json (and mirrored to notes.md for reading), so they survive restarts.
"""
from __future__ import annotations

import json
import threading
from typing import Callable, Optional

from .config import ROOT

PATH = ROOT / ".claude4dive-notes.json"
MD_PATH = ROOT / "notes.md"
MAX_ITEMS = 40
MAX_LEN = 300


class Notes:
    def __init__(self, on_change: Optional[Callable[[str, list[str]], None]] = None):
        self.on_change = on_change
        self._lock = threading.Lock()
        self.title = "笔记"
        self.items: list[str] = []
        self.visible = True
        try:
            data = json.loads(PATH.read_text(encoding="utf-8"))
            self.title = str(data.get("title") or "笔记")[:40]
            self.items = [str(i)[:MAX_LEN] for i in data.get("items", []) if str(i).strip()][:MAX_ITEMS]
        except (OSError, ValueError):
            pass

    def text(self) -> str:
        """The notes as Claude sees them with each new request."""
        with self._lock:
            if not self.items:
                return ""
            lines = "\n".join(f"{i}. {t}" for i, t in enumerate(self.items, 1))
            return f"Notes card on the user's screen, titled 「{self.title}」:\n{lines}"

    def apply(self, p: dict) -> str:
        """Run a notes tool call. Returns the result text; raises ValueError on bad input."""
        action = p.get("action")
        number = p.get("number")
        text = p.get("text").strip() if isinstance(p.get("text"), str) else ""
        many = [str(t).strip() for t in p.get("items", []) if str(t).strip()] if isinstance(p.get("items"), list) else []
        with self._lock:
            if action == "add":
                new = many or ([text] if text else [])
                if not new:
                    raise ValueError("add needs text or items")
                if len(self.items) + len(new) > MAX_ITEMS:
                    raise ValueError(f"the card holds at most {MAX_ITEMS} notes; remove some first")
                self.items.extend(t[:MAX_LEN] for t in new)
            elif action in ("update", "remove"):
                if not isinstance(number, int) or not 1 <= number <= len(self.items):
                    raise ValueError(f"number must be between 1 and {len(self.items)}")
                if action == "update":
                    if not text:
                        raise ValueError("update needs text")
                    self.items[number - 1] = text[:MAX_LEN]
                else:
                    del self.items[number - 1]
            elif action == "clear":
                self.items = []
            elif action == "title":
                if not text:
                    raise ValueError("title needs text")
                self.title = text[:40]
            else:
                raise ValueError("action must be add, update, remove, clear or title")
            self.visible = True
            title, items = self.title, list(self.items)
        self._save(title, items)
        if self.on_change:
            self.on_change(title, items)
        return f"The card now has {len(items)} note(s)." if items else "The card is empty and hidden."

    def clear(self) -> None:
        self.apply({"action": "clear"})

    def _save(self, title: str, items: list[str]) -> None:
        try:
            PATH.write_text(json.dumps({"title": title, "items": items}, ensure_ascii=False, indent=1),
                            encoding="utf-8")
            MD_PATH.write_text(f"# {title}\n\n" + "".join(f"{i}. {t}\n" for i, t in enumerate(items, 1)),
                               encoding="utf-8")
        except OSError:
            pass
