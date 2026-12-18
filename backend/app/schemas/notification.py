"""Push device registration for the mobile approval app."""
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PushDeviceRegister(BaseModel):
    provider: str = Field(description="expo | fcm | webhook")
    token: str = Field(min_length=1, max_length=512)
    platform: str = Field(default="", max_length=20)
    device_name: str = Field(default="", max_length=120)

    @field_validator("provider")
    @classmethod
    def _provider(cls, value: str) -> str:
        value = (value or "").strip().lower()
        if value not in ("expo", "fcm", "webhook"):
            raise ValueError("provider must be expo, fcm or webhook")
        return value

    @field_validator("token")
    @classmethod
    def _token(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("token is required")
        return value


class PushDeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    # Masked: a push token alone is enough to push to that phone.
    token_suffix: str
    platform: str
    device_name: str
    is_active: bool
    created_at: object
