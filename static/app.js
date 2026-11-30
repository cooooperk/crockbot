const COLORS = ["#ece7dc", "#7c9cff", "#f0a202", "#ef6f6c", "#7dce82", "#d48bdb", "#5ec8d8", "#f2f2f2"];
const SHAPES = ["circle", "triangle", "square", "pentagon", "hex", "squircle", "diamond", "pill", "shield"];
const MODES = [
  { id: "fast", name: "Fast", detail: "One short answer" },
  { id: "auto", name: "Auto", detail: "Crock lists goals, then asks before the worker starts" },
  { id: "expert", name: "Expert", detail: "Up to three visible steps" },
];
const STARTERS = [
  { label: "Plan my day", prompt: "Help me plan the rest of today.", icon: "sun" },
  { label: "Explain something", prompt: "Explain something clearly. Ask me what it is.", icon: "book" },
  { label: "Draft a message", prompt: "Help me draft a message. Ask who it is for.", icon: "pen" },
];

const SEND_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 17V7M7 11l5-5 5 5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const STOP_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="1.5" fill="currentColor"/></svg>';

const state = {
  bots: [],
  chats: [],
  skills: [],
  routines: [],
  queue: [],
  profile: { name: "", timezone: "" },
  botId: null,
  chatId: null,
  messages: [],
  mode: localStorage.getItem("crockbot-mode") || "auto",
  private: false,
  streaming: false,
  abort: null,
  startedAt: 0,
  timer: null,
  armedDelete: null,
  armedRoutine: null,
  drawerOpen: false,
  drawer: null,
};

let turnId = 0;

const app = document.getElementById("app");
const gate = document.getElementById("gate");
const stage = document.getElementById("stage");
const thread = document.getElementById("thread");
const input = document.getElementById("input");
const composer = document.getElementById("composer");
const sendBtn = document.getElementById("send");
const modeBtn = document.getElementById("mode-btn");
const modeMenu = document.getElementById("mode-menu");
const privateBtn = document.getElementById("private-toggle");
const chip = document.getElementById("bot-chip");
const botMenu = document.getElementById("bot-menu");
const modal = document.getElementById("modal");
const drawer = document.getElementById("drawer");
const drawerPanel = document.getElementById("drawer-panel");

function primary() {
  return state.bots.find((bot) => bot.isPrimary) || state.bots[0];
}

function currentBot() {
  return state.bots.find((bot) => bot.id === state.botId) || primary();
}

function svgAvatar(shape, color, size) {
  const safe = /^#[0-9a-fA-F]{6}$/.test(color || "") ? color : "#ece7dc";
  const s = size || 28;
  const body = {
    circle: `<circle cx="16" cy="16" r="13" fill="${safe}"/>`,
    triangle: `<polygon points="16,3 29,29 3,29" fill="${safe}"/>`,
    square: `<rect x="4" y="4" width="24" height="24" rx="2" fill="${safe}"/>`,
    pentagon: `<polygon points="16,2 30,13 25,29 7,29 2,13" fill="${safe}"/>`,
    squircle: `<rect x="3" y="3" width="26" height="26" rx="8" fill="${safe}"/>`,
    hex: `<polygon points="16,2 29,9.5 29,22.5 16,30 3,22.5 3,9.5" fill="${safe}"/>`,
    diamond: `<polygon points="16,2 30,16 16,30 2,16" fill="${safe}"/>`,
    pill: `<rect x="4" y="7" width="24" height="18" rx="9" fill="${safe}"/>`,
    shield: `<path d="M16 2 28 7v8c0 7-5 12-12 15C9 27 4 22 4 15V7z" fill="${safe}"/>`,
  }[SHAPES.includes(shape) ? shape : "circle"];
  return `<svg class="avatar" width="${s}" height="${s}" viewBox="0 0 32 32" aria-hidden="true">${body}</svg>`;
}

