"""`python run.py --check`: one cheap request with a synthetic screenshot, plus the speech server.

Verifies the API key, that each model accepts every parameter the agent sends,
that the 说说 recognition server answers with the configured token (half a
second of silence is sent), and that the background Claude Code server, when set, accepts the token
(no job is started). It does not look at or touch the real screen, and does
not open the microphone.
"""
from __future__ import annotations

import base64
import io
import sys
import time

import anthropic
from PIL import Image

from .agent import build_params
from .config import MODELS, Settings, find_shuoshuo


def main() -> int:
    settings = Settings()
    api = _check_api(settings)
    voice = _check_voice(settings)
    think = _check_thinker(settings)
    return api or voice or think


def _check_thinker(settings: Settings) -> int:
    if not settings.thinker_url:
        print("INFO  没设后台 Claude Code（CLAUDE4DIVE_THINKER），ask_claude_code 不可用")
        return 0
    from .thinker import Thinker

    t0 = time.perf_counter()
    problem = Thinker(settings.thinker_url, settings.thinker_token, emit=lambda m: None,
                      deliver=lambda a, b: None, board=lambda lines: None).check()
    if problem:
        print(f"FAIL  后台 Claude Code {settings.thinker_url}：{problem}")
        return 1
    print(f"OK    后台 Claude Code {settings.thinker_url}  {1000 * (time.perf_counter() - t0):.0f} ms")
    return 0


def _check_voice(settings: Settings) -> int:
    if settings.stt == "browser":
        print("SKIP  语音识别：用浏览器的（CLAUDE4DIVE_STT=browser）")
        return 0
    found = find_shuoshuo(settings) if settings.stt in ("auto", "shuoshuo") else None
    if not found:
        if settings.stt == "shuoshuo":
            print("FAIL  找不到说说：在 .env 里设 SHUOSHUO_SERVER 和 SHUOSHUO_TOKEN，或 SHUOSHUO_CONFIG=说说的 config.ini")
            return 1
        print("INFO  没找到说说，语音识别用本地 Whisper")
        return 0
    server, token, source = found
    try:
        from .voice import ShuoshuoTranscriber

        asr = ShuoshuoTranscriber(server, token, source)
        t0 = time.perf_counter()
        asr.load()
        print(f"OK    说说 {server}  {1000 * (time.perf_counter() - t0):.0f} ms（地址来自 {source}）")
        return 0
    except Exception as e:
        print(f"FAIL  说说 {server}：{e}（地址来自 {source}）。语音会退回本地 Whisper")
        return 1


def _check_api(settings: Settings) -> int:
    img = Image.new("RGB", (1280, 720), (90, 110, 140))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "Connectivity check: do not use any tools. Reply with exactly: OK"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
        ],
    }]
    ok = True
    # Every model in both thinking setups, plus fast mode where offered.
    runs = [(m, mode) for m in MODELS for mode in ("quick", "standard")]
    runs += [(m, "turbo") for m, spec in MODELS.items() if spec["fast"]]
    for model, mode in runs:
        params = build_params(model, mode, messages)
        t0 = time.perf_counter()
        try:
            client = anthropic.Anthropic(max_retries=1)
            with client.beta.messages.stream(**params) as stream:
                msg = stream.get_final_message()
        except anthropic.AuthenticationError:
            print("FAIL  API key is missing or invalid (ANTHROPIC_API_KEY in .env)")
            return 1
        except anthropic.APIStatusError as e:
            print(f"FAIL  {model:<18} mode={mode:<8} HTTP {e.status_code}: {e.message}")
            ok = False
            continue
        except anthropic.AnthropicError as e:
            print(f"FAIL  {e}")
            return 1
        except TypeError as e:
            if "authentication" in str(e):
                print("FAIL  no API key: put ANTHROPIC_API_KEY=... in .env")
                return 1
            raise
        text = "".join(b.text for b in msg.content if b.type == "text").strip()
        u = msg.usage
        print(f"OK    {model:<18} mode={mode:<8} stop={msg.stop_reason} "
              f"{time.perf_counter() - t0:.1f}s in={u.input_tokens} out={u.output_tokens} "
              f"speed={getattr(u, 'speed', None)} reply={text[:40]!r}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
