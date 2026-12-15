"""
Identity dependency.

AgentArena does NOT build login/signup. An existing auth provider issues
access tokens. This module validates incoming JWTs and resolves the internal
user. Configure via .env:

  AUTH_MODE=disabled   -> local dev/tests only, uses DEV_USER_ID
  AUTH_MODE=jwt        -> validate with AUTH_JWKS_URL (RS256) or AUTH_SECRET (HS256)

Required provider config for jwt mode:
  AUTH_JWKS_URL, AUTH_ISSUER, AUTH_AUDIENCE  (or AUTH_SECRET for HS256)
"""
from __future__ import annotations

import uuid

from fastapi import Depends, Request
from jose import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import unauthorized
from app.database.session import get_db
from app.models.workspace import User
from app.security.token import decode_and_validate_token

settings = get_settings()


async def get_or_create_internal_user(db: AsyncSession, external_id: str, email: str | None, display_name: str = "") -> User:
    result = await db.execute(select(User).where(User.external_id == external_id))
    user = result.scalar_one_or_none()
    if user is None and email:
        # Same person may already exist under a different external_id format
        # (e.g. an old token whose sub was the internal UUID recreated the row
        # with external_id = that UUID after a DB wipe, while email-code login
        # uses "email:<address>"). Email is unique, so reuse that account
        # instead of crashing on the unique-email constraint.
        result = await db.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()
        if user is not None and not user.external_id:
            user.external_id = external_id
    if user is None:
        user = User(external_id=external_id, email=email, display_name=display_name or "")
        db.add(user)
        await db.flush()
    else:
        if email and not user.email:
            user.email = email
        if display_name and not user.display_name:
            user.display_name = display_name
    return user


async def get_current_user(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    if settings.auth_mode == "disabled":
        user = await get_or_create_internal_user(
            db, settings.dev_user_id, settings.dev_user_email, "Dev User"
        )
        await db.commit()
        return user

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise unauthorized("Missing Bearer token")
    token = auth_header.removeprefix("Bearer ").strip()
    payload = decode_and_validate_token(token)
    external_id = payload.get("sub")
    if not external_id:
        raise unauthorized("Token has no subject (sub) claim")
    email = payload.get("email")
    display_name = payload.get("name", "")
    user = await _get_user_for_subject(db, str(external_id), email, display_name)
    await db.commit()
    return user


async def _get_user_for_subject(
    db: AsyncSession, subject: str, email: str | None, display_name: str = ""
) -> User:
    """Resolve a token subject to the internal user.

    Providers send an external subject (matched on external_id). Tokens we
    mint ourselves (email-code sign-in) carry the internal user UUID as sub,
    so try that first; either way an existing account is found by identity,
    never duplicated by email.
    """
    try:
        subject_uuid = uuid.UUID(subject)
    except (ValueError, AttributeError, TypeError):
        subject_uuid = None
    if subject_uuid is not None:
        result = await db.execute(select(User).where(User.id == subject_uuid))
        user = result.scalar_one_or_none()
        if user is not None:
            return user
    return await get_or_create_internal_user(db, subject, email, display_name)


def user_id_str(user: User) -> str:
    return str(user.id)
