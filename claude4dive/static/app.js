"use strict";

const $ = (s) => document.querySelector(s);
const feed = $("#feed");
const input = $("#input");
const micBtn = $("#mic");
const frameImg = $("#frame");
const canvas = $("#marks");
const ctx = canvas.getContext("2d");

let ws = null;
let state = "idle";
let pauseReason = null;
let shot = [1280, 720];
let ttsOn = true;              // the server owns this setting (voice commands change it too)
let stt = "browser";           // "whisper": the server listens; "browser": this page listens
let voiceStatus = "off";
let micPhase = "idle";
let replaying = false;
let taskStart = 0;
let timerHandle = null;
let actionCount = 0;
let actsRow = null;           // current row of action chips
let turnBlocks = {};          // content-block index -> element, reset each model turn
let marks = [];               // markers for the current batch (screenshot coordinates)
let oldMarks = [];            // markers of the previous batch, drawn faded

const STATUS = {
  idle: "待命",
  thinking: "思考中",
  acting: "操作中",
  waiting_confirm: "等你确认",
  paused: "已暂停",
};

// ------------------------------------------------------------ connection
function connect() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => { $("#conn").hidden = true; };
  ws.onmessage = (e) => handle(JSON.parse(e.data));
  ws.onclose = () => { $("#conn").hidden = false; setTimeout(connect, 1000); };
}
function send(obj) {
  if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj));
}

// ------------------------------------------------------------ feed helpers
function hideWelcome() { const w = $("#welcome"); if (w) w.remove(); }
function scrollDown() { feed.scrollTop = feed.scrollHeight; }
function add(el) { hideWelcome(); feed.appendChild(el); scrollDown(); return el; }
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function endActs() { actsRow = null; }
function sys(text, isError) { endActs(); add(el("div", "sys" + (isError ? " error" : ""), text)); }

function short(s, n = 28) {
  s = String(s ?? "").replace(/\s+/g, " ");
  return s.length > n ? s.slice(0, n) + "…" : s;
}
function describe(name, p) {
  const at = p.coordinate ? ` (${p.coordinate[0]}, ${p.coordinate[1]})` : "";
  const mod = p.text && name.endsWith("click") ? ` + ${p.text}` : "";
  switch (name) {
    case "screenshot": return "看一眼屏幕";
    case "zoom": return "放大查看细节";
    case "left_click": return `点击${at}${mod}`;
    case "right_click": return `右键${at}${mod}`;
    case "middle_click": return `中键${at}`;
    case "double_click": return `双击${at}${mod}`;
    case "triple_click": return `三击${at}`;
    case "left_click_drag": return "拖拽";
    case "mouse_move": return `移动鼠标${at}`;
    case "left_mouse_down": return "按下左键";
    case "left_mouse_up": return "松开左键";
    case "cursor_position": return "读取光标位置";
    case "scroll": return `滚动 ${{ up: "↑", down: "↓", left: "←", right: "→" }[p.scroll_direction] || ""}${p.scroll_amount ?? ""}`;
    case "type": return `输入 “${short(p.text)}”`;
    case "key": return `按键 ${p.text}${p.repeat > 1 ? " ×" + p.repeat : ""}`;
    case "hold_key": return `按住 ${p.text} ${p.duration}s`;
    case "wait": return `等待 ${p.duration}s`;
    case "annotate": {
      const items = p.items || [];
      if (p.clear && !items.length) return "清除标注";
      const names = { box: "矩形", circle: "椭圆", polygon: "多边形", line: "直线", arrow: "箭头", pen: "画笔",
        highlight: "荧光笔", text: "文字", point: "标记", note: "便签" };
      const kinds = [...new Set(items.map((i) => names[i.kind] || i.kind))].join("、");
      return `${p.clear ? "清除后" : ""}${p.append ? "添加" : "画"} ${items.length} 处：${kinds}${p.keep ? "（保留）" : ""}`;
    }
    case "notes": return { add: `记笔记：${short(p.text || (p.items || []).join("；"))}`, update: `改第 ${p.number} 条笔记`,
      remove: `删第 ${p.number} 条笔记`, clear: "清空笔记", title: `笔记标题：${short(p.text)}` }[p.action] || "笔记";
    case "ask_claude_code": return `交给后台 Claude Code：${short(p.task)}`;
    default: return name;
  }
}

