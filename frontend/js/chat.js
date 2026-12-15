import { api, streamAsk, $, el, toast, icon, initials, formatDate, confirmBox } from "./api.js";
import { renderAnswer, stripCitations } from "./md.js";

const state = { config: {}, user: null, convId: null, title: "New chat", messages: [], active: -1, busy: false, conversations: [] };
const nodes = {};
for (const id of ["app", "rail", "scrim", "thread", "title", "answeredFrom", "form", "q", "send", "sourcesPanel", "history", "historyList", "guestCard", "who", "whoAvatar", "whoName", "whoRole", "disclaimer", "status", "deleteChat", "settings"]) {
  nodes[id] = document.getElementById(id);
}

// hidden: plain answers. collapsed: plain answers plus a "Show sources" link. visible: [n] chips and a side panel. Admins always see them.
const citeMode = () => (state.user?.role === "admin" ? "visible" : state.config.citations || "collapsed");
const showCites = () => citeMode() === "visible";

// ---------- start ----------

async function init() {
  nodes.send.innerHTML = icon("send");
  $("#newChat").innerHTML = `${icon("plus", "icon")} New chat`;
  $("#menu").innerHTML = icon("menu");
  $("#newChatMobile").innerHTML = icon("plus");
  $("#deleteChat").innerHTML = icon("trash");
  $("#openSettings").innerHTML = icon("settings");

  const [config, me] = await Promise.all([api.get("/api/config").catch(() => ({})), api.get("/api/auth/me").catch(() => ({ user: null }))]);
  state.config = config;
  state.user = me.user;
  document.title = config.app_name || "Bowen AI";
  nodes.disclaimer.textContent = config.disclaimer || "";
  if (config.max_question_chars) nodes.q.maxLength = config.max_question_chars;

  paintRail();
  if (state.user) await loadHistory();
  const wanted = new URLSearchParams(location.search).get("c");
  if (wanted && state.user) await openConversation(wanted);
  else await showEmpty();
  wireEvents();
}

function wireEvents() {
  nodes.form.addEventListener("submit", (e) => { e.preventDefault(); const q = nodes.q.value; if (q.trim()) { nodes.q.value = ""; autosize(); send(q); } });
  nodes.q.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); nodes.form.requestSubmit(); }
  });
  nodes.q.addEventListener("input", autosize);
  for (const id of ["newChat", "newChatMobile"]) $("#" + id).addEventListener("click", () => { closeRail(); newChat(); });
  $("#menu").addEventListener("click", openRail);
  nodes.scrim.addEventListener("click", closeRail);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeRail(); });
  nodes.thread.addEventListener("click", onThreadClick);
  nodes.sourcesPanel.addEventListener("click", () => {});
  nodes.deleteChat.addEventListener("click", removeConversation);
  $("#openSettings").addEventListener("click", openSettings);
  $("#closeSettings").addEventListener("click", () => nodes.settings.close());
  $("#profileForm").addEventListener("submit", saveProfile);
  $("#signOut").addEventListener("click", async () => { await api.post("/api/auth/logout").catch(() => {}); location.href = "/"; });
  $("#deleteAccount").addEventListener("click", deleteAccount);
  window.addEventListener("popstate", () => { const c = new URLSearchParams(location.search).get("c"); c && state.user ? openConversation(c, false) : showEmpty(false); });
}

function autosize() {
  nodes.q.style.height = "auto";
  nodes.q.style.height = Math.min(nodes.q.scrollHeight, 180) + "px";
}

// ---------- rail ----------

function openRail() { nodes.rail.classList.add("open"); nodes.scrim.hidden = false; }
function closeRail() { nodes.rail.classList.remove("open"); nodes.scrim.hidden = true; }

function paintRail() {
  const u = state.user;
  nodes.history.hidden = !u;
  nodes.guestCard.hidden = !!u;
  nodes.who.hidden = !u;
  if (u) {
    nodes.whoAvatar.textContent = initials(u.name);
    nodes.whoName.textContent = u.name;
    nodes.whoRole.textContent = u.role;
  }
  paintHistory();
}

async function loadHistory() {
  try { state.conversations = (await api.get("/api/conversations")).conversations; } catch { state.conversations = []; }
  paintHistory();
}

function paintHistory() {
  nodes.historyList.replaceChildren(
    ...(state.conversations.length
      ? state.conversations.map((c) =>
          el("a", { href: `/?c=${c.id}`, text: c.title, "aria-current": c.id === state.convId ? "page" : false, onclick: (e) => { e.preventDefault(); closeRail(); openConversation(c.id); } }))
      : [el("p", { class: "disclaimer", style: false, text: "Your chats will appear here." })]),
  );
}

