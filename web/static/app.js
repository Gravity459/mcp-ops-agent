// MCP Ops Agent chat page: streams one agent turn over SSE (via fetch, since
// EventSource cannot POST) and shows tool steps, tokens and approval cards.
"use strict";

const $ = (sel) => document.querySelector(sel);
const log = $("#log");
const form = $("#composer");
const input = $("#input");
const sendBtn = $("#send");
const emptyState = $("#empty");

const TOOL_LABELS = {
  list_apps: "Listing apps",
  get_metrics: "Reading metrics",
  get_logs: "Reading logs",
  detect_anomalies: "Checking for anomalies",
  restart_app: "Restarting",
  clear_cache: "Clearing cache",
};
const ACTIONS = new Set(["restart_app", "clear_cache"]);
const ICONS = {
  wait: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M10 9v6M14 9v6"/></svg>',
  spin: '<svg class="spin" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
  ok: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  fail: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
  alert: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 8v5M12 16.5v.5M10.3 3.9 2.6 17.5A2 2 0 0 0 4.3 20.5h15.4a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/></svg>',
};

let threadId = newId();
let busy = false;
let controller = null;
let pendingCard = null; // approval card waiting for a decision

function newId() {
  return crypto.randomUUID ? crypto.randomUUID()
    : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
}

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Small, safe formatting: escape first, then **bold**, `code` and report labels.
function format(text) {
  return escapeHtml(text.trim())
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/^(Root cause|Evidence|Fix|Action taken|Result):/gm, "<strong>$1:</strong>");
}

function argText(args) {
  return Object.entries(args || {}).map(([k, v]) => `${k}=${v}`).join(", ");
}

// ---- scrolling: follow the stream only if the user is already near the bottom
function nearBottom() {
  return log.scrollHeight - log.scrollTop - log.clientHeight < 120;
}
function follow(wasNear) {
  if (wasNear) log.scrollTop = log.scrollHeight;
}
function add(parent, el) {
  const near = nearBottom();
  parent.appendChild(el);
  follow(near);
  return el;
}

// ---- smooth typing: tokens arrive in bursts, reveal them at a steady pace
class TextBlock {
  constructor(parent) {
    this.el = add(parent, Object.assign(document.createElement("div"), { className: "text streaming" }));
    this.full = "";
    this.shown = 0;
    this.closed = false;
    this.onDrained = null;
  }
  push(text) {
    this.full += text;
    TextBlock.tick();
  }
  close(cb) {
    this.closed = true;
    this.onDrained = cb || null;
    TextBlock.tick();
  }
  step() {
    const pending = this.full.length - this.shown;
    if (pending > 0) {
      const n = Math.max(2, Math.ceil(pending / 10));
      const near = nearBottom();
      this.shown += n;
      this.el.textContent = this.full.slice(0, this.shown);
      follow(near);
      return true;
    }
    if (this.closed && this.el.classList.contains("streaming")) {
      this.el.classList.remove("streaming");
      this.el.innerHTML = format(this.full);
      if (this.onDrained) this.onDrained();
    }
    return false;
  }
  static tick() {
    if (TextBlock.raf) return;
    const loop = () => {
      let more = false;
      for (const b of TextBlock.active) more = b.step() || more;
      TextBlock.active = TextBlock.active.filter((b) => b.el.classList.contains("streaming"));
      TextBlock.raf = more || TextBlock.active.some((b) => b.closed) ? requestAnimationFrame(loop) : null;
    };
    TextBlock.raf = requestAnimationFrame(loop);
  }
}
TextBlock.active = [];
TextBlock.raf = null;

// ---- one assistant turn (may span several streams when approvals happen)
class Turn {
  constructor() {
    this.el = add(log, Object.assign(document.createElement("div"), { className: "msg bot" }));
    this.blocks = new Map(); // model message id -> TextBlock
    this.tools = new Map();  // tool call id -> element
    this.thinking = null;
  }
  think(on) {
    if (on && !this.thinking) {
      this.thinking = add(this.el, Object.assign(document.createElement("div"), {
        className: "thinking", innerHTML: "<i></i><i></i><i></i>",
      }));
      this.thinking.setAttribute("aria-label", "Thinking");
    } else if (!on && this.thinking) {
      this.thinking.remove();
      this.thinking = null;
    }
  }
  token({ id, text }) {
    this.think(false);
    let block = this.blocks.get(id);
    if (!block) {
      this.closeText();
      block = new TextBlock(this.el);
      TextBlock.active.push(block);
      this.blocks.set(id, block);
    }
    block.push(text);
  }
  closeText(cb) {
    const open = [...this.blocks.values()].filter((b) => !b.closed);
    if (!open.length) return cb && cb();
    open.forEach((b, i) => b.close(i === open.length - 1 ? cb : null));
  }
  tool({ id, name, args }) {
    this.think(false);
    this.closeText();
    const el = document.createElement("div");
    el.className = "tool";
    const a = argText(args);
    const waiting = ACTIONS.has(name); // actions only run after the user approves
    if (waiting) el.classList.add("waiting");
    el.innerHTML = `${waiting ? ICONS.wait : ICONS.spin}` +
      `<span class="label">${waiting ? "Waiting for approval" : escapeHtml(TOOL_LABELS[name] || name)}</span>` +
      `<span class="args"><code>${escapeHtml(name)}</code>${a ? " " + escapeHtml(a) : ""}</span>`;
    el.dataset.name = name;
    this.tools.set(id, add(this.el, el));
  }
  decided(approve) {
    for (const el of this.el.querySelectorAll(".tool.waiting")) {
      el.classList.remove("waiting");
      el.querySelector(".label").textContent = approve ? (TOOL_LABELS[el.dataset.name] || el.dataset.name) : "Skipped";
      el.querySelector("svg").outerHTML = approve ? ICONS.spin : ICONS.fail;
      if (!approve) el.classList.add("fail");
    }
  }
  toolResult({ id, ok }) {
    const el = this.tools.get(id);
    if (el && !el.classList.contains("fail")) {
      el.classList.add(ok ? "ok" : "fail");
      el.querySelector("svg").outerHTML = ok ? ICONS.ok : ICONS.fail;
    }
    this.think(true);
  }
  approval({ requests }) {
    this.think(false);
    this.closeText(() => {
      const card = document.getElementById("t-approval").content.firstElementChild.cloneNode(true);
      card.querySelector(".approval-what").innerHTML = requests.map(describeAction).join("<br>");
      card.querySelectorAll("button").forEach((btn) => {
        btn.addEventListener("click", () => decide(this, card, btn.dataset.decision));
      });
      pendingCard = card;
      add(this.el, card);
      updateSend();
      if (!busy) card.querySelector(".primary").focus({ preventScroll: true });
    });
  }
  error({ message }) {
    this.think(false);
    this.closeText();
    const el = document.createElement("div");
    el.className = "error";
    el.setAttribute("role", "alert");
    el.innerHTML = ICONS.alert + `<span>${escapeHtml(message)}</span>`;
    add(this.el, el);
  }
}

