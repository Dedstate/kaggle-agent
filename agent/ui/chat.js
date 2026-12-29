import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import terminalStyles from "@xterm/xterm/css/xterm.css";
import { marked } from "marked";
import hljs from "highlight.js/lib/core";
import { findLiveKernel, watchConnection } from "./kernel.js";
import styles from "./chat.css";
import markup from "./chat.html";
import python from "highlight.js/lib/languages/python";
import javascript from "highlight.js/lib/languages/javascript";
import typescript from "highlight.js/lib/languages/typescript";
import json from "highlight.js/lib/languages/json";
import bash from "highlight.js/lib/languages/bash";
import sql from "highlight.js/lib/languages/sql";
import css from "highlight.js/lib/languages/css";
import xml from "highlight.js/lib/languages/xml";
import cpp from "highlight.js/lib/languages/cpp";
import java from "highlight.js/lib/languages/java";

for (const [name, grammar] of Object.entries({
  python,
  javascript,
  typescript,
  json,
  bash,
  sql,
  css,
  xml,
  cpp,
  java,
}))
  hljs.registerLanguage(name, grammar);

const anchor = document.getElementById("ka-" + uid);
const host = document.createElement("div");
anchor.append(host);
const shadow = host.attachShadow({ mode: "open" });
shadow.innerHTML = "<style>" + terminalStyles + styles + "</style>" + markup;

const TOAST_MS = 3200;
const STARTUP_TIMEOUT_MS = 15_000;
const PROMPT_TIMEOUT_MS = 30_000;
const RESIZE_DELAY_MS = 60;
const ACK_DELAY_MS = 16;
const MAX_ATTACHMENT_BYTES = 12 * 1024;
const MAX_HIGHLIGHT_CHARS = 24_000;

const $ = (selector) => shadow.querySelector(selector);
const app = $("#app"),
  feed = $("#feed"),
  scroll = $("#scroll"),
  input = $("textarea");
const send = $("#send"),
  status = $("#status"),
  stage = $("#stage"),
  panel = $("#panel");
const paths = {
  chevron: "M9 5l7 7-7 7",
  check: "M4 12l5 5L20 6",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
  edit: "M4 16 16 4q2-2 4 0t0 4L8 20l-5 1zM14 6l4 4",
  file: "M6 3h8l5 5v13H5V3zM14 3v6h5M9 13h6M9 17h4",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v5l3 2",
  plus: "M12 5v14M5 12h14",
  x: "M6 6l12 12M6 18L18 6",
  history: "M3 4v6h6M3 10a9 9 0 1 1 2 8M12 7v5l3 2",
  split: "M3 4h18v16H3zM12 4v16",
  terminal: "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM7 9l3 3-3 3m6 0h4",
  chat: "M6 18l-3 3V6q0-3 3-3h12q3 0 3 3v9q0 3-3 3ZM8 9h8M8 13h5",
  expand: "M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6",
  collapse: "M4 9h5V4m6 0v5h5m0 6h-5v5m-6 0v-5H4",
  send: "M12 20V4m-7 7 7-7 7 7",
  down: "M12 4v16m-7-7 7 7 7-7",
  stop: "M6 6h12v12H6z",
  clip: "M20 11 11 20a6 6 0 0 1-8-9l9-9a4 4 0 0 1 6 6l-9 9a2 2 0 0 1-3-3l8-8",
  slash: "M6 3h12q3 0 3 3v12q0 3-3 3H6q-3 0-3-3V6q0-3 3-3Zm8 4-4 10",
  code: "M7 6l-6 6 6 6m10 0 6-6-6-6M14 4l-4 16",
  folder: "M2 7q0-2 2-2h5l3 3h8q2 0 2 2v8q0 2-2 2H4q-2 0-2-2ZM2 11h20",
  bug: "M7 11h10v5a5 5 0 0 1-10 0ZM8 11V8a4 4 0 1 1 8 0v3M7 2l2 3m8-3-2 3M7 12 3 9m14 3 4-3M7 15H2m15 0h5M7 18l-4 3m14-3 4 3m-9-6v5",
  copy: "M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2ZM4 16q-1 0-1-2V5q0-2 2-2h9q2 0 2 1",
};
function icon(name, size = 18) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", size);
  svg.setAttribute("height", size);
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML =
    '<path stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" fill="' +
    (name === "stop" ? "currentColor" : "none") +
    '" d="' +
    paths[name] +
    '"/>';
  return svg;
}
function action(button, name, label) {
  button.title = label;
  button.setAttribute("aria-label", label);
  button.replaceChildren(icon(name));
}
for (const el of shadow.querySelectorAll("[data-icon]")) {
  el.prepend(icon(el.dataset.icon));
  if (el.title) el.setAttribute("aria-label", el.title);
}
function node(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}

