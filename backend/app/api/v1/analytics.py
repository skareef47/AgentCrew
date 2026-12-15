"""Phase 8 API: analytics overview, snapshots, trends, capability status.

Reads are open to any workspace member. Recording/deleting a snapshot is a
Manager action. Every number returned originates from a real query; costs are
null or explicitly labelled estimates and are never billing data.
"""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.analytics import SnapshotPeriod
from app.models.workspace import User
from app.schemas.analytics import SnapshotCreate, SnapshotDetailOut, SnapshotOut
from app.security.identity import get_current_user
from app.services import analytics_service as svc

router = APIRouter(tags=["analytics"])


@router.get("/workspaces/{workspace_id}/analytics/overview")
async def analytics_overview(
    workspace_id: uuid.UUID,
    days: int | None = Query(default=None, ge=1, le=3650),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.overview(db, workspace_id, current_user, start=start, end=end, days=days)


@router.get("/workspaces/{workspace_id}/analytics/status")
async def analytics_status(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.analytics_status(db, workspace_id, current_user)


@router.get("/workspaces/{workspace_id}/analytics/trend")
async def analytics_trend(
    workspace_id: uuid.UUID,
    limit: int = Query(default=30, ge=1, le=365),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.trend(db, workspace_id, current_user, limit=limit)


@router.post(
    "/workspaces/{workspace_id}/analytics/snapshots",
    response_model=SnapshotDetailOut,
    status_code=status.HTTP_201_CREATED,
)
async def record_snapshot(
    workspace_id: uuid.UUID,
    payload: SnapshotCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.snapshot_now(
        db,
        workspace_id,
        current_user,
        start=payload.start,
        end=payload.end,
        days=payload.days,
        period=payload.period,
    )


@router.get(
    "/workspaces/{workspace_id}/analytics/snapshots",
    response_model=list[SnapshotOut],
)
async def list_snapshots(
    workspace_id: uuid.UUID,
    limit: int = Query(default=30, ge=1, le=365),
    period: SnapshotPeriod | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_snapshots(db, workspace_id, current_user, limit=limit, period=period)


@router.get(
    "/workspaces/{workspace_id}/analytics/snapshots/{snapshot_id}",
    response_model=SnapshotDetailOut,
)
async def get_snapshot(
    workspace_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_snapshot(db, workspace_id, current_user, snapshot_id)


@router.delete(
    "/workspaces/{workspace_id}/analytics/snapshots/{snapshot_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_snapshot(
    workspace_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_snapshot(db, workspace_id, current_user, snapshot_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
