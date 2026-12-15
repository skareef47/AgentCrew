# Supabase magic-link authentication — setup guide

Passwordless sign-in: user enters email → Supabase sends a magic link →
Brevo delivers it (Supabase SMTP) → clicking the link verifies the user →
session token → FastAPI validates the Supabase JWT → workspace.

**Credentials stay where they belong:** Brevo SMTP keys live only in the
Supabase dashboard. The frontend uses the public anon key. The backend
verifies JWTs against Supabase's JWKS. No service-role key anywhere near
the frontend.

---

## 1. Supabase dashboard (one-time)

Project: use your existing project. In **Authentication → Sign In / Up**:

1. Enable the **Email** provider.
2. Turn on **"Allow new users to sign up"** (magic link creates the account).
3. Passwordless is the default for email links — no password fields appear.

### URL configuration (Authentication → URL Configuration)

- **Site URL:** your production app URL when you have one. For local dev:
  `http://localhost:5500/` (adjust to your dev server origin).
- **Redirect URLs** (add each):
  - `http://localhost:5500/login-page/callback.html`
  - `http://localhost:5500/**` (covers local variants)
  - your production `https://<your-domain>/login-page/callback.html`

The `emailRedirectTo` sent by the frontend must match one of these.

### SMTP (Authentication → Emails → SMTP Settings)

- Host: `smtp-relay.brevo.com`, Port: `587`
- Username/password: your Brevo SMTP login + generated SMTP key
  (entered in the dashboard only — never in this repo)
- Sender name: `Agentcrew`, Sender email: `lmmsa245@gmail.com`
- ⚠️ **Brevo requirement:** the sender email (or its domain) must be a
  **verified sender** in Brevo (Senders & IPs → Senders). Unverified
  senders are rejected by Brevo and the magic link never arrives.

### Magic Link email template (Authentication → Emails → Templates → Magic Link)

- Subject: `Sign in to Agentcrew`
- Body (keep `{{ .ConfirmationURL }}` exactly as-is):

```html
<h2>Welcome to Agentcrew!</h2>
<p>You requested to sign in to your Agentcrew workspace.</p>
<p>Click the button below to securely access your account.</p>
<p><a href="{{ .ConfirmationURL }}" style="display:inline-block;padding:14px 28px;background:#1c1c1e;color:#ffffff;text-decoration:none;border-radius:12px;font-family:Arial,sans-serif;">Sign in to Agentcrew</a></p>
<p>This link can only be used once. If you didn't request this sign-in link, you can safely ignore this email.</p>
<p>— Agentcrew Team</p>
```

- **OTP length:** the template uses the link, not a code. If you ever
  switch to OTP codes, set OTP length to 6 under the Email provider.

---

## 2. Frontend config (`login-page/config.js`)

```js
window.SUPABASE_CONFIG = {
  url: "https://<project-ref>.supabase.co",
  anonKey: "<anon/publishable key from Project Settings → API>",
};
```

Both empty (default) = built-in email-code sign-in (Phase 10 backend) is
used instead. The anon key is public by design; never add the
`service_role` key here.

---

## 3. Backend config (`backend/.env`)

```env
AUTH_MODE=jwt
AUTH_JWKS_URL=https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
AUTH_ISSUER=https://<project-ref>.supabase.co/auth/v1
AUTH_AUDIENCE=authenticated
```

- New Supabase projects sign tokens with **ES256** (legacy: RS256). The
  backend verifier (`app/security/token.py`) selects the key type from
  each token's `alg` header — no config needed per project age.
- With JWKS set, tokens are verified by signature + issuer + audience +
  expiry. The `sub` claim is the Supabase user UUID; the backend maps it
  to the internal user by `external_id` (created on first sign-in).
- Leave `AUTH_SECRET` empty in Supabase mode (HS256 secret mode is only
  for local email-code testing).

### Switching modes

| Mode | Frontend | Backend |
|------|----------|---------|
| Supabase magic link | `config.js` URL + anonKey filled | `AUTH_MODE=jwt` + JWKS vars above |
| Email-code (local) | `config.js` empty | `AUTH_MODE=jwt` + `AUTH_SECRET=...` + `AUTH_CODE_DEV_DELIVERY=true` |
| Dev no-auth | `config.js` empty | `AUTH_MODE=disabled` (tests only) |

---

## 4. Flow notes

- **Invite links:** opening `login-page/index.html?invite=<token>` then
  requesting a magic link carries the invite through the callback URL; on
  return, the callback accepts the invitation against the backend and
  lands the user directly in that workspace.
- **Resend:** the "Check your inbox" step has a 30 s countdown before
  "Send a new link" enables (Supabase also rate-limits per email).
- **Expired/reused links:** the callback shows a friendly error with
  "Request a new link" / "Back to sign in" — no dead ends, no open redirects.
- **Tokens are never logged**; the callback clears invite intent from
  session storage after use.

## 5. Not yet configured (needs you)

1. Paste the project URL + anon key into `login-page/config.js`.
2. Add redirect URLs + Brevo SMTP in the Supabase dashboard (above),
   and verify the sender in Brevo.
3. Set the three backend env vars and restart the API.
4. Send yourself a magic link locally and confirm delivery end-to-end —
   delivery is only "done" once a real email arrives.