// One continuous ribbon motif, drawn locally at the appropriate scale.
function mark(size) {
  const svg = icon("plus", size);
  svg.setAttribute("viewBox", "-20 -20 40 40");
  svg.innerHTML = Array.from(
    { length: 12 },
    (_, i) =>
      '<ellipse rx="6" ry="17" stroke="hsl(' +
      (243 + i * 5) +
      ' 95% 81%)" stroke-width="2.2" fill="none" transform="rotate(' +
      i * 15 +
      ')"/>',
  ).join("");
  return svg;
}
$(".mark").append(mark(26));
const waves = [];
for (let i = 0; i < 54; i++) {
  const t = i / 53;
  waves.push(
    '<path d="M 0 72 C 55 ' +
      (76 - 80 * t) +
      " 60 " +
      (136 - 37 * t) +
      " 120 " +
      (59 + 10 * t) +
      " S 181 " +
      (14 + 103 * t) +
      ' 240 52" stroke="url(#spectrum)" stroke-width=".58" fill="none"/>',
  );
}
$(".art").innerHTML =
  '<svg viewBox="0 0 240 126" aria-hidden="true"><defs>' +
  '<linearGradient id="spectrum"><stop stop-color="#7168ff" stop-opacity="0"/><stop offset=".2" stop-color="#9687ff"/>' +
  '<stop offset=".48" stop-color="#c5a5ff"/><stop offset=".78" stop-color="#ffb5a9"/><stop offset="1" stop-color="#ffb49a" stop-opacity="0"/></linearGradient>' +
  '<path id="spark" d="M0 -9 Q1 -1 8 0 Q1 1 0 9 Q-1 1 -8 0 Q-1 -1 0 -9" fill="#ecddff"/></defs>' +
  waves.join("") +
  '<use href="#spark" x="96" y="27"/><use href="#spark" transform="translate(149 99) scale(.6)"/>' +
  '<circle cx="74" cy="38" r="1.2" fill="#aca2ff"/><circle cx="168" cy="16" r="1" fill="#ffceb2"/></svg>';

let toastTimer;
function notify(text) {
  $("#toast").textContent = text;
  $("#toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").hidden = true), TOAST_MS);
}

function copyWithSelection(text) {
  const previous = shadow.activeElement;
  const field = node("textarea");
  field.style.position = "absolute";
  field.value = text;
  app.append(field);
  field.select();
  try {
    return document.execCommand("copy");
  } finally {
    field.remove();
    previous?.focus({ preventScroll: true });
  }
}

function copyButton(text, label) {
  const b = node("button", "copy", label);
  b.prepend(icon("copy", 15));
  b.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      if (!copyWithSelection(text)) return notify("Копирование запрещено браузером");
    }
    notify("Скопировано");
  };
  return b;
}

// Highlight only complete snippets. Streaming text can end mid-token.
function snippet(text, lang, partial) {
  const pre = node("pre", "", text);
  if (partial || !lang || text.length > MAX_HIGHLIGHT_CHARS || !hljs.getLanguage(lang)) return pre;
  function paint(token) {
    if (typeof token === "string") return document.createTextNode(token);
    const el = node("span", "syntax-" + token.kind);
    el.append(...token.children.map(paint));
    return el;
  }
  try {
    const tokens = hljs.highlight(text, { language: lang, ignoreIllegals: true }).emitter.rootNode;
    const painted = paint(tokens);
    if (painted.textContent === text) pre.replaceChildren(painted);
  } catch {
    /* Plain code remains available to copy. */
  }
  return pre;
}

function renderList(token) {
  const list = node(token.ordered ? "ol" : "ul");
  if (token.ordered) list.start = token.start;
  for (const item of token.items) {
    const li = node("li");
    if (item.task) li.append(item.checked ? "☑ " : "☐ ");
    render(item.tokens, li);
    list.append(li);
  }
  return list;
}

function renderTable(token) {
  const wrap = node("div", "grid");
  const table = node("table");
  for (const row of [token.header, ...token.rows]) {
    const tr = node("tr");
    for (const cell of row) {
      const td = node(row === token.header ? "th" : "td");
      render(cell.tokens, td);
      tr.append(td);
    }
    table.append(tr);
  }
  wrap.append(table);
  return wrap;
}