// ------------------------------------------------------------ vision markers
function resizeCanvas() {
  canvas.width = shot[0];
  canvas.height = shot[1];
  $("#vision").style.aspectRatio = `${shot[0]} / ${shot[1]}`;
}
function drawMarks() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const unit = canvas.width / 1280;
  const paint = (list, alpha) => {
    ctx.globalAlpha = alpha;
    for (const m of list) {
      ctx.strokeStyle = "#d97757";
      ctx.fillStyle = "#d97757";
      ctx.lineWidth = 3 * unit;
      if (m.kind === "drag") {
        ctx.beginPath(); ctx.moveTo(m.x, m.y); ctx.lineTo(m.x2, m.y2); ctx.stroke();
        ctx.beginPath(); ctx.arc(m.x2, m.y2, 6 * unit, 0, Math.PI * 2); ctx.fill();
      } else if (m.kind === "zoom") {
        ctx.setLineDash([8 * unit, 6 * unit]);
        ctx.strokeRect(m.x, m.y, m.x2 - m.x, m.y2 - m.y);
        ctx.setLineDash([]);
      } else {
        const r = 15 * unit;
        ctx.beginPath(); ctx.arc(m.x, m.y, r, 0, Math.PI * 2); ctx.stroke();
        ctx.beginPath(); ctx.arc(m.x + r * 0.9, m.y - r * 0.9, 10 * unit, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = "#1a1412";
        ctx.font = `600 ${12 * unit}px Segoe UI, sans-serif`;
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(String(m.n), m.x + r * 0.9, m.y - r * 0.9 + 0.5);
      }
    }
  };
  paint(oldMarks, 0.35);
  paint(marks, 1);
  ctx.globalAlpha = 1;
}
function markAction(name, p, n) {
  if (name === "left_click_drag" && p.start_coordinate && p.coordinate) {
    marks.push({ kind: "drag", x: p.start_coordinate[0], y: p.start_coordinate[1], x2: p.coordinate[0], y2: p.coordinate[1], n });
  } else if (name === "zoom" && Array.isArray(p.region)) {
    marks.push({ kind: "zoom", x: p.region[0], y: p.region[1], x2: p.region[2], y2: p.region[3], n });
  } else if (Array.isArray(p.coordinate)) {
    marks.push({ kind: "point", x: p.coordinate[0], y: p.coordinate[1], n });
  } else {
    return;
  }
  drawMarks();
}

// ------------------------------------------------------------ state & timer
function setState(s, reason) {
  const wasBusy = state !== "idle" && state !== "paused";
  state = s;
  pauseReason = reason || null;
  document.body.dataset.state = s;
  let label = STATUS[s] || s;
  if (s === "paused") label = reason === "takeover" ? "你接管了鼠标，已暂停" : "已停止";
  $("#statusText").textContent = label;
  const busy = s !== "idle" && s !== "paused";
  $("#stop").hidden = !busy;
  $("#resume").hidden = s !== "paused";
  if (s === "thinking") turnBlocks = {};
  if (busy && !wasBusy) startTimer();
  if (!busy) stopTimer();
}
function startTimer() {
  if (!taskStart) taskStart = performance.now();
  clearInterval(timerHandle);
  timerHandle = setInterval(() => {
    $("#timer").textContent = ((performance.now() - taskStart) / 1000).toFixed(1) + "s";
  }, 100);
}
function stopTimer() { clearInterval(timerHandle); timerHandle = null; }
function elapsed() { return taskStart ? ((performance.now() - taskStart) / 1000).toFixed(1) : null; }

