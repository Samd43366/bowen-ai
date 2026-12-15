import { api, $, el, icon, toast, formatDate, confirmBox } from "./api.js";

const SECTIONS = [
  ["overview", "Overview", "home"], ["documents", "Documents", "doc"], ["unanswered", "Unanswered questions", "help"],
  ["feedback", "Feedback", "thumb"], ["users", "Users", "users"], ["activity", "Activity log", "log"],
];
const main = $("#main");
let me = null, pollTimer = 0, replaceTarget = null, current = "";

async function init() {
  const config = await api.get("/api/config").catch(() => ({}));
  $("#disclaimer").textContent = config.disclaimer || "";
  me = (await api.get("/api/auth/me").catch(() => ({ user: null }))).user;
  if (!me) return void (location.replace("/sign-in.html?next=admin"));
  if (me.role !== "admin") { $("#denied").hidden = false; return; }
  $("#shell").hidden = false;
  window.addEventListener("hashchange", route);
  route();
}

function route() {
  clearTimeout(pollTimer);
  const id = SECTIONS.some(([k]) => k === location.hash.slice(1)) ? location.hash.slice(1) : "documents";
  current = id;
  $("#nav").replaceChildren(...SECTIONS.map(([k, label, ic]) => el("a", { href: `#${k}`, "aria-current": k === id ? "page" : false, html: `${icon(ic)}${label}` })));
  main.replaceChildren(el("p", { class: "disclaimer", text: "Loading" }));
  document.title = `${SECTIONS.find(([k]) => k === id)[1]} - Admin`;
  ({ overview, documents, unanswered, feedback, users, activity })[id]().catch((e) => main.replaceChildren(el("p", { class: "form-error", role: "alert", text: e.message })));
}

const head = (title, lede, action) => el("div", { class: "pagehead" }, el("div", {}, el("h1", { text: title }), lede ? el("p", { text: lede }) : null), action || null);
const table = (cols, rows) => el("div", { class: "tablebox" }, el("table", { class: "t" },
  el("thead", {}, el("tr", {}, ...cols.map(([label, cls]) => el("th", { scope: "col", class: cls || false }, cls === "acts" ? el("span", { class: "sr-only", text: label }) : label)))),
  el("tbody", {}, ...rows)));

// ---------- overview ----------
async function overview() {
  const o = await api.get("/api/admin/overview");
  const stat = (n, label, note) => el("div", { class: "stat" }, el("b", { text: n }), el("span", { text: label }), note ? el("small", { text: note }) : null);
  main.replaceChildren(
    head("Overview", "How Bowen AI is being used and where the documents fall short."),
    o.open_unanswered ? el("div", { class: "banner" }, el("p", {}, el("strong", { text: `${o.open_unanswered} open question${o.open_unanswered === 1 ? "" : "s"}` }), " could not be answered from your documents."), el("a", { href: "#unanswered", text: "Review unanswered questions" })) : null,
    el("div", { class: "stats" },
      stat(o.documents.ready, "Documents indexed", o.documents.processing || o.documents.failed ? `${o.documents.processing} indexing, ${o.documents.failed} failed` : "All ready"),
      stat(o.questions_7d, "Questions asked by signed-in users, last 7 days"),
      stat(o.open_unanswered, "Unanswered questions to review"),
      stat(o.helpful, "Answers marked helpful"),
      stat(o.wrong, "Answers reported wrong", o.wrong ? "Review them under Feedback" : null),
      stat(o.users, "Accounts")),
  );
}

// ---------- documents ----------
const KIND = { pdf: "PDF", docx: "Word", txt: "Text", md: "Markdown" };
const kindOf = (f) => KIND[(f.split(".").pop() || "").toLowerCase()] || "File";

