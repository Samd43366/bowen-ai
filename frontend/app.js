(() => {
  "use strict";

  const SESSION_KEY = "bowenai.session";
  const $ = (id) => document.getElementById(id);

  const el = (tag, attrs = {}, ...kids) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else node.setAttribute(key, value);
    }
    node.append(...kids);
    return node;
  };

  const store = {
    get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
    del: (k) => { try { localStorage.removeItem(k); } catch { /* private mode */ } },
  };

  const state = { config: null, token: null, history: [], busy: false, turns: 0 };

  const PURIFY = {
    FORBID_ATTR: ["style"],
    FORBID_TAGS: ["style", "form", "input", "button", "textarea", "select", "iframe", "img", "svg", "math"],
    ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|tel:)/i,
  };
  DOMPurify.addHook("afterSanitizeAttributes", (node) => {
    if (node.tagName === "A") {
      node.setAttribute("target", "_blank");
      node.setAttribute("rel", "noopener noreferrer");
    }
  });

  /* ---------- helpers ---------- */

  let statusTimer = 0;
  function setStatus(message, bad = false) {
    const node = $("status");
    node.textContent = message;
    node.classList.toggle("bad", bad);
    clearTimeout(statusTimer);
    if (message && !bad) statusTimer = setTimeout(() => { node.textContent = ""; }, 7000);
  }

  async function errorText(res) {
    try {
      const body = await res.json();
      if (typeof body.detail === "string") return body.detail;
      if (typeof body.error === "string") {
        return res.status === 429 ? "Too many requests. Wait a minute and try again." : body.error;
      }
      if (Array.isArray(body.detail)) return "Check your input and try again.";
    } catch { /* not JSON */ }
    return res.status === 429 ? "Too many requests. Wait a minute and try again." : `Request failed (${res.status}).`;
  }

  function loadSession() {
    try {
      const raw = store.get(SESSION_KEY);
      if (!raw) return;
      const session = JSON.parse(raw);
      if (session.token && Date.parse(session.expires_at) > Date.now()) state.token = session.token;
      else store.del(SESSION_KEY);
    } catch { store.del(SESSION_KEY); }
  }

  function dropSession() {
    state.token = null;
    store.del(SESSION_KEY);
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (state.token) headers["X-Session-Token"] = state.token;
    const res = await fetch(path, { ...options, headers });
    if (res.status === 401 && state.token) {
      dropSession();
      refreshDocuments();
    }
    return res;
  }

  async function ensureSession() {
    if (state.token) return;
    const res = await fetch("/api/session", { method: "POST" });
    if (!res.ok) throw new Error(await errorText(res));
    const session = await res.json();
    state.token = session.token;
    store.set(SESSION_KEY, JSON.stringify(session));
  }

  /* ---------- library ---------- */

  function docItem(doc, removable) {
    const item = el("li", {}, el("span", { class: "title", text: doc.title }));
    if (removable) {
      const button = el("button", { class: "link", type: "button", text: "Remove", "aria-label": `Remove ${doc.title}` });
      button.addEventListener("click", () => removeDocument(doc));
      item.append(button);
    }
    return item;
  }

  async function refreshDocuments() {
    const res = await api("/api/documents");
    if (!res.ok) { setStatus(await errorText(res), true); return; }
    const { documents } = await res.json();
    const demo = documents.filter((d) => d.scope === "demo");
    const own = documents.filter((d) => d.scope === "own");

    $("demo-count").textContent = demo.length ? `(${demo.length})` : "";
    $("demo-list").replaceChildren(...demo.map((d) => docItem(d, false)));
    $("demo-docs").hidden = demo.length === 0;
    $("own-list").replaceChildren(...own.map((d) => docItem(d, true)));
    $("own-empty").hidden = own.length > 0;
    $("wipe").hidden = !state.token;
    $("pick").disabled = own.length >= state.config.limits.max_docs;
  }

  async function removeDocument(doc) {
    const res = await api(`/api/documents/${doc.id}`, { method: "DELETE" });
    if (!res.ok && res.status !== 404) { setStatus(await errorText(res), true); return; }
    setStatus(`Removed ${doc.title}.`);
    refreshDocuments();
  }

  async function upload(file) {
    const { max_upload_bytes: maxBytes, extensions } = state.config.limits;
    const ext = file.name.includes(".") ? "." + file.name.split(".").pop().toLowerCase() : "";
    if (!extensions.includes(ext)) { setStatus(`Unsupported file type. Use ${extensions.join(", ")}.`, true); return; }
    if (file.size > maxBytes) { setStatus(`${file.name} is larger than ${Math.round(maxBytes / 1e6)} MB.`, true); return; }

    $("pick").disabled = true;
    setStatus(`Adding ${file.name}…`);
    try {
      for (let attempt = 0; attempt < 2; attempt++) {
        await ensureSession();
        const body = new FormData();
        body.append("file", file);
        const res = await api("/api/documents", { method: "POST", body });
        if (res.status === 401 && attempt === 0) continue; // session expired: start a fresh one and retry once
        if (!res.ok) { setStatus(`Couldn't add ${file.name}. ${await errorText(res)}`, true); return; }
        setStatus(`Added ${file.name}. You can ask about it now.`);
        return;
      }
    } catch (err) {
      setStatus(`Couldn't add ${file.name}. ${err.message}`, true);
    } finally {
      await refreshDocuments();
    }
  }

  async function wipe() {
    if (!window.confirm("Delete everything you uploaded in this session?")) return;
    const res = await api("/api/session", { method: "DELETE" });
    if (!res.ok && res.status !== 401) { setStatus(await errorText(res), true); return; }
    dropSession();
    setStatus("Your uploads were deleted.");
    refreshDocuments();
  }

  /* ---------- answers ---------- */

  function renderMarkdown(target, markdown) {
    target.innerHTML = DOMPurify.sanitize(marked.parse(markdown, { gfm: true, breaks: false }), PURIFY);
  }

  function linkCitations(root, sources, turnId) {
    const known = new Set(sources.map((s) => s.n));
    const cited = new Set();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: (node) => (node.parentElement.closest("code, pre, a") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);

    for (const node of nodes) {
      const text = node.nodeValue;
      const pattern = /\[(\d{1,2})\]/g;
      if (!pattern.test(text)) continue;
      pattern.lastIndex = 0;
      const fragment = document.createDocumentFragment();
      let last = 0;
      let match;
      while ((match = pattern.exec(text))) {
        const n = Number(match[1]);
        fragment.append(text.slice(last, match.index));
        if (known.has(n)) {
          cited.add(n);
          fragment.append(el("button", { class: "cite", type: "button", "data-target": `src-${turnId}-${n}`, "aria-label": `Show source ${n}`, text: String(n) }));
        } else {
          fragment.append(match[0]);
        }
        last = match.index + match[0].length;
      }
      fragment.append(text.slice(last));
      node.replaceWith(fragment);
    }
    return cited;
  }

  function sourceItem(source, turnId) {
    return el(
      "details", { id: `src-${turnId}-${source.n}` },
      el("summary", { text: `[${source.n}] ${source.title}` }),
      el("blockquote", { text: source.excerpt }),
    );
  }

  function renderSources(slot, sources, cited, turnId) {
    slot.replaceChildren();
    if (!sources.length) return;
    const section = el("section", { class: "sources", "aria-label": "Sources" });
    const used = sources.filter((s) => cited.has(s.n));
    const rest = sources.filter((s) => !cited.has(s.n));

    if (used.length) {
      section.append(el("h3", { text: "Sources" }), ...used.map((s) => sourceItem(s, turnId)));
    } else {
      section.append(el("p", { class: "none", text: "This answer doesn't cite a passage. Check it against the documents before relying on it." }));
    }
    if (rest.length) {
      const more = el("details", {}, el("summary", { text: `Also searched (${rest.length})` }), ...rest.map((s) => sourceItem(s, turnId)));
      section.append(more);
    }
    slot.append(section);
  }

  function addTurn(question) {
    state.turns += 1;
    const id = state.turns;
    const body = el("div", { class: "a" }, el("span", { class: "pending", text: "Searching the documents…" }));
    const slot = el("div");
    const wrap = el("article", { class: "turn" }, el("p", { class: "q", text: question }), body, slot);
    $("col").append(wrap);
    return { id, body, slot, wrap };
  }

  function scrollDown(force = false) {
    const thread = $("thread");
    const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 160;
    if (force || nearBottom) thread.scrollTop = thread.scrollHeight;
  }

  function setBusy(busy) {
    state.busy = busy;
    $("send").disabled = busy;
    $("question").disabled = busy;
    if (!busy) $("question").focus();
  }

  async function ask(question) {
    if (state.busy || !question.trim()) return;
    setBusy(true);
    const empty = $("empty");
    if (empty) empty.remove();
    const turn = addTurn(question);
    scrollDown(true);

    let text = "";
    let sources = [];
    let failed = false;
    let frame = 0;
    const paint = () => { frame = 0; renderMarkdown(turn.body, text); scrollDown(); };

    const handle = (event) => {
      if (event.type === "sources") sources = event.data;
      else if (event.type === "token") {
        text += event.content;
        if (!frame) frame = requestAnimationFrame(paint);
      } else if (event.type === "error") {
        failed = true;
        turn.wrap.append(el("p", { class: "err", role: "alert", text: event.message }));
      }
    };

    try {
      const res = await api("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, history: state.history.slice(-6) }),
      });
      if (!res.ok) throw new Error(await errorText(res));

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let newline;
        while ((newline = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, newline).trim();
          buffer = buffer.slice(newline + 1);
          if (line) handle(JSON.parse(line));
        }
      }
    } catch (err) {
      failed = true;
      const message = state.token === null && /expired/i.test(err.message) ? `${err.message} Your uploads were removed.` : err.message;
      turn.wrap.append(el("p", { class: "err", role: "alert", text: message }));
    } finally {
      if (frame) cancelAnimationFrame(frame);
      if (text) {
        renderMarkdown(turn.body, text);
        const cited = linkCitations(turn.body, sources, turn.id);
        renderSources(turn.slot, sources, cited, turn.id);
      } else {
        turn.body.replaceChildren();
      }
      if (text && !failed) {
        state.history.push({ role: "user", content: question.slice(0, 1900) });
        state.history.push({ role: "assistant", content: text.slice(0, 1900) });
        setStatus("Answer ready.");
      }
      scrollDown(true);
      setBusy(false);
    }
  }

  /* ---------- wiring ---------- */

  function autosize() {
    const box = $("question");
    box.style.height = "auto";
    box.style.height = `${Math.min(box.scrollHeight, 160)}px`;
  }

  function wire() {
    $("composer").addEventListener("submit", (event) => {
      event.preventDefault();
      const box = $("question");
      const question = box.value.trim();
      if (!question) return;
      box.value = "";
      autosize();
      ask(question);
    });
    $("question").addEventListener("input", autosize);
    $("question").addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        $("composer").requestSubmit();
      }
    });

    $("col").addEventListener("click", (event) => {
      const cite = event.target.closest(".cite");
      if (!cite) return;
      const target = $(cite.dataset.target);
      if (!target) return;
      target.open = true;
      target.scrollIntoView({ block: "nearest" });
      target.querySelector("summary").focus();
    });

    const input = $("file");
    $("pick").addEventListener("click", () => input.click());
    input.addEventListener("change", () => {
      if (input.files[0]) upload(input.files[0]);
      input.value = "";
    });
    const drop = $("drop");
    for (const name of ["dragenter", "dragover"]) {
      drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.add("over"); });
    }
    for (const name of ["dragleave", "drop"]) {
      drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.remove("over"); });
    }
    drop.addEventListener("drop", (event) => {
      const file = event.dataTransfer && event.dataTransfer.files[0];
      if (file) upload(file);
    });

    $("wipe").addEventListener("click", wipe);
    $("lib-toggle").addEventListener("click", () => {
      const open = $("shell").classList.toggle("lib-open");
      $("lib-toggle").setAttribute("aria-expanded", String(open));
    });
  }

  async function start() {
    loadSession();
    try {
      const res = await fetch("/api/config");
      if (!res.ok) throw new Error();
      state.config = await res.json();
    } catch {
      setStatus("The service is not reachable. Reload the page to try again.", true);
      return;
    }
    const { app_name: name, limits } = state.config;
    document.title = name;
    document.querySelectorAll("[data-app]").forEach((node) => { node.textContent = name; });
    $("disclaimer").textContent = state.config.disclaimer || "";
    $("demo-note").textContent = state.config.demo_note || "";
    $("demo-note").hidden = !state.config.demo_note;
    $("ttl").textContent = limits.session_ttl_hours;
    $("file-hint").textContent = `PDF, Word, text or Markdown, up to ${Math.round(limits.max_upload_bytes / 1e6)} MB. Up to ${limits.max_docs} documents. Scanned PDFs aren't supported.`;
    $("question").maxLength = limits.max_question_chars;

    const examples = $("examples");
    for (const question of state.config.example_questions) {
      const button = el("button", { type: "button", text: question });
      button.addEventListener("click", () => ask(question));
      examples.append(el("li", {}, button));
    }
    wire();
    await refreshDocuments();
  }

  start();
})();