function icon(name) {
  const paths = {
    sun: "M12 4v2M12 18v2M4 12H6M18 12h2M6.5 6.5l1.4 1.4M16.1 16.1l1.4 1.4M17.5 6.5l-1.4 1.4M7.9 16.1l-1.4 1.4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
    book: "M5 5.5h6a3 3 0 0 1 3 3V19a3 3 0 0 0-3-2.5H5zM19 5.5h-6a3 3 0 0 0-3 3V19a3 3 0 0 1 3-2.5H19z",
    pen: "M4 20l4.2-1.1L19.5 7.6a1.8 1.8 0 0 0-2.5-2.5L5.7 16.4z",
  };
  return `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>`;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    method: options.method || "GET",
    headers: { "Content-Type": "application/json" },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (response.status === 401) {
    showGate();
    throw new Error("Sign in");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Request failed");
  return data;
}

function showGate() {
  app.hidden = true;
  gate.hidden = false;
  document.getElementById("passphrase").focus();
}

function showApp() {
  gate.hidden = true;
  app.hidden = false;
  if (localStorage.getItem("crockbot-collapsed") === "1") app.classList.add("collapsed");
  renderMode();
  renderStarters();
  renderSidebar();
  renderChip();
  input.focus();
}

async function boot() {
  const session = await fetch("/api/session").then((response) => response.json());
  if (session.authRequired && !session.authed) {
    showGate();
    return;
  }
  await loadBootstrap();
  showApp();
}

async function loadBootstrap() {
  const data = await api("/api/bootstrap");
  state.bots = data.bots;
  state.chats = data.chats;
  state.profile = data.profile;
  state.skills = data.skills;
  state.routines = data.routines || [];
  state.queue = data.queue || [];
  if (!state.botId || !state.bots.some((bot) => bot.id === state.botId)) {
    state.botId = primary().id;
  }
  renderSidebar();
  renderChip();
}

function renderSidebar() {
  const bots = document.getElementById("bot-list");
  bots.replaceChildren();
  for (const bot of state.bots) {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "side-row" + (bot.id === state.botId && !state.chatId ? " active" : "");
    button.dataset.bot = bot.id;
    button.innerHTML = svgAvatar(bot.shape, bot.color, 26);
    const name = document.createElement("span");
    name.className = "name label";
    name.textContent = bot.name;
    button.append(name);
    if (bot.isPrimary) {
      const meta = document.createElement("span");
      meta.className = "meta label";
      meta.textContent = "Primary";
      button.append(meta);
    }
    li.append(button);
    bots.append(li);
  }

  const chats = document.getElementById("chat-list");
  chats.replaceChildren();
  for (const chat of state.chats) {
    const bot = state.bots.find((item) => item.id === chat.botId);
    const li = document.createElement("li");
    const row = document.createElement("div");
    row.className = "side-row chat-row" + (chat.id === state.chatId ? " active" : "");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "side-row";
    button.dataset.chat = chat.id;
    button.style.flex = "1";
    button.style.padding = "0";
    if (bot) button.innerHTML = svgAvatar(bot.shape, bot.color, 22);
    const name = document.createElement("span");
    name.className = "name label";
    name.textContent = chat.title;
    button.append(name);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "chat-delete label" + (state.armedDelete === chat.id ? " armed" : "");
    remove.dataset.deleteChat = chat.id;
    remove.textContent = state.armedDelete === chat.id ? "Delete?" : "Delete";
    remove.setAttribute("aria-label", "Delete " + chat.title);
    row.append(button, remove);
    li.append(row);
    chats.append(li);
  }
  const routines = document.getElementById("routine-list");
  routines.replaceChildren();
  const activeQueue = state.queue.filter((item) => item.status === "queued" || item.status === "running");
  for (const item of activeQueue) {
    const li = document.createElement("li");
    li.className = "empty label";
    li.style.padding = "4px 8px";
    const label = item.status === "running" ? "Running" : "Queued";
    li.textContent = label + " · " + item.prompt.slice(0, 42);
    routines.append(li);
  }
  for (const routine of state.routines) {
    const li = document.createElement("li");
    const row = document.createElement("div");
    row.className = "side-row chat-row";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "side-row";
    button.style.flex = "1";
    button.style.padding = "4px";
    const name = document.createElement("span");
    name.className = "name label";
    name.textContent = routine.name;
    const when = document.createElement("span");
    when.className = "routine-meta";
    when.textContent = routineWhen(routine);
    button.append(name, when);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "chat-delete label" + (state.armedRoutine === routine.id ? " armed" : "");
    remove.dataset.deleteRoutine = routine.id;
    remove.textContent = state.armedRoutine === routine.id ? "Delete?" : "Delete";
    remove.setAttribute("aria-label", "Delete " + routine.name);
    row.append(button, remove);
    li.append(row);
    routines.append(li);
  }
  if (!state.routines.length && !activeQueue.length) {
    const li = document.createElement("li");
    li.className = "empty label";
    li.style.padding = "4px 8px";
    li.textContent = "Nothing scheduled";
    routines.append(li);
  }

  if (!state.chats.length) {
    const li = document.createElement("li");
    li.className = "empty label";
    li.style.padding = "4px 8px";
    li.textContent = "No chats yet";
    chats.append(li);
  }
}

function renderChip() {
  const bot = currentBot();
  if (!bot) return;
  chip.innerHTML = svgAvatar(bot.shape, bot.color, 22);
  const name = document.createElement("span");
  name.textContent = bot.name;
  const chev = document.createElement("span");
  chev.className = "chev";
  chev.setAttribute("aria-hidden", "true");
  chev.textContent = "▾";
  chip.append(name, chev);
  chip.title = bot.label || bot.name;
  const note = document.getElementById("hero-note");
  if (note) note.textContent = bot.isPrimary ? "This window is Crock." : "Talking to " + bot.name + ".";
  privateBtn.setAttribute("aria-pressed", String(state.private));
}

function closeBotMenu() {
  botMenu.hidden = true;
  chip.setAttribute("aria-expanded", "false");
}

function openBotMenu() {
  botMenu.replaceChildren();
  for (const bot of state.bots) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "mode-option";
    button.dataset.pickBot = bot.id;
    button.setAttribute("aria-checked", String(bot.id === state.botId && !state.chatId));
    button.innerHTML = svgAvatar(bot.shape, bot.color, 22);
    const label = document.createElement("span");
    label.textContent = bot.name;
    button.append(label);
    botMenu.append(button);
  }
  const details = document.createElement("button");
  details.type = "button";
  details.className = "mode-option";
  details.dataset.botDetails = "1";
  details.textContent = "Bot details";
  botMenu.append(details);
  botMenu.hidden = false;
  chip.setAttribute("aria-expanded", "true");
  modeMenu.hidden = true;
}

