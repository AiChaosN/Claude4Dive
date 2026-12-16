#!/usr/bin/env python3
"""Claude4Dive thinker: runs Claude Code in the background for Claude4Dive's ask_claude_code tool.

Run it on the machine where Claude Code is installed and signed in. Claude4Dive, on any PC that can
reach this one (for example over Tailscale), sends a task; this server runs `claude -p` on it in a work
folder, reports progress, and returns Claude Code's final report. Standard library only.

    ./run.sh                          # 127.0.0.1 and this machine's Tailscale address, port 8770
    ./run.sh --host 127.0.0.1         # this machine only

On first run it creates a token and writes the two lines Claude4Dive's .env needs to
~/.config/claude4dive/thinker.env.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import shutil
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

CONFIG_DIR = Path.home() / ".config" / "claude4dive"
MAX_BODY = 64 * 1024
MAX_TEXT = 8000

SYSTEM = """You are running in the background for Claude4Dive, a voice assistant that operates the user's Windows PC. The user asked for this by voice and is doing other things meanwhile. Nobody is watching this session and nobody can answer questions, so do not ask: make reasonable assumptions and state them.
Work in the current folder. Put files you create in a subfolder named for this task. You may read anything that helps, but do not change the user's own projects or files outside the current folder unless the task says the user explicitly asked you to; another session may be editing them.
Your final message is the report. The assistant reads it, tells the user the conclusion in a sentence or two, and shows the full report in its panel. Write it in the user's language (Chinese unless the task is in another language). Start with the answer or conclusion in one or two sentences, then the key details, numbers and sources. Keep it under about 400 words unless the task needs more. Give the full paths of files you created."""


def describe(name: str, inp: dict) -> str:
    """One line of progress for a Claude Code tool call."""
    inp = inp if isinstance(inp, dict) else {}
    base = lambda p: os.path.basename(str(p or "").rstrip("/")) or str(p or "")  # noqa: E731
    if name == "WebSearch":
        text = f"搜索：{inp.get('query', '')}"
    elif name == "WebFetch":
        text = f"读网页：{inp.get('url', '')}"
    elif name == "Bash":
        text = f"运行：{inp.get('description') or inp.get('command', '')}"
    elif name == "Read":
        text = f"读取：{base(inp.get('file_path'))}"
    elif name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        text = f"写入：{base(inp.get('file_path') or inp.get('notebook_path'))}"
    elif name in ("Grep", "Glob"):
        text = f"查找：{inp.get('pattern', '')}"
    elif name in ("Task", "Agent"):
        text = f"子任务：{inp.get('description', '')}"
    elif name == "TodoWrite":
        text = "整理计划"
    else:
        text = name
    text = " ".join(text.split())
    return text if len(text) <= 100 else text[:99] + "…"


class Job:
    def __init__(self, jid: int, task: str, context: str, resume: str = ""):
        self.id, self.task, self.context, self.resume = jid, task, context, resume
        self.state = "queued"  # queued | running | done | error | cancelled
        self.events: list[dict] = []
        self.result = self.error = self.session_id = ""
        self.cost: float | None = None
        self.duration: float | None = None
        self.created = time.time()
        self.proc: subprocess.Popen | None = None
        self.cancelled = False
        self.lock = threading.Lock()

    def add(self, text: str) -> None:
        with self.lock:
            self.events.append({"t": round(time.time() - self.created, 1), "text": text})

    def view(self, since: int = 0) -> dict:
        with self.lock:
            return {"id": self.id, "state": self.state, "task": self.task, "events": self.events[since:],
                    "next": len(self.events), "result": self.result, "error": self.error, "cost": self.cost,
                    "duration": self.duration, "session_id": self.session_id}

    def summary(self) -> dict:
        return {"id": self.id, "state": self.state, "task": self.task[:200], "created": self.created,
                "cost": self.cost, "session_id": self.session_id}


