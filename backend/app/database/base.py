import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(DateTime):
    """A DateTime(timezone=True) that always hands back an aware UTC value.

    SQLite (and some drivers) drop the timezone and return naive datetimes.
    Values are stored as UTC, so a naive result is tagged as UTC on the way
    out: the API then serialises "…+00:00" and a browser in any timezone
    (e.g. IST) shows the correct local time instead of reading UTC as local.
    """

    cache_ok = True

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("timezone", True)
        super().__init__(*args, **kwargs)

    def result_processor(self, dialect, coltype):
        process = super().result_processor(dialect, coltype)
        if dialect.name == "sqlite":
            def to_utc(value):
                if process is not None:
                    value = process(value)
                if isinstance(value, datetime) and value.tzinfo is None:
                    return value.replace(tzinfo=timezone.utc)
                return value
            return to_utc
        return process


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False
    )


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()
