// Passwordless sign-in. Two providers, one UI:
//   * Supabase magic link (preferred when config.js has URL + anon key):
//     signInWithOtp -> Brevo delivers via Supabase SMTP -> callback page.
//   * Built-in email-code (Phase 10 backend) when Supabase is not configured.
// Either way the user ends up with a backend access token; invited users
// join their workspace directly.

const API_BASE = window.AGENTARENA_API_BASE || "http://localhost:8000/api/v1";

const steps = {
  email: document.getElementById("stepEmail"),
  magic: document.getElementById("stepMagic"),
  code: document.getElementById("stepCode"),
  workspace: document.getElementById("stepWorkspace"),
  name: document.getElementById("stepName"),
  invite: document.getElementById("stepInvite"),
};

// ---------- Supabase (magic link) ----------

const supabaseCfg = window.SUPABASE_CONFIG || {};
// Supabase mode only when BOTH the config is filled AND the CDN library
// actually loaded. If the CDN is unreachable (offline), we silently fall
// back to email-code mode instead of dead-ending the form.
const useSupabase = !!(
  supabaseCfg.url && supabaseCfg.anonKey &&
  window.supabase && typeof window.supabase.createClient === "function"
);
let sbClient = null;
if (useSupabase) {
  sbClient = window.supabase.createClient(supabaseCfg.url, supabaseCfg.anonKey, {
    auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
  });
}

function magicCallbackUrl() {
  // Returns the user to callback.html, preserving any pending invite intent.
  const base = location.origin + location.pathname.replace(/[^/]*$/, "") + "callback.html";
  const params = new URLSearchParams();
  if (pendingInvite && pendingInvite.token) {
    params.set("invite", pendingInvite.token);
    if (pendingInvite.workspace) params.set("workspace_name", pendingInvite.workspace);
  }
  const qs = params.toString();
  return qs ? base + "?" + qs : base;
}

async function sendMagicLink() {
  const { error } = await sbClient.auth.signInWithOtp({
    email: signedInEmail,
    options: {
      emailRedirectTo: magicCallbackUrl(),
      shouldCreateUser: true,
    },
  });
  if (error) throw error;
}

const emailForm = document.getElementById("emailForm");
const emailInput = document.getElementById("emailInput");
const emailError = document.getElementById("emailError");
const emailSubmit = document.getElementById("emailSubmit");

const codeForm = document.getElementById("codeForm");
const codeError = document.getElementById("codeError");
const codeSubmit = document.getElementById("codeSubmit");
const otpBoxes = Array.from(document.querySelectorAll(".otp-box"));
const resendBtn = document.getElementById("resendBtn");

const workspaceList = document.getElementById("workspaceList");
const signedInAs = document.getElementById("signedInAs");

const nameForm = document.getElementById("nameForm");
const wsNameInput = document.getElementById("wsNameInput");
const nameError = document.getElementById("nameError");
const nameSubmit = document.getElementById("nameSubmit");

const inviteLinkInput = document.getElementById("inviteLinkInput");
const inviteWsName = document.getElementById("inviteWsName");
const copyLinkBtn = document.getElementById("copyLinkBtn");
const copyLinkLabel = document.getElementById("copyLinkLabel");

const TOKEN_KEY = "aa.authToken";
const RESEND_SECONDS = 30;

let resendTimer = null;
let signedInEmail = "";
let accessToken = null;
let pendingInvite = null; // { token, workspace } when opened via an invite link
let currentWorkspace = null;
let myWorkspaces = [];

// ---------- API helper ----------

async function api(path, options) {
  const opts = options || {};
  const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
  if (accessToken) headers.Authorization = "Bearer " + accessToken;
  const resp = await fetch(API_BASE + path, Object.assign({}, opts, { headers: headers }));
  let body = null;
  try {
    body = await resp.json();
  } catch (e) { /* empty body */ }
  if (!resp.ok) {
    const message =
      (body && body.error && body.error.message) ||
      (body && body.detail) ||
      "Request failed (" + resp.status + ")";
    const err = new Error(message);
    err.status = resp.status;
    throw err;
  }
  return body;
}

function persistSession(workspaceId) {
  try {
    localStorage.setItem(TOKEN_KEY, accessToken);
    if (workspaceId) localStorage.setItem("aa.workspaceId", workspaceId);
  } catch (e) { /* storage unavailable */ }
}

function enterApp(workspaceId) {
  if (workspaceId) persistSession(workspaceId);
  else persistSession(null);
  location.href = "../index.html" + (workspaceId ? "?workspace=" + encodeURIComponent(workspaceId) : "");
}