function renderMode() {
  const mode = MODES.find((item) => item.id === state.mode) || MODES[1];
  modeBtn.innerHTML = `${mode.name} <span class="chev" aria-hidden="true">▾</span>`;
  modeMenu.replaceChildren();
  for (const item of MODES) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "mode-option";
    button.setAttribute("role", "menuitemradio");
    button.setAttribute("aria-checked", String(item.id === state.mode));
    button.dataset.mode = item.id;
    const title = document.createElement("strong");
    title.textContent = item.name;
    const detail = document.createElement("span");
    detail.textContent = item.detail;
    button.append(title, detail);
    modeMenu.append(button);
  }
}

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function routineWhen(routine) {
  const hh = String(routine.hour).padStart(2, "0");
  const mm = String(routine.minute).padStart(2, "0");
  const days = routine.days || "";
  const label = days === "0123456" ? "daily" : DAY_NAMES.filter((_, index) => days.includes(String(index))).join(" ");
  return hh + ":" + mm + " " + label;
}

function openRoutine() {
  const draft = { days: "0123456" };
  modal.hidden = false;
  modal.replaceChildren();
  const card = document.createElement("form");
  card.className = "card";
  const title = document.createElement("h2");
  title.textContent = "Add a routine";
  const nameField = field("Name", "text", "");
  nameField.querySelector("input").required = true;
  nameField.querySelector("input").maxLength = 40;
  const promptField = document.createElement("label");
  promptField.className = "field";
  const promptLabel = document.createElement("span");
  promptLabel.textContent = "What should it do?";
  const prompt = document.createElement("textarea");
  prompt.required = true;
  prompt.maxLength = 2000;
  promptField.append(promptLabel, prompt);
  const timeField = field("Time", "time", "07:00");
  const dayLabel = document.createElement("span");
  dayLabel.className = "group-title";
  dayLabel.textContent = "Days";
  const days = document.createElement("div");
  days.className = "days";
  function paintDays() {
    days.replaceChildren();
    DAY_NAMES.forEach((name, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "day-btn";
      button.textContent = name.slice(0, 2);
      button.setAttribute("aria-checked", String(draft.days.includes(String(index))));
      button.addEventListener("click", () => {
        const key = String(index);
        draft.days = draft.days.includes(key)
          ? draft.days.replace(key, "")
          : (draft.days + key).split("").sort().join("");
        paintDays();
      });
      days.append(button);
    });
  }
  paintDays();
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "primary";
  save.textContent = "Save routine";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "text-btn";
  cancel.textContent = "Cancel";
  cancel.addEventListener("click", closeModal);
  card.addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = nameField.querySelector("input").value.trim();
    const ask = prompt.value.trim();
    const time = timeField.querySelector("input").value || "07:00";
    const [hour, minute] = time.split(":").map((part) => Number(part));
    if (!draft.days) return;
    const routine = await api("/api/routines", {
      method: "POST",
      body: { name, prompt: ask, hour, minute, days: draft.days, botId: state.botId },
    });
    state.routines.push(routine);
    state.routines.sort((a, b) => a.hour - b.hour || a.minute - b.minute);
    closeModal();
    renderSidebar();
  });
  card.append(title, nameField, promptField, timeField, dayLabel, days, save, cancel);
  modal.append(card);
  nameField.querySelector("input").focus();
}

function renderStarters() {
  const root = document.getElementById("starters");
  root.replaceChildren();
  for (const starter of STARTERS) {
    const button = document.createElement("button");
    button.type = "button";
    button.innerHTML = icon(starter.icon);
    const label = document.createElement("span");
    label.textContent = starter.label;
    button.append(label);
    button.addEventListener("click", () => send(starter.prompt));
    root.append(button);
  }
}

function renderComposer() {
  const ready = input.value.trim().length > 0;
  sendBtn.disabled = state.streaming ? false : !ready;
  sendBtn.classList.toggle("ready", ready && !state.streaming);
  sendBtn.classList.toggle("stopping", state.streaming);
  sendBtn.setAttribute("aria-label", state.streaming ? "Stop" : "Send");
  sendBtn.innerHTML = state.streaming ? STOP_ICON : SEND_ICON;
}

function resizeInput() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 160) + "px";
}

function showHome() {
  stage.classList.add("home");
  stage.classList.remove("thread");
  thread.replaceChildren();
}

function showThread() {
  stage.classList.remove("home");
  stage.classList.add("thread");
}

function renderThread() {
  showThread();
  thread.replaceChildren();
  if (state.private) {
    const note = document.createElement("p");
    note.className = "private-note";
    note.textContent = "This chat stays in this tab.";
    thread.append(note);
  }
  state.messages.forEach((message, index) => {
    thread.append(renderMessage(message, index === state.messages.length - 1));
  });
  stick();
}