// ------------------------------------------------------------ events
function handle(m) {
  switch (m.type) {
    case "hello": {
      shot = m.shot; resizeCanvas();
      buildModels(m.models || {}, m.model);
      buildModes(m.modes, m.mode);
      applyModel(m.model);
      stt = m.stt || "browser";
      applyTts(m.tts !== false);
      applyHud(!!m.hud, !!m.hud_available);
      micBtn.disabled = stt === "browser" && !SR;
      micHint();
      feed.querySelectorAll(":scope > :not(#welcome)").forEach((n) => n.remove());
      replaying = true;
      for (const h of m.history) handle(h);
      replaying = false;
      break;
    }
    case "state": setState(m.state, m.reason); break;
    case "frame": {
      frameImg.src = `data:${m.media_type};base64,${m.data}`;
      frameImg.classList.add("on");
      $("#visionEmpty").hidden = true;
      if (m.w !== shot[0] || m.h !== shot[1]) { shot = [m.w, m.h]; resizeCanvas(); }
      oldMarks = marks; marks = [];
      drawMarks();
      break;
    }
    case "background": {
      endActs();
      const b = add(el("div", "msg user bg"));
      b.appendChild(el("span", "tag", "后台"));
      b.appendChild(document.createTextNode(m.text));
      if (!m.steer) { taskStart = performance.now(); actionCount = 0; }
      break;
    }
    case "job": {
      if (m.task) sys(`后台 Claude Code #${m.id} 开始：${m.task}`);
      break;
    }
    case "job_done": {
      endActs();
      const card = add(el("div", "job"));
      const head = `后台 Claude Code #${m.id} · ${m.state === "done" ? "完成" : m.state === "cancelled" ? "已取消" : "没有完成"}`
        + ` · ${m.took}${m.cost != null ? ` · $${Number(m.cost).toFixed(2)}` : ""}`;
      card.appendChild(el("div", "q", head));
      card.appendChild(el("div", "what", m.task));
      if (m.result) card.appendChild(el("div", "report", m.result));
      if (m.error && m.state !== "done") card.appendChild(el("div", "verdict", m.error));
      if (m.path) card.appendChild(el("div", "path", m.path));
      scrollDown();
      break;
    }
    case "user": {
      endActs();
      const b = add(el("div", "msg user"));
      if (m.steer) b.appendChild(el("span", "tag", "补充指令"));
      b.appendChild(document.createTextNode(m.text));
      if (!m.steer) { taskStart = performance.now(); actionCount = 0; oldMarks = []; marks = []; drawMarks(); }
      break;
    }
    case "progress_delta": {
      let b = turnBlocks["p" + m.index];
      if (!b) { endActs(); b = turnBlocks["p" + m.index] = add(el("div", "progress", "")); }
      b.textContent += m.text; scrollDown();
      break;
    }
    case "text_delta": {
      let b = turnBlocks["t" + m.index];
      if (!b) { endActs(); b = turnBlocks["t" + m.index] = add(el("div", "msg claude", "")); }
      b.textContent += m.text; scrollDown();
      break;
    }
    case "action": {
      actionCount += 1;
      if (!actsRow) actsRow = add(el("div", "acts"));
      const c = el("span", "chip");
      c.appendChild(el("span", "n", String(actionCount)));
      c.appendChild(document.createTextNode(describe(m.name, m.input || {})));
      c.title = JSON.stringify(m.input);
      actsRow.appendChild(c); scrollDown();
      markAction(m.name, m.input || {}, actionCount);
      break;
    }
    case "action_error": {
      if (!actsRow) actsRow = add(el("div", "acts"));
      const c = el("span", "chip err", `✕ ${m.text}`);
      actsRow.appendChild(c); scrollDown();
      break;
    }
    case "final": {
      endActs();
      const keys = Object.keys(turnBlocks).filter((k) => k.startsWith("t"));
      let b = keys.length ? turnBlocks[keys[keys.length - 1]] : null;
      if (!b) b = add(el("div", "msg claude"));
      b.textContent = m.text || "完成";
      if (!m.text) b.classList.add("quiet");
      const t = elapsed();
      if (t && !replaying) b.appendChild(el("span", "took", `用时 ${t}s · ${actionCount} 个动作`));
      taskStart = 0;
      if (!replaying && m.text) speak(m.text);
      scrollDown();
      break;
    }
    case "confirm": {
      endActs();
      const card = add(el("div", "confirm"));
      card.id = "c-" + m.id;
      card.appendChild(el("div", "q", "Claude 想做下面这件事，需要你确认"));
      card.appendChild(el("div", "what", m.action));
      const row = card.appendChild(el("div", "row"));
      const yes = row.appendChild(el("button", "yes", "允许"));
      const no = row.appendChild(el("button", "", "拒绝"));
      yes.onclick = () => send({ type: "confirm", approved: true });
      no.onclick = () => send({ type: "confirm", approved: false });
      if (!replaying) { speak("需要你确认：" + m.action); yes.focus(); }
      break;
    }
    case "confirm_done": {
      const card = document.getElementById("c-" + m.id);
      if (card) {
        card.classList.add("done");
        card.appendChild(el("div", "verdict", m.approved ? "✓ 已允许" : "✕ 已拒绝"));
      }
      break;
    }
    case "notice": sys(m.text); break;
    case "error": sys(m.text, true); if (!replaying) speak(m.text); break;
    case "usage": {
      const tokIn = m.input + m.cache_read + m.cache_write;
      const k = (n) => (n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n));
      $("#usage").textContent = (m.priced === false ? "" : `本会话 ≈ $${m.cost.toFixed(3)} · `) + `${k(tokIn)} 入 / ${k(m.output)} 出`;
      break;
    }
    case "mode": selectMode(m.mode); break;
    case "model": applyModel(m.model); break;
    case "toggle_mic": toggleMic(); break;
    case "mic_state": {
      listening = !!m.on;
      micBtn.setAttribute("aria-pressed", String(listening));
      if (!listening) micBtn.style.setProperty("--level", "0");
      micHint();
      break;
    }
    case "mic_phase": micPhase = m.phase; micHint(); break;
    case "mic_level": micBtn.style.setProperty("--level", String(m.level)); break;
    case "voice_status": {
      voiceStatus = m.status;
      if (m.status === "error") sys(`本地语音识别没能启动：${m.error || ""}`, true);
      micHint();
      break;
    }
    case "tts_state": applyTts(!!m.on); break;
    case "tts_stop":  // you started talking over Claude
      if ("speechSynthesis" in window) speechSynthesis.cancel();
      currentUtterance = null;
      pauseListening(false);
      break;
    case "hud_state": applyHud(!!m.on, m.available !== false); break;
    case "cleared": {
      feed.innerHTML = "";
      endActs(); turnBlocks = {}; marks = []; oldMarks = []; drawMarks();
      sys("已开始新会话");
      break;
    }
  }
}