// ---------- helpers ----------

function showStep(name) {
  Object.entries(steps).forEach(([key, el]) => {
    el.classList.toggle("hidden", key !== name);
  });
}

function setLoading(button, loading, busyText) {
  button.disabled = loading;
  button.classList.toggle("loading", loading);
  const label = button.querySelector(".btn-label");
  if (loading) {
    label.dataset.text = label.textContent;
    label.textContent = busyText;
  } else if (label.dataset.text) {
    label.textContent = label.dataset.text;
  }
}

function flagInvalid(input, errorEl, message) {
  input.classList.remove("invalid");
  void input.offsetWidth; // restart the shake animation
  input.classList.add("invalid");
  errorEl.textContent = message;
  input.focus();
}

function clearInvalid(input, errorEl) {
  input.classList.remove("invalid");
  errorEl.textContent = "";
}

// ---------- invite detection ----------

function detectInvite() {
  const params = new URLSearchParams(location.search);
  const token = params.get("invite") || params.get("token");
  const workspace = params.get("workspace");
  if (!token && !workspace) return null;
  return { token: token || "", workspace: workspace || "" };
}

pendingInvite = detectInvite();
if (pendingInvite && pendingInvite.token) {
  try {
    sessionStorage.setItem("aa.pendingInvite", JSON.stringify(pendingInvite));
  } catch (e) { /* storage unavailable; in-memory copy still works */ }
} else {
  try {
    const saved = sessionStorage.getItem("aa.pendingInvite");
    if (saved) pendingInvite = JSON.parse(saved);
  } catch (e) { /* ignore */ }
}

// ---------- step 1: email -> request code ----------

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

emailForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = emailInput.value.trim();

  if (!email) {
    flagInvalid(emailInput, emailError, "Enter your email address.");
    return;
  }
  if (!EMAIL_RE.test(email)) {
    flagInvalid(emailInput, emailError, "That doesn't look like a valid email address.");
    return;
  }

  clearInvalid(emailInput, emailError);
  signedInEmail = email;

  if (useSupabase) {
    setLoading(emailSubmit, true, "Sending…");
    try {
      await sendMagicLink();
      setLoading(emailSubmit, false);
      showStep("magic");
      startMagicCountdown();
    } catch (err) {
      setLoading(emailSubmit, false);
      flagInvalid(emailInput, emailError, friendlyAuthError(err));
    }
    return;
  }

  setLoading(emailSubmit, true, "Sending…");

  try {
    const data = await api("/auth/email-code/request", {
      method: "POST",
      body: JSON.stringify({
        email: email,
        invitation_token: pendingInvite && pendingInvite.token ? pendingInvite.token : undefined,
      }),
    });
    setLoading(emailSubmit, false);
    showStep("code");
    clearOtp();
    startResendCountdown();
    // Local dev only: backend returns the code when AUTH_CODE_DEV_DELIVERY=true.
    if (data.dev_code) prefillOtp(data.dev_code);
    otpBoxes[0].focus();
  } catch (err) {
    setLoading(emailSubmit, false);
    if (err.status === 429) {
      flagInvalid(emailInput, emailError, err.message);
    } else {
      flagInvalid(emailInput, emailError, err.message || "Could not send a code. Try again.");
    }
  }
});

emailInput.addEventListener("input", () => clearInvalid(emailInput, emailError));

// ---------- magic-link step (Supabase mode) ----------

function friendlyAuthError(err) {
  const msg = (err && err.message) || "Something went wrong. Try again.";
  if (/rate limit|too many|security purposes/i.test(msg)) {
    return "Too many attempts — wait a moment and try again.";
  }
  if (/invalid.*email|email.*invalid/i.test(msg)) {
    return "That doesn't look like a valid email address.";
  }
  return msg;
}

let magicTimer = null;
const magicResendBtn = document.getElementById("magicResendBtn");
const magicError = document.getElementById("magicError");

function startMagicCountdown() {
  stopMagicCountdown();
  let left = RESEND_SECONDS;
  magicResendBtn.disabled = true;
  magicResendBtn.innerHTML = 'Send a new link in <span id="magicCount">' + left + "</span>&nbsp;s";
  magicTimer = setInterval(() => {
    left -= 1;
    const el = document.getElementById("magicCount");
    if (left <= 0) {
      stopMagicCountdown();
      magicResendBtn.disabled = false;
      magicResendBtn.textContent = "Send a new link";
      return;
    }
    if (el) el.textContent = left;
  }, 1000);
}

function stopMagicCountdown() {
  if (magicTimer) clearInterval(magicTimer);
  magicTimer = null;
}

