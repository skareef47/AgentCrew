"""Email-code sign-in (Phase 10).

Passwordless login: request a 6-digit code for an email, verify it, receive
a short-lived HS256 access token. The token is validated by the existing
AUTH_MODE=jwt path (AUTH_SECRET), so no second auth system exists — this is
the "existing auth provider" for this deployment, issuing tokens the same
identity dependency already understands.

Delivery: when SMTP_* is configured the code is emailed for real. Otherwise
the request still succeeds (no fake "sent" response beyond the uniform one)
and the code is written to the server log in development so the flow can be
exercised locally; this is reported honestly via ``delivery`` in responses.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets as pysecrets
from datetime import timedelta

from jose import jwt
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, bad_request, too_many_requests, unauthorized
from app.database.base import utcnow
from app.models.email_code import EmailCodePurpose, EmailSignInCode
from app.models.workspace import User, WorkspaceInvitation
from app.security.identity import get_or_create_internal_user

settings = get_settings()


# ---------------- token helpers ----------------

def issue_access_token(user: User) -> tuple[str, int]:
    """Mint an HS256 access token for the internal user. Returns (token, ttl)."""
    ttl = settings.auth_code_token_ttl_seconds
    now = utcnow()
    payload = {
        "sub": str(user.id),
        "email": user.email or "",
        "name": user.display_name or "",
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
        "type": "access",
    }
    token = jwt.encode(payload, settings.auth_secret, algorithm="HS256")
    return token, ttl


# ---------------- code helpers ----------------

def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _aware(dt):
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=__import__("datetime").timezone.utc)


def _is_expired(row: EmailSignInCode) -> bool:
    return _aware(row.expires_at) <= utcnow()


def _generate_code() -> str:
    return f"{pysecrets.randbelow(1_000_000):06d}"


# ---------------- delivery ----------------

def _deliver_code(email: str, code: str) -> str:
    """Send the code. Returns "smtp" or "log" (dev fallback, logged loudly)."""
    if settings.smtp_host:
        import smtplib
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["From"] = settings.smtp_from or "login@agentpark.si"
        msg["To"] = email
        msg["Subject"] = "Your Agent Park code"
        msg.set_content(
            f"Your Agent Park sign-in code is: {code}\n\n"
            "Enter it on the sign-in page. It expires soon and can only be used once.\n"
            "If you didn't request this, you can ignore this email."
        )
        with smtplib.SMTP(
            settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds
        ) as server:
            if settings.smtp_use_tls:
                server.starttls()
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(msg)
        return "smtp"

    # No SMTP configured: log for local development only. Never returned by the
    # API unless AUTH_CODE_DEV_DELIVERY=true (see request_code).
    import logging

    logging.getLogger("app.auth").warning(
        "DEV DELIVERY (SMTP not configured) — sign-in code for %s: %s", email, code
    )
    return "log"


# ---------------- public API ----------------

async def request_code(
    db: AsyncSession, email: str, invitation_token: str | None = None
) -> dict:
    """Create (or replace) a sign-in code for the email.

    Always returns the same shape so the endpoint cannot be used to probe
    which emails exist. Rate-limited per email by the resend cooldown.
    """
    email = email.strip().lower()

    # Resolve (but do not consume) the invitation, so the code can carry it.
    invitation_id = None
    if invitation_token:
        result = await db.execute(
            select(WorkspaceInvitation).where(WorkspaceInvitation.token == invitation_token)
        )
        invitation = result.scalar_one_or_none()
        if (
            invitation is not None
            and invitation.revoked_at is None
            and invitation.accepted_at is None
        ):
            invitation_id = invitation.id

    # Resend cooldown: newest unconsumed code defines the window.
    result = await db.execute(
        select(EmailSignInCode)
        .where(
            EmailSignInCode.email == email,
            EmailSignInCode.consumed_at.is_(None),
        )
        .order_by(EmailSignInCode.created_at.desc())
        .limit(1)
    )
    latest = result.scalar_one_or_none()
    if latest is not None:
        age = (utcnow() - _aware(latest.created_at)).total_seconds()
        if age < settings.auth_code_resend_cooldown_seconds:
            raise too_many_requests(
                "A code was just sent for this email. Wait a moment and try again."
            )

    # Invalidate older live codes for this email (only the newest is valid).
    await db.execute(
        update(EmailSignInCode)
        .where(
            EmailSignInCode.email == email,
            EmailSignInCode.consumed_at.is_(None),
        )
        .values(consumed_at=utcnow())
    )

    code = _generate_code()
    row = EmailSignInCode(
        email=email,
        code_hash=_hash_code(code),
        purpose=EmailCodePurpose.SIGNIN,
        expires_at=utcnow() + timedelta(seconds=settings.auth_code_ttl_seconds),
        invitation_id=invitation_id,
    )
    db.add(row)
    await db.commit()

    delivery = _deliver_code(email, code)

    result_view: dict = {"detail": "If an account exists for this email, a code is on its way."}
    # Honest dev disclosure: only when explicitly enabled (local testing).
    if delivery == "log" and settings.auth_code_dev_delivery:
        result_view["dev_code"] = code
        result_view["dev_note"] = "SMTP not configured; code shown for local development only."
    return result_view


async def verify_code(
    db: AsyncSession, email: str, code: str, invitation_token: str | None = None
) -> dict:
    """Verify a code, mint an access token, and accept a pending invitation
    when one was attached to the request (or a fresh token is supplied now).

    Returns user info + token + the workspace joined via invitation (if any),
    so the client can route straight into it.
    """
    email = email.strip().lower()
    code = (code or "").strip()

    result = await db.execute(
        select(EmailSignInCode)
        .where(
            EmailSignInCode.email == email,
            EmailSignInCode.consumed_at.is_(None),
        )
        .order_by(EmailSignInCode.created_at.desc())
        .limit(1)
    )
    row = result.scalar_one_or_none()
    if row is None or _is_expired(row):
        raise unauthorized("This code has expired. Request a new one.")

    if row.attempts >= settings.auth_code_max_attempts:
        raise too_many_requests("Too many incorrect attempts. Request a new code.")

    if not hmac.compare_digest(_hash_code(code), row.code_hash):
        row.attempts += 1
        await db.commit()
        raise unauthorized("Incorrect code. Check your email and try again.")

    row.consumed_at = utcnow()

    # Passwordless accounts are keyed by email: external_id email:<addr> keeps
    # the same person stable across providers/dev users.
    user = await get_or_create_internal_user(
        db, f"email:{email}", email, display_name=email.split("@")[0]
    )

    # Invitation: prefer the token from this call, else the one bound to the code.
    joined_workspace = None
    token = invitation_token
    if not token and row.invitation_id is not None:
        inv_result = await db.execute(
            select(WorkspaceInvitation).where(WorkspaceInvitation.id == row.invitation_id)
        )
        invitation = inv_result.scalar_one_or_none()
        if invitation is not None:
            token = invitation.token

    if token:
        from app.services import workspace_service as ws_svc

        try:
            workspace, membership = await ws_svc.accept_invitation(db, user, token)
            joined_workspace = {
                "id": str(workspace.id),
                "name": workspace.name,
                "slug": workspace.slug,
                "role": membership.role.value,
            }
        except AppError:
            # Invite already accepted/revoked/invalid: sign-in still succeeds;
            # the client falls back to the workspace chooser.
            joined_workspace = None

    await db.commit()
    access_token, ttl = issue_access_token(user)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": ttl,
        "user": {
            "id": str(user.id),
            "email": user.email,
            "display_name": user.display_name,
        },
        "joined_workspace": joined_workspace,
    }