class Thinker:
    def __init__(self, args):
        self.args = args
        self.workdir = Path(args.workdir).expanduser()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.store = self.workdir / ".jobs"
        self.store.mkdir(exist_ok=True)
        self.jobs: dict[int, Job] = {}
        self.slots = threading.Semaphore(args.max_jobs)
        self.lock = threading.Lock()
        self.next_id = 1
        for f in self.store.glob("*.json"):  # earlier jobs: keep numbering, allow follow-ups
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                job = Job(int(d["id"]), d.get("task", ""), "")
                job.state, job.result, job.error = d.get("state", "done"), d.get("result", ""), d.get("error", "")
                job.session_id, job.cost, job.created = d.get("session_id", ""), d.get("cost"), d.get("created", 0)
                self.jobs[job.id] = job
                self.next_id = max(self.next_id, job.id + 1)
            except (OSError, ValueError, KeyError):
                pass

    def submit(self, task: str, context: str, follow_up) -> Job:
        resume = ""
        if follow_up is not None:
            earlier = self.jobs.get(follow_up) if isinstance(follow_up, int) else None
            if earlier is None or not earlier.session_id:
                raise ValueError(f"job #{follow_up} is unknown or has no session to continue")
            resume = earlier.session_id
        with self.lock:
            job = Job(self.next_id, task, context, resume)
            self.next_id += 1
            self.jobs[job.id] = job
        job.add("排队中" if self._busy() else "启动中")
        threading.Thread(target=self._run, args=(job,), name=f"job-{job.id}", daemon=True).start()
        return job

    def _busy(self) -> bool:
        return sum(j.state == "running" for j in self.jobs.values()) >= self.args.max_jobs

    def cancel(self, job: Job) -> None:
        job.cancelled = True
        if job.proc and job.proc.poll() is None:
            try:
                os.killpg(job.proc.pid, signal.SIGTERM)
            except OSError:
                pass

    def _run(self, job: Job) -> None:
        with self.slots:
            if job.cancelled:
                job.state = "cancelled"
                self._save(job)
                return
            job.state = "running"
            print(f"[job {job.id}] {job.task[:80]!r}", flush=True)
            prompt = job.task + (f"\n\nContext from the user's session:\n{job.context}" if job.context else "")
            cmd = [self.args.claude, "-p", "--output-format", "stream-json", "--verbose",
                   "--permission-mode", self.args.permission_mode, "--append-system-prompt", SYSTEM,
                   "--max-budget-usd", str(self.args.max_budget_usd)]
            if self.args.model:
                cmd += ["--model", self.args.model]
            if self.args.effort:
                cmd += ["--effort", self.args.effort]
            if job.resume:
                cmd += ["--resume", job.resume]
            deadline = time.monotonic() + self.args.max_minutes * 60
            try:
                job.proc = subprocess.Popen(cmd, cwd=self.workdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                            errors="replace", start_new_session=True)
                job.proc.stdin.write(prompt)
                job.proc.stdin.close()
                timer = threading.Timer(max(1.0, deadline - time.monotonic()), self._timeout, args=(job,))
                timer.daemon = True
                timer.start()
                final = None
                last_text = ""
                for line in job.proc.stdout:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    kind = ev.get("type")
                    if kind == "system" and ev.get("subtype") == "init":
                        job.session_id = ev.get("session_id", "")
                        job.add("Claude Code 已开始")
                    elif kind == "assistant":
                        for block in (ev.get("message") or {}).get("content", []):
                            if block.get("type") == "tool_use":
                                job.add(describe(block.get("name", ""), block.get("input") or {}))
                            elif block.get("type") == "text" and block.get("text", "").strip():
                                last_text = block["text"]
                    elif kind == "result":
                        final = ev
                job.proc.wait()
                timer.cancel()
                err_tail = job.proc.stderr.read()[-500:].strip()
            except OSError as e:
                final, err_tail, last_text = None, f"无法启动 Claude Code：{e}", ""
            if job.cancelled:
                job.state = "cancelled"
                job.error = job.error or "已取消"
            elif final is not None:
                job.session_id = final.get("session_id") or job.session_id
                job.cost = final.get("total_cost_usd")
                job.duration = round((final.get("duration_ms") or 0) / 1000, 1)
                job.result = (final.get("result") or last_text or "").strip()
                if final.get("is_error") or final.get("subtype") != "success":
                    job.state = "error"
                    job.error = (f"{final.get('subtype', 'error')}"
                                 + (f"：{job.result[:300]}" if job.result else ""))
                else:
                    job.state = "done"
            else:
                job.state = "error"
                job.error = job.error or err_tail or "Claude Code 没有给出结果"
            job.add({"done": "完成", "error": "出错", "cancelled": "已取消"}.get(job.state, job.state))
            print(f"[job {job.id}] {job.state} cost={job.cost} {job.error[:120]}", flush=True)
            self._save(job)

    def _timeout(self, job: Job) -> None:
        if job.proc and job.proc.poll() is None:
            job.error = f"超过 {self.args.max_minutes} 分钟，已停止"
            try:
                os.killpg(job.proc.pid, signal.SIGTERM)
            except OSError:
                pass

    def _save(self, job: Job) -> None:
        d = job.summary() | {"result": job.result, "error": job.error, "duration": job.duration}
        try:
            (self.store / f"{job.id}.json").write_text(json.dumps(d, ensure_ascii=False, indent=1),
                                                       encoding="utf-8")
        except OSError:
            pass