magicResendBtn.addEventListener("click", async () => {
  if (magicResendBtn.disabled || !signedInEmail) return;
  magicError.textContent = "";
  startMagicCountdown();
  try {
    await sendMagicLink();
  } catch (err) {
    magicError.textContent = friendlyAuthError(err);
  }
});

document.getElementById("magicBackBtn").addEventListener("click", () => {
  showStep("email");
  emailInput.focus();
});

// ---------- step 2: 6-box code ----------

function clearOtp() {
  otpBoxes.forEach((box) => {
    box.value = "";
    box.classList.remove("invalid");
  });
  codeError.textContent = "";
}

function prefillOtp(code) {
  String(code).replace(/\D/g, "").slice(0, 6).split("").forEach((ch, j) => {
    if (otpBoxes[j]) otpBoxes[j].value = ch;
  });
}

function otpValue() {
  return otpBoxes.map((b) => b.value).join("");
}

otpBoxes.forEach((box, i) => {
  box.addEventListener("input", () => {
    box.value = box.value.replace(/\D/g, "").slice(-1);
    clearInvalid(box, codeError);
    if (box.value && i < otpBoxes.length - 1) otpBoxes[i + 1].focus();
    if (otpValue().length === 6) codeSubmit.focus();
  });

  box.addEventListener("keydown", (e) => {
    if (e.key === "Backspace" && !box.value && i > 0) {
      otpBoxes[i - 1].focus();
      otpBoxes[i - 1].select();
    }
  });

  box.addEventListener("paste", (e) => {
    const text = (e.clipboardData.getData("text") || "").replace(/\D/g, "");
    if (!text) return;
    e.preventDefault();
    text.slice(0, 6).split("").forEach((ch, j) => {
      if (otpBoxes[j]) otpBoxes[j].value = ch;
    });
    const next = Math.min(text.length, 5);
    otpBoxes[next].focus();
    if (text.length === 6) codeSubmit.focus();
  });
});

// ---------- resend countdown ----------

function startResendCountdown() {
  stopResendCountdown();
  let left = RESEND_SECONDS;
  resendBtn.disabled = true;
  resendBtn.innerHTML = 'Send a new code in <span id="resendCount">' + left + "</span>&nbsp;s";
  resendTimer = setInterval(() => {
    left -= 1;
    const el = document.getElementById("resendCount");
    if (left <= 0) {
      stopResendCountdown();
      resendBtn.disabled = false;
      resendBtn.textContent = "Send a new code";
      return;
    }
    if (el) el.textContent = left;
  }, 1000);
}

function stopResendCountdown() {
  if (resendTimer) clearInterval(resendTimer);
  resendTimer = null;
}

resendBtn.addEventListener("click", async () => {
  if (resendBtn.disabled || !signedInEmail) return;
  startResendCountdown();
  clearOtp();
  try {
    const data = await api("/auth/email-code/request", {
      method: "POST",
      body: JSON.stringify({
        email: signedInEmail,
        invitation_token: pendingInvite && pendingInvite.token ? pendingInvite.token : undefined,
      }),
    });
    if (data.dev_code) prefillOtp(data.dev_code);
  } catch (err) {
    flagInvalid(otpBoxes[0], codeError, err.message || "Could not resend the code.");
  }
  otpBoxes[0].focus();
});

document.getElementById("backToEmail").addEventListener("click", () => {
  showStep("email");
  emailInput.focus();
});

// ---------- step 2 submit -> verify ----------

codeForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const code = otpValue();

  if (code.length < 6) {
    const firstEmpty = otpBoxes.find((b) => !b.value) || otpBoxes[0];
    flagInvalid(firstEmpty, codeError, "Enter the 6-digit code from your email.");
    return;
  }

  setLoading(codeSubmit, true, "Verifying…");
  try {
    const data = await api("/auth/email-code/verify", {
      method: "POST",
      body: JSON.stringify({
        email: signedInEmail,
        code: code,
        invitation_token: pendingInvite && pendingInvite.token ? pendingInvite.token : undefined,
      }),
    });
    accessToken = data.access_token;
    signedInEmail = (data.user && data.user.email) || signedInEmail;
    currentUserId = (data.user && data.user.id) || null;
    setLoading(codeSubmit, false);
    stopResendCountdown();

    if (data.joined_workspace) {
      // Invited through the link: straight into that workspace.
      pendingInvite = null;
      try { sessionStorage.removeItem("aa.pendingInvite"); } catch (err) { /* ignore */ }
      enterApp(data.joined_workspace.id);
      return;
    }
    await showWorkspaceChooser();
  } catch (err) {
    setLoading(codeSubmit, false);
    const firstBox = otpBoxes.find((b) => b.value) || otpBoxes[0];
    flagInvalid(firstBox, codeError, err.message || "That code didn't work. Try again.");
  }
});

