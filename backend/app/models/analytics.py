"""Phase 8 models: analytics snapshots.

A snapshot is a *recorded* recomputation of the workspace's metrics at a point
in time. Trends are read from these rows only — there is no interpolation,
back-fill or synthesised history. If a workspace has no snapshots, the trend
endpoint says so rather than inventing a series.

The metrics payload is the same structure the live report returns, so a
snapshot and a live report are directly comparable.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Enum as SAEnum
from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, new_uuid


class SnapshotPeriod(str, enum.Enum):
    DAILY = "daily"
    MANUAL = "manual"


class AnalyticsSnapshot(Base, TimestampMixin):
    __tablename__ = "analytics_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "period", "period_start", name="uq_snapshot_workspace_period_start"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    period: Mapped[SnapshotPeriod] = mapped_column(
        SAEnum(SnapshotPeriod, name="analytics_snapshot_period"),
        nullable=False,
        default=SnapshotPeriod.DAILY,
        index=True,
    )
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Full report body, identical in shape to GET /analytics/overview.
    metrics: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    generated_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Which server version produced it, so an old snapshot is recognisable.
    schema_version: Mapped[str] = mapped_column(String(20), nullable=False, default="1")
