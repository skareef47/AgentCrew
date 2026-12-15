"""Passwordless email-code sign-in endpoints (Phase 10).

These are the only unauthenticated entry points: request a code, verify it.
Everything after that uses the returned access token through the existing
AUTH_MODE=jwt identity path.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.schemas.auth import CodeRequestIn, CodeRequestOut, CodeVerifyIn, CodeVerifyOut
from app.services import auth_service as svc

router = APIRouter(tags=["auth"])


@router.post("/auth/email-code/request", response_model=CodeRequestOut)
async def request_email_code(payload: CodeRequestIn, db: AsyncSession = Depends(get_db)):
    """Send a 6-digit sign-in code to the email. Uniform response (no account
    probing). Optional invitation_token binds the code to a workspace invite."""
    return await svc.request_code(db, payload.email, payload.invitation_token)


@router.post("/auth/email-code/verify", response_model=CodeVerifyOut)
async def verify_email_code(payload: CodeVerifyIn, db: AsyncSession = Depends(get_db)):
    """Verify the code and mint an access token. If an invitation is attached
    (via token now or at request time), the user joins that workspace and the
    response names it, so the client can route straight in."""
    return await svc.verify_code(db, payload.email, payload.code, payload.invitation_token)
