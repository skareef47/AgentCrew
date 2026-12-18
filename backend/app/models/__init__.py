"""Database models. Importing this package registers all tables on Base.metadata."""

from app.models.agent import (  # noqa: F401
    Agent,
    AgentRun,
    AgentRunStatus,
    AgentTask,
    AgentTaskStatus,
    ConversationAgent,
    SwarmRun,
    SwarmRunStatus,
)
from app.models.analytics import AnalyticsSnapshot, SnapshotPeriod  # noqa: F401
from app.models.automation import (  # noqa: F401
    ApprovalStatus,
    Automation,
    AutomationApproval,
    AutomationExecution,
    AutomationTrigger,
    ExecutionStatus,
    StepStatus,
)
from app.models.communication import (  # noqa: F401
    ChannelVisibility,
    Conversation,
    ConversationKind,
    ConversationMember,
    Message,
    MessageReaction,
)
from app.models.computer import AgentComputer, AgentComputerStatus  # noqa: F401
from app.models.email_code import EmailCodePurpose, EmailSignInCode  # noqa: F401
from app.models.integration import (  # noqa: F401
    Integration,
    IntegrationAuthKind,
    IntegrationStatus,
    OAuthState,
)
from app.models.knowledge import (  # noqa: F401
    Document,
    DocumentChunk,
    DocumentStatus,
    KnowledgeEntity,
    KnowledgeRelationship,
    SourceKind,
)
from app.models.notification import PushDevice, PushProvider  # noqa: F401
from app.models.project_task import (  # noqa: F401
    Comment,
    Label,
    Project,
    Task,
    TaskHistory,
    TaskPriority,
    TaskStatus,
    task_labels,
)
from app.models.workspace import (  # noqa: F401
    User,
    Workspace,
    WorkspaceActivity,
    WorkspaceInvitation,
    WorkspaceMember,
    WorkspaceRole,
)

__all__ = [
    "Agent",
    "AgentComputer",
    "AgentComputerStatus",
    "AgentRun",
    "AgentRunStatus",
    "AgentTask",
    "AgentTaskStatus",
    "AnalyticsSnapshot",
    "ApprovalStatus",
    "Automation",
    "AutomationApproval",
    "AutomationExecution",
    "AutomationTrigger",
    "ChannelVisibility",
    "Comment",
    "Conversation",
    "ConversationAgent",
    "ConversationKind",
    "ConversationMember",
    "Document",
    "DocumentChunk",
    "DocumentStatus",
    "ExecutionStatus",
    "Integration",
    "IntegrationAuthKind",
    "IntegrationStatus",
    "KnowledgeEntity",
    "KnowledgeRelationship",
    "Label",
    "Message",
    "MessageReaction",
    "OAuthState",
    "Project",
    "PushDevice",
    "PushProvider",
    "SnapshotPeriod",
    "SourceKind",
    "StepStatus",
    "SwarmRun",
    "SwarmRunStatus",
    "Task",
    "TaskHistory",
    "TaskPriority",
    "TaskStatus",
    "User",
    "Workspace",
    "WorkspaceActivity",
    "WorkspaceInvitation",
    "WorkspaceMember",
    "WorkspaceRole",
    "task_labels",
]
