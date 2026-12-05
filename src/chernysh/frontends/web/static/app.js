// Чернок окон Chernysh (ТЗ §10): одна страница, без сборщика и фреймворков.
//
// Правило, из которого растёт весь файл: браузер не знает ни строк для речи
// (§17.5), ни логики агента (§17.8). Он берёт карту клавиш из `/api/keys`,
// подсказки и сводки — с сервера, а разметку меняет только добавлением `<li>`
// (§10.3 п. 3: ни мутаций внутри уже вставленного узла).

const PANES = ["sessions", "dialog", "trace", "answer"];
const SOURCE_CYCLE = ["answer", "trace", "off"];

const els = {
  conn: document.getElementById("conn"),
  profile: document.getElementById("profile"),
  announcer: document.getElementById("announcer"),
  alerts: document.getElementById("alerts"),
  messages: document.getElementById("messages"),
  trace: document.getElementById("trace-list"),
  answer: document.getElementById("answer-list"),
  sessions: document.getElementById("session-list"),
  prompt: document.getElementById("prompt"),
  form: document.getElementById("composer"),
  approval: document.getElementById("approval"),
  approvalTitle: document.getElementById("approval-title"),
  approvalDetail: document.getElementById("approval-detail"),
  approvalLines: document.getElementById("approval-lines"),
  answerPane: document.getElementById("answer"),
};

let keys = {}; // строка клавиши → действие
let live = "answer"; // панель-источник озвучки (§10.3 п. 1)
let approvalOpen = false;
let lastFocus = null;

// --- разметка ---------------------------------------------------------------

function add(list, text, className) {
  const item = document.createElement("li");
  if (className) item.className = className;
  item.textContent = text; // только текст: разметку модели не доверяем (§8.4)
  list.appendChild(item);
  autoscroll(list);
  return item;
}

// §10.3 п. 9: автоскролл отключается, если пользователь ушёл выше
function autoscroll(list) {
  const pane = list.closest("section, main");
  if (!pane || reducedMotion()) return;
  const bottom = pane.scrollHeight - pane.clientHeight;
  if (pane.scrollTop >= bottom - 24) pane.scrollTop = pane.scrollHeight;
}