// ------------------------------------------------------------ modes
function buildModes(modes, current) {
  const box = $("#modes");
  box.innerHTML = "";
  for (const [key, label] of Object.entries(modes)) {
    const b = el("button", key, label);
    b.dataset.mode = key;
    b.setAttribute("role", "radio");
    b.title = { quick: "低思考强度，标准速度", turbo: "低思考强度 + 快速输出（按 2 倍价格计费）", standard: "中等思考强度，更稳" }[key] || "";
    b.onclick = () => send({ type: "mode", mode: key });
    box.appendChild(b);
  }
  selectMode(current);
}
let models = {};
function buildModels(list, current) {
  models = list;
  const sel = $("#model");
  sel.innerHTML = "";
  for (const [id, info] of Object.entries(list)) {
    const o = el("option", "", info.label);
    o.value = id;
    o.title = info.hint || "";
    sel.appendChild(o);
  }
  if (!(current in list)) {
    const o = el("option", "", current);
    o.value = current;
    sel.appendChild(o);
  }
  sel.onchange = () => send({ type: "model", model: sel.value });
}
function applyModel(id) {
  const sel = $("#model");
  sel.value = id;
  const info = models[id];
  sel.title = (info ? `${info.label}：${info.hint}。` : "") + "也可以说“换成 Haiku / Sonnet / Opus”";
  const turbo = document.querySelector('#modes button[data-mode="turbo"]');
  if (turbo) {
    const ok = !info || info.fast;
    turbo.disabled = !ok;
    turbo.title = ok ? "低思考强度 + 快速输出（按 2 倍价格计费）" : "极速模式只有 Opus 5.5 支持；当前模型按“快速”处理";
  }
}
function selectMode(mode) {
  document.querySelectorAll("#modes button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.mode === mode)));
}

// ------------------------------------------------------------ submit
const YES = /^(确认|可以|好的?|同意|允许|是的?|行|没问题|继续|ok|okay|yes)$/i;
const NO = /^(取消|不要|不行|拒绝|算了|别|不|no)$/i;
const STOP = /^(停|停止|停下|停一下|暂停|别动|stop)$/i;

function submit(text) {
  text = text.trim();
  if (!text) return;
  const bare = text.replace(/[。，,.!！?？\s]/g, "");
  if (state === "waiting_confirm") {
    if (YES.test(bare)) return send({ type: "confirm", approved: true });
    if (NO.test(bare)) return send({ type: "confirm", approved: false });
  }
  if ((state === "thinking" || state === "acting") && STOP.test(bare)) return send({ type: "stop" });
  if (state === "paused" && /^(继续|接着做|continue)$/i.test(bare)) return send({ type: "resume" });
  send({ type: "task", text });
}

$("#send").onclick = () => { const t = input.value; input.value = ""; autosize(); submit(t); };
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("#send").click();
  }
});
function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 140) + "px"; }
input.addEventListener("input", autosize);
$("#stop").onclick = () => send({ type: "stop" });
$("#resume").onclick = () => send({ type: "resume" });
$("#reset").onclick = () => {
  if (state !== "idle" && state !== "paused") return;
  if (confirm("开始新会话？当前对话记录会清空。")) send({ type: "reset" });
};

