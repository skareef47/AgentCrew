// Supabase magic-link callback.
//
// Flow: the email link lands here with the session in the URL fragment
// (implicit) — supabase-js parses and stores it automatically. We then:
//   1. read the session ONCE (guarded against duplicate processing),
//   2. persist the access token where the main app expects it,
//   3. if an invite token rode along (?invite=...), accept it against the
//      backend so the user joins that workspace directly,
//   4. redirect into the app — to the invited/joined workspace, else the
//      saved one, else the app's own default resolution.
// Expired/invalid links and any failure land back on the login page with a
// friendly message, never a dead end. Redirect targets are fixed app paths
// only (no open redirects).

const API_BASE = window.AGENTARENA_API_BASE || "http://localhost:8000/api/v1";
const TOKEN_KEY = "aa.authToken";
const APP_URL = new URL("../index.html", location.href).href;

const titleEl = document.getElementById("cbTitle");
const messageEl = document.getElementById("cbMessage");
const errorEl = document.getElementById("cbError");
const actionsEl = document.getElementById("cbActions");

let processed = false;

function fail(message) {
  titleEl.textContent = "That link didn't work";
  messageEl.textContent = "Magic links expire after a while and can only be used once.";
  errorEl.textContent = message;
  actionsEl.style.display = "flex";
}

document.getElementById("cbRetryBtn").addEventListener("click", () => {
  location.href = "index.html";
});
document.getElementById("cbBackBtn").addEventListener("click", () => {
  location.href = "index.html";
});

async function backendAcceptInvite(token, inviteToken) {
  const resp = await fetch(API_BASE + "/workspaces/accept-invitation", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: "Bearer " + token,
    },
    body: JSON.stringify({ token: inviteToken }),
  });
  if (!resp.ok) return null;
  return resp.json();
}

async function run() {
  if (processed) return;
  processed = true;

  const cfg = window.SUPABASE_CONFIG || {};
  if (!cfg.url || !cfg.anonKey || !window.supabase) {
    fail("Supabase is not configured on this page.");
    return;
  }

  // Error params Supabase appends for expired/invalid links.
  const params = new URLSearchParams(location.search);
  const hashParams = new URLSearchParams(location.hash.replace(/^#/, ""));
  const errCode = params.get("error_code") || hashParams.get("error_code") || params.get("error");
  if (errCode) {
    fail("This sign-in link has expired or was already used. Request a new one.");
    return;
  }

  const supabase = window.supabase.createClient(cfg.url, cfg.anonKey, {
    auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
  });

  // The library consumes the URL fragment and establishes the session.
  const { data, error } = await supabase.auth.getSession();
  const session = data && data.session;
  if (error || !session) {
    fail("We couldn't verify that link. Request a new one to continue.");
    return;
  }

  const accessToken = session.access_token;
  try {
    localStorage.setItem(TOKEN_KEY, accessToken);
  } catch (e) { /* storage unavailable */ }

  // Invite intent: ?invite=... on this callback URL (set when the magic
  // link was requested from an invite link), else the saved pending invite.
  let inviteToken = params.get("invite") || "";
  let inviteWsName = params.get("workspace_name") || "";
  if (!inviteToken) {
    try {
      const saved = JSON.parse(sessionStorage.getItem("aa.pendingInvite") || "null");
      if (saved) {
        inviteToken = saved.token || "";
        inviteWsName = saved.workspace || "";
      }
    } catch (e) { /* ignore */ }
  }

  let targetWorkspaceId = null;
  if (inviteToken) {
    const joined = await backendAcceptInvite(accessToken, inviteToken);
    if (joined && joined.workspace) targetWorkspaceId = joined.workspace.id;
    // If the invite is stale/already accepted, fall through to the chooser
    // behavior of the app rather than erroring.
    try { sessionStorage.removeItem("aa.pendingInvite"); } catch (e) { /* ignore */ }
  }

  if (!targetWorkspaceId) {
    try { targetWorkspaceId = localStorage.getItem("aa.workspaceId") || null; } catch (e) {}
  }

  titleEl.textContent = "You're signed in";
  messageEl.textContent = "Taking you to your workspace…";
  location.replace(APP_URL + (targetWorkspaceId ? "?workspace=" + encodeURIComponent(targetWorkspaceId) : ""));
}

run().catch(() => fail("Something went wrong signing you in. Request a new link."));