function reducedMotion() {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// §10.3 п. 1: живая панель одна; переключение меняет атрибуты, а не DOM
function applyLive() {
  for (const id of ["answer", "trace", "dialog"]) {
    const list = { answer: els.answer, trace: els.trace, dialog: els.messages }[id];
    if (list) list.setAttribute("aria-live", id === live ? "polite" : "off");
  }
}

function say(text) {
  els.announcer.textContent = text;
}

function alert(text) {
  els.alerts.textContent = text;
}

// --- события шины (§3) ------------------------------------------------------

const onEvent = {
  status(event) {
    const state = event.state || "";
    els.conn.textContent = { connecting: "Генерирую…", generating: "Генерирую…", idle: "Готов" }[state] || state;
    if (state === "connecting" || state === "generating") els.answerPane.setAttribute("aria-busy", "true");
  },
  sentence(event) {
    add(els.answer, event.text || "");
  },
  trace(event) {
    add(els.trace, event.text || "", "trace-reasoning");
  },
  reasoning(event) {
    // §10.4: ход рассуждений — в «Ход работы» с пометкой, и никогда в речь
    add(els.trace, `${event.text || ""} (источник: провайдер)`, "trace-reasoning");
  },
  tool_call(event) {
    add(els.trace, `${event.step ? `шаг ${event.step}: ` : ""}${event.name}`, "tool");
  },
  tool_result(event) {
    const mark = event.ok ? "ok" : `ошибка${event.code ? ` ${event.code}` : ""}`;
    add(els.trace, `${mark}${event.elapsed_ms ? `, ${event.elapsed_ms} мс` : ""}${event.summary ? ` — ${event.summary}` : ""}`, "tool");
  },
  approval_request(event) {
    openApproval(event);
    alert(event.title || "");
  },
  approval_result() {
    closeApproval();
  },
  notice(event) {
    say(event.text || "");
  },
  error(event) {
    add(els.messages, `Ошибка: ${event.spoken || event.message || ""}`, "error");
    alert(event.spoken || event.message || "");
  },
  done(event) {
    els.answerPane.setAttribute("aria-busy", "false");
    els.conn.textContent = "Готов";
    closeApproval();
    if (event.sentences) say(`Ответ готов. ${event.sentences}.`);
  },
};

function handle(event) {
  const name = event.type || "message";
  const fn = onEvent[name];
  if (fn) fn(event.payload || event);
}

// --- подтверждение (§7, §10.4) ---------------------------------------------

function openApproval(event) {
  approvalOpen = true;
  lastFocus = document.activeElement;
  els.approvalTitle.textContent = event.title || "";
  els.approvalDetail.textContent = event.detail || "";
  els.approvalLines.textContent = (event.lines || []).join("\n");
  els.approval.hidden = false;
  document.getElementById("approval-yes").focus();
}

function closeApproval() {
  if (!approvalOpen) return;
  approvalOpen = false;
  els.approval.hidden = true;
  if (lastFocus && lastFocus.focus) lastFocus.focus();
  else els.prompt.focus();
}

async function decide(answer) {
  await post("/api/decision", { answer });
  closeApproval();
}

// §10.4: ловушка фокуса — Tab ходит по трём кнопкам, Esc отвечает «нет»
function trapFocus(event) {
  if (event.key !== "Tab") return;
  const buttons = [...els.approval.querySelectorAll("button")];
  const index = buttons.indexOf(document.activeElement);
  if (index < 0) return;
  const next = (index + (event.shiftKey ? -1 : 1) + buttons.length) % buttons.length;
  event.preventDefault();
  buttons[next].focus();
}

// --- история ----------------------------------------------------------------

// Шаг 10 П‑1: после перезапуска окна история на месте. Рисуем её как обычные
// `<li>` без озвучки: живые регионы на загрузке `off` (§10.3 п. 1), и экран
// не должен зачитывать вчерашний диалог заново.
function paintHistory(messages) {
  els.messages.replaceChildren();
  for (const row of messages || []) add(els.messages, row.content, row.role);
}


// --- сеть -------------------------------------------------------------------

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  return response.json().catch(() => ({}));
}

async function send() {
  const text = els.prompt.value.trim();
  if (!text) return;
  els.prompt.value = "";
  add(els.messages, text, "user");
  await post("/api/message", { text });
}

// --- клавиши (§9: карта приходит с сервера) ---------------------------------

function normalize(event) {
  const parts = [];
  if (event.ctrlKey) parts.push("Ctrl");
  if (event.shiftKey && !event.key.startsWith("Shift")) parts.push("Shift");
  if (event.altKey) parts.push("Alt");
  const key = event.key.length === 1 ? event.key.toUpperCase() : event.key;
  const alias = { Enter: "Enter", Escape: "Esc", "/": "/" }[event.key] || key;
  parts.push(alias === "Enter" && event.ctrlKey ? "Enter" : alias);
  const label = parts.join("+");
  return label === "Enter" && event.ctrlKey ? "Ctrl+Enter" : label;
}

async function loadKeys() {
  const data = await (await fetch("/api/keys")).json();
  keys = {};
  for (const item of data.actions || []) {
    for (const key of item.keys || []) keys[key] = item.action;
  }
  const hint = (data.actions || []).find((item) => item.action === "send");
  if (hint) document.getElementById("hint").textContent = `${hint.hint}. Остановить — Escape.`;
  return data;
}

