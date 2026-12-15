"""Schemas for passwordless email-code sign-in (Phase 10)."""
from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _normalize_email(value: str) -> str:
    value = value.strip().lower()
    if not EMAIL_RE.match(value):
        raise ValueError("invalid email address")
    return value


class CodeRequestIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    invitation_token: str | None = Field(default=None, max_length=255)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return _normalize_email(v)


class CodeVerifyIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    code: str = Field(min_length=4, max_length=12)
    invitation_token: str | None = Field(default=None, max_length=255)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return _normalize_email(v)

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        digits = re.sub(r"\D", "", v or "")
        if len(digits) != 6:
            raise ValueError("code must be 6 digits")
        return digits


class UserOut(BaseModel):
    id: str
    email: str | None = None
    display_name: str = ""


class JoinedWorkspaceOut(BaseModel):
    id: str
    name: str
    slug: str
    role: str


class CodeRequestOut(BaseModel):
    detail: str
    # Present only in explicit local-dev delivery mode (see auth_service).
    dev_code: str | None = None
    dev_note: str | None = None


class CodeVerifyOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut
    joined_workspace: JoinedWorkspaceOut | None = None