// ------------------------------------------------------------ speech out
let zhVoice = null;
function pickVoice() {
  const voices = speechSynthesis.getVoices().filter((v) => v.lang && v.lang.toLowerCase().startsWith("zh"));
  zhVoice = voices.find((v) => /Xiaoxiao/i.test(v.name)) || voices.find((v) => /Natural|Online/i.test(v.name)) || voices[0] || null;
}
if ("speechSynthesis" in window) { pickVoice(); speechSynthesis.onvoiceschanged = pickVoice; }

// Keep a reference: Chromium can garbage-collect a playing utterance and then
// never fire its onend, which used to leave the microphone muted for good.
let currentUtterance = null;
let ttsStartedAt = 0;

function speak(text) {
  if (!ttsOn || !("speechSynthesis" in window) || !text) return;
  if (stt === "whisper") send({ type: "tts", speaking: true, chars: text.length, text });
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  if (zhVoice) u.voice = zhVoice;
  u.lang = zhVoice ? zhVoice.lang : "zh-CN";
  u.rate = 1.1;
  currentUtterance = u;
  ttsStartedAt = Date.now();
  u.onend = u.onerror = () => {
    if (currentUtterance === u) currentUtterance = null;
    pauseListening(false);
  };
  pauseListening(true);
  speechSynthesis.speak(u);
}
// Safety net for when onend never comes (common with Edge's online voices).
setInterval(() => {
  if (!mutedForTts || !("speechSynthesis" in window)) return;
  if (Date.now() - ttsStartedAt > 1200 && !speechSynthesis.speaking && !speechSynthesis.pending) {
    currentUtterance = null;
    pauseListening(false);
  }
}, 400);
function applyTts(on) {
  ttsOn = on;
  const b = $("#tts");
  b.setAttribute("aria-pressed", String(on));
  b.title = on ? "朗读已开（点击关闭，或说“关闭朗读”）" : "朗读已关（点击打开，或说“打开朗读”）";
  if (!on && "speechSynthesis" in window) { speechSynthesis.cancel(); pauseListening(false); }
}
$("#tts").onclick = () => send({ type: "tts_set", on: !ttsOn });

let hudOn = false;
function applyHud(on, available) {
  hudOn = on;
  const b = $("#hud");
  b.hidden = !available;
  b.setAttribute("aria-pressed", String(on));
  b.title = on ? "屏幕浮窗已开（点击关闭，或说“关闭浮窗”）" : "屏幕浮窗已关（点击打开，或说“打开浮窗”）";
}
$("#hud").onclick = () => send({ type: "hud_set", on: !hudOn });

// ------------------------------------------------------------ speech in
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let rec = null;
let listening = false;
let mutedForTts = false;
let recActive = false;     // a recognition session is running right now
let lastStart = 0;
let restartTimer = null;
let heard = "";
let silence = null;