const actions = {
  send: () => send(),
  stop: () => (approvalOpen ? decide("нет") : post("/api/stop", {})),
  "speech-source": () => {
    live = SOURCE_CYCLE[(SOURCE_CYCLE.indexOf(live) + 1) % SOURCE_CYCLE.length];
    applyLive();
    say(live === "off" ? "Озвучка выключена" : `Говорит панель: ${live}`);
  },
  "next-pane": () => focusPane(1),
  "prev-pane": () => focusPane(-1),
  "pane-dialogs": () => focusPaneById("sessions"),
  "pane-dialog": () => focusPaneById("dialog"),
  "pane-trace": () => focusPaneById("trace"),
  "pane-answer": () => focusPaneById("answer"),
  copy: () => navigator.clipboard?.writeText(els.answer.textContent || ""),
  explain: () => post("/api/message", { text: "Объясни" }),
  // §9: статус, сохранение и новый диалог живут на сервере — браузер их не считает
  status: async () => {
    const data = await (await fetch("/api/status")).json();
    say(data.spoken || "");
  },
  save: async () => {
    const response = await fetch("/api/export?fmt=txt");
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "chernysh.txt";
    link.click();
    URL.revokeObjectURL(link.href);
  },
  "new-dialog": async () => {
    await post("/api/sessions/new", {});
    els.messages.replaceChildren();
    els.answer.replaceChildren();
    els.trace.replaceChildren();
  },
  sessions: async () => {
    const data = await (await fetch("/api/sessions")).json();
    say(data.summary || "");
  },
};

function focusPane(step) {
  const current = PANES.indexOf(document.activeElement?.id || "");
  focusPaneById(PANES[(current + step + PANES.length) % PANES.length]);
}

function focusPaneById(id) {
  const pane = document.getElementById(id);
  if (pane) pane.focus();
}

async function summarize(event) {
  const pane = event.target?.id;
  if (!PANES.includes(pane)) return;
  const data = await (await fetch(`/api/summary?pane=${pane}`)).json();
  if (data.spoken) say(data.spoken);
}

// --- запуск -----------------------------------------------------------------

async function start() {
  await loadKeys();
  applyLive();
  els.prompt.focus(); // шаг 10 П‑1: курсор в поле ввода при старте

  els.form.addEventListener("submit", (event) => {
    event.preventDefault();
    send();
  });
  document.addEventListener("keydown", (event) => {
    if (approvalOpen) {
      trapFocus(event);
      if (event.key === "Escape") {
        event.preventDefault();
        decide("нет");
      }
    }
    const action = keys[normalize(event)];
    if (!action) return;
    event.preventDefault();
    (actions[action] || (() => {}))();
  });
  document.querySelectorAll("button[value]").forEach((button) => {
    button.addEventListener("click", () => decide(button.textContent.trim()));
  });
  // «Копировать всё» и «Объяснить» из §10.1 — без этой строки кнопки мёртвые
  document.getElementById("copy").addEventListener("click", actions.copy);
  document.getElementById("explain").addEventListener("click", actions.explain);
  document.querySelector(".layout").addEventListener("focusin", summarize);

  const source = new EventSource("/api/events");
  for (const type of Object.keys(onEvent)) {
    source.addEventListener(type, (event) => handle({ type, payload: JSON.parse(event.data || "{}") }));
  }
  source.onerror = () => {
    els.conn.textContent = "Нет связи с сервером";
  };

  const sessions = await (await fetch("/api/sessions")).json();
  els.profile.textContent = sessions.current || "";
  paintHistory(sessions.messages);
  for (const row of sessions.sessions || []) {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = `#${row.id}`;
    link.textContent = row.title || row.id;
    if (row.current) link.setAttribute("aria-current", "true");
    link.addEventListener("click", async (event) => {
      event.preventDefault();
      const opened = await post("/api/sessions/open", { id: row.id });
      els.answer.replaceChildren();
      els.trace.replaceChildren();
      paintHistory(opened.messages);
    });
    item.appendChild(link);
    els.sessions.appendChild(item);
  }
}

start();
