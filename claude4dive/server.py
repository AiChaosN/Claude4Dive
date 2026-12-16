"""Local web server for the control panel (127.0.0.1 only), plus voice, HUD and hotkeys."""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import subprocess
import threading
import webbrowser
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .computer import WindowsComputer, list_monitors  # imported first: sets DPI awareness
from .agent import Agent
from .config import MODELS, MODES, ROOT, Settings, find_shuoshuo
from .hotkeys import Hotkeys
from .hud import HudController
from .overlay import Overlay
from .notes import Notes
from .thinker import Thinker
from . import transcript

STATIC = Path(__file__).resolve().parent / "static"
STATE_FILE = ROOT / ".claude4dive-state.json"  # remembers the model and speed mode you picked
settings = Settings()
transcript.configure(settings.log)


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(**extra) -> None:
    """Remember what you picked (model, speed) and where you put things (panel, cards)."""
    state = _load_state()
    if agent is not None:
        state.update(model=agent.model, mode=agent.mode)
    state.update(extra)
    try:
        STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    except Exception:
        pass

# Events that describe live state rather than the conversation; never replayed.
_TRANSIENT = {"frame", "usage", "toggle_mic", "mic_level", "mic_phase", "mic_state", "voice_status",
              "tts_state", "hud_state"}


class Hub:
    """Fans events out to every open panel and the HUD; replays recent ones on reconnect."""

    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queue: asyncio.Queue | None = None
        self.history: deque[dict] = deque(maxlen=300)
        self.last_frame: dict | None = None
        self.state: dict = {"type": "state", "state": "idle", "reason": None}
        self.usage: dict | None = None
        self.hud: HudController | None = None

    def emit(self, msg: dict) -> None:  # any thread
        transcript.event(msg)
        if self.hud is not None:
            try:
                self.hud.on_event(msg)
            except Exception:
                pass
        loop = self.loop
        if loop is None or self.queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self.queue.put_nowait, msg)
        except RuntimeError:  # the server is shutting down; voice threads may still be talking
            pass

    async def pump(self) -> None:
        assert self.queue is not None
        while True:
            msg = await self.queue.get()
            kind = msg.get("type")
            if kind == "frame":
                self.last_frame = msg
            elif kind == "usage":
                self.usage = msg
            elif kind not in _TRANSIENT:
                if kind == "state":
                    self.state = msg
                elif kind == "cleared":
                    self.history.clear()
                self.history.append(msg)
            data = json.dumps(msg, ensure_ascii=False)
            for ws in list(self.clients):
                try:
                    await ws.send_text(data)
                except Exception:
                    self.clients.discard(ws)


hub = Hub()
computer: WindowsComputer | None = None
agent: Agent | None = None
voice = None  # VoiceListener when local speech recognition is available
overlay: Overlay | None = None
notes: Notes | None = None
thinker: Thinker | None = None
tts_on = settings.tts


def _on_screenshot(b64: str, media_type: str, w: int, h: int) -> None:
    hub.emit({"type": "frame", "data": b64, "media_type": media_type, "w": w, "h": h})


# ------------------------------------------------------------------ voice commands
_PUNCT = re.compile(r"[。，,.!！?？、\s]")
# While Claude waits for a yes/no: the whole sentence must be made of these words, after
# dropping fillers, so "嗯，可以，就这样" counts as yes but "发一下朋友圈" does not.
_YES_WORDS = ["确认", "确定", "可以", "好的", "好", "同意", "允许", "是的", "是", "对", "行", "没问题", "继续",
              "就这样", "就这么办", "就这么发", "就这样发", "发吧", "发送", "发出去", "发了吧", "发", "没错", "对的", "对对",
              "没毛病", "可以发", "允许发送", "ok", "okay", "yes"]
_NO_WORDS = ["取消", "不要", "不行", "拒绝", "算了", "先不发", "不发", "别发", "先别", "等一下", "等等", "别", "不", "no"]
_LEAD = re.compile(r"^(嗯|啊|呃|哦|噢|哎|唉|欸|诶|那就|那|然后)+")
_TAIL = re.compile(r"(了|吧|啊|呀|哈|嘛)+$")


_PARTICLES = ["了", "吧", "啊", "呀", "哈", "嘛", "嗯"]


