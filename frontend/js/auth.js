import { api, $, $$, icon, toast } from "./api.js";

const params = new URLSearchParams(location.search);
const next = params.get("next") === "admin" ? "/admin.html" : "/";
const views = { auth: $("#viewAuth"), verify: $("#viewVerify"), forgot: $("#viewForgot") };
let pendingEmail = "";
let resendTimer = 0;

function show(name) {
  for (const [k, v] of Object.entries(views)) v.hidden = k !== name;
  const focus = { auth: "#inEmail", verify: ".code", forgot: "#fgEmail" }[name];
  if (name === "auth") setMode(mode);
  $(focus, views[name]) ?.focus();
}

function say(id, text) { const n = $("#" + id); n.textContent = text || ""; n.hidden = !text; }
function busy(form, on) { const b = $("button[type=submit]", form); b.disabled = on; b.setAttribute("aria-disabled", on); }

// ---------- sign in / create account ----------
let mode = params.get("mode") === "signup" ? "up" : "in";
function setMode(m) {
  mode = m;
  $("#formIn").hidden = m !== "in";
  $("#formUp").hidden = m !== "up";
  $("#tabIn").setAttribute("aria-selected", m === "in");
  $("#tabUp").setAttribute("aria-selected", m === "up");
  $("#authTitle").textContent = m === "in" ? "Sign in" : "Create your account";
  say("authError", ""); say("authOk", "");
}
$("#tabIn").addEventListener("click", () => setMode("in"));
$("#tabUp").addEventListener("click", () => setMode("up"));
for (const b of $$("[data-toggle]")) {
  b.innerHTML = icon("eye");
  b.addEventListener("click", () => {
    const input = document.getElementById(b.dataset.toggle);
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    b.setAttribute("aria-label", reveal ? "Hide password" : "Show password");
  });
}

$("#formIn").addEventListener("submit", async (e) => {
  e.preventDefault();
  say("authError", "");
  const form = e.currentTarget;
  busy(form, true);
  try {
    await api.post("/api/auth/login", { email: $("#inEmail").value.trim(), password: $("#inPw").value });
    location.href = next;
  } catch (err) {
    if (err.status === 403 && /confirm your email/i.test(err.message)) { startVerify($("#inEmail").value.trim()); }
    else say("authError", err.message);
  } finally { busy(form, false); }
});

$("#formUp").addEventListener("submit", async (e) => {
  e.preventDefault();
  say("authError", "");
  const form = e.currentTarget;
  busy(form, true);
  try {
    const email = $("#upEmail").value.trim();
    await api.post("/api/auth/register", {
      name: $("#upName").value, email, password: $("#upPw").value,
      level: $("#upLevel").value || null, department: $("#upDept").value || null,
    });
    startVerify(email);
  } catch (err) { say("authError", err.message); }
  finally { busy(form, false); }
});

// ---------- verification ----------
function startVerify(email) {
  pendingEmail = email;
  $("#verifyEmail").textContent = email;
  for (const c of $$(".code")) c.value = "";
  say("verifyError", "");
  show("verify");
  cooldown();
}

function cooldown(seconds = 60) {
  const btn = $("#resend");
  clearInterval(resendTimer);
  let left = seconds;
  btn.disabled = true;
  const tick = () => { btn.textContent = left > 0 ? `Send a new code (${left}s)` : "Send a new code"; btn.disabled = left > 0; if (left-- <= 0) clearInterval(resendTimer); };
  tick();
  resendTimer = setInterval(tick, 1000);
}

const boxes = $$(".code");
boxes.forEach((box, i) => {
  box.addEventListener("input", () => {
    const digits = box.value.replace(/\D/g, "");
    if (digits.length > 1) { fill(digits); return; } // paste or autofill into one box
    box.value = digits;
    if (digits && i < 5) boxes[i + 1].focus();
    if (code().length === 6) $("#formVerify").requestSubmit();
  });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Backspace" && !box.value && i > 0) boxes[i - 1].focus();
    if (e.key === "ArrowLeft" && i > 0) boxes[i - 1].focus();
    if (e.key === "ArrowRight" && i < 5) boxes[i + 1].focus();
  });
  box.addEventListener("focus", () => box.select());
});
boxes[0].removeAttribute("maxlength");
function fill(digits) {
  boxes.forEach((b, i) => (b.value = digits[i] || ""));
  boxes[Math.min(digits.length, 5)].focus();
  if (digits.length >= 6) $("#formVerify").requestSubmit();
}
const code = () => boxes.map((b) => b.value).join("");

$("#formVerify").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (code().length !== 6) return say("verifyError", "Enter all 6 digits.");
  const form = e.currentTarget;
  busy(form, true);
  try {
    await api.post("/api/auth/verify", { email: pendingEmail, code: code() });
    location.href = next;
  } catch (err) { say("verifyError", err.message); boxes.forEach((b) => (b.value = "")); boxes[0].focus(); }
  finally { busy(form, false); }
});

$("#resend").addEventListener("click", async () => {
  try { await api.post("/api/auth/resend", { email: pendingEmail }); toast("A new code is on its way."); cooldown(); }
  catch (err) { say("verifyError", err.message); }
});
$("#changeEmail").addEventListener("click", () => { clearInterval(resendTimer); show("auth"); setMode("up"); });

// ---------- password reset ----------
$("#toForgot").addEventListener("click", () => {
  $("#fgEmail").value = $("#inEmail").value;
  $("#formForgot").hidden = false; $("#formReset").hidden = true;
  say("forgotError", "");
  show("forgot");
});
$("#backToSignIn").addEventListener("click", () => show("auth"));

$("#formForgot").addEventListener("submit", async (e) => {
  e.preventDefault();
  say("forgotError", "");
  const form = e.currentTarget;
  busy(form, true);
  try {
    await api.post("/api/auth/forgot", { email: $("#fgEmail").value.trim() });
    pendingEmail = $("#fgEmail").value.trim();
    $("#forgotLede").textContent = "If that email has an account, a code is on its way. Enter it below with a new password.";
    form.hidden = true; $("#formReset").hidden = false; $("#rsCode").focus();
  } catch (err) { say("forgotError", err.message); }
  finally { busy(form, false); }
});

$("#formReset").addEventListener("submit", async (e) => {
  e.preventDefault();
  say("forgotError", "");
  const form = e.currentTarget;
  busy(form, true);
  try {
    await api.post("/api/auth/reset", { email: pendingEmail, code: $("#rsCode").value, password: $("#rsPw").value });
    $("#inEmail").value = pendingEmail; $("#inPw").value = "";
    show("auth"); setMode("in");
    say("authOk", "Password changed. Sign in with your new password.");
  } catch (err) { say("forgotError", err.message); }
  finally { busy(form, false); }
});

// ---------- start ----------
api.get("/api/config").then((c) => { $("#disclaimer").textContent = c.disclaimer || ""; document.title = `Sign in - ${c.app_name || "Bowen AI"}`; }).catch(() => {});
api.get("/api/auth/me").then((r) => { if (r.user) location.replace(next); }).catch(() => {});
setMode(mode);