function renderMessage(message, isLast) {
  const article = document.createElement("article");
  article.className = "msg " + message.role;
  article.dataset.id = message.id;
  if (message.role === "user") {
    article.textContent = message.content;
    return article;
  }
  const goals = message.goals || (message.trace && message.trace.goals) || [];
  if (goals.length) {
    const list = document.createElement("ol");
    list.className = "goals";
    goals.forEach((goal, index) => {
      const li = document.createElement("li");
      if (message.pending && message.goalActive === index) li.classList.add("active");
      const n = document.createElement("span");
      n.className = "n";
      n.textContent = String(index + 1);
      const text = document.createElement("span");
      text.textContent = goal;
      li.append(n, text);
      list.append(li);
    });
    article.append(list);
  }
  const steps = (message.trace && message.trace.steps) || [];
  if (steps.length) {
    const trace = document.createElement("div");
    trace.className = "trace";
    const title = document.createElement("div");
    title.className = "trace-title" + (message.pending ? " live" : "");
    if (message.pending) title.textContent = `Working for ${elapsed()}s`;
    else if (message.trace.seconds) title.textContent = `Worked for ${message.trace.seconds}s`;
    trace.append(title);
    steps.forEach((step, index) => {
      const row = document.createElement("div");
      const active = message.pending && !message.content && index === steps.length - 1;
      row.className = "step " + (active ? "active" : "done");
      const mark = document.createElement("span");
      mark.className = "mark";
      const label = document.createElement("span");
      label.textContent = step.label;
      row.append(mark, label);
      trace.append(row);
    });
    article.append(trace);
  }
  const body = document.createElement("div");
  body.className = "body md" + (message.pending ? " streaming" : "") + (message.error ? " error" : "");
  if (message.pending || message.error) body.textContent = message.content;
  else body.innerHTML = renderMarkdown(message.content);
  article.append(body);
  if (!message.pending && message.content) {
    const actions = document.createElement("div");
    actions.className = "actions";
    const copy = document.createElement("button");
    copy.type = "button";
    copy.dataset.copy = "1";
    copy.textContent = "Copy";
    actions.append(copy);
    if (isLast && !state.streaming) {
      const again = document.createElement("button");
      again.type = "button";
      again.dataset.regen = "1";
      again.textContent = "Regenerate";
      actions.append(again);
    }
    article.append(actions);
  }
  return article;
}

function paintPending() {
  const message = state.messages[state.messages.length - 1];
  const body = thread.querySelector('[data-id="pending"] .body');
  if (!body) {
    renderThread();
    return;
  }
  body.textContent = message.content;
  body.classList.add("streaming");
  thread.querySelectorAll('[data-id="pending"] .step').forEach((row) => {
    row.classList.remove("active");
    row.classList.add("done");
  });
  stick();
}

function pending() {
  let message = state.messages[state.messages.length - 1];
  if (!message || message.role !== "assistant" || !message.pending) {
    message = { id: "pending", role: "assistant", content: "", trace: { steps: [], seconds: 0 }, pending: true };
    state.messages.push(message);
    renderThread();
  }
  return message;
}

function finishPending() {
  const message = state.messages[state.messages.length - 1];
  if (message && message.pending) {
    message.pending = false;
    if (!message.trace.seconds) message.trace.seconds = elapsed();
    renderThread();
  }
}

function elapsed() {
  if (!state.startedAt) return 0;
  return Math.max(1, Math.round((Date.now() - state.startedAt) / 1000));
}

function startTimer() {
  state.startedAt = Date.now();
  stopTimer();
  state.timer = setInterval(() => {
    const title = thread.querySelector(".trace-title.live");
    if (title) title.textContent = `Working for ${elapsed()}s`;
  }, 250);
}

function stopTimer() {
  if (state.timer) clearInterval(state.timer);
  state.timer = null;
}

function stick() {
  const near = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
  if (near) thread.scrollTop = thread.scrollHeight;
}

function cancelStream() {
  turnId += 1;
  if (state.abort) state.abort.abort();
  state.abort = null;
  state.streaming = false;
  stopTimer();
  renderComposer();
}

function stop() {
  finishPending();
  cancelStream();
}

function priorHistory() {
  return state.messages
    .filter((message) => message.role === "user" || message.role === "assistant")
    .filter((message) => message.content)
    .slice(-12)
    .map((message) => ({ role: message.role, content: message.content }));
}

function privatePending() {
  const last = [...state.messages].reverse().find((message) => message.role === "assistant");
  const goals = (last && (last.goals || (last.trace && last.trace.goals))) || [];
  if (!last || !last.trace || last.trace.awaiting !== "confirm" || !goals.length) return undefined;
  return { goals, request: last.trace.request || "" };
}

async function send(text) {
  const content = (text == null ? input.value : text).trim();
  if (!content || state.streaming) return;
  const history = priorHistory();
  const pendingPlan = state.private ? privatePending() : undefined;
  input.value = "";
  resizeInput();
  renderComposer();
  state.messages.push({
    id: "local-" + Date.now(),
    role: "user",
    content,
    trace: { steps: [], seconds: 0 },
  });
  renderThread();
  await streamTurn("/api/chat", {
    botId: state.botId,
    chatId: state.private ? null : state.chatId,
    mode: state.mode,
    content,
    private: state.private,
    history: state.private ? history : undefined,
    pending: pendingPlan,
  });
}