async function documents() {
  const [{ documents: docs }, o] = await Promise.all([api.get("/api/admin/documents"), api.get("/api/admin/overview")]);
  const add = el("button", { class: "btn primary", type: "button", html: `${icon("plus")} Add document`, onclick: openAdd });
  const rows = docs.map((d) => el("tr", {},
    el("th", { scope: "row" }, d.title, el("span", { class: "sub", text: `${kindOf(d.filename)} · ${(d.size_bytes / 1024).toFixed(0)} KB${d.allow_download ? " · downloadable" : ""}` })),
    el("td", { text: d.category }),
    el("td", {}, statusChip(d), d.status === "failed" && d.error ? el("span", { class: "errtext", text: d.error }) : null),
    el("td", { class: "num", text: d.status === "ready" ? d.n_chunks : "" }),
    el("td", { text: formatDate(d.updated_at) }),
    el("td", { class: "acts" },
      el("button", { class: "icon-btn", type: "button", "aria-label": `Replace ${d.title}`, title: "Replace file", html: icon("replace"), onclick: () => { replaceTarget = d; $("#replaceInput").click(); } }),
      el("button", { class: "icon-btn", type: "button", "aria-label": d.allow_download ? `Stop downloads of ${d.title}` : `Allow downloads of ${d.title}`, title: d.allow_download ? "Downloads allowed. Click to stop." : "Downloads off. Click to allow.", html: icon("open"), onclick: () => toggleDownload(d) }),
      el("button", { class: "icon-btn", type: "button", "aria-label": `Remove ${d.title}`, title: "Remove", html: icon("trash"), onclick: () => removeDoc(d) }))));
  main.replaceChildren(
    head("Documents", "Bowen AI answers only from the documents listed here.", add),
    o.open_unanswered ? el("div", { class: "banner" }, el("p", {}, el("strong", { text: `${o.open_unanswered} question${o.open_unanswered === 1 ? "" : "s"}` }), " could not be answered from these documents."), el("a", { href: "#unanswered", text: "Review unanswered questions" })) : null,
    docs.length
      ? table([["Document"], ["Category"], ["Status"], ["Passages", "num"], ["Updated"], ["Actions", "acts"]], rows)
      : el("div", { class: "tablebox" }, el("div", { class: "empty-box" }, el("p", { text: "No documents yet. Upload a handbook, fee schedule or calendar and students can start asking questions." }), add.cloneNode(true))),
  );
  main.querySelectorAll(".empty-box .btn").forEach((b) => b.addEventListener("click", openAdd));
  $("#categories").replaceChildren(...[...new Set(docs.map((d) => d.category))].map((c) => el("option", { value: c })));
  if (docs.some((d) => d.status === "processing") && current === "documents") pollTimer = setTimeout(() => documents().catch(() => {}), 2500);
}

function statusChip(d) {
  if (d.status === "ready") return el("span", { class: "chip ok", text: "Indexed" });
  if (d.status === "processing") return el("span", { class: "chip wait", text: "Indexing" });
  return el("span", { class: "chip fail", text: "Failed" });
}

function openAdd() {
  $("#addForm").reset(); $("#addCategory").value = "General"; $("#addError").hidden = true;
  $("#addDialog").showModal();
}
$("#addCancel").addEventListener("click", () => $("#addDialog").close());
$("#addForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const file = $("#addFile").files[0];
  const err = $("#addError");
  err.hidden = true;
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  fd.append("title", $("#addTitleInput").value);
  fd.append("category", $("#addCategory").value);
  fd.append("allow_download", $("#addDownload").checked ? "true" : "false");
  const submit = $("button[type=submit]", e.currentTarget);
  submit.disabled = true;
  try {
    await api.upload("/api/admin/documents", fd);
    $("#addDialog").close();
    toast("Uploaded. Indexing has started.");
    documents();
  } catch (x) { err.textContent = x.message; err.hidden = false; }
  finally { submit.disabled = false; }
});

$("#replaceInput").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file || !replaceTarget) return;
  const fd = new FormData();
  fd.append("file", file);
  try { await api.put(`/api/admin/documents/${replaceTarget.id}`, fd); toast("File replaced. Indexing has started."); documents(); }
  catch (x) { toast(x.message); }
});

async function toggleDownload(d) {
  try { await api.patch(`/api/admin/documents/${d.id}`, { allow_download: !d.allow_download }); toast(d.allow_download ? "Downloads turned off" : "Downloads turned on"); documents(); }
  catch (x) { toast(x.message); }
}
async function removeDoc(d) {
  if (!(await confirmBox(`Remove "${d.title}"? Answers will stop using it.`, "Remove"))) return;
  try { await api.del(`/api/admin/documents/${d.id}`); toast("Document removed"); documents(); } catch (x) { toast(x.message); }
}

// ---------- unanswered ----------
let unansweredStatus = "open";
async function unanswered() {
  const { questions } = await api.get(`/api/admin/unanswered?status=${unansweredStatus}`);
  const seg = el("div", { class: "seg", role: "group", "aria-label": "Show" },
    ...[["open", "Open"], ["resolved", "Resolved"]].map(([k, label]) => el("button", { type: "button", text: label, "aria-pressed": unansweredStatus === k, onclick: () => { unansweredStatus = k; unanswered(); } })));
  main.replaceChildren(
    head("Unanswered questions", "Questions the documents could not answer. Add or update a document, then mark the question resolved."),
    seg,
    questions.length
      ? el("div", { class: "cards" }, ...questions.map((q) => el("div", { class: "card" },
          el("p", { class: "q", text: q.question }),
          el("div", { class: "row" }, el("span", { class: "meta", text: `${q.asker || "Guest"} · ${formatDate(q.created_at)}` }),
            q.status === "open" ? el("button", { class: "btn secondary", type: "button", text: "Mark resolved", onclick: async () => { try { await api.post(`/api/admin/unanswered/${q.id}/resolve`); unanswered(); } catch (x) { toast(x.message); } } }) : null))))
      : el("div", { class: "tablebox" }, el("div", { class: "empty-box" }, el("p", { text: unansweredStatus === "open" ? "Nothing to review. Every question so far had an answer in the documents." : "No resolved questions yet." }))),
  );
}