// ---------- empty state ----------

async function showEmpty(push = true) {
  state.convId = null; state.messages = []; state.active = -1; state.title = "New chat";
  if (push) history.pushState({}, "", "/");
  paintHeader();
  renderPanel();
  const docs = await api.get("/api/documents").then((r) => r.documents).catch(() => []);
  const starters = (state.config.example_questions || []).slice(0, 4);
  nodes.thread.replaceChildren(
    el("div", { class: "empty" },
      el("div", {}, el("h1", { text: "Ask about rules, fees and deadlines" }), el("p", { class: "lede", text: "Every answer shows the passage it came from, so you can check it before you act on it." })),
      starters.length ? el("section", {}, el("h2", { text: "Common questions" }), ...starters.map((s) => el("button", { class: "starter", type: "button", text: s, onclick: () => send(s) }))) : null,
      el("section", {}, el("h2", { text: "Documents behind the answers" }),
        docs.length
          ? el("div", { class: "doclist" }, ...docs.map((d) => el("span", { class: "docpill" }, el("span", { html: icon("doc") }), `${d.title}`)))
          : el("p", { class: "fine", text: state.user?.role === "admin" ? "No documents yet. Add some in the admin area." : "No documents have been added yet, so there is nothing to answer from." })),
      el("p", { class: "fine", text: "If the documents do not cover your question, Bowen AI says so and points you to the office that can help." }),
    ),
  );
  window.scrollTo(0, 0);
  paintHistory();
}

function newChat() { if (!state.busy) showEmpty(); }

// ---------- conversations ----------

async function openConversation(id, push = true) {
  try {
    const conv = await api.get(`/api/conversations/${id}`);
    state.convId = conv.id; state.title = conv.title;
    state.messages = conv.messages.map((m) => ({ role: m.role, content: m.content, sources: m.sources || [], id: m.id, answered: !m.unanswered, feedback: m.feedback }));
    state.active = lastWithSources();
    if (push) history.pushState({}, "", `/?c=${conv.id}`);
    paintHeader(); renderThread(); renderPanel(); paintHistory();
    window.scrollTo(0, document.body.scrollHeight);
  } catch (e) {
    toast(e.message);
    showEmpty();
  }
}

function lastWithSources() {
  for (let i = state.messages.length - 1; i >= 0; i--) if (state.messages[i].sources?.length) return i;
  return -1;
}

async function removeConversation() {
  if (!state.convId || !(await confirmBox("Delete this chat?"))) return;
  try {
    await api.del(`/api/conversations/${state.convId}`);
    state.conversations = state.conversations.filter((c) => c.id !== state.convId);
    showEmpty();
    toast("Chat deleted");
  } catch (e) { toast(e.message); }
}

function paintHeader() {
  nodes.title.textContent = state.title;
  nodes.deleteChat.hidden = !state.convId;
}

// ---------- thread ----------

function renderThread() {
  nodes.thread.replaceChildren(...state.messages.map((m, i) => buildTurn(m, i)));
}

function buildTurn(m, i) {
  if (m.role === "user") {
    return el("div", { class: "turn user", "data-idx": i },
      el("div", { class: "avatar", "aria-hidden": "true", text: state.user ? initials(state.user.name) : "You" }),
      el("p", { text: m.content }));
  }
  const root = el("div", { class: "turn assistant", "data-idx": i });
  paintAssistant(root, m, i);
  return root;
}

function paintAssistant(root, m, i) {
  const kids = [];
  const answer = el("article", { class: "answer" + (m.answered === false ? " note-style" : ""), "aria-label": "Answer", "aria-busy": m.pending ? "true" : "false" });
  const body = el("div");
  answer.append(body);
  if (m.pending && !m.content) {
    body.replaceWith(el("div", { class: "thinking" }, el("span", { class: "dots", "aria-hidden": "true", html: "<i></i><i></i><i></i>" }), "Searching the documents"));
  } else if (m.content) {
    renderAnswer(body, m.content, m.sources?.length || 0, !showCites());
  }
  kids.push(answer);
  if (m.error) {
    kids.push(el("div", { class: "turn-error", role: "alert" }, el("span", { text: m.error }), el("button", { class: "btn secondary", type: "button", text: "Try again", onclick: () => retry(i) })));
  }
  if (!m.pending && !m.error && m.content) kids.push(buildActions(m, i));
  const mode = citeMode();
  if (m.sources?.length && (mode === "visible" || (mode === "collapsed" && m.showSources))) {
    kids.push(el("section", { id: `m${i}-sources`, class: "inline-sources" + (mode === "collapsed" ? " always" : ""), "aria-label": "Sources" },
      el("h2", { text: "Sources" }), ...m.sources.map((s) => sourceCard(s, `m${i}-`, m, mode === "collapsed"))));
  }
  root.replaceChildren(...kids);
}