async function regenerate() {
  if (state.streaming) return;
  const last = state.messages[state.messages.length - 1];
  if (!last || last.role !== "assistant") return;
  state.messages.pop();
  renderThread();
  if (state.private || !state.chatId) {
    const history = priorHistory();
    const user = [...state.messages].reverse().find((message) => message.role === "user");
    if (!user) return;
    const older = history.slice(0, -1);
    await streamTurn("/api/chat", {
      botId: state.botId,
      mode: state.mode,
      content: user.content,
      private: true,
      history: older,
    });
    return;
  }
  await streamTurn(`/api/chats/${state.chatId}/regenerate`, { mode: state.mode });
}

async function streamTurn(path, body) {
  const mine = ++turnId;
  if (state.abort) state.abort.abort();
  const controller = new AbortController();
  state.abort = controller;
  state.streaming = true;
  startTimer();
  renderComposer();
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (response.status === 401) {
      showGate();
      return;
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "Request failed");
    }
    await readStream(response, (event) => {
      if (mine === turnId) handleEvent(event);
    });
  } catch (error) {
    if (error.name === "AbortError" || mine !== turnId) return;
    const message = pending();
    message.content = error.message || "The request failed.";
    message.error = true;
    message.pending = false;
    renderThread();
  } finally {
    if (mine === turnId) {
      state.streaming = false;
      state.abort = null;
      stopTimer();
      renderComposer();
    }
  }
}

function handleEvent(event) {
  if (event.type === "meta") {
    if (event.chatId) {
      state.chatId = event.chatId;
      upsertChat(event);
    }
    return;
  }
  if (event.type === "goals") {
    const message = pending();
    message.goals = event.goals || [];
    message.trace.goals = message.goals;
    message.goalActive = Number.isInteger(event.active) ? event.active : null;
    renderThread();
    return;
  }
  if (event.type === "plan") {
    const message = pending();
    if (event.status === "confirm") {
      message.goals = event.goals || message.goals || [];
      message.trace.goals = message.goals;
      message.trace.awaiting = "confirm";
      message.trace.request = event.request || "";
      message.goalActive = null;
    } else if (event.status === "clear") {
      message.trace.awaiting = "";
      message.goalActive = null;
    }
    renderThread();
    return;
  }
  if (event.type === "step") {
    const message = pending();
    message.trace.steps.push({ label: event.label, state: "done" });
    renderThread();
    return;
  }
  if (event.type === "token") {
    const message = pending();
    message.content += event.text;
    paintPending();
    return;
  }
  if (event.type === "text" || event.type === "error") {
    const message = pending();
    if (event.type === "error" && message.content) message.content += "\n\n" + event.text;
    else message.content = event.text;
    message.error = event.type === "error";
    renderThread();
    return;
  }
  if (event.type === "memory") {
    if (state.drawerOpen) refreshDrawerLists();
    return;
  }
  if (event.type === "done") {
    const message = state.messages[state.messages.length - 1];
    if (message && message.pending) {
      message.pending = false;
      message.trace.seconds = event.seconds || elapsed();
    }
    if (event.chatId && !state.private) loadChat(event.chatId);
    else renderThread();
  }
}

function upsertChat(event) {
  let chat = state.chats.find((item) => item.id === event.chatId);
  if (!chat) {
    chat = { id: event.chatId, botId: event.botId, title: event.title || "New chat" };
    state.chats.unshift(chat);
  } else {
    chat.title = event.title || chat.title;
    state.chats = [chat, ...state.chats.filter((item) => item.id !== chat.id)];
  }
  renderSidebar();
}

async function loadChat(id) {
  const data = await api("/api/chats/" + id);
  if (state.chatId && state.chatId !== id && state.streaming) return;
  state.chatId = data.chat.id;
  state.botId = data.chat.botId;
  state.messages = data.messages.map((message) => ({
    ...message,
    pending: false,
    goals: (message.trace && message.trace.goals) || [],
  }));
  renderThread();
  renderSidebar();
  renderChip();
}

async function openChat(id) {
  cancelStream();
  state.private = false;
  state.chatId = id;
  closeNav();
  await loadChat(id);
}

function openHome(botId) {
  cancelStream();
  state.botId = botId || (primary() && primary().id);
  state.chatId = null;
  state.messages = [];
  state.armedDelete = null;
  showHome();
  renderSidebar();
  renderChip();
  closeNav();
  input.focus();
}

async function removeChat(id) {
  await api("/api/chats/" + id, { method: "DELETE" });
  state.chats = state.chats.filter((chat) => chat.id !== id);
  state.armedDelete = null;
  if (state.chatId === id) openHome(state.botId);
  else renderSidebar();
}

function closeNav() {
  app.classList.remove("nav-open");
  document.getElementById("backdrop").hidden = true;
}

