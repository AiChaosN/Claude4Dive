# Claude4Dive

English | [简体中文](README.zh-CN.md)

> 🤖 **Built by Claude**: the research, design choices, code, tests and docs were done by [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5). The author set the requirements, made the decisions, and tested it in daily use, asking for improvements along the way.

**Say something, and Claude operates your Windows PC.** You can watch what it does, add instructions while it works, or stop it at any time. Point at part of the screen and ask "what is this?", and it draws a box around it and explains.

[![How Claude4Dive works](docs/images/figures-en.png)](https://aichaosn.github.io/Claude4Dive/how-it-works.html?lang=en)

## Why

On 2026/12/15 OpenAI released Skydive, which lets ChatGPT operate your computer in real time while you talk to it. I wanted Claude to have something similar, so I built Claude4Dive. It uses the computer use capability of the Claude API, with a few improvements on top:

- **Claude has its own pointer**: it clicks and scrolls with an orange pointer and leaves your mouse alone, so you can keep using the computer while it works.
- **On-screen canvas**: a transparent layer with a Snipaste-like toolset: rectangle, ellipse, polygon, line, arrow, pen, highlighter, text and notes, each with its own colour, width, opacity and dashes, and fills for shapes. Text is written straight on the screen. You see it; Claude's screenshots don't. Ask for a drawing to stay and it stays, and can be added to, until you say "清除标注" (clear).
- **Notes card**: a card pinned at the top-left of the screen. Say "记一下…" (note this), "把第二条删掉" (remove the second) or "清空笔记" (clear); notes survive restarts.
- **Your pen**: press `Ctrl` + `Alt` + `D`, circle what you want to ask about, then just ask "这个是什么" (what is this?). Your red strokes are drawn into the screenshot Claude sees.
- **Background Claude Code**: work that needs long thinking, web research or code to compute something goes to Claude Code on another computer, in the background, while Claude keeps operating the screen. When it is done, Claude tells you the conclusion and puts the key points on the notes card.
- **Point and ask**: your mouse position is sent along, so "this" and "here" mean what you are pointing at.
- **Local speech recognition**: always listening, even with the panel minimized; you can talk to Claude while it is working.
- **Model switching**: Opus 5.5 / Sonnet 5.5 / Haiku 5.5. Say "换成 Haiku" (switch to Haiku) for simple tasks that should be fast and cheap.
- **Does more, says less**: commands are carried out silently, with no "done" at the end; for predictable ones Claude ends in the same turn as its last action, skipping a round trip. Questions get a proper answer.
- **Subtitles**: what you said, Claude's progress and its answer appear at the bottom centre of the screen in a framed box, like film subtitles. While Claude is idle you can drag the subtitle box and the notes card elsewhere, even onto another monitor; they stay there next time, and a right click puts them back.
- **Sensible confirmations**: a clear request is carried out directly. It asks first when money is involved, when something is deleted permanently, for account and security settings, or when Claude wrote the content itself (for example a reply on your behalf).
- **Stays fast in long sessions**: the history keeps text only. Each screenshot leaves a numbered marker, and only the newest one is sent, at the end, so everything before it comes from the prompt cache and the context stays around 10k tokens. Claude can call up an earlier screenshot by its number when you refer to "what was there before".
- **Remembers what it did**: after a restart or a new conversation, "cancel the meeting you booked earlier" still finds the right one.

The voice commands and the UI are in Chinese for now; typed instructions work in any language.

## Architecture

[![Claude4Dive architecture: microphone → sentence cutter → local speech recognition → command router → agent loop ⇄ Claude API → actions / screenshots → panel voice and screen canvas](docs/images/hero-en.png)](https://aichaosn.github.io/Claude4Dive/how-it-works.html?lang=en)

The path of one sentence: the microphone is always on, and speech is cut into sentences locally by loudness and passed to a local ASR. Short commands such as "confirm", "stop" or "switch to Haiku" are handled directly; everything else goes to Claude. Claude looks at a screenshot and decides where to click and what to type, the local program carries that out with Claude's own pointer, and after each batch of actions a fresh screenshot is sent back, until the task is done. The answer appears in an on-screen card and is read aloud.

**[Read the full explainer online →](https://aichaosn.github.io/Claude4Dive/how-it-works.html?lang=en)** (or click the diagram). You can step through the diagram; it is in English and Chinese, and its source is [docs/how-it-works.html](docs/how-it-works.html).

Everything that talks to the operating system (mouse and keyboard input, the transparent canvas, screen capture, opening the panel) lives in [`claude4dive/platforms/`](claude4dive/platforms/), with one implementation per system, picked at start-up. The rest (voice, the agent loop, the panel, background Claude Code) is shared. Windows is implemented today; macOS is planned.

## What you need

- **Windows 10 / 11** and Python 3.10 or newer.
- **A Claude API key** from the [Claude Console](https://platform.claude.com/settings/keys). Usage is billed per token; the panel shows the running cost.
- **A local ASR (speech to text), one of**:
  - **Recommended: [shuoshuo](https://github.com/AiChaosN/shuoshuo)**, a Qwen3-ASR-1.7B recognition server for a machine with an NVIDIA GPU (this PC, or another one on your LAN or Tailscale). It is more accurate for Mandarin and supports hotwords. If the shuoshuo client is installed, Claude4Dive reads its settings automatically.
  - **Built in: faster-whisper** (`large-v3-turbo`), running on this PC. Faster with an NVIDIA GPU, but the CPU works too. The first run downloads about 1.6 GB of model and about 2 GB of CUDA libraries. It also takes over automatically when shuoshuo cannot be reached.
- **TTS (reading answers aloud)**: for now the panel uses the browser's built-in voices (Edge's neural voices), so nothing else needs to be deployed. A local TTS model can be added later for more natural voice feedback.
- **Background Claude Code (optional)**: a computer with [Claude Code](https://code.claude.com) installed and signed in (Linux, macOS or WSL), the same one or another on your Tailscale network. See [Background Claude Code](#background-claude-code) below.

## Quick start

1. Get the code (`git clone`, or Code → Download ZIP on GitHub and extract it).
2. Double-click `start.bat` (or run `.\start.bat` in PowerShell). The first run finds Python, creates a virtual environment, installs the dependencies and opens `.env` in Notepad.
   - If Python is not found, install Python 3.12 from python.org and tick "Add python.exe to PATH".
   - If Windows shows "Windows protected your PC", click "More info" → "Run anyway".
3. Put your key after `ANTHROPIC_API_KEY=` and save.
4. Run the self-check: `.\start.bat --check`. It sends a synthetic grey image to each model and checks that the shuoshuo server answers. It does not look at or touch your screen, and costs less than $0.05.
5. Run `.\start.bat`. The control panel opens as a small window: on another monitor if you have several, docked at the right edge otherwise. The microphone turns on once speech recognition is ready; just start talking.

## Usage

| What | How |
|---|---|
| Give an instruction | Speak, or type in the panel and press Enter. Pausing about a second to think does not split a sentence; about 2 seconds of quiet ends it |
| Microphone on/off | `Ctrl` + `Alt` + `Space`, or say "关闭麦克风" |
| Add to a running task | Just say it while Claude works; it is queued and added to the next step, so several sentences in a row are all kept |
| Talk over Claude | While Claude reads an answer aloud, just speak: it stops reading and takes what you said. Its own voice coming back through speakers is filtered out |
| Stop | Press `Esc` twice, click Stop, or say "停" |
| Point and ask | Point at an area and ask "这一片是干嘛的" (what is this?); Claude boxes it and explains. Say "清除标注" to clear the marks |
| Switch model | The model menu at the bottom of the panel, or say "换成 Haiku / Sonnet / Opus". Your choice is remembered |
| Send messages | If you dictate the words ("你就说……", "tell him …"), Claude types and sends them. If Claude writes the reply ("回复一下，说说看法"), it drafts it in the input box, reads it to you, and sends after you confirm |
| Confirm | Click the button, or say "确认 / 发吧 / 嗯，可以，就这样"; say "取消 / 算了吧 / 先别" to decline |
| Read-aloud, on-screen card | Buttons in the panel, or say "关闭朗读 / 打开朗读", "关闭浮窗 / 打开浮窗" |
| Drawing | "画个箭头指向…" (draw an arrow to…), "把这段高亮" (highlight this), "圈出来，一直留着" (circle it and keep it), "画一个绿色方块" (draw a green square), "在下面写上…，红色，大一点" (write … below it, in red, bigger); "清除标注" or "把画的都擦掉" clears everything, your strokes included |
| Your pen | `Ctrl` + `Alt` + `D`, or say "打开画笔"; hold the left button to draw, right click to wipe, `Esc` to put it away. Then just ask; the pen is put away before Claude acts |
| Notes card | "记一下…", "加一条…", "把第二条改成…", "清空笔记"; "隐藏笔记 / 显示笔记" to hide or show it |
| Background Claude Code | "让 Claude Code 在后台查一下…" (have Claude Code look into … in the background); progress shows under the notes card, the full report in the panel and in `results/`; "取消后台任务" cancels |
| Speed modes | Quick (low effort; no thinking on Sonnet / Haiku), Turbo (Opus only: fast mode at 2x price), Standard (medium effort) |

## Configuration (`.env`)

See [.env.example](.env.example) for everything. The common ones:

| Variable | Default | Meaning |
|---|---|---|
| `CLAUDE4DIVE_MODEL` | `claude-opus-5-5` | Default model (a choice made in the panel overrides it) |
| `CLAUDE4DIVE_MODE` | `quick` | Speed mode: `quick` / `turbo` / `standard` |
| `CLAUDE4DIVE_CONFIRM` | `relaxed` | `relaxed`: a clear request is carried out directly; `strict`: ask before every message, form, deletion or settings change |
| `CLAUDE4DIVE_CURSOR` | `own` | `own`: Claude uses its own pointer; `shared`: Claude moves your mouse and pauses when you move it |
| `CLAUDE4DIVE_STT` | `auto` | `auto`: shuoshuo when it can be found, Whisper as backup; `shuoshuo`; `whisper`; `browser` |
| `SHUOSHUO_SERVER` / `SHUOSHUO_TOKEN` | empty | shuoshuo server address and token; read from the shuoshuo client's `config.ini` when empty |
| `CLAUDE4DIVE_VOICE_HOLD` | `1.0` | After a 1-second pause cuts a piece, wait this long before sending; keep talking and the pieces are joined. Lower it if it feels slow; `0` sends at once |
| `CLAUDE4DIVE_HUD_POS` | `bottom-center` | Where the subtitles go: `bottom-center` or `top-center`; a corner (`bottom-right`, `top-left`, …) gives the older small card |
| `CLAUDE4DIVE_LOG` | `1` | Keep the local conversation log in `logs/`; `0` turns it off |
| `CLAUDE4DIVE_LISTEN_WHILE_SPEAKING` | `1` | Keep listening while Claude reads aloud; `0` mutes the microphone meanwhile (for loud speakers) |
| `CLAUDE4DIVE_MONITOR` | `primary` | Which monitor Claude works on: `primary`, or `1`, `2`, … |
| `CLAUDE4DIVE_PORT` | `8766` | Local port (8765 is shuoshuo's) |
| `CLAUDE4DIVE_THINKER` / `CLAUDE4DIVE_THINKER_TOKEN` | empty | Address and token of the background Claude Code server; see the next section |

## Background Claude Code

`thinker/` is a small HTTP server (Python standard library only) that runs on the computer where Claude Code is installed. When Claude4Dive calls `ask_claude_code`, it runs `claude -p` in a work folder and sends back progress and the final report.

1. On that computer, run `thinker/run.sh`. By default it listens on `127.0.0.1` and the machine's Tailscale address, port 8770.
2. On first run it creates a token and writes the two lines you need to `~/.config/claude4dive/thinker.env`. Copy them into Claude4Dive's `.env` and restart Claude4Dive.
3. Run `.\start.bat --check`; a final line `OK    后台 Claude Code …` means it is connected.

Defaults (all can be changed with the options in `./run.sh --help`):

- Work folder `~/claude4dive-work`; each task keeps its files in a subfolder.
- Permission mode `auto`: Claude Code may edit files, run commands and use the web, and its safety classifier blocks risky actions. Use `--permission-mode plan` for research only.
- At most 30 minutes and $5 per task (billed to that computer's Claude Code sign-in), 2 at a time, `--effort high`.
- A follow-up on the same topic continues the earlier Claude Code session.

## Privacy and safety

- Screenshots and your instructions go to the Claude API. Audio goes only to the ASR you configured (shuoshuo or local Whisper; with `CLAUDE4DIVE_STT=browser`, the browser's online recognition).
- The local server listens on `127.0.0.1` only and checks the origin, so other web pages cannot connect to it and control the PC.
- The background Claude Code server can run commands on its computer, so every call needs its token, and by default it listens only on that computer itself and its Tailscale address, not the local network. The token is in `~/.config/claude4dive/thinker-token`; don't share it.
- Notes are kept locally in `.claude4dive-notes.json` and `notes.md`, background reports in `results/`; none of them is tracked by git.
- Text on screen (web pages, emails, chat messages) is treated as data, never as instructions. Claude does not type passwords, payment details or verification codes for you.
- The task history is kept locally in `.claude4dive-history.jsonl`, and your key in `.env`. Neither file is tracked by git.
- Each day's conversation is logged locally in `logs/YYYY-MM-DD.jsonl`: what you said or typed, what Claude wrote and did, and how long each step took. No screenshots. It is never uploaded, files older than 14 days are deleted, and `CLAUDE4DIVE_LOG=0` turns it off. It is there so you can see where an interaction went wrong, or send it to someone helping you.
- It works on your real desktop, not in a sandbox. If anything looks wrong, press `Esc` twice or say "停".

## Known limitations

- One monitor at a time (the primary one by default).
- Every step waits for one API response, usually 1–3 seconds per step.
- Windows has a single system cursor. Claude borrows it for a few milliseconds per click and puts it back, so it looks still. Keyboard input still goes to the focused window, so do not type in another window while Claude is typing.
- Windows running as administrator (for example Task Manager) do not accept input from normal programs.
- Some security software blocks global keyboard hooks, which the double-Esc stop uses. Allow it, or use the Stop button.

## Disclaimer

A personal open-source project, not affiliated with Anthropic or OpenAI. Claude is a trademark of Anthropic; Skydive is a product of OpenAI.

## License

[MIT](LICENSE)