// Model text never enters innerHTML.
function render(tokens, parent, partial = false) {
  for (const t of tokens || []) {
    const inline = {
      paragraph: "p",
      strong: "strong",
      em: "em",
      del: "del",
      blockquote: "blockquote",
      heading: "h" + Math.min(4, t.depth + 1),
    };
    if (Object.hasOwn(inline, t.type)) {
      const el = node(inline[t.type]);
      render(t.tokens, el);
      parent.append(el);
    } else if (t.type === "code") {
      const block = node("section", "snippet"),
        bar = node("div");
      bar.append(
        node("span", "", (t.lang || "Код").split(/\s/)[0].slice(0, 36)),
        copyButton(t.text, "Копировать"),
      );
      block.append(bar, snippet(t.text, t.lang?.split(/\s/)[0], partial));
      parent.append(block);
    } else if (t.type === "codespan") parent.append(node("code", "", t.text));
    else if (t.type === "list") parent.append(renderList(t));
    else if (t.type === "table") parent.append(renderTable(t));
    else if (t.type === "link" && /^https?:\/\//i.test(t.href)) {
      const a = node("a");
      a.href = t.href;
      a.target = "_blank";
      a.rel = "noreferrer noopener";
      a.title = t.href;
      render(t.tokens, a);
      parent.append(a);
    } else if (t.type === "hr" || t.type === "br") parent.append(node(t.type));
    else if (t.tokens) render(t.tokens, parent);
    else if (t.type !== "space") parent.append(document.createTextNode(t.text ?? t.raw));
  }
}
// Keep the last top-level block mutable: a later line can turn it into a table,
// continue a list, or close a fence. Never split Markdown on blank lines inside code.
function markdown(answer, text, final = false) {
  const { body, tail } = answer;
  try {
    if (final && (!text.startsWith(answer.text) || /^ {0,3}\[.+?\]:/m.test(text))) {
      // Pi corrected the stream or a later reference definition affects earlier blocks.
      body.replaceChildren(tail);
      answer.offset = 0;
    }
    const source = text.slice(answer.offset);
    const tokens = marked.lexer(source, { gfm: true, breaks: true });
    let cut = tokens.length;
    if (!final) {
      while (cut && tokens[cut - 1].type === "space") cut--;
      cut = Math.max(0, cut - 1);
    }
    if (cut) {
      const blocks = tokens.slice(0, cut);
      const frozen = document.createDocumentFragment();
      render(blocks, frozen);
      tail.before(frozen);
      answer.offset += blocks.reduce((size, token) => size + token.raw.length, 0);
    }
    if (final) tail.remove();
    else {
      const fragment = document.createDocumentFragment();
      render(tokens.slice(cut), fragment, true);
      tail.replaceChildren(fragment);
    }
  } catch {
    tail.replaceChildren(node("pre", "", text.slice(answer.offset)));
  }
}

const tools = new Map();
const toolNames = { read: "Чтение", write: "Запись", edit: "Правка", bash: "Bash" };
function toolCard(item) {
  const complete = item.role === "toolResult";
  let detail = tools.get(item.id);
  if (!detail) {
    detail = node("details", "tool");
    const header = node("summary");
    const subject = node("code", "", item.subject);
    subject.title = item.subject || "";
    const symbol = { bash: "terminal", edit: "edit", write: "file", read: "file" }[item.name];
    header.append(
      icon(symbol || "code", 16),
      node("strong", "", toolNames[item.name] || item.name),
      subject,
      node("span", "outcome"),
      icon("chevron", 14),
    );
    detail.append(header);
    if (item.args) {
      const params = node("details", "params");
      const label = node("summary", "", "Аргументы");
      label.prepend(icon("chevron", 13));
      params.append(label, node("pre", "arguments", item.args));
      detail.append(params);
    }
    feed.append(detail);
  }
  const outcome = detail.querySelector(".outcome");
  if (!complete) {
    tools.set(item.id, detail);
    outcome.textContent = "В работе…";
    return;
  }
  tools.delete(item.id);
  detail.classList.add(item.failed ? "fail" : "done");
  outcome.textContent = item.failed ? "Ошибка" : "Готово";
  outcome.prepend(icon(item.failed ? "x" : "check", 14));
  const result = node("pre", "result");
  if (item.name === "edit" && !item.failed) {
    const lines = item.text.split("\n");
    // Oppi includes a prose heading before its numbered diff.
    if (lines.length > 1 && /^Edited .+ Changed lines \(- old, \+ new\):$/.test(lines[0])) {
      result.title = lines.shift();
    }
    for (const line of lines.slice(0, 18)) {
      result.append(
        node("span", line.startsWith("+") ? "added" : line.startsWith("-") ? "removed" : "", line + "\n"),
      );
    }
    if (lines.length > 18) result.append("… Продолжение в терминале");
  } else result.textContent = item.text || "Без вывода";
  detail.querySelector("summary").after(result);
}

