"""Speech recognition: microphone -> energy-based segmentation -> a recognizer.

Runs in the server process, so it keeps listening whether or not the panel is
visible. Recognizers, in order of preference:
  * 说说 (shuoshuo): your own Qwen3-ASR server, reached over the LAN or Tailscale.
    Much more accurate on Mandarin than Whisper.
  * faster-whisper on this machine (GPU when CUDA works, otherwise CPU), used when
    说说 is not configured or does not answer.
"""
from __future__ import annotations

import os
import queue
import re
import threading
import time
import traceback
import io
import wave
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import numpy as np

from . import transcript

SAMPLE_RATE = 16000
FRAME = 480  # 30 ms at 16 kHz
FRAME_SEC = FRAME / SAMPLE_RATE

# Whisper tends to invent these on silence or noise.
_HALLUCINATION = re.compile(
    r"(字幕|订阅|点赞|打赏|转发|谢谢观看|感谢观看|谢谢大家|明镜|Amara|请不吝|下次再见|下期再见|"
    r"thank(s| you) for watching|subscribe)",
    re.IGNORECASE,
)
_ONLY_PUNCT = re.compile(r"^[\s\W_]*$")
_PROMPT = "以下是普通话的句子，用简体中文书写，可能夹杂英文术语，比如 Claude、Edge、Chrome、GitHub、Python。"


def _add_cuda_dll_dirs() -> None:
    """Make the cuBLAS / cuDNN DLLs from the nvidia-* pip wheels findable on Windows."""
    try:
        import nvidia  # namespace package installed by nvidia-cublas-cu12 / nvidia-cudnn-cu12
    except ImportError:
        return
    for base in list(getattr(nvidia, "__path__", [])):
        for sub in ("cublas", "cudnn", "cuda_runtime", "cuda_nvrtc"):
            d = Path(base) / sub / "bin"
            if d.is_dir():
                try:
                    os.add_dll_directory(str(d))
                except (AttributeError, OSError):
                    pass
                os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")


class Segmenter:
    """Cuts a stream of 30 ms frames into utterances, using loudness against an adaptive noise floor."""

    def __init__(self, silence_end: float = 1.0, min_voiced: float = 0.2, max_len: float = 30.0,
                 preroll: float = 0.3, start_after: float = 0.12):
        self.silence_frames = max(1, round(silence_end / FRAME_SEC))
        self.min_voiced_frames = max(1, round(min_voiced / FRAME_SEC))
        self.max_frames = round(max_len / FRAME_SEC)
        self.preroll_frames = round(preroll / FRAME_SEC)
        self.start_frames = max(1, round(start_after / FRAME_SEC))
        self.noise = 0.003
        self.reset()

    def reset(self) -> None:
        self.pre: list[np.ndarray] = []
        self.buf: list[np.ndarray] = []
        self.in_speech = False
        self.run = 0
        self.silent = 0
        self.voiced = 0

    @property
    def threshold(self) -> float:
        return max(self.noise * 3.5, 0.006)

    def feed(self, frame: np.ndarray) -> Optional[np.ndarray]:
        rms = float(np.sqrt(np.mean(frame * frame)) + 1e-9)
        loud = rms > self.threshold
        if not self.in_speech:
            if not loud:  # learn the room's noise level only from quiet frames
                self.noise = min(0.05, max(0.0005, 0.97 * self.noise + 0.03 * rms))
            self.pre.append(frame)
            if len(self.pre) > self.preroll_frames + self.start_frames:
                self.pre.pop(0)
            self.run = self.run + 1 if loud else 0
            if self.run >= self.start_frames:
                self.in_speech = True
                self.buf = list(self.pre)
                self.pre = []
                self.voiced = self.run
                self.silent = 0
            return None

        self.buf.append(frame)
        if rms > self.threshold * 0.7:  # a little hysteresis so soft syllables don't end the phrase
            self.silent = 0
            self.voiced += 1
        else:
            self.silent += 1
        if self.silent >= self.silence_frames or len(self.buf) >= self.max_frames:
            keep = len(self.buf) - max(0, self.silent - round(0.25 / FRAME_SEC))
            audio = np.concatenate(self.buf[:keep]) if keep > 0 else None
            enough = self.voiced >= self.min_voiced_frames
            self.reset()
            return audio if (audio is not None and enough) else None
        return None


