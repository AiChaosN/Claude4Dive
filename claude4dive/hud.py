"""Turns the event stream into what the floating HUD shows."""
from __future__ import annotations

import threading
import time
from typing import Optional

from .overlay import Overlay


def describe_action(name: str, params: dict) -> str:
    """A few words for what Claude is doing, shown on its pointer and in the HUD."""
    p = params if isinstance(params, dict) else {}
    text = p.get("text") if isinstance(p.get("text"), str) else ""
    if name == "type":
        t = " ".join(text.split())
        return f"输入“{t[:14]}{'…' if len(t) > 14 else ''}”"
    if name == "key":
        return f"按 {text}"
    if name == "hold_key":
        return f"按住 {text}"
    if name == "scroll":
        return {"up": "向上滚动", "down": "向下滚动", "left": "向左滚动", "right": "向右滚动"}.get(
            p.get("scroll_direction"), "滚动")
    return {
        "left_click": "点击", "double_click": "双击", "triple_click": "三击", "right_click": "右键",
        "middle_click": "中键", "left_click_drag": "拖动", "mouse_move": "悬停", "left_mouse_down": "按下",
        "left_mouse_up": "松开", "screenshot": "看屏幕", "zoom": "放大查看", "wait": "等待",
        "cursor_position": "找指针", "annotate": "标注", "request_confirmation": "等你确认",
    }.get(name, name)


def _clip(text: str, n: int = 220) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


class HudController:
    def __init__(self, overlay: Optional[Overlay]):
        self.overlay = overlay
        self.agent_state = "idle"
        self.pause_reason: Optional[str] = None
        self.mic_on = False
        self.mic_phase = "idle"
        self.voice_status = "off"  # off | loading | ready | error
        self.heard = ""
        self.heard_who = "你"
        self.pen = False
        self.body = ""
        self.kind = ""  # progress | answer | confirm | error | notice
        self.body_until = 0.0  # when an answer / notice collapses back to the status line
        self.heard_until = 0.0
        self._progress_index: Optional[int] = None
        self.task_t0 = 0.0
        self.steps = 0
        self.action_desc = ""
        self.done_line = ""
        self._lock = threading.Lock()
        threading.Thread(target=self._ticker, name="hud", daemon=True).start()

    # ------------------------------------------------------------ events
    def on_event(self, msg: dict) -> None:
        if self.overlay is None:
            return
        kind = msg.get("type")
        now = time.monotonic()
        with self._lock:
            if kind == "state":
                self.agent_state = msg.get("state", "idle")
                self.pause_reason = msg.get("reason")
                if self.agent_state == "thinking":
                    self._progress_index = None
            elif kind == "mic_state":
                self.mic_on = bool(msg.get("on"))
            elif kind == "mic_phase":
                self.mic_phase = msg.get("phase", "idle")
            elif kind == "voice_status":
                self.voice_status = msg.get("status", "off")
            elif kind == "pen":
                self.pen = bool(msg.get("on"))
            elif kind in ("user", "background"):
                self.heard_who = "后台" if kind == "background" else "你"
                self.heard = msg.get("text", "")
                self.heard_until = now + 30
                if not msg.get("steer"):
                    self.body, self.kind = "", ""
                    self.task_t0, self.steps, self.action_desc, self.done_line = now, 0, "", ""
            elif kind == "action":
                self.steps += 1
                self.action_desc = describe_action(msg.get("name", ""), msg.get("input") or {})
            elif kind == "progress_delta":
                if self.kind == "confirm":
                    return
                if msg.get("index") != self._progress_index or self.kind != "progress":
                    self._progress_index = msg.get("index")
                    self.body, self.kind = "", "progress"
                self.body += msg.get("text", "")
            elif kind == "final":
                self.body, self.kind = msg.get("text", ""), "answer"
                self.body_until = now + (2.5 if not self.body else min(40.0, max(8.0, len(self.body) / 4)))
                self.heard_until = self.body_until
                took = f" · {now - self.task_t0:.1f} 秒" if self.task_t0 else ""
                self.done_line = f"完成 · {self.steps} 步{took}"
            elif kind == "confirm":
                self.body, self.kind = msg.get("action", ""), "confirm"
            elif kind == "confirm_done":
                if self.kind == "confirm":
                    self.body = "已允许" if msg.get("approved") else "已拒绝"
                    self.kind, self.body_until = "notice", now + 3
            elif kind == "error":
                self.body, self.kind = msg.get("text", ""), "error"
                self.body_until = now + 12
            elif kind == "notice":
                if self.kind in ("confirm", "answer") and self.body_until > now:
                    return
                self.body, self.kind = msg.get("text", ""), "notice"
                self.body_until = now + 6
            elif kind == "cleared":
                self.heard, self.body, self.kind = "", "", ""
            else:
                return
            view = self._view(now)
        self.overlay.hud(view)

    def refresh(self) -> None:
        if self.overlay is not None:
            with self._lock:
                view = self._view(time.monotonic())
            self.overlay.hud(view)

    # ------------------------------------------------------------ view
    def _status(self, now: float) -> tuple[str, str]:
        s = self.agent_state
        if s == "thinking":
            return ("● 思考中" + (f" · 已做 {self.steps} 步" if self.steps else "")), "busy"
        if s == "acting":
            return f"● 第 {self.steps} 步 · {self.action_desc}" if self.steps else "● Claude 操作中", "busy"
        if s == "waiting_confirm":
            return "● 需要你确认", "confirm"
        if s == "paused":
            return ("● 你接管了鼠标，已暂停" if self.pause_reason == "takeover" else "● 已停止"), "error"
        if self.pen:
            return "● 画笔 · 按住左键画，右键擦掉，Esc 收起", "confirm"
        if self.done_line and self.kind == "answer" and now < self.body_until:
            return self.done_line, "done"
        if self.voice_status == "loading":
            return "● 语音模型加载中…", "idle"
        if self.mic_on:
            if self.mic_phase == "speech":
                return "● 在听你说…", "listen"
            if self.mic_phase == "transcribing":
                return "● 识别中…", "listen"
            return "● 正在听 · 直接说话", "listen"
        return "● 麦克风关闭 · Ctrl+Alt+Space 开启", "idle"

    def _view(self, now: float) -> dict:
        status, tone = self._status(now)
        busy = self.agent_state in ("thinking", "acting", "waiting_confirm")
        body, kind, hint = "", "", ""
        if self.kind in ("progress", "confirm") or (self.kind and now < self.body_until):
            body, kind = self.body, self.kind
        if kind == "progress" and not busy:
            body, kind = "", ""
        if kind == "confirm":
            hint = "说“确认”或“取消”，也可以在面板里点"
        heard = (f"{self.heard_who}：{_clip(self.heard, 120)}"
                 if self.heard and (busy or now < self.heard_until) else "")
        visible = bool(body or heard or busy or self.mic_on or self.pen or self.agent_state == "paused"
                       or self.voice_status == "loading")
        return {"status": status, "tone": tone, "heard": heard, "body": _clip(body, 260), "kind": kind,
                "hint": hint, "visible": visible}

    def _ticker(self) -> None:
        # Collapse expired answers and notices back to the status line.
        last = None
        while True:
            time.sleep(0.5)
            if self.overlay is None:
                continue
            with self._lock:
                view = self._view(time.monotonic())
            key = (view["body"], view["heard"], view["status"], view["visible"])
            if key != last:
                last = key
                self.overlay.hud(view)