// ---------- feedback ----------
let feedbackKind = "wrong";
async function feedback() {
  const { feedback: items } = await api.get(`/api/admin/feedback?kind=${feedbackKind}`);
  const seg = el("div", { class: "seg", role: "group", "aria-label": "Show" },
    ...[["wrong", "Reported wrong"], ["helpful", "Marked helpful"]].map(([k, label]) => el("button", { type: "button", text: label, "aria-pressed": feedbackKind === k, onclick: () => { feedbackKind = k; feedback(); } })));
  main.replaceChildren(
    head("Feedback", "Signed-in users can mark an answer helpful or report it as wrong."),
    seg,
    items.length
      ? el("div", { class: "cards" }, ...items.map((f) => el("div", { class: "card" },
          el("p", { class: "q", text: f.question || "(question not found)" }),
          el("p", { class: "a", text: f.answer.length > 420 ? f.answer.slice(0, 420) + "…" : f.answer }),
          f.note ? el("p", { class: "meta", text: `Note: ${f.note}` }) : null,
          el("span", { class: "meta", text: formatDate(f.created_at) }))))
      : el("div", { class: "tablebox" }, el("div", { class: "empty-box" }, el("p", { text: "Nothing here yet." }))),
  );
}

// ---------- users ----------
async function users() {
  const { users: list } = await api.get("/api/admin/users");
  const rows = list.map((u) => {
    const self = u.id === me.id;
    const role = el("select", { class: "input", style: false, "aria-label": `Role for ${u.name}`, onchange: async (e) => {
      try { await api.patch(`/api/admin/users/${u.id}`, { role: e.target.value }); toast("Role updated"); } catch (x) { toast(x.message); users(); }
    } }, ...["student", "staff", "admin"].map((r) => el("option", { value: r, text: r, selected: r === u.role })));
    return el("tr", {},
      el("th", { scope: "row" }, u.name, el("span", { class: "sub", text: u.email })),
      el("td", {}, role),
      el("td", { text: [u.level, u.department].filter(Boolean).join(", ") || "Not set" }),
      el("td", {}, u.disabled ? el("span", { class: "chip off", text: "Disabled" }) : u.email_verified ? el("span", { class: "chip ok", text: "Active" }) : el("span", { class: "chip wait", text: "Unverified" })),
      el("td", { text: u.last_login_at ? formatDate(u.last_login_at) : "Never" }),
      el("td", { class: "acts" }, self ? el("span", { class: "disclaimer", text: "You" }) : el("button", { class: "btn secondary", type: "button", text: u.disabled ? "Enable" : "Disable", onclick: async () => {
        if (!u.disabled && !(await confirmBox(`Disable ${u.name}? They will be signed out.`, "Disable"))) return;
        try { await api.patch(`/api/admin/users/${u.id}`, { disabled: !u.disabled }); users(); } catch (x) { toast(x.message); }
      } })));
  });
  main.replaceChildren(head("Users", "Everyone with an account. Make someone an administrator to let them manage documents."), table([["Name"], ["Role"], ["Level and department"], ["Status"], ["Last sign-in"], ["Actions", "acts"]], rows));
}

// ---------- activity ----------
async function activity() {
  const { events } = await api.get("/api/admin/audit");
  const label = { "document.upload": "Uploaded a document", "document.replace": "Replaced a document", "document.edit": "Edited a document", "document.delete": "Removed a document", "user.edit": "Changed a user", "unanswered.resolve": "Resolved a question", "account.delete": "Deleted their account" };
  main.replaceChildren(head("Activity log", "The most recent administrator actions."), events.length
    ? table([["When"], ["Who"], ["What"], ["Target"]], events.map((e) => el("tr", {}, el("td", { text: new Date(e.at).toLocaleString() }), el("td", { text: e.actor || "System" }), el("td", { text: label[e.action] || e.action }), el("td", { text: e.target || "" }))))
    : el("div", { class: "tablebox" }, el("div", { class: "empty-box" }, el("p", { text: "No activity yet." }))));
}

init();
