"""Phase 9 schemas: automations, executions, approvals.

Execution payloads are typed around the recorded fields; the event/steps JSON
is passed through verbatim because it is exactly what the engine recorded.
No schema can carry a credential — automations never store any.
"""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.automation.actions import ACTION_TYPES
from app.models.automation import (
    ApprovalStatus,
    AutomationTrigger,
    ExecutionStatus,
)


class AutomationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    description: str
    trigger: AutomationTrigger
    condition: dict
    actions: list
    is_enabled: bool
    requires_approval: bool
    max_retries: int
    schedule_config: dict
    created_by_id: uuid.UUID
    last_run_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AutomationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    trigger: AutomationTrigger
    condition: dict = Field(default_factory=dict)
    actions: list[dict] = Field(min_length=1, max_length=20)
    is_enabled: bool = True
    requires_approval: bool = False
    max_retries: int | None = None
    schedule_config: dict = Field(default_factory=dict)


class AutomationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    trigger: AutomationTrigger | None = None
    condition: dict | None = None
    actions: list[dict] | None = Field(default=None, min_length=1, max_length=20)
    is_enabled: bool | None = None
    requires_approval: bool | None = None
    max_retries: int | None = None
    schedule_config: dict | None = None


class ExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    automation_id: uuid.UUID
    status: ExecutionStatus
    trigger_event: str
    event: dict
    condition_result: bool | None
    condition_reason: str
    steps: list
    error: str
    depth: int
    caused_by_execution_id: uuid.UUID | None
    executed_by_id: uuid.UUID | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    execution_id: uuid.UUID
    step_index: int
    status: ApprovalStatus
    summary: str
    requested_by_id: uuid.UUID
    decided_by_id: uuid.UUID | None
    decided_at: datetime | None
    decision_note: str
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ApprovalDecision(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=1000)


class ManualTriggerIn(BaseModel):
    event: dict = Field(default_factory=dict)


def catalog() -> dict:
    return {
        "triggers": [trigger.value for trigger in AutomationTrigger],
        "actions": [
            {"type": name, "label": spec["label"], "needs_approval_by_default": spec["needs_approval"]}
            for name, spec in sorted(ACTION_TYPES.items())
        ],
    }