_CJK_END = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]$")
_CJK_START = re.compile(r"^[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")


_NOT_WORD = re.compile(r"[\W_]+")


def is_echo(piece: str, spoken: str) -> bool:
    """Does a recognized piece look like a stretch of what Claude was reading aloud?"""
    a, b = _NOT_WORD.sub("", piece.lower()), _NOT_WORD.sub("", spoken.lower())
    if not a or not b:
        return False
    if len(a) <= 3:  # "好了" echoing a short answer; but "确认" said over "需要你确认：…" is you
        return len(b) <= 6 and a in b
    grams = {a[i:i + 2] for i in range(len(a) - 1)}
    return sum(g in b for g in grams) / len(grams) >= 0.6


def join_pieces(parts: list[str]) -> str:
    """Join recognized pieces of one sentence: no space between Chinese pieces, a space otherwise."""
    out = ""
    for p in (p.strip() for p in parts):
        if not p:
            continue
        out = p if not out else out + ("" if _CJK_END.search(out) or _CJK_START.match(p) else " ") + p
    return out


def clean_transcript(text: str, whisper: bool = True) -> str:
    text = text.strip()
    if not text or _ONLY_PUNCT.match(text):
        return ""
    if whisper and _HALLUCINATION.search(text) and len(text) < 30:
        return ""
    return text


class Resampler:
    """Streaming resampler for microphones that refuse 16 kHz.

    Low-pass first (windowed sinc), then interpolate: plain interpolation from 48 kHz
    folds everything above 8 kHz back into the speech band, which hurts recognition.
    """

    def __init__(self, src: int, dst: int = SAMPLE_RATE, taps: int = 127):
        self.step = src / dst
        fc = 0.45 * dst / src  # cutoff in cycles per input sample, just under the new Nyquist
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(taps)
        self.h = (h / h.sum()).astype(np.float32)
        self.hist = np.zeros(taps - 1, dtype=np.float32)
        self.tail = np.zeros(0, dtype=np.float32)
        self.pos = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        full = np.concatenate([self.hist, x.astype(np.float32)])
        y = np.convolve(full, self.h, mode="valid")
        self.hist = full[-(len(self.h) - 1):]
        buf = np.concatenate([self.tail, y])
        last = len(buf) - 1
        if last < self.pos:
            return np.zeros(0, dtype=np.float32)
        count = int((last - self.pos) // self.step) + 1
        where = self.pos + self.step * np.arange(count)
        out = np.interp(where, np.arange(len(buf)), buf)
        self.pos = self.pos + self.step * count - last
        self.tail = buf[-1:]
        return out.astype(np.float32)


def wav_bytes(audio: np.ndarray, rate: int = SAMPLE_RATE) -> bytes:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return out.getvalue()


class ShuoshuoTranscriber:
    """Sends each sentence to a 说说 server (POST /asr with the WAV, Bearer token) and gets {"text"} back."""

    kind = "shuoshuo"
    broken = False

    def __init__(self, server: str, token: str, source: str = ""):
        import urllib.request

        self.server = server.rstrip("/")
        self.token = token
        self.source = source
        host = urlparse(self.server).hostname or self.server
        self.model_name = f"说说 Qwen3-ASR @ {host}"
        self.device = host
        # No proxies: the server is on your LAN / tailnet, a system proxy would only get in the way.
        self._http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _call(self, path: str, body: Optional[bytes] = None, timeout: float = 20.0) -> tuple[int, dict]:
        import json
        import urllib.error
        import urllib.request

        req = urllib.request.Request(self.server + path, data=body, method="POST" if body is not None else "GET")
        if body is not None:
            req.add_header("Content-Type", "audio/wav")
            if self.token:
                req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with self._http.open(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read() or b"{}")
            except Exception:
                data = {}
            return e.code, data

    def health(self, timeout: float = 4.0) -> bool:
        try:
            code, data = self._call("/health", timeout=timeout)
            return code == 200 and bool(data.get("ok"))
        except Exception:
            return False

    def load(self) -> str:
        code, data = self._call("/health", timeout=4.0)
        if code != 200:
            raise ConnectionError(f"/health 返回 HTTP {code}")
        self.transcribe(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))  # proves the token works
        return self.device

    def transcribe(self, audio: np.ndarray) -> str:
        code, data = self._call("/asr", wav_bytes(audio))
        if code == 401:
            self.broken = True  # a wrong token will not fix itself: stop switching back to it
            raise PermissionError("说说的 token 不对（看说说客户端 config.ini 里的 token）")
        if code == 400:  # empty or too-short audio
            return ""
        if code != 200:
            raise ConnectionError(f"HTTP {code}: {data.get('error', '')}")
        return clean_transcript(str(data.get("text", "")), whisper=False)