let reasoning;
function reason(text) {
  thinking.remove();
  if (!reasoning) {
    const block = node("details", "reasoning");
    const summary = node("summary");
    const label = node("span", "", "Думаю…");
    const elapsed = node("span", "elapsed");
    summary.append(icon("clock", 16), label, elapsed, icon("chevron", 14));
    const body = node("pre");
    const content = document.createTextNode("");
    body.append(content);
    block.append(summary, body);
    feed.append(block);
    const start = performance.now();
    const update = (done = false) => {
      const seconds = Math.floor((performance.now() - start) / 1000);
      if (done) {
        label.textContent = "Рассуждение";
        block.classList.add("complete");
      }
      elapsed.textContent = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
    };
    update();
    reasoning = { content, body, update, timer: setInterval(update, 1000) };
  }
  const { body, content } = reasoning;
  const bottom = body.scrollHeight - body.scrollTop - body.clientHeight < 36;
  content.appendData(text);
  if (bottom) body.scrollTop = body.scrollHeight;
}
function finishReasoning() {
  if (!reasoning) return;
  clearInterval(reasoning.timer);
  reasoning.update(true);
  reasoning = null;
}
function endTurn() {
  finishReasoning();
  thinking.remove();
  for (const detail of tools.values()) detail.querySelector(".outcome").textContent = "Прервано";
  tools.clear();
  cancelAnimationFrame(paint);
  paint = 0;
  busy = false;
}

let launching = false,
  comm,
  destroyed = false,
  active = false,
  ready = false,
  busy = false,
  pending = null,
  requestId = 0,
  following = true;
let stream = null,
  attachment = null,
  session = "",
  usage = null,
  transport = "",
  rtt = "",
  history = [],
  timer;
const thinking = node("div", "", "Думаю…");
thinking.id = "thinking";
thinking.prepend(mark(19));
function follow(force = false) {
  if (force) following = true;
  if (following) scroll.scrollTop = scroll.scrollHeight;
  $("#down").hidden = following;
}
scroll.onscroll = () => {
  following = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 50;
  $("#down").hidden = following;
};
$("#down").onclick = () => follow(true);
function showFeed() {
  $("#welcome").hidden = true;
  feed.hidden = false;
}
function setStatus(text, phase) {
  status.textContent = text;
  status.dataset.phase = phase;
}
function refresh() {
  const running = busy || !!pending;
  const name = running ? "stop" : "send";
  if (send.dataset.icon !== name) {
    action(send, name, running ? "Остановить ответ (Esc)" : "Отправить");
    send.dataset.icon = name;
    send.classList.toggle("stop", running);
  }
  send.disabled = running ? !busy : !ready || (!input.value.trim() && !attachment);
  input.readOnly = !!pending || (launching && !!session);
  $("#attach").disabled = input.readOnly;
  $("#file button").disabled = input.readOnly;
  const switchingDisabled = running || launching || !comm;
  $("#new").disabled = switchingDisabled;
  $("#commands").disabled = running || !ready;
  $("#history").disabled = switchingDisabled;
  if (busy) setStatus("Генерация", "busy");
  else if (pending) setStatus("Отправка…", "loading");
  else if (ready) setStatus("На связи", "ready");
}
function context(tokens) {
  usage = Number.isFinite(tokens) ? tokens : null;
  $("#context span").style.setProperty("--used", Math.min(100, ((usage || 0) * 100) / contextSize) + "%");
  $("#context b").textContent =
    (usage === null ? "" : usage.toLocaleString("ru-RU") + " / ") + contextSize / 1024 + "K";
}
function answer() {
  const el = node("article", "answer"),
    title = node("div", "byline", "Muse Glimmer");
  title.prepend(mark(19));
  const body = node("div", "text");
  el.append(title, body);
  feed.append(el);
  const tail = node("div", "tail");
  body.append(tail);
  return { el, body, tail, offset: 0, text: "" };
}
function row(item) {
  showFeed();
  if (item.role === "user") {
    const bubble = node("div", "user");
    const file = /(?:^|\n\n)Файл ([^\r\n]+):\n/.exec(item.text);
    if (file) {
      const details = node("details");
      details.append(
        node("summary", "", file[1]),
        node("pre", "", item.text.slice(file.index + file[0].length)),
      );
      bubble.append(item.text.slice(0, file.index), details);
    } else bubble.textContent = item.text;
    bubble.prompt = item.text;
    feed.append(bubble);
  } else if (item.role === "assistant") {
    const a = stream || answer();
    stream = null;
    markdown(a, item.text.replace(/\r\n?/g, "\n"), true);
    if (item.error) a.el.append(node("div", "notice fail", item.error));
    if (item.aborted) a.el.append(node("div", "notice", "Ответ остановлен"));
    if (item.text) a.el.append(copyButton(item.text, "Копировать"));
  } else if (item.role === "toolResult") {
    toolCard(item);
  } else feed.append(node("div", "notice", item.text));
}
function wait(label) {
  showFeed();
  thinking.lastChild.textContent = label;
  feed.append(thinking);
}
function loadSession(event) {
  if (session && session !== event.session) {
    drafts.set(session, { text: input.value, file: attachment });
    const saved = drafts.get(event.session);
    edit(saved?.text || "");
    attach(saved?.file);
  }
  clearTimeout(timer);
  launching = false;
  ready = true;
  session = event.session;
  feed.replaceChildren();
  endTurn();
  acknowledge();
  stream = null;
  feed.hidden = true;
  $("#welcome").hidden = false;
  event.rows.forEach(row);
  context(event.usage);
  follow(true);
}