function describeAction({ name, args }) {
  const app = `<code>${escapeHtml(String((args || {}).app ?? "?"))}</code>`;
  if (name === "restart_app") return `Restart the ${app} app.`;
  if (name === "clear_cache") return `Clear the PHP cache of ${app}.`;
  return `Run <code>${escapeHtml(name)}</code> (${escapeHtml(argText(args))}).`;
}

function decide(turn, card, decision) {
  if (busy) return;
  pendingCard = null;
  const approve = decision === "approve";
  card.querySelectorAll("button").forEach((b) => (b.disabled = true));
  card.classList.add("decided", approve ? "approved" : "rejected");
  card.querySelector(".approval-head span").textContent = approve ? "Approved by you" : "Rejected by you";
  card.querySelector(".approval-actions").remove();
  if (!approve) card.insertAdjacentHTML("beforeend", '<p class="verdict">Nothing was changed.</p>');
  turn.decided(approve);
  run("/api/resume", { thread_id: threadId, decision }, turn);
}

// ---- streaming
async function run(url, body, turn) {
  setBusy(true);
  turn.think(true);
  controller = new AbortController();
  let ended = false;
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!res.ok) {
      let msg = "Request failed. Please try again.";
      try { const j = await res.json(); if (typeof j.detail === "string") msg = j.detail; } catch (_) {}
      turn.error({ message: msg });
      return;
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buf.indexOf("\n\n")) >= 0) {
        const raw = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        const ev = parse(raw);
        if (!ev) continue;
        if (ev.event === "done") ended = true;
        handle(turn, ev);
      }
    }
    if (!ended) turn.error({ message: "The connection closed early. Please try again." });
  } catch (e) {
    if (e.name !== "AbortError") turn.error({ message: "Could not reach the server. Is it running?" });
  } finally {
    turn.think(false);
    turn.closeText();
    controller = null;
    setBusy(false);
  }
}

function parse(raw) {
  let event = "message", data = "";
  for (const line of raw.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data += line.slice(5).trim();
  }
  try { return { event, data: data ? JSON.parse(data) : {} }; } catch (_) { return null; }
}

function handle(turn, { event, data }) {
  if (event === "token") turn.token(data);
  else if (event === "tool") turn.tool(data);
  else if (event === "tool_result") turn.toolResult(data);
  else if (event === "approval") turn.approval(data);
  else if (event === "error") turn.error(data);
}

// ---- composer
function setBusy(on) {
  busy = on;
  log.setAttribute("aria-busy", String(on));
  updateSend();
  if (on) return;
  if (pendingCard) pendingCard.querySelector(".primary").focus({ preventScroll: true });
  else input.focus({ preventScroll: true });
}
function updateSend() {
  const locked = busy || !!pendingCard; // one thing at a time: answer the approval first
  input.disabled = locked;
  input.placeholder = pendingCard ? "Approve or reject the action above first" : "Describe the problem...";
  sendBtn.disabled = locked || !input.value.trim();
}
function autosize() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 200) + "px";
}

function send(text) {
  text = text.trim();
  if (!text || busy) return;
  if (emptyState.isConnected) emptyState.remove();
  const user = document.createElement("div");
  user.className = "msg user";
  user.innerHTML = `<div class="bubble">${escapeHtml(text)}</div>`;
  add(log, user);
  log.scrollTop = log.scrollHeight;
  input.value = "";
  autosize();
  run("/api/chat", { thread_id: threadId, message: text }, new Turn());
}

form.addEventListener("submit", (e) => { e.preventDefault(); send(input.value); });
input.addEventListener("input", () => { autosize(); updateSend(); });
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(input.value); }
});
document.querySelectorAll(".suggestion").forEach((b) => b.addEventListener("click", () => send(b.textContent)));

$("#new-chat").addEventListener("click", () => {
  if (controller) controller.abort();
  TextBlock.active = [];
  pendingCard = null;
  threadId = newId();
  log.replaceChildren(emptyState);
  input.value = "";
  autosize();
  setBusy(false);
});

input.focus();