function buildActions(m, i) {
  const wrap = el("div", { class: "actions" });
  wrap.append(el("button", { class: "btn secondary", type: "button", html: `${icon("copy")} Copy`, onclick: async (e) => {
    try { await navigator.clipboard.writeText(showCites() ? m.content : stripCitations(m.content)); toast("Copied"); } catch { toast("Could not copy. Select the text and copy it."); }
  } }));
  if (citeMode() === "collapsed" && m.sources?.length && m.answered !== false) {
    wrap.append(el("button", { class: "btn secondary", type: "button", "aria-expanded": !!m.showSources, "aria-controls": `m${i}-sources`,
      text: m.showSources ? "Hide sources" : `Show sources (${m.sources.length})`,
      onclick: () => { m.showSources = !m.showSources; paintAssistant(nodes.thread.querySelector(`.turn.assistant[data-idx="${i}"]`), m, i); } }));
  }
  if (state.user && m.id && m.answered !== false) {
    for (const [kind, label, ic] of [["helpful", "This helped", "check"], ["wrong", "Report a wrong answer", "flag"]]) {
      wrap.append(el("button", { class: "btn secondary", type: "button", "aria-pressed": m.feedback === kind ? "true" : "false", html: `${icon(ic)} ${label}`, onclick: () => rate(m, kind, i) }));
    }
  }
  return wrap;
}

async function rate(m, kind, i) {
  try {
    await api.post(`/api/messages/${m.id}/feedback`, { kind });
    m.feedback = kind;
    paintAssistant(nodes.thread.querySelector(`.turn.assistant[data-idx="${i}"]`), m, i);
    toast(kind === "wrong" ? "Thanks. An administrator will review this answer." : "Thanks for the feedback.");
  } catch (e) { toast(e.message); }
}

// ---------- sources ----------

function words(text) { return new Set((text.toLowerCase().match(/[a-z0-9₦]{4,}/g) || [])); }

// Mark the sentence of the excerpt that best matches what the answer says next to [n]. A visual aid only.
function bestSentence(excerpt, answer, n) {
  const claims = answer.split(/(?<=[.!?\n])\s+/).filter((s) => s.includes(`[${n}]`)).join(" ");
  if (!claims) return null;
  const claimWords = words(claims);
  let best = null, bestScore = 1;
  for (const s of excerpt.split(/(?<=[.!?])\s+/)) {
    let score = 0;
    for (const w of words(s)) if (claimWords.has(w)) score += /\d/.test(w) ? 3 : 1;
    if (score > bestScore) { best = s; bestScore = score; }
  }
  return best;
}

function sourceCard(s, prefix, m, plain = false) {
  const quote = el("blockquote");
  const hit = m ? bestSentence(s.excerpt, m.content, s.n) : null;
  quote.append("“");
  if (hit && s.excerpt.includes(hit)) {
    const [before, after] = s.excerpt.split(hit);
    quote.append(before, el("mark", { text: hit }), after);
  } else quote.append(s.excerpt);
  quote.append("”");
  return el("article", { class: "src" + (plain ? " plain" : ""), id: `${prefix}source-${s.n}` },
    plain ? null : el("span", { class: "tab", text: s.n }),
    el("div", {}, el("div", { class: "title", text: s.title }), s.heading ? el("div", { class: "section", text: s.heading }) : null),
    quote,
    el("div", { class: "foot" },
      s.allow_download ? el("a", { href: `/api/documents/${s.document_id}/file`, html: `Download document ${icon("open")}` }) : null,
      s.updated_at ? el("span", { class: "disclaimer", text: `Updated ${formatDate(s.updated_at)}` }) : null),
  );
}

function renderPanel() {
  const m = state.messages[state.active];
  const sources = showCites() ? m?.sources || [] : [];
  nodes.app.classList.toggle("has-sources", sources.length > 0);
  nodes.sourcesPanel.hidden = sources.length === 0;
  nodes.sourcesPanel.replaceChildren(...(sources.length ? [el("h2", { text: "Sources for this answer" }), ...sources.map((s) => sourceCard(s, "", m))] : []));
  const docs = new Set(sources.map((s) => s.document_id)).size;
  nodes.answeredFrom.textContent = docs ? `Answered from ${docs} document${docs === 1 ? "" : "s"}` : "";
  document.querySelectorAll(".cite.on").forEach((c) => c.classList.remove("on"));
}