def whisper_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("faster_whisper") is not None


class Transcriber:
    kind = "whisper"

    def __init__(self, model: str, language: Optional[str], download_root: Path):
        self.model_name = f"Whisper {model}"
        self.model_id = model
        self.language = language or None
        self.download_root = download_root
        self.model = None
        self.device = None

    def load(self) -> str:
        _add_cuda_dll_dirs()
        from faster_whisper import WhisperModel

        attempts = [("cuda", "float16"), ("cpu", "int8")]
        last: Optional[Exception] = None
        for device, compute_type in attempts:
            try:
                model = WhisperModel(self.model_id, device=device, compute_type=compute_type,
                                     download_root=str(self.download_root))
                # A tiny run proves the GPU kernels actually work on this card.
                list(model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language="zh",
                                      beam_size=1, without_timestamps=True)[0])
                self.model, self.device = model, device
                return device
            except Exception as e:  # e.g. no CUDA, missing DLL, unsupported GPU
                last = e
                print(f"  [voice] {device} not usable: {e}")
        raise RuntimeError(f"Whisper could not start: {last}")

    def transcribe(self, audio: np.ndarray) -> str:
        assert self.model is not None
        segments, _info = self.model.transcribe(
            audio,
            language=self.language,
            beam_size=3,
            vad_filter=True,
            initial_prompt=_PROMPT if (self.language or "zh") == "zh" else None,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        parts = [s.text for s in segments if not (s.no_speech_prob > 0.6 and s.avg_logprob < -0.8)]
        return clean_transcript("".join(parts))

    def health(self, timeout: float = 0) -> bool:
        return self.model is not None


class VoiceListener:
    """Owns the microphone stream, the segmenter thread and the recognizer thread.

    engines are tried in order: the first that starts is used. When the preferred one
    (说说) fails, the next (local Whisper) takes over and the preferred one is checked
    again every 30 seconds.
    """

    def __init__(self, on_text: Callable[[str], None], emit: Callable[[dict], None], *,
                 engines: list, silence: float = 1.0, mic: str = "", hold: float = 1.0,
                 quick: Optional[Callable[[str], bool]] = None, duplex: bool = True):
        assert engines
        self.on_text = on_text
        # A pause cuts a piece after `silence` seconds and recognition starts at once, but the text is
        # held `hold` more seconds: if you keep talking, the pieces are sent as one sentence.
        # `quick(text)` marks commands that must not wait, such as "停" or "确认".
        self.hold = max(0.0, hold)
        self.quick = quick
        self._held: list[str] = []
        self._held_until = 0.0
        self._held_since = 0.0
        self._inflight = 0
        self._hold_cv = threading.Condition()
        # duplex: keep listening while Claude reads an answer aloud. Pieces that are only Claude's
        # own voice coming back through speakers are dropped by comparing them with what was read.
        self.duplex = duplex
        self._tts_text = ""
        self._tts_start = 0.0
        self._tts_end: Optional[float] = None
        self.emit = emit
        self.mic = mic
        self.engines = engines
        self.transcriber = engines[0]
        self._loaded: set[int] = set()
        self._watching = False
        self.segmenter = Segmenter(silence_end=silence)
        self.status = "loading"  # loading | ready | error
        self.error: Optional[str] = None
        self.enabled = False
        self._muted_until = 0.0
        self._stream = None
        self._resample = None
        self._frames: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=1000)
        self._utterances: "queue.Queue[tuple[np.ndarray, float]]" = queue.Queue()
        self._ready = threading.Event()
        self._lock = threading.Lock()
        threading.Thread(target=self._load, name="voice-load", daemon=True).start()
        threading.Thread(target=self._segment_loop, name="voice-seg", daemon=True).start()
        threading.Thread(target=self._transcribe_loop, name="voice-asr", daemon=True).start()
        threading.Thread(target=self._hold_loop, name="voice-hold", daemon=True).start()

    # ------------------------------------------------------------ state
    def info(self) -> dict:
        return {"type": "voice_status", "status": self.status, "device": self.transcriber.device,
                "model": self.transcriber.model_name, "engine": self.transcriber.kind, "error": self.error}

    def _start(self, i: int) -> None:
        eng = self.engines[i]
        if i in self._loaded:
            return
        if eng.kind == "whisper":
            print(f"  [voice] loading {eng.model_name} (the first time it downloads about 1.6 GB)...")
        where = eng.load()
        self._loaded.add(i)
        print(f"  [voice] {eng.model_name} ready" + (f" on {where}" if eng.kind == "whisper" else ""))

    def _load(self) -> None:
        errors = []
        for i, eng in enumerate(self.engines):
            try:
                self._start(i)
                self.transcriber = eng
                self.status, self.error = "ready", None
                break
            except Exception as e:
                errors.append(f"{eng.model_name}: {e}")
                print(f"  [voice] {eng.model_name} not usable: {e}")
                if i + 1 < len(self.engines):
                    self.emit({"type": "notice", "text": f"连不上{eng.model_name}，先用本地 {self.engines[i + 1].model_name}。"})
        else:
            self.status, self.error = "error", "; ".join(errors)
        self._ready.set()
        self.emit(self.info())
        if self.status == "ready" and self.transcriber is not self.engines[0]:
            self._watch_preferred()

    def _watch_preferred(self) -> None:
        """While on the fallback, check the preferred recognizer every 30 s and switch back when it answers."""
        if self._watching:
            return
        self._watching = True

        def watch() -> None:
            first = self.engines[0]
            while self.transcriber is not first and not getattr(first, "broken", False):
                time.sleep(30)
                try:
                    if first.health():
                        self._start(0)
                        self.transcriber = first
                        print(f"  [voice] {first.model_name} is back")
                        self.emit({"type": "notice", "text": f"已切回{first.model_name}。"})
                        self.emit(self.info())
                except Exception:
                    pass
            self._watching = False

        threading.Thread(target=watch, name="voice-watch", daemon=True).start()

    def _recognize(self, audio: np.ndarray) -> str:
        """Transcribe with the current recognizer; on failure fall through to the next one."""
        start = self.engines.index(self.transcriber)
        for i in range(start, len(self.engines)):
            eng = self.engines[i]
            try:
                if i != start:
                    self._start(i)
                text = eng.transcribe(audio)
                if eng is not self.transcriber:
                    self.transcriber = eng
                    self.emit(self.info())
                    self._watch_preferred()
                return text
            except Exception as e:
                print(f"  [voice] {eng.model_name} failed: {e}")
                if i + 1 < len(self.engines):
                    self.emit({"type": "notice", "text": f"{eng.model_name}这次没响应，改用本地 {self.engines[i + 1].model_name}。"})
                else:
                    raise
        return ""

    # ------------------------------------------------------------ microphone
    def set_enabled(self, on: bool) -> None:
        with self._lock:
            if on and self._stream is None:
                try:
                    self._open_stream()
                except Exception as e:
                    traceback.print_exc()
                    self.emit({"type": "error", "text": f"打不开麦克风：{e}"})
                    on = False
            elif not on and self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                finally:
                    self._stream = None
            self.enabled = on
            self.segmenter.reset()
        self.emit({"type": "mic_state", "on": self.enabled})

    def toggle(self) -> None:
        self.set_enabled(not self.enabled)

    def set_muted(self, muted: bool, max_seconds: float = 30.0, text: str = "") -> None:
        """Claude starts or stops reading aloud.

        duplex: keep listening and remember what is being read, to tell your voice from its echo.
        Otherwise ignore the microphone meanwhile (and briefly after); max_seconds caps that in
        case the panel never reports the end of speech.
        """
        now = time.monotonic()
        if self.duplex:
            if muted:
                self._tts_text, self._tts_start, self._tts_end = text, now, now + max_seconds
            elif self._tts_end is None or self._tts_end > now:
                self._tts_end = now
            return
        self._muted_until = now + (max_seconds if muted else 0.35)
        self.segmenter.reset()

    def _speaking(self) -> bool:
        return bool(self._tts_text) and self._tts_end is not None and time.monotonic() < self._tts_end

    def _echo(self, text: str, started: float) -> bool:
        """A piece that began while Claude was reading and matches what it read is its own voice."""
        if not self._tts_text or self._tts_end is None:
            return False
        if not (self._tts_start - 0.2 <= started <= self._tts_end + 0.3):
            return False
        return is_echo(text, self._tts_text)

    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        return self._ready.wait(timeout) and self.status == "ready"

    def _open_stream(self) -> None:
        import sounddevice as sd

        device = None
        if self.mic:
            device = int(self.mic) if self.mic.isdigit() else self.mic
        try:
            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=FRAME,
                                    device=device, callback=self._callback)
            self._resample = None
        except Exception:
            # Some devices refuse 16 kHz: record at their native rate and resample.
            native = int(sd.query_devices(device, "input")["default_samplerate"])
            self._resample = Resampler(native)
            stream = sd.InputStream(samplerate=native, channels=1, dtype="float32",
                                    blocksize=round(FRAME * native / SAMPLE_RATE), device=device,
                                    callback=self._callback)
        stream.start()
        self._stream = stream
        name = sd.query_devices(stream.device)["name"] if hasattr(stream, "device") else "default"
        rate = f" ({int(self._resample.step * SAMPLE_RATE)} Hz -> 16 kHz)" if self._resample else ""
        print(f"  [voice] microphone on: {name}{rate}")

    def _callback(self, indata, frames, time_info, status) -> None:
        mono = indata[:, 0].copy()
        if self._resample:
            mono = self._resample.process(mono)
        try:
            self._frames.put_nowait(mono)
        except queue.Full:
            pass

    # ------------------------------------------------------------ worker threads
    def _segment_loop(self) -> None:
        pending = np.zeros(0, dtype=np.float32)
        last_level = 0.0
        phase = "idle"
        while True:
            chunk = self._frames.get()
            pending = np.concatenate([pending, chunk])
            while len(pending) >= FRAME:
                frame, pending = pending[:FRAME], pending[FRAME:]
                if time.monotonic() < self._muted_until or not self.enabled:
                    if phase != "idle":
                        phase = "idle"
                        self.emit({"type": "mic_phase", "phase": phase})
                    continue
                audio = self.segmenter.feed(frame)
                new_phase = "speech" if self.segmenter.in_speech else "idle"
                if new_phase != phase:
                    phase = new_phase
                    self.emit({"type": "mic_phase", "phase": phase})
                if audio is not None:
                    with self._hold_cv:
                        self._inflight += 1
                    self._utterances.put((audio, time.monotonic()))
            now = time.monotonic()
            if now - last_level > 0.1 and self.enabled:
                last_level = now
                rms = float(np.sqrt(np.mean(chunk * chunk)) + 1e-9)
                level = min(1.0, max(0.0, (20 * np.log10(rms) + 60) / 45))  # -60 dBFS .. -15 dBFS
                self.emit({"type": "mic_level", "level": round(level, 2)})

    def _transcribe_loop(self) -> None:
        while True:
            audio, ended = self._utterances.get()
            text = ""
            try:
                text = self._transcribe_one(audio)
            except Exception:
                traceback.print_exc()
            finally:
                self._deliver(text, ended, len(audio) / SAMPLE_RATE)

    def _transcribe_one(self, audio: np.ndarray) -> str:
        if not self._ready.is_set():
            self.emit({"type": "notice", "text": "语音识别还在启动，好了以后会处理你刚才说的话。"})
            self._ready.wait()
        if self.status != "ready":
            return ""
        self.emit({"type": "mic_phase", "phase": "transcribing"})
        t0 = time.perf_counter()
        try:
            text = self._recognize(audio)
        except Exception as e:
            traceback.print_exc()
            self.emit({"type": "error", "text": f"语音识别出错：{e}"})
            text = ""
        took = time.perf_counter() - t0
        self.emit({"type": "mic_phase", "phase": "idle"})
        print(f"  [voice] {len(audio) / SAMPLE_RATE:.1f}s audio -> {took:.2f}s ({self.transcriber.kind}): {text!r}")
        transcript.write("asr", audio_s=round(len(audio) / SAMPLE_RATE, 1), ms=round(took * 1000),
                         engine=self.transcriber.kind, text=text)
        return text

    # ------------------------------------------------------------ holding for more
    def _deliver(self, text: str, ended: float, seconds: float = 0.0) -> None:
        """A recognized piece: hold it in case you keep talking, or send a quick command at once."""
        if text and self.duplex:
            if self._echo(text, ended - seconds):
                print(f"  [voice] dropped as Claude's own voice: {text!r}")
                transcript.write("echo_dropped", text=text)
                text = ""
            elif self._speaking():
                self._tts_end = time.monotonic()
                self.emit({"type": "tts_stop"})  # you talked over Claude: stop reading
        held: list[str] = []
        command = ""
        with self._hold_cv:
            self._inflight -= 1
            if text and (self.hold <= 0 or (self.quick is not None and self.quick(text))):
                held, self._held, command = self._held, [], text  # what was held goes out first
            elif text:
                if not self._held:
                    self._held_since = time.monotonic()
                self._held.append(text)
                self._held_until = ended + self.hold
            self._hold_cv.notify_all()
        if held:
            self._send(held)
        if command:
            self._send([command])

    def _hold_loop(self) -> None:
        while True:
            with self._hold_cv:
                self._hold_cv.wait(timeout=0.05)
                if not self._held:
                    continue
                now = time.monotonic()
                busy = self._inflight > 0 or (self.enabled and self.segmenter.in_speech)
                if (busy or now < self._held_until) and now - self._held_since < 40:
                    continue
                parts, self._held = self._held, []
            self._send(parts)

    def _send(self, parts: list[str]) -> None:
        if len(parts) > 1:
            print(f"  [voice] joined {len(parts)} pieces into one sentence")
            transcript.write("joined", parts=parts)
        text = join_pieces(parts)
        if text:
            self.on_text(text)