def _words(words: list[str]) -> re.Pattern:
    words = words + _PARTICLES  # "算了吧", "可以啊"
    return re.compile("^(?:" + "|".join(sorted(map(re.escape, words), key=len, reverse=True)) + ")+$", re.I)


YES, NO = _words(_YES_WORDS), _words(_NO_WORDS)


def _is_answer(pattern: re.Pattern, bare: str) -> bool:
    lead = _LEAD.sub("", bare)
    return any(_TAIL.sub("", c) and pattern.match(c) for c in (lead, _TAIL.sub("", lead)))
STOP = re.compile(r"^(停|停止|停下|停一下|暂停|别动|stop)$", re.I)
RESUME = re.compile(r"^(继续|接着做|continue)$", re.I)
TTS_OFF = re.compile(r"^(关闭|关掉|停止|不要|别)(朗读|读了|念了|语音播报)|^静音$")
TTS_ON = re.compile(r"^(打开|开启|恢复)(朗读|语音播报)$")
HUD_OFF = re.compile(r"^(关闭|关掉|隐藏)(浮窗|悬浮窗)$")
HUD_ON = re.compile(r"^(打开|开启|显示)(浮窗|悬浮窗)$")
MIC_OFF = re.compile(r"^(关闭|关掉)(麦克风|语音)$|^别听了$")
_CLR_V = r"(清除|清掉|擦掉|去掉|删掉|删除|拿掉|关掉|关闭|清空|擦了|清了)"
_CLR_T = r"(标注|标记|框框|框|圈圈|圈|画的东西|画的|画|图形|画布|笔迹|涂鸦|屏幕上的东西|屏幕)"
CLEAR_MARKS = re.compile(rf"^(清屏|{_CLR_V}(所有|全部)?(的)?{_CLR_T}"
                         rf"|(你)?(把)?(这些|那些|这个|那个|刚才|屏幕上)?(的)?{_CLR_T}(都|全|全部)?(可以)?{_CLR_V})$")
PEN_ON = re.compile(r"^(打开|开启|拿出|用)?画笔$|^我(要|来)画$")
PEN_OFF = re.compile(r"^(关闭|关掉|收起|放下)画笔$")
NOTES_CLEAR = re.compile(r"^(清空|清除|删掉|删除)(所有)?笔记$")
NOTES_HIDE = re.compile(r"^(隐藏|关闭|关掉|收起)笔记(板|卡片)?$")
NOTES_SHOW = re.compile(r"^(显示|打开|展开)笔记(板|卡片)?$")
JOBS_CANCEL = re.compile(r"^(取消|停止|停掉|关掉|结束)(所有)?后台(的)?(任务|Claude ?Code)?$"
                         r"|^(把)?(所有|全部)?后台(的)?(那[两几]?个|这[两几]?个|所有|全部)?(任务|Claude ?Code)?(都|全)?"
                         r"(取消|停止|停掉|关掉|结束)(吧|了|掉)?$", re.I)
_MODEL_ALIASES = {
    "haiku": "claude-haiku-5-5", "海酷": "claude-haiku-5-5", "嗨酷": "claude-haiku-5-5", "海库": "claude-haiku-5-5",
    "哈库": "claude-haiku-5-5", "嗨库": "claude-haiku-5-5", "哈酷": "claude-haiku-5-5",
    "小模型": "claude-haiku-5-5", "快模型": "claude-haiku-5-5", "最快的模型": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5", "索内特": "claude-sonnet-5-5", "中模型": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5", "欧普斯": "claude-opus-5-5", "奥普斯": "claude-opus-5-5",
    "大模型": "claude-opus-5-5", "最强的模型": "claude-opus-5-5",
}
# Only a bare switch ("换成 Haiku", "用小模型") — "用 Sonnet 写首诗" is a task, not a switch.
SWITCH = re.compile(r"^(?:换成|换到|换用|切换到|切换成|切到|改用|用)(" + "|".join(
    sorted(map(re.escape, _MODEL_ALIASES), key=len, reverse=True)) + r")(?:模型)?(?:吧)?$", re.I)


def _model_from_words(word: str) -> str | None:
    return _MODEL_ALIASES.get(word.lower())


def set_tts(on: bool) -> None:
    global tts_on
    tts_on = bool(on)
    hub.emit({"type": "tts_state", "on": tts_on})