function onThreadClick(e) {
  const chip = e.target.closest("a.cite");
  if (!chip) return;
  e.preventDefault();
  const turn = chip.closest(".turn.assistant");
  const idx = Number(turn.dataset.idx);
  if (state.active !== idx) { state.active = idx; renderPanel(); }
  const n = chip.dataset.n;
  const panelVisible = getComputedStyle(nodes.sourcesPanel).display !== "none" && !nodes.sourcesPanel.hidden;
  const target = panelVisible ? document.getElementById(`source-${n}`) : turn.querySelector(`#m${idx}-source-${n}`);
  if (!target) return;
  target.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  target.classList.add("flash");
  setTimeout(() => target.classList.remove("flash"), 1400);
  target.querySelector("a, blockquote")?.setAttribute("tabindex", "-1");
}

// ---------- asking ----------

function nearBottom() { return document.body.scrollHeight - (window.scrollY + window.innerHeight) < 200; }

function guestHistory() {
  return state.messages.filter((m) => m.content && !m.error).slice(-6).map((m) => ({ role: m.role, content: m.content.slice(0, 2000) }));
}

async function send(question) {
  if (state.busy) return;
  question = question.trim().slice(0, state.config.max_question_chars || 1000);
  if (!question) return;
  state.busy = true;
  nodes.send.disabled = true;
  const prior = state.user ? [] : guestHistory();
  if (!state.messages.length) {
    nodes.thread.replaceChildren();
    if (!state.user) { state.title = question.length > 60 ? question.slice(0, 57).trimEnd() + "..." : question; paintHeader(); }
  }
  state.messages.push({ role: "user", content: question });
  const a = { role: "assistant", content: "", sources: [], pending: true, answered: true };
  state.messages.push(a);
  const idx = state.messages.length - 1;
  nodes.thread.append(buildTurn(state.messages[idx - 1], idx - 1), buildTurn(a, idx));
  window.scrollTo({ top: document.body.scrollHeight });
  const root = () => nodes.thread.querySelector(`.turn.assistant[data-idx="${idx}"]`);
  let raf = 0;
  const repaint = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => { const stick = nearBottom(); paintAssistant(root(), a, idx); if (stick) window.scrollTo({ top: document.body.scrollHeight }); }); };

  try {
    await streamAsk({ question, conversation_id: state.convId, history: prior }, (ev) => {
      if (ev.type === "conversation") {
        state.convId = ev.id; state.title = ev.title;
        if (!state.conversations.some((c) => c.id === ev.id)) state.conversations.unshift({ id: ev.id, title: ev.title });
        history.replaceState({}, "", `/?c=${ev.id}`);
        paintHeader(); paintHistory();
      } else if (ev.type === "sources") {
        a.sources = ev.data; state.active = idx; renderPanel(); repaint();
      } else if (ev.type === "token") {
        a.content += ev.content; repaint();
      } else if (ev.type === "done") {
        a.pending = false; a.answered = ev.answered; a.id = ev.message_id || null;
        if (!ev.answered) { a.sources = []; renderPanel(); }
      } else if (ev.type === "error") {
        a.error = ev.message;
      }
    });
  } catch (e) {
    a.error = e.message;
  } finally {
    a.pending = false;
    cancelAnimationFrame(raf);
    paintAssistant(root(), a, idx);
    renderPanel();
    state.busy = false;
    nodes.send.disabled = false;
    nodes.status.textContent = a.error ? "The answer failed" : "Answer ready";
    if (!matchMedia("(hover: none)").matches) nodes.q.focus();
  }
}

function retry(i) {
  const question = state.messages[i - 1]?.content;
  if (!question || state.busy) return;
  state.messages.splice(i - 1, 2);
  renderThread();
  send(question);
}

// ---------- account dialog ----------

function openSettings() {
  const u = state.user;
  $("#pName").value = u.name; $("#pLevel").value = u.level || ""; $("#pDept").value = u.department || "";
  $("#adminLink").hidden = u.role !== "admin";
  $("#profileError").hidden = true; $("#deleteError").hidden = true; $("#delPw").value = "";
  nodes.settings.showModal();
}

async function saveProfile(e) {
  e.preventDefault();
  const err = $("#profileError");
  err.hidden = true;
  try {
    const r = await api.patch("/api/auth/profile", { name: $("#pName").value, level: $("#pLevel").value || null, department: $("#pDept").value || null });
    state.user = r.user; paintRail(); nodes.settings.close(); toast("Saved");
  } catch (x) { err.textContent = x.message; err.hidden = false; }
}

async function deleteAccount() {
  const err = $("#deleteError");
  err.hidden = true;
  try {
    await api.del("/api/auth/account", { password: $("#delPw").value });
    location.href = "/";
  } catch (x) { err.textContent = x.message; err.hidden = false; }
}

init();
