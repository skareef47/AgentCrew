"""Phase 9 models: automations (rules), executions, and approvals.

An Automation is a workspace rule: a real event trigger, an optional safely
evaluated condition, and a list of action steps. An AutomationExecution is one
run of a rule for one event. Steps that need a human decision stop as PENDING
and surface as AutomationApprovals, which a Manager must explicitly approve or
reject — approval is a real second authorization check, not a flag flipped by
the rule itself.

Loop prevention has three layers, all recorded here rather than inferred:
  * every execution carries the identity of the acting user (`executed_by_id`),
    so automation-caused system events are recognisable;
  * `system_events` counts events originating from automations, which the
    dispatcher caps and suppresses on;
  * a per-run `depth` counter bounds how many automation hops a causal chain
    may take before it is stopped and reported.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum as SAEnum
from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, new_uuid


class AutomationTrigger(str, enum.Enum):
    # A task entered the given status (payload: {status: "done", ...}).
    TASK_STATUS_CHANGED = "task.status_changed"
    TASK_CREATED = "task.created"
    TASK_UPDATED = "task.updated"
    MESSAGE_POSTED = "message.posted"
    AGENT_RUN_SUCCEEDED = "agent.run.succeeded"
    AGENT_RUN_FAILED = "agent.run.failed"
    DOCUMENT_READY = "document.ready"
    DOCUMENT_FAILED = "document.failed"
    SCHEDULE = "schedule"
    MANUAL = "manual"


class ExecutionStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    BLOCKED_LOOP = "blocked_loop"
    AWAITING_APPROVAL = "awaiting_approval"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class StepStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    AWAITING_APPROVAL = "awaiting_approval"
    REJECTED = "rejected"


class ApprovalStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class Automation(Base, TimestampMixin):
    __tablename__ = "automations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    trigger: Mapped[AutomationTrigger] = mapped_column(
        SAEnum(AutomationTrigger, name="automation_trigger"),
        nullable=False,
        index=True,
    )
    # Optional condition tree (see app.automation.conditions). Empty = always.
    condition: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # Action steps, validated against the registry at save time:
    # [{"type": "create_task", ...}, {"type": "post_message", ...}, ...]
    actions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # When true, an execution stops before any side-effecting step and waits
    # for a Manager decision. This overrides per-step flags.
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Retry budget for transient step failures; 0 = never retry.
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    # Schedule config for trigger=schedule: {"interval_seconds": 3600}.
    schedule_config: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def effective_requires_approval(self) -> bool:
        if self.requires_approval:
            return True
        for step in self.actions or []:
            if isinstance(step, dict) and step.get("requires_approval"):
                return True
        return False


class AutomationExecution(Base, TimestampMixin):
    __tablename__ = "automation_executions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    automation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("automations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[ExecutionStatus] = mapped_column(
        SAEnum(ExecutionStatus, name="automation_execution_status"),
        nullable=False,
        default=ExecutionStatus.QUEUED,
        index=True,
    )
    trigger_event: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    # The event payload that caused this run (redacted identifiers only).
    event: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # Result of condition evaluation, when one was configured.
    condition_result: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    condition_reason: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    # Per-step outcomes: [{step_index, type, status, attempts, output, error}]
    steps: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Causal chain depth for loop prevention (0 = direct/human caused).
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0, index=True)
    # The run that caused this one, when it was automation-caused.
    caused_by_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("automation_executions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Who the actions run as: the real actor for human events, or the
    # automation's own system user for automation-caused chains.
    executed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutomationApproval(Base, TimestampMixin):
    __tablename__ = "automation_approvals"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("automation_executions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[ApprovalStatus] = mapped_column(
        SAEnum(ApprovalStatus, name="automation_approval_status"),
        nullable=False,
        default=ApprovalStatus.PENDING,
        index=True,
    )
    # Human-readable summary of what will happen if approved.
    summary: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    requested_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Delivery state of the push notice to Managers' phones:
    # {"attempts", "sent", "delivered", "last_error", "at"}. Managed by
    # app.services.approval_notifier; never holds message content.
    push_state: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