def set_pen(on) -> None:
    """Your pen: on=None toggles. Not while Claude works, since the pen would catch its clicks."""
    if overlay is None:
        hub.emit({"type": "notice", "text": "画笔需要屏幕浮层，这台电脑上没有打开。"})
        return
    on = (not overlay.pen_on) if on is None else bool(on)
    if on and agent is not None and agent.running:
        hub.emit({"type": "notice", "text": "Claude 正在操作，先等它做完（或双击 Esc 停下）再画。"})
        return
    if on != overlay.pen_on:
        overlay.set_pen(on)


def _on_pen(on: bool) -> None:
    hub.emit({"type": "pen", "on": on})
    hub.emit({"type": "notice", "text": "画笔已打开：按住左键画，右键擦掉，Esc 或 Ctrl+Alt+D 收起。画完直接说话问。"
              if on else "画笔已收起，画的内容会留着给 Claude 看。"})


def set_hud(on: bool) -> None:
    if overlay is not None:
        overlay.set_hud_enabled(bool(on))
    hub.emit({"type": "hud_state", "on": bool(on), "available": overlay is not None})


def is_quick(text: str) -> bool:
    """Spoken commands that must not wait to see whether you keep talking: stop, continue, yes, no."""
    if agent is None:
        return False
    bare = _PUNCT.sub("", text)
    state = agent.state
    if state == "waiting_confirm" and (_is_answer(YES, bare) or _is_answer(NO, bare)):
        return True
    return bool((state in ("thinking", "acting") and STOP.match(bare)) or (state == "paused" and RESUME.match(bare)))


def route_text(text: str, source: str = "voice") -> None:
    """Spoken (or typed) text: a quick command, a confirmation, or a task for Claude."""
    assert agent is not None
    bare = _PUNCT.sub("", text)
    state = agent.state
    transcript.write("input", source=source, text=text, agent_state=state)
    if state == "waiting_confirm":
        if _is_answer(YES, bare):
            hub.emit({"type": "notice", "text": f"听到“{bare}”，已允许。"})
            return agent.confirm(True)
        if _is_answer(NO, bare):
            hub.emit({"type": "notice", "text": f"听到“{bare}”，已拒绝。"})
            return agent.confirm(False)
    if state in ("thinking", "acting") and STOP.match(bare):
        return agent.stop()
    if state == "paused" and RESUME.match(bare):
        return agent.resume()
    m = SWITCH.match(bare)
    model = _model_from_words(m.group(1)) if m else None
    if model and agent.set_model(model):
        _save_state()
        hub.emit({"type": "notice", "text": f"已切换到 {MODELS[model]['label']}，下一步开始生效。"})
        return
    if CLEAR_MARKS.match(_TAIL.sub("", _LEAD.sub("", bare))):
        if overlay is not None:
            overlay.clear_annotations(everything=True)
        hub.emit({"type": "notice", "text": "已清除标注和画笔。"})
        return
    if NOTES_CLEAR.match(bare) and notes is not None:
        notes.clear()
        hub.emit({"type": "notice", "text": "笔记已清空。"})
        return
    if JOBS_CANCEL.match(bare):
        n = thinker.cancel_all() if thinker is not None else 0
        hub.emit({"type": "notice", "text": f"已取消 {n} 个后台任务。" if n else "没有正在运行的后台任务。"})
        return
    for pattern, action, note in (
        (TTS_OFF, lambda: set_tts(False), "已关闭朗读。"),
        (TTS_ON, lambda: set_tts(True), "已打开朗读。"),
        (HUD_OFF, lambda: set_hud(False), "已隐藏浮窗。"),
        (HUD_ON, lambda: set_hud(True), "已显示浮窗。"),
        (MIC_OFF, lambda: voice and voice.set_enabled(False), "麦克风已关闭，按 Ctrl+Alt+Space 重新打开。"),
        (PEN_ON, lambda: set_pen(True), ""),
        (PEN_OFF, lambda: set_pen(False), ""),
        (NOTES_HIDE, lambda: overlay and overlay.set_notes_visible(False), "笔记已隐藏，说“显示笔记”再打开。"),
        (NOTES_SHOW, lambda: overlay and overlay.set_notes_visible(True), "已显示笔记。"),
    ):
        if pattern.match(bare):
            action()
            if note:
                hub.emit({"type": "notice", "text": note})
            return
    agent.submit(text)


