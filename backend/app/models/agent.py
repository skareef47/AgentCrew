"""Phase 5 models: agents, agent runs, swarm runs/tasks, conversation agents.

An Agent is a workspace-scoped AI worker with its own system user (so its
messages have a real, distinguishable author). An AgentRun is one durable
execution record. A SwarmRun decomposes a goal into AgentTasks, each backed
by its own AgentRun. ConversationAgent links agents into channels/groups with
a respond mode (mention / always / manual) used by the smart router.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum as SAEnum
from sqlalchemy import Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, new_uuid


class AgentRunStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SwarmRunStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentTaskStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class Agent(Base, TimestampMixin):
    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_agent_workspace_slug"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    character: Mapped[str] = mapped_column(String(60), nullable=False, default="blob")
    profile_color: Mapped[str] = mapped_column(String(20), nullable=False, default="#7c5cff")
    # Provider/model overrides; empty string = server-level LLM_* settings.
    provider: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.7)
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=4096)
    # Names of built-in tools this agent may call (see app.agents.tools).
    tools: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Internal system user that authors this agent's messages.
    system_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    runs: Mapped[list["AgentRun"]] = relationship(
        back_populates="agent", cascade="all, delete-orphan", lazy="selectin"
    )
    conversation_links: Mapped[list["ConversationAgent"]] = relationship(
        back_populates="agent", cascade="all, delete-orphan", lazy="selectin"
    )


class ConversationAgent(Base, TimestampMixin):
    __tablename__ = "conversation_agents"
    __table_args__ = (
        UniqueConstraint("conversation_id", "agent_id", name="uq_conversation_agent"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    added_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # mention: only when @mentioned | always: every human message | manual: invoke only
    respond_mode: Mapped[str] = mapped_column(String(20), nullable=False, default="mention")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    agent: Mapped[Agent] = relationship(back_populates="conversation_links")


class SwarmRun(Base, TimestampMixin):
    __tablename__ = "swarm_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    strategy: Mapped[str] = mapped_column(String(60), nullable=False, default="plan")
    status: Mapped[SwarmRunStatus] = mapped_column(
        SAEnum(SwarmRunStatus, name="swarm_run_status"),
        nullable=False,
        default=SwarmRunStatus.QUEUED,
        index=True,
    )
    result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Agent ids explicitly requested by the creator (may be empty = all
    # active agents available to the planner).
    agent_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    tasks: Mapped[list["AgentTask"]] = relationship(
        back_populates="swarm_run",
        cascade="all, delete-orphan",
        order_by="AgentTask.order_index.asc()",
        lazy="selectin",
    )


class AgentTask(Base, TimestampMixin):
    """One planned step inside a SwarmRun, executed by one agent."""

    __tablename__ = "agent_tasks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    swarm_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("swarm_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[AgentTaskStatus] = mapped_column(
        SAEnum(AgentTaskStatus, name="agent_task_status"),
        nullable=False,
        default=AgentTaskStatus.QUEUED,
        index=True,
    )
    result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    swarm_run: Mapped[SwarmRun] = relationship(back_populates="tasks")


class AgentRun(Base, TimestampMixin):
    """One durable execution of one agent: direct invoke or a swarm step."""

    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # direct | swarm_step | swarm_synthesis
    kind: Mapped[str] = mapped_column(String(30), nullable=False, default="direct")
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    trigger_message_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    swarm_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("swarm_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # No DB-level FK here: agent_tasks.run_id already points back at
    # agent_runs, and a two-way FK cycle cannot be created on SQLite.
    agent_task_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    # Optional Phase 3 task this run works on (context for the agent).
    linked_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[AgentRunStatus] = mapped_column(
        SAEnum(AgentRunStatus, name="agent_run_status"),
        nullable=False,
        default=AgentRunStatus.QUEUED,
        index=True,
    )
    result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    provider: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tools_used: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Set when this run handed its work to another agent (see the handoff
    # tool): who took it over and why. The target's own run has kind
    # "handoff", so the UI can draw the chain from these rows alone.
    handoff: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    post_reply: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    agent: Mapped[Agent] = relationship(back_populates="runs")


class AgentSchedule(Base, TimestampMixin):
    """A recurring agent run, e.g. a meeting digest that summarises the
    calendar into a channel on an interval. Each firing creates a real
    AgentRun (kind "scheduled") and stamps last_run_at, so the runner is
    idempotent and the history is inspectable like any other run.
    """

    __tablename__ = "agent_schedules"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # The channel the agent's notes are posted in.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # meeting_notes | custom. meeting_notes reads the calendar window first.
    kind: Mapped[str] = mapped_column(String(30), nullable=False, default="meeting_notes")
    prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # How often it fires (interval mode), and how far ahead/back the calendar
    # window looks.
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=3600)
    # Cron mode: a 5-field expression evaluated in timezone_name, e.g.
    # "0 9 * * 1-5" = weekdays at 09:00. Empty = interval mode. The optional
    # hour window limits which firings are allowed (e.g. 8..18).
    cron_expression: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    timezone_name: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    window_start_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    window_end_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    window_hours_before: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    window_hours_after: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