function openCreate() {
  const draft = { name: "", shape: "circle", color: COLORS[2] };
  modal.hidden = false;
  modal.replaceChildren();
  const card = document.createElement("form");
  card.className = "card";
  const title = document.createElement("h2");
  title.textContent = "Create a bot";
  const nameField = field("Name", "text", "");
  nameField.querySelector("input").required = true;
  nameField.querySelector("input").maxLength = 40;
  const shapeLabel = document.createElement("span");
  shapeLabel.className = "group-title";
  shapeLabel.textContent = "Picture";
  const shapes = document.createElement("div");
  shapes.className = "shapes";
  const colors = document.createElement("div");
  colors.className = "swatches";
  function paint() {
    shapes.replaceChildren();
    for (const shape of SHAPES) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "shape-btn";
      button.setAttribute("aria-checked", String(shape === draft.shape));
      button.innerHTML = svgAvatar(shape, draft.color, 26);
      button.addEventListener("click", () => {
        draft.shape = shape;
        paint();
      });
      shapes.append(button);
    }
    colors.replaceChildren();
    for (const color of COLORS) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "swatch";
      button.setAttribute("aria-checked", String(color === draft.color));
      button.setAttribute("aria-label", color);
      const dot = document.createElement("i");
      dot.style.background = color;
      button.append(dot);
      button.addEventListener("click", () => {
        draft.color = color;
        paint();
      });
      colors.append(button);
    }
  }
  paint();
  const actions = document.createElement("div");
  actions.className = "card-actions";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "ghost";
  cancel.textContent = "Cancel";
  cancel.addEventListener("click", closeModal);
  const create = document.createElement("button");
  create.type = "submit";
  create.className = "primary";
  create.textContent = "Create";
  actions.append(cancel, create);
  card.append(title, nameField, shapeLabel, shapes, colors, actions);
  card.addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = nameField.querySelector("input").value.trim();
    if (!name) return;
    create.disabled = true;
    try {
      const bot = await api("/api/bots", { method: "POST", body: { name, shape: draft.shape, color: draft.color } });
      state.bots.push(bot);
      closeModal();
      openHome(bot.id);
    } catch (error) {
      create.disabled = false;
      nameField.querySelector("input").setCustomValidity(error.message);
      nameField.querySelector("input").reportValidity();
    }
  });
  modal.append(card);
  nameField.querySelector("input").focus();
}

function closeModal() {
  modal.hidden = true;
  modal.replaceChildren();
}

function field(label, type, value) {
  const wrap = document.createElement("label");
  wrap.className = "field";
  const span = document.createElement("span");
  span.textContent = label;
  const inputEl = document.createElement("input");
  inputEl.type = type;
  inputEl.value = value || "";
  wrap.append(span, inputEl);
  return wrap;
}

async function openDrawer() {
  const bot = currentBot();
  if (!bot) return;
  state.drawer = await api("/api/bots/" + bot.id);
  state.drawerOpen = true;
  drawer.hidden = false;
  renderDrawer();
}

function renderDrawer() {
  const data = state.drawer;
  const bot = data.bot;
  drawerPanel.replaceChildren();
  const top = document.createElement("div");
  top.className = "panel-top";
  top.innerHTML = svgAvatar(bot.shape, bot.color, 42);
  const close = document.createElement("button");
  close.type = "button";
  close.className = "icon-btn";
  close.setAttribute("aria-label", "Close details");
  close.textContent = "×";
  close.addEventListener("click", closeDrawer);
  top.append(close);
  const blurb = document.createElement("p");
  blurb.className = "muted";
  blurb.textContent = bot.isPrimary
    ? "Reviews the request, lists goals, and asks before the worker starts."
    : bot.isWorker
      ? "Writes one accepted goal at a time."
      : "Keeps its own notes and writes with the worker.";
  let locked = null;
  if (bot.isPrimary || bot.isWorker) {
    locked = document.createElement("p");
    locked.className = "muted";
    locked.textContent = "The picture follows the Pi this bot runs on.";
  }
  const nameField = field("Name", "text", bot.name);
  const labelField = field("Label", "text", bot.label);
  labelField.querySelector("input").placeholder = "Add a label";
  const aboutName = field("Your name", "text", data.profile.name);
  const aboutZone = field("Time zone", "text", data.profile.timezone);
  const save = document.createElement("button");
  save.type = "button";
  save.className = "primary";
  save.textContent = "Save";
  save.addEventListener("click", async () => {
    const name = nameField.querySelector("input").value.trim();
    const label = labelField.querySelector("input").value.trim();
    const person = aboutName.querySelector("input").value.trim();
    const zone = aboutZone.querySelector("input").value.trim();
    const updated = await api("/api/bots/" + bot.id, { method: "PATCH", body: { name, label } });
    state.profile = await api("/api/profile", { method: "PATCH", body: { name: person, timezone: zone } });
    const index = state.bots.findIndex((item) => item.id === bot.id);
    state.bots[index] = updated;
    state.drawer.bot = updated;
    state.drawer.profile = state.profile;
    renderSidebar();
    renderChip();
    renderDrawer();
  });
  const lists = document.createElement("div");
  lists.id = "memory-lists";
  drawerPanel.append(top, blurb);
  if (locked) drawerPanel.append(locked);
  drawerPanel.append(nameField, labelField, aboutName, aboutZone, save, lists);
  renderMemoryLists();
}