# ------------------------------------------------------------------ panel window
def _find_browser() -> str | None:
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    return next((c for c in candidates if os.path.exists(c)), None)


def _panel_rect(panel_w: int = 420) -> tuple[int, int, int, int]:
    """Where to put the panel, in the browser's logical pixels.

    With several monitors it goes on another monitor, on the side nearest the
    one Claude works on, so it never covers what Claude sees. With one monitor
    it docks at the right edge.
    """
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem() or 96
    except Exception:
        dpi = 96
    scale = dpi / 96
    assert computer is not None
    work = (computer.left, computer.top, computer.width, computer.height)
    others = [m for m in list_monitors() if (m["left"], m["top"], m["width"], m["height"]) != work]
    if others:
        m = min(others, key=lambda o: abs((o["left"] + o["width"] / 2) - (computer.left + computer.width / 2)))
        left, top, width, height = m["left"], m["top"], m["width"], m["height"]
        on_left = left + width / 2 < computer.left + computer.width / 2
    else:
        left, top, width, height = work
        on_left = True  # dock at the right edge of the only screen
    lx, ly, lw, lh = (round(v / scale) for v in (left, top, width, height))
    panel_h = max(600, lh - 90)
    x = lx + lw - panel_w - 6 if on_left else lx + 6
    return x, ly + 8, panel_w, panel_h


def _saved_panel_rect() -> Optional[tuple[int, int, int, int]]:
    """Where you last left the panel (browser pixels), if that is still on a monitor."""
    rect = _load_state().get("panel")
    try:
        x, y, w, h = (int(v) for v in rect)
    except (TypeError, ValueError):
        return None
    if not (300 <= w <= 3000 and 300 <= h <= 3000):
        return None
    try:
        scale = (ctypes.windll.user32.GetDpiForSystem() or 96) / 96
    except Exception:
        scale = 1.0
    for m in list_monitors():
        ml, mt, mw, mh = (v / scale for v in (m["left"], m["top"], m["width"], m["height"]))
        # at least the title bar's middle must be on this monitor, so it can be grabbed
        if ml <= x + w / 2 <= ml + mw and mt <= y + 10 <= mt + mh:
            return x, y, w, h
    return None


def _open_panel(url: str) -> None:
    """Open the panel as a narrow app window."""
    browser = _find_browser()
    if not browser:
        webbrowser.open(url)
        return
    x, y, panel_w, panel_h = _saved_panel_rect() or _panel_rect()
    profile = ROOT / ".panel-profile"  # own profile: remembers the mic permission, honours window size
    subprocess.Popen([
        browser,
        f"--app={url}",
        f"--user-data-dir={profile}",
        f"--window-size={panel_w},{panel_h}",
        f"--window-position={x},{y}",
        "--autoplay-policy=no-user-gesture-required",  # read answers aloud even if the panel was never clicked
        "--no-first-run",
        "--no-default-browser-check",
    ])


