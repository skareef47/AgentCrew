"""Phase 5 schemas: agents, conversation agents, runs, swarms."""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.tools import ALL_TOOL_NAMES
from app.agents.tools import validate_tool_names as _validate_tool_names
from app.models.agent import AgentRunStatus, AgentTaskStatus, SwarmRunStatus


class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=2000)
    system_prompt: str = Field(default="", max_length=20000)
    character: str = Field(default="blob", max_length=60)
    profile_color: str = Field(default="#7c5cff", max_length=20)
    provider: str = Field(default="", max_length=60)
    model: str = Field(default="", max_length=120)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, ge=1, le=16000)
    tools: list[str] = Field(default_factory=list)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be empty")
        return v

    @field_validator("tools")
    @classmethod
    def _tools(cls, v: list[str]) -> list[str]:
        if v is None:
            return []
        return _validate_tool_names(list(v))


class AgentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    system_prompt: str | None = Field(default=None, max_length=20000)
    character: str | None = Field(default=None, max_length=60)
    profile_color: str | None = Field(default=None, max_length=20)
    provider: str | None = Field(default=None, max_length=60)
    model: str | None = Field(default=None, max_length=120)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=16000)
    tools: list[str] | None = None
    is_active: bool | None = None

    @field_validator("tools")
    @classmethod
    def _tools(cls, v):
        if v is None:
            return v
        return _validate_tool_names(list(v))


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    slug: str
    description: str
    system_prompt: str
    character: str
    profile_color: str
    provider: str
    model: str
    temperature: float
    max_tokens: int
    tools: list
    is_active: bool
    system_user_id: uuid.UUID | None
    created_by_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class ConversationAgentCreate(BaseModel):
    agent_id: uuid.UUID
    respond_mode: str = Field(default="mention", pattern="^(mention|always|manual)$")


class ConversationAgentUpdate(BaseModel):
    respond_mode: str | None = Field(default=None, pattern="^(mention|always|manual)$")
    enabled: bool | None = None


class ConversationAgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID
    agent_id: uuid.UUID
    added_by_id: uuid.UUID
    respond_mode: str
    enabled: bool
    created_at: datetime
    updated_at: datetime


class AgentInvoke(BaseModel):
    prompt: str = Field(min_length=1, max_length=20000)
    conversation_id: uuid.UUID | None = None
    linked_task_id: uuid.UUID | None = None
    post_reply: bool = True

    @field_validator("prompt")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("prompt must not be empty")
        return v


class AgentRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    kind: str
    conversation_id: uuid.UUID | None
    trigger_message_id: uuid.UUID | None
    swarm_run_id: uuid.UUID | None
    agent_task_id: uuid.UUID | None
    linked_task_id: uuid.UUID | None
    prompt: str
    status: AgentRunStatus
    result: str
    error: str
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    tools_used: list
    handoff: dict | None = None
    post_reply: bool
    created_by_id: uuid.UUID
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SwarmCreate(BaseModel):
    goal: str = Field(min_length=1, max_length=20000)
    conversation_id: uuid.UUID | None = None
    agent_ids: list[uuid.UUID] = Field(default_factory=list)
    strategy: str = Field(default="plan", max_length=60)

    @field_validator("goal")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("goal must not be empty")
        return v

    @field_validator("agent_ids")
    @classmethod
    def _dedupe(cls, v: list[uuid.UUID]) -> list[uuid.UUID]:
        seen: set[uuid.UUID] = set()
        out: list[uuid.UUID] = []
        for item in v:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out


class AgentTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    swarm_run_id: uuid.UUID
    agent_id: uuid.UUID
    title: str
    instructions: str
    order_index: int
    status: AgentTaskStatus
    result: str
    error: str
    run_id: uuid.UUID | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SwarmRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID | None
    goal: str
    strategy: str
    status: SwarmRunStatus
    result: str
    error: str
    agent_ids: list
    created_by_id: uuid.UUID
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    tasks: list[AgentTaskOut] = []
    tasks: list[AgentTaskOut] = Field(default_factory=list)


class AgentScheduleCreate(BaseModel):
    agent_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    name: str = Field(default="", max_length=200)
    kind: str = Field(default="meeting_notes", max_length=30)
    prompt: str = Field(default="", max_length=20000)
    interval_seconds: int = Field(default=3600, ge=60, le=7 * 24 * 3600)
    # Cron mode (e.g. "0 9 * * 1-5"); when set it replaces the interval.
    cron_expression: str = Field(default="", max_length=100)
    timezone_name: str = Field(default="", max_length=60)
    window_start_hour: int | None = Field(default=None, ge=0, le=23)
    window_end_hour: int | None = Field(default=None, ge=0, le=24)
    window_hours_before: int = Field(default=1, ge=0, le=48)
    window_hours_after: int = Field(default=24, ge=1, le=168)
    is_enabled: bool = True

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        v = (v or "meeting_notes").strip()
        if v not in ("meeting_notes", "custom"):
            raise ValueError("kind must be meeting_notes or custom")
        return v

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return (v or "").strip()

    @field_validator("cron_expression")
    @classmethod
    def _cron(cls, v: str) -> str:
        from app.services.cron_service import CronError, parse_cron

        v = (v or "").strip()
        if not v:
            return ""
        try:
            return parse_cron(v).expression
        except CronError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("timezone_name")
    @classmethod
    def _tz(cls, v: str) -> str:
        from app.services.cron_service import ZoneInfo

        v = (v or "").strip()
        if not v:
            return ""
        if ZoneInfo is None:
            raise ValueError("timezone support is not available on this server")
        try:
            ZoneInfo(v)
        except Exception as exc:
            raise ValueError(f"unknown timezone '{v}'") from exc
        return v

    @model_validator(mode="after")
    def _window(self) -> "AgentScheduleCreate":
        if (
            self.window_start_hour is not None
            and self.window_end_hour is not None
            and self.window_start_hour >= self.window_end_hour
        ):
            raise ValueError("window_start_hour must be before window_end_hour")
        return self


class AgentScheduleUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    prompt: str | None = Field(default=None, max_length=20000)
    interval_seconds: int | None = Field(default=None, ge=60, le=7 * 24 * 3600)
    cron_expression: str | None = Field(default=None, max_length=100)
    timezone_name: str | None = Field(default=None, max_length=60)
    # Explicit null clears an hour window; omit the key to keep it.
    window_start_hour: int | None = Field(default=None, ge=0, le=23)
    window_end_hour: int | None = Field(default=None, ge=0, le=24)
    window_hours_before: int | None = Field(default=None, ge=0, le=48)
    window_hours_after: int | None = Field(default=None, ge=1, le=168)
    is_enabled: bool | None = None

    @field_validator("cron_expression")
    @classmethod
    def _cron(cls, v: str | None) -> str | None:
        from app.services.cron_service import CronError, parse_cron

        if v is None:
            return None
        v = v.strip()
        if not v:
            return ""
        try:
            return parse_cron(v).expression
        except CronError as exc:
            raise ValueError(str(exc)) from exc


class AgentScheduleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    conversation_id: uuid.UUID | None
    name: str
    kind: str
    prompt: str
    interval_seconds: int
    cron_expression: str
    timezone_name: str
    window_start_hour: int | None
    window_end_hour: int | None
    window_hours_before: int
    window_hours_after: int
    is_enabled: bool
    last_run_at: datetime | None
    last_run_id: uuid.UUID | None
    created_by_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    # Computed by the API for display: when it runs and when it fires next.
    schedule_text: str = ""
    next_run_at: datetime | None = None