function renderMemoryLists() {
  const lists = document.getElementById("memory-lists");
  if (!lists || !state.drawer) return;
  lists.replaceChildren();
  const groups = [
    ["Rules", state.drawer.memories.filter((item) => item.kind === "rule")],
    ["Facts", state.drawer.memories.filter((item) => item.kind === "fact")],
    ["Work log", state.drawer.memories.filter((item) => item.kind === "log")],
  ];
  for (const [title, items] of groups) {
    lists.append(groupTitle(title));
    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "Nothing saved.";
      lists.append(empty);
      continue;
    }
    for (const item of items) lists.append(memoryRow(item));
  }
  lists.append(groupTitle("Skills"));
  if (!state.drawer.skills.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Say “save that as a skill called …” after a reply.";
    lists.append(empty);
  } else {
    for (const skill of state.drawer.skills) lists.append(skillRow(skill));
  }
}

function groupTitle(text) {
  const title = document.createElement("p");
  title.className = "group-title";
  title.style.marginTop = "18px";
  title.textContent = text;
  return title;
}

function memoryRow(item) {
  const row = document.createElement("div");
  row.className = "memory-row";
  const text = document.createElement("p");
  text.textContent = item.text;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "mini";
  button.textContent = "Forget";
  button.addEventListener("click", async () => {
    await api("/api/memories/" + item.id, { method: "DELETE" });
    state.drawer.memories = state.drawer.memories.filter((memory) => memory.id !== item.id);
    renderMemoryLists();
  });
  row.append(text, button);
  return row;
}

function skillRow(skill) {
  const row = document.createElement("div");
  row.className = "skill-row";
  const text = document.createElement("p");
  text.textContent = skill.name;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "mini";
  button.textContent = "Delete";
  button.addEventListener("click", async () => {
    await api("/api/skills/" + skill.id, { method: "DELETE" });
    state.drawer.skills = state.drawer.skills.filter((item) => item.id !== skill.id);
    state.skills = state.drawer.skills;
    renderMemoryLists();
  });
  row.append(text, button);
  return row;
}

async function refreshDrawerLists() {
  if (!state.drawerOpen || !state.drawer) return;
  const data = await api("/api/bots/" + state.drawer.bot.id);
  state.drawer.memories = data.memories;
  state.drawer.skills = data.skills;
  state.drawer.profile = data.profile;
  state.skills = data.skills;
  state.profile = data.profile;
  renderMemoryLists();
}

function closeDrawer() {
  state.drawerOpen = false;
  drawer.hidden = true;
}

async function readStream(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let split;
    while ((split = buffer.indexOf("\n\n")) >= 0) {
      const raw = buffer.slice(0, split);
      buffer = buffer.slice(split + 2);
      const data = raw
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trim())
        .join("\n");
      if (data) onEvent(JSON.parse(data));
    }
  }
}