let paint = 0;
function appendDelta(text) {
  thinking.remove();
  if (!stream) stream = answer();
  stream.text += text.replace(/\r\n?/g, "\n");
  if (paint) return;
  paint = requestAnimationFrame(() => {
    paint = 0;
    if (stream) markdown(stream, stream.text);
    follow();
  });
}

function chat(e) {
  switch (e.kind) {
    case "ready":
      loadSession(e);
      break;
    case "busy":
      if (pending && e.id === pending.id) acknowledge();
      busy = true;
      hidePanel();
      wait("Думаю…");
      break;
    case "tool":
      finishReasoning();
      thinking.remove();
      toolCard(e);
      break;
    case "thinking_delta":
      reason(e.text);
      break;
    case "thinking_end":
      finishReasoning();
      break;
    case "delta":
      finishReasoning();
      appendDelta(e.text);
      return;
    case "message":
      finishReasoning();
      thinking.remove();
      row(e.row);
      if (e.row.role === "user") {
        if (pending?.prompt === e.row.text) acknowledge();
        busy = true;
        wait("Думаю…");
        follow(true);
      } else if (e.row.role === "toolResult") wait("Думаю…");
      break;
    case "idle":
      endTurn();
      if (stream) row({ role: "assistant", text: stream.text, aborted: e.aborted });
      if (e.aborted && !feed.lastElementChild?.querySelector(".notice"))
        feed.append(node("div", "notice", "Ответ остановлен"));
      context(e.usage);
      break;
    case "missing":
      clearTimeout(timer);
      launching = false;
      ready = true;
      notify("Не удалось открыть этот чат");
      break;
    case "rejected":
      if (!pending || e.id !== pending.id) return;
      recover();
      notify("Подождите, пока Pi закончит ответ");
      break;
    case "exit":
      recover();
      clearTimeout(timer);
      launching = ready = false;
      endTurn();
      setStatus("Pi завершён · откройте новый чат", "error");
      break;
  }
  refresh();
  follow();
}

const term = new Terminal({
  cursorBlink: !matchMedia("(prefers-reduced-motion: reduce)").matches,
  fontSize: 14,
  lineHeight: 1.28,
  fontFamily: '"Liberation Mono", monospace',
  theme: {
    background: "#0d1117",
    foreground: "#e8e8ed",
    red: "#f49a99",
    green: "#84d7b4",
    yellow: "#f6ca83",
    cyan: "#85cbd9",
    magenta: "#c5afff",
    blue: "#89baff",
    cursor: "#bdb1ff",
    selectionBackground: "#57516f",
  },
});
const fit = new FitAddon();
term.loadAddon(fit);
term.open(stage);
// xterm consumes Alt combinations before they reach the widget.
term.attachCustomKeyEventHandler((e) => {
  if (e.altKey && e.code === "KeyI") {
    e.preventDefault();
    e.stopPropagation();
    if (e.type === "keydown") terminal(false);
    return false;
  }
  return true;
});
let resizeTimer,
  ackTimer,
  seq = 0;