def make_handler(thinker: Thinker, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Claude4DiveThinker/1"

        def log_message(self, fmt, *a):  # quiet: one line per job is printed elsewhere
            pass

        def _send(self, code: int, obj: dict) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            got = self.headers.get("Authorization", "")
            if hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
                return True
            self._send(401, {"error": "bad token"})
            return False

        def _body(self) -> dict | None:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self._send(413, {"error": "too large"})
                return None
            try:
                d = json.loads(self.rfile.read(n) or b"{}")
                return d if isinstance(d, dict) else {}
            except ValueError:
                self._send(400, {"error": "bad json"})
                return None

        def _job(self, parts: list[str]) -> Job | None:
            try:
                job = thinker.jobs.get(int(parts[1]))
            except (IndexError, ValueError):
                job = None
            if job is None:
                self._send(404, {"error": "no such job"})
            return job

        def do_GET(self):
            u = urlparse(self.path)
            parts = [p for p in u.path.split("/") if p]
            if parts == ["health"]:
                return self._send(200, {"ok": True})
            if not self._authorized():
                return
            q = parse_qs(u.query)
            if parts == ["jobs"]:
                limit = int((q.get("limit") or ["20"])[0])
                jobs = sorted(thinker.jobs.values(), key=lambda j: -j.id)[:max(1, min(limit, 200))]
                return self._send(200, {"jobs": [j.summary() for j in jobs]})
            if len(parts) == 2 and parts[0] == "jobs":
                job = self._job(parts)
                if job:
                    self._send(200, job.view(int((q.get("since") or ["0"])[0])))
                return
            self._send(404, {"error": "not found"})

        def do_POST(self):
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if not self._authorized():
                return
            body = self._body()
            if body is None:
                return
            if parts == ["jobs"]:
                task = str(body.get("task") or "").strip()
                if not task:
                    return self._send(400, {"error": "task is empty"})
                try:
                    job = thinker.submit(task[:MAX_TEXT], str(body.get("context") or "")[:MAX_TEXT],
                                         body.get("follow_up"))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, {"id": job.id, "state": job.state})
            if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel":
                job = self._job(parts)
                if job:
                    thinker.cancel(job)
                    self._send(200, {"id": job.id, "cancelled": True})
                return
            self._send(404, {"error": "not found"})

    return Handler


def tailscale_ip() -> str:
    exe = shutil.which("tailscale")
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5).stdout
        return out.split()[0] if out.split() else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def load_token() -> str:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    path = CONFIG_DIR / "thinker-token"
    if path.exists():
        token = path.read_text().strip()
        if token:
            return token
    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n")
    path.chmod(0o600)
    return token


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1,tailscale",
                    help="addresses to listen on, comma-separated; 'tailscale' means this machine's Tailscale IPv4")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--workdir", default="~/claude4dive-work", help="folder Claude Code works in")
    ap.add_argument("--permission-mode", default="auto",
                    help="Claude Code permission mode: auto (a classifier allows edits and commands and blocks "
                         "risky ones), acceptEdits, dontAsk, plan, bypassPermissions")
    ap.add_argument("--model", default="", help="Claude Code model, for example opus or sonnet (default: its own)")
    ap.add_argument("--effort", default="high", help="low, medium, high, xhigh or max; empty for the default")
    ap.add_argument("--max-budget-usd", type=float, default=5.0, help="stop a job that would cost more than this")
    ap.add_argument("--max-minutes", type=float, default=30.0, help="stop a job that runs longer than this")
    ap.add_argument("--max-jobs", type=int, default=2, help="jobs that run at the same time; the rest wait")
    ap.add_argument("--claude", default=shutil.which("claude") or str(Path.home() / ".local/bin/claude"))
    args = ap.parse_args()
    if not Path(args.claude).exists():
        raise SystemExit(f"Claude Code not found at {args.claude}; install it or pass --claude")

    token = load_token()
    thinker = Thinker(args)
    hosts = []
    for h in [h.strip() for h in args.host.split(",") if h.strip()]:
        if h == "tailscale":
            h = tailscale_ip()
            if not h:
                print("  Tailscale address not found; listening locally only", flush=True)
                continue
        hosts.append(h)
    servers = [ThreadingHTTPServer((h, args.port), make_handler(thinker, token)) for h in hosts]
    remote = next((h for h in hosts if h not in ("127.0.0.1", "localhost")), "127.0.0.1")
    env = CONFIG_DIR / "thinker.env"
    env.write_text("# Put these two lines in Claude4Dive's .env on the PC you talk to\n"
                   f"CLAUDE4DIVE_THINKER=http://{remote}:{args.port}\nCLAUDE4DIVE_THINKER_TOKEN={token}\n")
    env.chmod(0o600)
    print(f"  Claude4Dive thinker on {', '.join(f'{h}:{args.port}' for h in hosts)}", flush=True)
    print(f"  work folder {thinker.workdir} · permission mode {args.permission_mode} · "
          f"up to {args.max_jobs} jobs, ${args.max_budget_usd:g} and {args.max_minutes:g} min each", flush=True)
    print(f"  settings for Claude4Dive's .env: {env}", flush=True)
    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
