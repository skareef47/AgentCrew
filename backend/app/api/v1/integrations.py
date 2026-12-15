"""Phase 7 API: external integrations (OAuth + static tokens).

Route shape:
  /api/v1/integrations/providers                     catalog + honest config state
  /api/v1/workspaces/{id}/integrations               connected accounts
  /api/v1/workspaces/{id}/integrations/oauth/{provider}/start
  /api/v1/integrations/oauth/{provider}/callback     browser redirect (no bearer)
  /api/v1/workspaces/{id}/integrations/{iid}         detail
  /api/v1/workspaces/{id}/integrations/{iid}/verify
  /api/v1/workspaces/{id}/integrations/{iid}/refresh
  /api/v1/workspaces/{id}/integrations/status

No route ever returns a provider token.
"""
import uuid
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.workspace import User
from app.schemas.integration import ApiKeyConnectIn, IntegrationOut, OAuthStartIn, OAuthStartOut
from app.security.identity import get_current_user
from app.services import integration_service as svc

router = APIRouter(tags=["integrations"])


@router.get("/integrations/providers")
async def list_providers(current_user: User = Depends(get_current_user)):
    return svc.provider_catalog()


@router.get("/workspaces/{workspace_id}/integrations", response_model=list[IntegrationOut])
async def list_integrations(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = await svc.list_integrations(db, workspace_id, current_user)
    return [IntegrationOut.from_row(row) for row in rows]


@router.get("/workspaces/{workspace_id}/integrations/status")
async def integrations_status(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.integrations_status(db, workspace_id, current_user)


@router.post(
    "/workspaces/{workspace_id}/integrations/oauth/{provider}/start",
    response_model=OAuthStartOut,
)
async def start_oauth(
    workspace_id: uuid.UUID,
    provider: str,
    payload: OAuthStartIn | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.start_oauth(
        db,
        workspace_id,
        current_user,
        provider,
        frontend_redirect=(payload.frontend_redirect if payload else ""),
    )


@router.post(
    "/workspaces/{workspace_id}/integrations/{provider}/token",
    response_model=IntegrationOut,
    status_code=status.HTTP_201_CREATED,
)
async def connect_with_token(
    workspace_id: uuid.UUID,
    provider: str,
    payload: ApiKeyConnectIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await svc.connect_api_key(
        db,
        workspace_id,
        current_user,
        provider,
        token=payload.token,
        config=payload.config,
        account_label=payload.account_label,
    )
    return IntegrationOut.from_row(row)


@router.get("/integrations/oauth/{provider}/callback")
async def oauth_callback(
    provider: str,
    db: AsyncSession = Depends(get_db),
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
):
    """Provider redirect target. The browser has no bearer token, so the
    single-use `state` row is the authorization binding."""
    if error:
        return RedirectResponse(
            url=_callback_redirect(provider, ok=False, error=error_description or error),
            status_code=status.HTTP_302_FOUND,
        )
    if not code or not state:
        return RedirectResponse(
            url=_callback_redirect(provider, ok=False, error="Missing code or state"),
            status_code=status.HTTP_302_FOUND,
        )
    try:
        integration = await svc.complete_oauth(db, provider, code=code, state_value=state)
    except Exception as exc:  # surface the real reason, never a fake success
        message = getattr(exc, "message", None) or str(exc)
        return RedirectResponse(
            url=_callback_redirect(provider, ok=False, error=message),
            status_code=status.HTTP_302_FOUND,
        )
    return RedirectResponse(
        url=_callback_redirect(
            provider, ok=True, integration_id=str(integration.id)
        ),
        status_code=status.HTTP_302_FOUND,
    )


def _callback_redirect(
    provider: str, *, ok: bool, integration_id: str = "", error: str = ""
) -> str:
    """Redirect to the SPA when a frontend is configured, else to a plain
    result endpoint that renders the same information as JSON."""
    from app.core.config import get_settings

    frontend = (get_settings().integrations_frontend_redirect_url or "").rstrip("/")
    params = {"provider": provider, "status": "connected" if ok else "error"}
    if integration_id:
        params["integration_id"] = integration_id
    if error:
        params["message"] = error[:400]
    if frontend:
        return f"{frontend}?{urlencode(params)}"
    return f"/api/v1/integrations/oauth/{provider}/result?{urlencode(params)}"


@router.get("/integrations/oauth/{provider}/result")
async def oauth_result(
    provider: str,
    status_value: str = Query(default="", alias="status"),
    integration_id: str = Query(default=""),
    message: str = Query(default=""),
):
    return {
        "provider": provider,
        "status": status_value or "unknown",
        "integration_id": integration_id or None,
        "message": message or None,
    }


@router.get("/workspaces/{workspace_id}/integrations/{integration_id}", response_model=IntegrationOut)
async def get_integration(
    workspace_id: uuid.UUID,
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await svc.get_integration(db, workspace_id, current_user, integration_id)
    return IntegrationOut.from_row(row)


@router.post(
    "/workspaces/{workspace_id}/integrations/{integration_id}/verify",
    response_model=IntegrationOut,
)
async def verify_integration(
    workspace_id: uuid.UUID,
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await svc.verify(db, workspace_id, current_user, integration_id)
    return IntegrationOut.from_row(row)


@router.post(
    "/workspaces/{workspace_id}/integrations/{integration_id}/refresh",
    response_model=IntegrationOut,
)
async def refresh_integration(
    workspace_id: uuid.UUID,
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await svc.refresh(db, workspace_id, current_user, integration_id)
    return IntegrationOut.from_row(row)


@router.delete(
    "/workspaces/{workspace_id}/integrations/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def disconnect_integration(
    workspace_id: uuid.UUID,
    integration_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.disconnect(db, workspace_id, current_user, integration_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