function micHint() {
  if (stt === "whisper") {
    if (voiceStatus === "loading") input.placeholder = "语音模型加载中（第一次要下载约 1.6 GB）…";
    else if (!listening) input.placeholder = "说话或输入指令…（Ctrl+Alt+Space 开麦）";
    else if (mutedForTts) input.placeholder = "Claude 在说话，稍后继续听…";
    else input.placeholder = { speech: "在听你说…", transcribing: "识别中…" }[micPhase] || "正在听，直接说话（面板可以最小化）";
    return;
  }
  if (!listening) input.placeholder = "说话或输入指令…";
  else if (mutedForTts) input.placeholder = "Claude 在说话，稍后继续听…";
  else input.placeholder = recActive ? "正在听…" : "正在连接麦克风…";
}
function startRec() {
  if (stt !== "browser" || !rec || !listening || mutedForTts || recActive) return;
  lastStart = Date.now();
  try { rec.start(); } catch (_) { /* still shutting down; the watchdog retries */ }
}
function restartSoon(delay = 250) {
  clearTimeout(restartTimer);
  restartTimer = setTimeout(startRec, delay);
}

function flushVoice() {
  const t = heard.trim();
  heard = "";
  input.value = "";
  autosize();
  if (t) submit(t);
}

if (!SR) {
  micBtn.disabled = true;
  micBtn.title = "这个浏览器不支持语音识别，请用 Edge 或 Chrome";
} else {
  rec = new SR();
  rec.lang = "zh-CN";
  rec.continuous = true;
  rec.interimResults = true;
  rec.onresult = (e) => {
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const r = e.results[i];
      if (r.isFinal) heard += r[0].transcript;
      else interim += r[0].transcript;
    }
    input.value = heard + interim;
    autosize();
    clearTimeout(silence);
    // Send after a pause once the recognizer has settled on a phrase.
    silence = setTimeout(flushVoice, interim ? 2500 : 1300);
  };
  rec.onerror = (e) => {
    if (e.error === "not-allowed" || e.error === "service-not-allowed") {
      setListening(false);
      sys("麦克风权限被拒绝：点地址栏左侧的锁形图标允许麦克风。", true);
    } else if (e.error === "network") {
      setListening(false);
      sys("语音识别需要联网（浏览器的在线识别服务）。", true);
    }
  };
  rec.onstart = () => { recActive = true; micHint(); };
  rec.onend = () => {
    recActive = false;
    micHint();
    if (listening && !mutedForTts) restartSoon();
  };
  // Edge ends continuous sessions on its own now and then; make sure we are always listening.
  setInterval(() => {
    if (listening && !mutedForTts && !recActive && Date.now() - lastStart > 1500) startRec();
  }, 1000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) restartSoon(100); });
}
function setListening(on) {
  listening = on;
  micBtn.setAttribute("aria-pressed", String(on));
  micHint();
  if (!rec) return;
  if (on) {
    heard = "";
    startRec();
  } else {
    clearTimeout(silence);
    clearTimeout(restartTimer);
    try { rec.stop(); } catch (_) { /* not started */ }
    if (heard.trim()) flushVoice();
  }
}
function toggleMic() {
  if (stt === "whisper") return send({ type: "mic", on: !listening });
  if (rec) setListening(!listening);
}
// Don't let the recognizer hear Claude's own voice.
function pauseListening(muted) {
  if (mutedForTts === muted) return;
  mutedForTts = muted;
  micHint();
  if (stt === "whisper") {
    if (!muted) send({ type: "tts", speaking: false });
    return;
  }
  if (!rec || !listening) return;
  if (muted) {
    clearTimeout(silence);
    clearTimeout(restartTimer);
    heard = "";
    try { rec.abort(); } catch (_) {}
  } else {
    restartSoon(300);  // a short gap so the tail of Claude's voice isn't picked up
  }
}
micBtn.onclick = toggleMic;

resizeCanvas();
connect();

// Remember where the panel window is, so the app opens it there next time.
let panelRect = "";
setInterval(() => {
  const r = [window.screenX, window.screenY, window.outerWidth, window.outerHeight];
  if (r.join() !== panelRect && r[2] > 0 && r[3] > 0 && ws && ws.readyState === 1) {
    panelRect = r.join();
    send({ type: "panel_rect", rect: r });
  }
}, 2000);