def _start_voice() -> None:
    global voice
    if settings.stt == "browser":
        return
    try:
        from .voice import ShuoshuoTranscriber, Transcriber, VoiceListener, whisper_available
        import sounddevice  # noqa: F401  (fail early if PortAudio is missing)
    except Exception as e:
        print(f"  [voice] microphone capture unavailable ({e}); using the browser's speech recognition.")
        return
    engines = []
    if settings.stt in ("auto", "shuoshuo"):
        found = find_shuoshuo(settings)
        if found:
            server, token, source = found
            engines.append(ShuoshuoTranscriber(server, token, source))
            print(f"  [voice] 说说 server {server} (from {source})")
        elif settings.stt == "shuoshuo":
            print("  [voice] 找不到说说的地址：在 .env 里设 SHUOSHUO_SERVER 和 SHUOSHUO_TOKEN，"
                  "或者 SHUOSHUO_CONFIG=说说客户端的 config.ini")
    if whisper_available():
        engines.append(Transcriber(settings.voice_model, settings.voice_lang, ROOT / ".models"))
    if not engines:
        print("  [voice] no recognizer available; using the browser's speech recognition.")
        return
    voice = VoiceListener(route_text, hub.emit, engines=engines, silence=settings.voice_silence, mic=settings.mic,
                          hold=settings.voice_hold, quick=is_quick, duplex=settings.listen_while_speaking)
    hub.emit(voice.info())

    def enable_when_ready() -> None:
        if voice.wait_ready() and settings.mic_on_start:
            voice.set_enabled(True)

    threading.Thread(target=enable_when_ready, daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global computer, agent, overlay, notes, thinker
    hub.loop = asyncio.get_running_loop()
    hub.queue = asyncio.Queue()
    pump = asyncio.create_task(hub.pump())

    computer = WindowsComputer(
        long_edge=settings.long_edge,
        image_format=settings.image_format,
        on_screenshot=_on_screenshot,
        monitor=settings.monitor,
        cursor=settings.cursor,
    )
    if settings.overlay or settings.hud:
        overlay = Overlay(computer.left, computer.top, computer.width, computer.height,
                          hud=settings.hud, hud_pos=settings.hud_pos, places=_load_state().get("places"))
        if not overlay.ok:
            overlay = None
    computer.overlay = overlay if settings.overlay else None
    hub.hud = HudController(overlay)
    agent = Agent(computer, settings, hub.emit, overlay=overlay)
    notes = Notes(on_change=lambda title, items: overlay and overlay.notes(title, items))
    agent.notes = notes
    if overlay is not None:
        overlay.on_pen = _on_pen

        def card_moved(name: str, place) -> None:
            places = dict(_load_state().get("places") or {})
            places[name] = list(place) if place else None
            _save_state(places=places)
        overlay.on_moved = card_moved
        overlay.notes(notes.title, notes.items)
    if settings.thinker_url:
        thinker = Thinker(settings.thinker_url, settings.thinker_token, hub.emit,
                          deliver=lambda text, label: agent.submit(text, label=label),
                          board=lambda lines: overlay and overlay.board_jobs(lines))
        agent.thinker = thinker

        def check_thinker() -> None:
            problem = thinker.check()
            print(f"  [thinker] {'后台 Claude Code 可用' if not problem else '后台 Claude Code 连不上：' + problem}"
                  f" · {settings.thinker_url}")
        threading.Thread(target=check_thinker, daemon=True).start()
    saved = _load_state()
    if saved.get("model") in MODELS:  # what you last picked in the panel wins over .env
        agent.model = saved["model"]
    if saved.get("mode") in MODES:
        agent.mode = saved["mode"]
    _start_voice()

    def double_esc() -> None:
        if agent and agent.running:
            agent.stop()

    def toggle_mic() -> None:
        if voice is not None:
            voice.toggle()
        else:
            hub.emit({"type": "toggle_mic"})

    Hotkeys(double_esc, toggle_mic, computer.is_injecting, on_pen=set_pen,
            pen_on=lambda: bool(overlay and overlay.pen_on)).start()

    url = f"http://127.0.0.1:{settings.port}/"
    print(f"\n  Claude4dive 已启动: {url}")
    print(f"  模型 {agent.model} · 操作屏幕 {computer.width}x{computer.height} @ ({computer.left},{computer.top}) "
          f"· Claude 看到 {computer.shot_w}x{computer.shot_h}")
    asr = " → ".join(e.model_name for e in voice.engines) + "（备用）" * (len(voice.engines) > 1) if voice else "浏览器"
    print(f"  语音识别 {asr} · "
          f"浮窗 {'开' if overlay and settings.hud else '关'}"
          f"{'（不进截图）' if overlay and overlay.capture_safe else ''} · "
          f"{'Claude 用自己的指针，不动你的鼠标' if computer.own_cursor else 'Claude 用你的鼠标，动鼠标会暂停'}")
    print("  双击 Esc 停止 · Ctrl+Alt+Space 开关麦克风 · Ctrl+Alt+D 画笔 · 关闭此窗口即退出\n")
    if settings.open_panel:
        threading.Timer(0.6, _open_panel, args=(url,)).start()
    try:
        yield
    finally:
        pump.cancel()
        if agent:
            agent.stop()
        if voice:
            voice.set_enabled(False)


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def no_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache"  # updates show up without a hard refresh
    return response


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


def _origin_ok(ws: WebSocket) -> bool:
    # Only our own page may drive the computer: a web page in any other origin
    # could otherwise open ws://127.0.0.1 and send tasks.
    origin = ws.headers.get("origin", "")
    return origin in (f"http://127.0.0.1:{settings.port}", f"http://localhost:{settings.port}")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not _origin_ok(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    hub.clients.add(ws)
    assert computer is not None and agent is not None
    await ws.send_text(json.dumps({
        "type": "hello",
        "model": agent.model,
        "models": {k: {"label": v["label"], "hint": v["hint"], "fast": v["fast"]} for k, v in MODELS.items()},
        "mode": agent.mode,
        "modes": {k: v["label"] for k, v in MODES.items()},
        "screen": [computer.width, computer.height],
        "shot": [computer.shot_w, computer.shot_h],
        "can_resume": agent.pending is not None and not agent.running,
        "stt": "whisper" if voice is not None else "browser",
        "tts": tts_on,
        "hud": bool(overlay and overlay.hud_enabled),
        "hud_available": overlay is not None,
        "history": list(hub.history),
    }, ensure_ascii=False))
    extra = [hub.state, hub.usage, hub.last_frame]
    if voice is not None:
        extra += [voice.info(), {"type": "mic_state", "on": voice.enabled}]
    for msg in extra:
        if msg:
            await ws.send_text(json.dumps(msg, ensure_ascii=False))
    try:
        while True:
            try:
                msg = json.loads(await ws.receive_text())
            except (ValueError, TypeError):
                continue
            kind = msg.get("type")
            if kind == "task":
                route_text(str(msg.get("text", ""))[:4000], source="typed")
            elif kind == "stop":
                agent.stop()
            elif kind == "resume":
                agent.resume()
            elif kind == "confirm":
                agent.confirm(bool(msg.get("approved")))
            elif kind == "mode":
                agent.set_mode(str(msg.get("mode")))
                _save_state()
            elif kind == "model":
                if agent.set_model(str(msg.get("model"))):
                    _save_state()
            elif kind == "reset":
                if agent.reset():
                    hub.emit({"type": "cleared"})
            elif kind == "mic" and voice is not None:
                voice.set_enabled(bool(msg.get("on")))
            elif kind == "tts" and voice is not None:
                # The panel is reading aloud: tell the listener, so Claude's own voice is not taken for yours.
                said = str(msg.get("text") or "")[:2000]
                chars = int(msg.get("chars") or len(said))
                voice.set_muted(bool(msg.get("speaking")), max_seconds=min(45.0, 1.5 + chars / 3.5), text=said)
            elif kind == "tts_set":
                set_tts(bool(msg.get("on")))
            elif kind == "hud_set":
                set_hud(bool(msg.get("on")))
            elif kind == "panel_rect":  # the panel window moved or was resized: open it there next time
                try:
                    rect = [int(v) for v in msg.get("rect")][:4]
                except (TypeError, ValueError):
                    continue
                if len(rect) == 4 and rect != _load_state().get("panel"):
                    _save_state(panel=rect)
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(ws)


def _port_free(port: int) -> bool:
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _is_claude4dive(port: int) -> bool:
    import urllib.request

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/", timeout=2) as r:
            return b"<title>Claude4dive</title>" in r.read(4096)
    except Exception:
        return False


ALREADY_RUNNING = 3  # exit code start.bat recognises


def main() -> None:
    port = settings.port
    if not _port_free(port):
        if _is_claude4dive(port):
            print(f"\n  Claude4dive 已经在运行了（端口 {port}），这次不再启动第二个。")
            print("  要换成刚更新的版本：先关掉之前那个 Claude4dive 命令行窗口，再运行 start.bat。")
            print(f"  只是找不到面板的话，用浏览器打开 http://127.0.0.1:{port}/\n")
            raise SystemExit(ALREADY_RUNNING)
        free = next((p for p in range(port + 1, port + 40) if _port_free(p)), None)
        if free is None:
            raise SystemExit(f"端口 {port} 到 {port + 39} 都被占用了：在 .env 里设 CLAUDE4DIVE_PORT=别的端口")
        print(f"  端口 {port} 被别的程序占用了，这次改用 {free}。")
        settings.port = free
    uvicorn.run(app, host="127.0.0.1", port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()
