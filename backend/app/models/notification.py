"""Push devices for the mobile approval app.

A device row is one installed mobile app (or a webhook endpoint) that can
receive push notifications for one user. The push token is the device's
address at the push provider; it is never returned by the API (a token is
enough to push to that phone, so the list endpoint exposes a masked suffix
only).

Nothing here stores message content: a notification is a short summary of an
action waiting for a decision, sent when it is created.
"""
import enum
import uuid

from sqlalchemy import Boolean, Enum as SAEnum, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, new_uuid


class PushProvider(str, enum.Enum):
    # Expo push service: one endpoint for Android (FCM) and iOS (APNs).
    EXPO = "expo"
    # Firebase Cloud Messaging HTTP v1, for a native app built on FCM.
    FCM = "fcm"
    # A plain HTTPS endpoint the workspace's own app receives JSON on.
    WEBHOOK = "webhook"


class PushDevice(Base, TimestampMixin):
    __tablename__ = "push_devices"
    __table_args__ = (
        UniqueConstraint("provider", "token", name="uq_push_device_token"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[PushProvider] = mapped_column(
        SAEnum(PushProvider, name="push_provider"), nullable=False
    )
    # ExpoPushToken / FCM registration token / webhook URL.
    token: Mapped[str] = mapped_column(String(512), nullable=False)
    platform: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    device_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