const dims = () => ({ cols: term.cols, rows: term.rows });
function resize() {
  if (destroyed) return;
  if (app.classList.contains("split") && !$("#split").offsetWidth) return terminal(false);
  fit.fit();
  app.style.setProperty("--offset", $("footer").offsetHeight + 5 + "px");
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => comm?.send({ t: "r", ...dims() }), RESIZE_DELAY_MS);
  follow();
}
const observer = new ResizeObserver(resize);
observer.observe(stage);
observer.observe($("footer"));
function terminal(on, split = false) {
  active = on;
  app.classList.toggle("split", split);
  $("#split").setAttribute("aria-pressed", String(split));
  stage.inert = !on && !split;
  $("main").inert = on;
  app.classList.toggle("console", on);
  action($("#terminal"), on ? "chat" : "terminal", on ? "Вернуться в чат" : "Терминал Pi");
  $("#terminal").setAttribute("aria-pressed", String(on));
  resize();
  if (on) term.focus();
  else input.focus();
}
$("#split").onclick = () => terminal(false, !app.classList.contains("split"));
$("#terminal").onclick = () => terminal(!active);
$("#expand").onclick = () => {
  const large = host.classList.toggle("expanded");
  (large ? document.body : anchor).append(host);
  $("#expand").setAttribute("aria-pressed", String(large));
  action($("#expand"), large ? "collapse" : "expand", large ? "Свернуть" : "На весь экран");
  terminal(active, app.classList.contains("split"));
};
term.onData((d) => {
  if (comm) comm.send({ t: "i", d });
});
function frameBytes(buffer, fallback) {
  if (!buffer) return Uint8Array.from(atob(fallback || ""), (ch) => ch.charCodeAt(0));
  if (ArrayBuffer.isView(buffer)) return new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
  return new Uint8Array(buffer);
}

function output(msg, d) {
  const bytes = frameBytes(msg.buffers?.[0], d.b);
  // Acknowledge only after xterm has consumed the bytes.
  term.write(bytes, () => {
    seq = Math.max(seq, d.s);
    if (ackTimer) return;
    ackTimer = setTimeout(() => {
      ackTimer = null;
      comm?.send({ t: "a", s: seq });
    }, ACK_DELAY_MS);
  });
}

