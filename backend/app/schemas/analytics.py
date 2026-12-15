"""Phase 8 schemas: analytics reports and snapshots.

The report body is returned as an open dict because its shape is versioned by
`schema_version` and mirrors exactly what was stored in a snapshot. Snapshot
metadata is typed so list/detail responses stay stable.
"""
import uuid
from datetime import datetime

from pydantic import BaseModel

from app.models.analytics import SnapshotPeriod


class SnapshotOut(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    period: SnapshotPeriod
    period_start: datetime
    period_end: datetime
    schema_version: str
    generated_by_id: uuid.UUID | None
    created_at: datetime

    @classmethod
    def from_row(cls, row) -> "SnapshotOut":
        return cls(
            id=row.id,
            workspace_id=row.workspace_id,
            period=row.period,
            period_start=row.period_start,
            period_end=row.period_end,
            schema_version=row.schema_version,
            generated_by_id=row.generated_by_id,
            created_at=row.created_at,
        )


class SnapshotDetailOut(SnapshotOut):
    metrics: dict

    @classmethod
    def from_row(cls, row) -> "SnapshotDetailOut":
        base = SnapshotOut.from_row(row)
        return cls(**base.model_dump(), metrics=dict(row.metrics or {}))


class SnapshotCreate(BaseModel):
    days: int | None = None
    start: datetime | None = None
    end: datetime | None = None
    period: SnapshotPeriod = SnapshotPeriod.MANUAL
