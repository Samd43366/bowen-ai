// Thin wrapper around fetch: adds the client header the server requires on unsafe methods,
// turns error responses into readable messages, and reads the NDJSON answer stream.

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function messageFrom(status, body) {
  const detail = body && body.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0];
    const field = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : "";
    const text = String(first.msg || "Invalid value").replace(/^Value error, /, "");
    return field && field !== "body" ? `${labelFor(field)}: ${text}` : text;
  }
  if (status === 429) return "You are going too fast. Wait a moment and try again.";
  if (status >= 500) return "Something went wrong on our side. Try again in a minute.";
  return "The request could not be completed.";
}

function labelFor(field) {
  return { email: "Email", name: "Name", password: "Password", question: "Question", code: "Code", level: "Level" }[field] || field;
}

export async function request(method, path, body, form) {
  const headers = { "X-Bowen-Client": "1" };
  let payload;
  if (form) payload = form;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, { method, headers, body: payload, credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Check your connection and try again.");
  }
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) throw new ApiError(res.status, messageFrom(res.status, data));
  return data;
}

export const api = {
  get: (p) => request("GET", p),
  post: (p, b) => request("POST", p, b ?? {}),
  patch: (p, b) => request("PATCH", p, b),
  put: (p, form) => request("PUT", p, undefined, form),
  del: (p, b) => request("DELETE", p, b),
  upload: (p, form) => request("POST", p, undefined, form),
};

export async function streamAsk(payload, onEvent) {
  let res;
  try {
    res = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Bowen-Client": "1" },
      body: JSON.stringify(payload),
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Check your connection and try again.");
  }
  if (!res.ok) {
    let data = null;
    try { data = await res.json(); } catch { /* ignore */ }
    throw new ApiError(res.status, messageFrom(res.status, data));
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let nl;
    while ((nl = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, nl).trim();
      buffer = buffer.slice(nl + 1);
      if (line) onEvent(JSON.parse(line));
    }
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer));
}

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (typeof v === "boolean" && k.startsWith("aria-")) { node.setAttribute(k, String(v)); continue; }
    if (v === false || v == null) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "html") node.innerHTML = v; // only ever called with trusted constants
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) node.append(c.nodeType ? c : document.createTextNode(c));
  return node;
}

let toastTimer;
export function toast(message) {
  document.querySelector(".toast")?.remove();
  const t = el("div", { class: "toast", role: "status", text: message });
  document.body.append(t);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.remove(), 3500);
}

export function formatDate(iso) {
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export function initials(name) {
  return (name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");
}

const ICONS = {
  plus: '<path d="M12 5v14M5 12h14"/>',
  send: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  copy: '<rect x="8" y="8" width="11" height="12" rx="2"/><path d="M5 16V5a1 1 0 011-1h9"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  flag: '<path d="M6 21V4M6 5h11l-2 4 2 4H6"/>',
  open: '<path d="M14 4h6v6M20 4l-9 9M18 14v5H5V6h5"/>',
  settings: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
  replace: '<path d="M4 4v6h6M20 20v-6h-6M20 9A8 8 0 006.3 6.3L4 10M4 15a8 8 0 0013.7 2.7L20 14"/>',
  home: '<path d="M4 11l8-7 8 7v9H4z"/>',
  doc: '<path d="M7 3h8l4 4v14H7zM15 3v4h4M10 12h6M10 16h6"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 114 2c-.9.6-1.5 1.1-1.5 2.2M12 17h.01"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.6 3.2-5.5 6.5-5.5s5.9 1.9 6.5 5.5M16 4.8a3.5 3.5 0 010 6.4M18 14.8c2 .6 3.2 2.3 3.5 5.2"/>',
  log: '<path d="M4 6h16M4 12h16M4 18h10"/>',
  thumb: '<path d="M7 11v9H4v-9zM7 11l4-7c1.7 0 2.5 1.1 2.2 2.7L12.7 9H19a2 2 0 011.9 2.6l-2 7A2 2 0 0117 20H7"/>',
};
export function icon(name, cls = "icon") {
  return `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
}

// A small accessible replacement for window.confirm.
export function confirmBox(message, actionLabel = "Delete") {
  return new Promise((resolve) => {
    const dialog = el("dialog", { "aria-label": message },
      el("div", { class: "dialog-body" },
        el("h2", { text: message }),
        el("div", { class: "dialog-actions" },
          el("button", { class: "btn secondary", type: "button", text: "Cancel", onclick: () => dialog.close("no") }),
          el("button", { class: "btn danger", type: "button", text: actionLabel, onclick: () => dialog.close("yes") }),
        ),
      ),
    );
    dialog.addEventListener("close", () => { resolve(dialog.returnValue === "yes"); dialog.remove(); });
    document.body.append(dialog);
    dialog.showModal();
  });
}