let panelButton;
function hidePanel() {
  panel.hidden = true;
  panelButton?.setAttribute("aria-expanded", "false");
  panelButton = null;
}
function showPanel(button, title) {
  const open = button !== panelButton;
  hidePanel();
  if (!open) return false;
  panelButton = button;
  button.setAttribute("aria-expanded", "true");
  panel.hidden = false;
  panel.classList.toggle("low", button !== $("#history"));
  $(".search-row").hidden = button !== $("#history");
  $(".panel-top strong").textContent = title;
  $("#items").replaceChildren();
  return true;
}
$(".panel-top button").onclick = () => {
  panelButton?.focus();
  hidePanel();
};
function outside(e) {
  if (!panel.hidden && !e.composedPath().includes(panel) && !e.composedPath().includes(panelButton))
    hidePanel();
}
document.addEventListener("pointerdown", outside, true);
const sessionTime = new Intl.DateTimeFormat("ru", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
});
function listChats() {
  const target = $("#items"),
    query = $("#search").value.trim().toLowerCase();
  target.replaceChildren();
  for (const item of history.filter((i) => (i.title + " " + i.id).toLowerCase().includes(query))) {
    const b = node("button", "session");
    const current = item.id === session;
    const meta = node("small", "", sessionTime.format(item.time));
    if (current) meta.prepend(node("strong", "", "Текущий"));
    b.append(icon(current ? "check" : "chat", 16), node("span", "", item.title || "Без названия"), meta);
    b.title = item.title;
    b.setAttribute("aria-pressed", String(current));
    b.onclick = () => restart(item.key);
    target.append(b);
  }
  if (!target.children.length)
    target.append(node("p", "", query ? "Ничего не найдено" : "Здесь появятся ваши диалоги"));
}
$("#history").onclick = () => {
  if (!comm || !showPanel($("#history"), "История чатов")) return;
  $("#search").value = "";
  $("#search").focus();
  $("#items").append(node("p", "", "Загружаю историю…"));
  comm.send({ t: "history" });
};
$("#search").oninput = listChats;
panel.onkeydown = (event) => {
  if (panelButton !== $("#history")) return;
  const items = [...panel.querySelectorAll(".session")];
  const index = items.indexOf(shadow.activeElement);
  if (event.key === "Enter" && index < 0 && shadow.activeElement === $("#search")) items[0]?.click();
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const next = index + (event.key === "ArrowDown" ? 1 : -1);
    (items[next] || $("#search")).focus();
  }
};
$("#context").onclick = () => {
  if (!showPanel($("#context"), "Сеанс Pi")) return;
  for (const text of [
    "Muse Glimmer 1.5 · 30B INT4",
    "Контекст: " +
      (usage == null ? "" : usage.toLocaleString("ru-RU") + " / ") +
      contextSize.toLocaleString("ru-RU") +
      " токенов",
    "Oppi · bash, read, edit, write",
    "Связь: " + (transport || "подключение") + (rtt ? " · " + rtt : ""),
  ]) {
    $("#items").append(node("p", "", text));
  }
};
$("#commands").onclick = () => {
  if (!showPanel($("#commands"), "Команды в терминале")) return;
  const commands = [
    ["/session", "Сведения о сессии"],
    ["/tree", "Дерево диалога"],
    ["/hotkeys", "Сочетания клавиш"],
  ];
  for (const [cmd, label] of commands) {
    const b = node("button", "", cmd);
    b.append(node("small", "", label));
    b.onclick = () => command(cmd);
    $("#items").append(b);
  }
  $("#items button").focus();
};
function command(text) {
  if (!ready || busy || pending) return;
  hidePanel();
  terminal(true);
  comm.send({ t: "submit", d: text });
}
function starting() {
  ready = busy = false;
  launching = true;
  refresh();
  setStatus("Запускаю Pi…", "loading");
  clearTimeout(timer);
  timer = setTimeout(() => {
    if (ready) return;
    launching = false;
    refresh();
    setStatus("Проверьте запуск в терминале", "error");
  }, STARTUP_TIMEOUT_MS);
}
const drafts = new Map();
function restart(key) {
  if (!comm || busy || pending || launching) return;
  hidePanel();
  if (!ready || !key || history.find((item) => item.key === key)?.id !== session) {
    historyIndex = -1;
    starting();
    term.reset();
    comm.send({ t: key ? "open_session" : "new_session", key, ...dims() });
  }
  terminal(false);
}
$("#new").onclick = () => restart(null);
function attach(file) {
  attachment = file;
  $("#file").hidden = !file;
  $("#file span").textContent = file?.name || "";
  refresh();
}
$("#attach").onclick = () => $("#upload").click();
$("#file button").onclick = () => attach(null);
$("#upload").onchange = async (e) => {
  const selectedIn = session;
  const file = e.target.files[0];
  if (!file) return;
  e.target.value = "";
  if (file.size > MAX_ATTACHMENT_BYTES) return notify("Размер файла превышает 12 КиБ");
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
    if (!text.trim() || text.includes("\0")) throw Error();
    if (pending || launching || selectedIn !== session) return;
    attach({ name: file.name, text });
    input.focus();
  } catch {
    notify("Нужен непустой текстовый файл UTF-8");
  }
};

let historyIndex = -1,
  draft = "";