function escapeHtml(value) {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdown(source) {
  const fences = [];
  const text = String(source).replace(/```([\w-]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    fences.push({ lang: lang || "code", code });
    return "\u0000" + (fences.length - 1) + "\u0000";
  });
  const blocks = blockMarkdown(inlineMarkdown(escapeHtml(text)));
  return blocks.replace(/\u0000(\d+)\u0000/g, (_, index) => fenceHtml(fences[Number(index)]));
}

function inlineMarkdown(text) {
  return text
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])\*([^*\n]+)\*/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
}

function blockMarkdown(text) {
  const lines = text.split("\n");
  const out = [];
  let para = [];
  let list = null;
  const flushPara = () => {
    if (!para.length) return;
    out.push("<p>" + para.join("<br>") + "</p>");
    para = [];
  };
  const flushList = () => {
    if (!list) return;
    out.push(`<${list.tag}>${list.items.join("")}</${list.tag}>`);
    list = null;
  };
  for (const line of lines) {
    if (line.includes("\u0000")) {
      flushPara();
      flushList();
      out.push(line);
      continue;
    }
    const heading = /^(#{1,3}) (.+)$/.exec(line);
    if (heading) {
      flushPara();
      flushList();
      const level = heading[1].length;
      out.push(`<h${level}>${heading[2]}</h${level}>`);
      continue;
    }
    const bullet = /^[-*] (.+)$/.exec(line);
    const numbered = /^\d+\. (.+)$/.exec(line);
    if (bullet || numbered) {
      flushPara();
      const tag = bullet ? "ul" : "ol";
      if (!list || list.tag !== tag) {
        flushList();
        list = { tag, items: [] };
      }
      list.items.push("<li>" + (bullet ? bullet[1] : numbered[1]) + "</li>");
      continue;
    }
    if (!line.trim()) {
      flushPara();
      flushList();
      continue;
    }
    flushList();
    para.push(line);
  }
  flushPara();
  flushList();
  return out.join("");
}

function fenceHtml(fence) {
  const code = escapeHtml(fence.code.replace(/\n$/, ""));
  const lang = escapeHtml(fence.lang || "code");
  return `<div class="code"><div class="code-bar"><span>${lang}</span><button type="button" data-copy-code>Copy</button></div><pre><code>${code}</code></pre></div>`;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
}

document.getElementById("gate-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = document.getElementById("gate-error");
  error.textContent = "";
  try {
    await api("/api/login", { method: "POST", body: { passphrase: document.getElementById("passphrase").value } });
    await loadBootstrap();
    showApp();
  } catch (err) {
    error.textContent = err.message;
  }
});

document.getElementById("new-chat").addEventListener("click", () => openHome(primary() && primary().id));
document.getElementById("create-bot").addEventListener("click", openCreate);
document.getElementById("add-routine").addEventListener("click", openRoutine);
document.getElementById("collapse").addEventListener("click", () => {
  app.classList.toggle("collapsed");
  localStorage.setItem("crockbot-collapsed", app.classList.contains("collapsed") ? "1" : "0");
  document.getElementById("collapse").setAttribute("aria-label", app.classList.contains("collapsed") ? "Expand sidebar" : "Collapse sidebar");
});
document.getElementById("nav-open").addEventListener("click", () => {
  app.classList.add("nav-open");
  document.getElementById("backdrop").hidden = false;
});
document.getElementById("backdrop").addEventListener("click", closeNav);
chip.addEventListener("click", () => {
  if (botMenu.hidden) openBotMenu();
  else closeBotMenu();
});
botMenu.addEventListener("click", (event) => {
  if (event.target.closest("[data-bot-details]")) {
    closeBotMenu();
    openDrawer();
    return;
  }
  const pick = event.target.closest("[data-pick-bot]");
  if (!pick) return;
  closeBotMenu();
  openHome(pick.dataset.pickBot);
});
privateBtn.addEventListener("click", () => {
  if (state.streaming) return;
  state.private = !state.private;
  if (state.private) {
    state.chatId = null;
    state.messages = [];
    showHome();
    renderSidebar();
  }
  renderChip();
});
modeBtn.addEventListener("click", () => {
  modeMenu.hidden = !modeMenu.hidden;
  modeBtn.setAttribute("aria-expanded", String(!modeMenu.hidden));
});
modeMenu.addEventListener("click", (event) => {
  const button = event.target.closest("[data-mode]");
  if (!button) return;
  state.mode = button.dataset.mode;
  localStorage.setItem("crockbot-mode", state.mode);
  modeMenu.hidden = true;
  renderMode();
});
composer.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!state.streaming) send();
});
sendBtn.addEventListener("click", (event) => {
  if (state.streaming) {
    event.preventDefault();
    stop();
  }
});
input.addEventListener("input", () => {
  resizeInput();
  renderComposer();
});
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    if (!state.streaming) composer.requestSubmit();
  }
});
document.getElementById("sidebar").addEventListener("click", (event) => {
  const routineRemove = event.target.closest("[data-delete-routine]");
  if (routineRemove) {
    const id = routineRemove.dataset.deleteRoutine;
    if (state.armedRoutine === id) {
      api("/api/routines/" + id, { method: "DELETE" }).then(() => {
        state.routines = state.routines.filter((item) => item.id !== id);
        state.armedRoutine = null;
        renderSidebar();
      });
    } else {
      state.armedRoutine = id;
      renderSidebar();
    }
    return;
  }
  const remove = event.target.closest("[data-delete-chat]");
  if (remove) {
    const id = remove.dataset.deleteChat;
    if (state.armedDelete === id) removeChat(id);
    else {
      state.armedDelete = id;
      renderSidebar();
    }
    return;
  }
  const chat = event.target.closest("[data-chat]");
  if (chat) {
    openChat(chat.dataset.chat);
    return;
  }
  const bot = event.target.closest("[data-bot]");
  if (bot) openHome(bot.dataset.bot);
});
thread.addEventListener("click", async (event) => {
  const codeBtn = event.target.closest("[data-copy-code]");
  if (codeBtn) {
    const code = codeBtn.closest(".code").querySelector("code").textContent;
    await copyText(code);
    codeBtn.textContent = "Copied";
    setTimeout(() => { codeBtn.textContent = "Copy"; }, 1200);
    return;
  }
  const copy = event.target.closest("[data-copy]");
  if (copy) {
    const id = copy.closest("[data-id]").dataset.id;
    const message = state.messages.find((item) => item.id === id);
    if (message) {
      await copyText(message.content);
      copy.textContent = "Copied";
      setTimeout(() => { copy.textContent = "Copy"; }, 1200);
    }
    return;
  }
  if (event.target.closest("[data-regen]")) regenerate();
});
drawer.addEventListener("click", (event) => {
  if (event.target.closest("[data-close-drawer]")) closeDrawer();
});
document.addEventListener("click", (event) => {
  if (!event.target.closest(".mode")) {
    modeMenu.hidden = true;
    modeBtn.setAttribute("aria-expanded", "false");
  }
  if (!event.target.closest(".who")) closeBotMenu();
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (!modal.hidden) closeModal();
  else if (state.drawerOpen) closeDrawer();
  else if (!botMenu.hidden) closeBotMenu();
  else if (state.streaming) stop();
  else closeNav();
});

setInterval(() => {
  if (!state.streaming && !app.hidden) loadBootstrap().catch(() => {});
}, 20000);

boot().catch((error) => {
  document.body.textContent = error.message || "Crockbot failed to start.";
});