// ---------- step 3: choose a workspace ----------

async function showWorkspaceChooser() {
  signedInAs.textContent = signedInEmail;
  try {
    myWorkspaces = await api("/workspaces");
  } catch (err) {
    myWorkspaces = [];
  }
  renderWorkspaces();
  showStep("workspace");
}

function renderWorkspaces() {
  workspaceList.innerHTML = "";
  myWorkspaces.forEach((ws) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ws-item";
    const initials = (ws.name || "?").replace(/[^A-Za-z0-9 ]/g, "").split(/\s+/).filter(Boolean)
      .slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";
    btn.innerHTML =
      '<span class="ws-avatar">' + initials + "</span>" +
      '<span><span class="ws-name"></span><span class="ws-meta"></span></span>';
    btn.querySelector(".ws-name").textContent = ws.name;
    const roleLabel = ws.owner_id && currentUserId && ws.owner_id === currentUserId ? "Owner" : "Member";
    btn.querySelector(".ws-meta").textContent = roleLabel;
    btn.addEventListener("click", () => enterApp(ws.id));
    workspaceList.appendChild(btn);
  });
}

let currentUserId = null;

document.getElementById("createWorkspaceBtn").addEventListener("click", () => {
  showStep("name");
  wsNameInput.focus();
});

document.getElementById("signOutBtn").addEventListener("click", () => {
  stopResendCountdown();
  stopMagicCountdown();
  clearOtp();
  emailInput.value = "";
  wsNameInput.value = "";
  signedInEmail = "";
  accessToken = null;
  try {
    localStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem("aa.pendingInvite");
  } catch (e) { /* ignore */ }
  pendingInvite = null;
  showStep("email");
  emailInput.focus();
});

// ---------- step 4: name your workspace ----------

nameForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = wsNameInput.value.trim();

  if (!name) {
    flagInvalid(wsNameInput, nameError, "Give your workspace a name.");
    return;
  }

  clearInvalid(wsNameInput, nameError);
  setLoading(nameSubmit, true, "Creating…");

  try {
    const ws = await api("/workspaces", {
      method: "POST",
      body: JSON.stringify({ name: name }),
    });
    currentWorkspace = ws;
    myWorkspaces.unshift(ws);
    setLoading(nameSubmit, false);
    showInviteStep(ws);
  } catch (err) {
    setLoading(nameSubmit, false);
    flagInvalid(wsNameInput, nameError, err.message || "Could not create the workspace.");
  }
});

wsNameInput.addEventListener("input", () => clearInvalid(wsNameInput, nameError));

// ---------- step 5: invite your team ----------

function inviteLinkFor(ws) {
  return (
    location.origin + "/login-page/index.html" +
    "?invite=" + ws.inviteToken + "&workspace=" + encodeURIComponent(ws.name)
  );
}

async function showInviteStep(ws) {
  inviteWsName.textContent = ws.name;
  inviteLinkInput.value = "Generating…";
  copyLinkLabel.textContent = "Copy link";
  copyLinkBtn.classList.remove("copied");
  showStep("invite");

  try {
    // Unique, server-issued, single-use link for this workspace.
    const created = await api("/workspaces/" + ws.id + "/invitations/link", { method: "POST" });
    inviteLinkInput.value =
      location.origin + "/login-page/index.html" +
      "?invite=" + encodeURIComponent(created.token) +
      "&workspace=" + encodeURIComponent(ws.name);
  } catch (err) {
    inviteLinkInput.value = "Could not generate a link — try Skip for now and create one from the app.";
  }
  inviteLinkInput.focus();
  inviteLinkInput.select();
}

copyLinkBtn.addEventListener("click", async () => {
  inviteLinkInput.select();
  let ok = false;
  try {
    await navigator.clipboard.writeText(inviteLinkInput.value);
    ok = true;
  } catch (err) {
    ok = document.execCommand("copy");
  }
  if (ok) {
    copyLinkLabel.textContent = "Copied!";
    copyLinkBtn.classList.add("copied");
    setTimeout(() => {
      copyLinkLabel.textContent = "Copy link";
      copyLinkBtn.classList.remove("copied");
    }, 2000);
  }
});

document.getElementById("skipInviteBtn").addEventListener("click", () => {
  if (currentWorkspace) enterApp(currentWorkspace.id);
});

// Match the screenshot: cursor starts in the email field.
emailInput.focus();