function acknowledge() {
  if (!pending) return;
  clearTimeout(pending.timer);
  pending = null;
}
function recover() {
  if (!pending) return;
  const { text, file } = pending;
  acknowledge();
  if (!input.value && !attachment) {
    edit(text);
    attach(file);
  }
}
function edit(text) {
  if (input.value !== text) input.value = text;
  input.style.height = "auto";
  input.style.height = input.scrollHeight + "px";
  refresh();
}
input.oninput = () => {
  historyIndex = -1;
  edit(input.value);
};
for (const button of shadow.querySelectorAll("[data-prompt]")) {
  button.onclick = () => {
    if (input.readOnly) return;
    edit(input.value + button.dataset.prompt.replace("\\n", "\n"));
    input.focus();
  };
}
function interrupt() {
  if (busy) comm?.send({ t: "abort" });
}
function submit() {
  if (!comm || !ready || busy || pending || send.disabled) return;
  const content = input.value;

  let text = content;
  if (attachment) text += (text ? "\n\n" : "") + "Файл " + attachment.name + ":\n" + attachment.text;
  if (/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(text)) return notify("Уберите управляющие символы");

  if (content.startsWith("/") && !content.includes("\n")) {
    if (attachment) return notify("Уберите вложение перед отправкой команды");
    command(content);
    edit("");
    return;
  }
  const id = ++requestId;
  pending = {
    id,
    prompt: text,
    text: content,
    file: attachment,
    timer: setTimeout(() => {
      if (pending?.id !== id) return;
      recover();
      refresh();
      notify("Нет подтверждения. Проверьте терминал Pi");
    }, PROMPT_TIMEOUT_MS),
  };
  historyIndex = -1;
  edit("");
  attach(null);
  follow(true);
  input.focus();
  try {
    comm.send({ t: "prompt", d: text, id });
  } catch {
    disconnected();
  }
}
send.onclick = () => (busy ? interrupt() : submit());
input.onkeydown = (e) => {
  if (e.isComposing || input.readOnly) return;
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    submit();
    return;
  }
  if (input.selectionStart !== input.selectionEnd) return;
  if (e.ctrlKey && e.key === "c") return interrupt();
  if (e.shiftKey || e.ctrlKey || e.metaKey || e.altKey) return;

  const previous = e.key === "ArrowUp" && !input.value.slice(0, input.selectionStart).includes("\n");
  const next = e.key === "ArrowDown" && !input.value.slice(input.selectionEnd).includes("\n");
  if (!previous && !next) return;
  const prompts = Array.from(feed.querySelectorAll(".user")).reverse();
  if (previous && historyIndex + 1 >= prompts.length) return;
  if (next && historyIndex < 0) return;
  e.preventDefault();
  if (historyIndex === -1) draft = input.value;
  historyIndex += previous ? 1 : -1;
  edit(historyIndex === -1 ? draft : prompts[historyIndex].prompt);
};
for (const name of ["keydown", "keyup", "keypress"]) {
  app.addEventListener(name, (e) => {
    e.stopPropagation();
    if (name !== "keydown") return;
    if (e.altKey && e.code === "KeyI") {
      e.preventDefault();
      terminal(false);
    }
    if (e.key === "Escape") {
      if (!panel.hidden) {
        panelButton?.focus();
        hidePanel();
      } else if (stage.contains(shadow.activeElement)) return;
      else if (!active && busy) interrupt();
      else if (!active && host.classList.contains("expanded")) $("#expand").click();
    }
  });
}
let unwatch;
function disconnected() {
  if (destroyed) return;
  unwatch?.();
  unwatch = null;
  $("#reconnect").hidden = false;
  transport = rtt = "";
  recover();
  launching = ready = false;
  endTurn();
  comm = null;
  hidePanel();
  clearTimeout(timer);
  setStatus("Нет связи с ядром Jupyter", "error");
  refresh();
}
function receiveFrame(msg) {
  if (destroyed || !comm) return;
  const d = msg.content?.data || {};
  switch (d.t) {
    case "o":
      output(msg, d);
      break;
    case "chat":
      chat(d);
      break;
    case "history":
      history = d.items;
      if (panelButton === $("#history")) listChats();
      break;
    case "bin_probe": {
      const ok = msg.buffers?.[0]?.byteLength === 4;
      transport = ok ? "Binary Comm" : "Base64";
      comm.send({ t: "bin_ok", ok });
      comm.send({ t: "ping", ts: performance.now() });
      break;
    }
    case "pong": {
      const ms = Math.round(performance.now() - d.ts);
      rtt = ms + " мс";
      comm.send({ t: "rtt", ms });
      break;
    }
  }
}

function connect() {
  const { kernel, via } = findLiveKernel(anchor);
  if (!kernel || kernel.connectionStatus === "disconnected" || kernel.status === "dead") {
    disconnected();
    return;
  }
  starting();
  $("#reconnect").hidden = true;
  unwatch = watchConnection(kernel, disconnected);
  const channel = kernel.createComm(targetName);
  comm = channel;
  channel.onClose = () => {
    if (comm === channel) disconnected();
  };
  channel.onMsg = (msg) => {
    if (comm === channel) receiveFrame(msg);
  };
  comm.open({ uid, ...dims(), info: { via, kernel_name: kernel.name || "" } });
}
function cleanup() {
  if (destroyed) return;
  destroyed = true;
  unwatch?.();
  endTurn();
  acknowledge();
  observer.disconnect();
  removal.disconnect();
  document.removeEventListener("pointerdown", outside, true);
  for (const t of [timer, resizeTimer, toastTimer, ackTimer]) clearTimeout(t);
  comm?.close?.();
  term.dispose();
  host.remove();
  if (window.__KT_V3_CLEANUP__ === cleanup) delete window.__KT_V3_CLEANUP__;
}
const removal = new MutationObserver(() => {
  if (!anchor.isConnected) cleanup();
});
// Observe just the output's ancestry, never unrelated notebook subtrees.
for (let el = anchor.parentNode; el; el = el.parentNode) removal.observe(el, { childList: true });
window.__KT_V3_CLEANUP__?.();
window.__KT_V3_CLEANUP__ = cleanup;
context(null);
resize();
$("#reconnect").onclick = () => {
  try {
    connect();
  } catch {
    disconnected();
  }
};
$("#reconnect").onclick();
