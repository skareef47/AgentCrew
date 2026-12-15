"""Phase 3 business logic: projects, tasks, labels, comments, history.

Every function takes workspace_id and re-checks membership through the
Phase 2 permission helpers. Any member may create/edit tasks; deletion is
Manager-only. Every task change writes a TaskHistory row.
"""
from __future__ import annotations

import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import bad_request, forbidden, not_found
from app.database.base import utcnow
from app.models.project_task import (
    Comment,
    Label,
    Project,
    Task,
    TaskHistory,
    TaskPriority,
    TaskStatus,
)
from app.models.workspace import User, WorkspaceRole
from app.schemas.project_task import (
    ProjectCreate,
    ProjectUpdate,
    TaskCreate,
    TaskUpdate,
)
from app.security.permissions import get_membership, require_manager, require_membership
from app.services.workspace_service import record_activity

PRIORITY_ORDER = {
    TaskPriority.URGENT: 0,
    TaskPriority.HIGH: 1,
    TaskPriority.MEDIUM: 2,
    TaskPriority.LOW: 3,
}


def _task_event(task: Task, *, from_status: str | None = None) -> dict:
    """Automation event payload: identifiers and enums only, never bodies."""
    event = {
        "task": {
            "id": str(task.id),
            "project_id": str(task.project_id) if task.project_id else None,
            "title": task.title,
            "status": task.status.value,
            "priority": task.priority.value,
            "assignee_id": str(task.assignee_id) if task.assignee_id else None,
            "created_by_id": str(task.created_by_id),
        }
    }
    if from_status is not None:
        event["task"]["previous_status"] = from_status
        event["from_status"] = from_status
        event["to_status"] = task.status.value
    return event


async def _record_history(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    actor_id: uuid.UUID,
    action: str,
    details: dict | None = None,
) -> None:
    db.add(
        TaskHistory(
            workspace_id=workspace_id,
            task_id=task_id,
            actor_id=actor_id,
            action=action,
            details=details or {},
        )
    )


async def _get_project_in_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, project_id: uuid.UUID
) -> Project:
    result = await db.execute(
        select(Project).where(
            Project.id == project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise not_found("Project not found in this workspace")
    return project


async def _get_task_in_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, task_id: uuid.UUID
) -> Task:
    result = await db.execute(
        select(Task)
        .options(selectinload(Task.labels))
        .where(
            Task.id == task_id,
            Task.workspace_id == workspace_id,
            Task.deleted_at.is_(None),
        )
    )
    task = result.scalar_one_or_none()
    if task is None:
        raise not_found("Task not found in this workspace")
    return task


async def _get_label_in_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, label_id: uuid.UUID
) -> Label:
    result = await db.execute(
        select(Label).where(Label.id == label_id, Label.workspace_id == workspace_id)
    )
    label = result.scalar_one_or_none()
    if label is None:
        raise not_found("Label not found in this workspace")
    return label


async def _validate_assignee(
    db: AsyncSession, workspace_id: uuid.UUID, assignee_id: uuid.UUID | None
) -> None:
    if assignee_id is None:
        return
    membership = await get_membership(db, workspace_id, assignee_id)
    if membership is None:
        raise bad_request("Assignee must be a member of this workspace")


async def _resolve_labels(
    db: AsyncSession, workspace_id: uuid.UUID, label_ids: list[uuid.UUID]
) -> list[Label]:
    labels: list[Label] = []
    for label_id in label_ids:
        labels.append(await _get_label_in_workspace(db, workspace_id, label_id))
    return labels


# ---------------- Projects ----------------


async def create_project(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: ProjectCreate
) -> Project:
    await require_membership(db, workspace_id, user)
    owner_id = payload.owner_id or user.id
    await _validate_assignee(db, workspace_id, owner_id)
    project = Project(
        workspace_id=workspace_id,
        name=payload.name,
        description=payload.description,
        owner_id=owner_id,
    )
    db.add(project)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "project.created", "project", project.id)
    await db.commit()
    await db.refresh(project)
    return project


async def list_projects(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    search: str | None = None,
    owner_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Project]:
    await require_membership(db, workspace_id, user)
    stmt = select(Project).where(
        Project.workspace_id == workspace_id, Project.deleted_at.is_(None)
    )
    if search:
        stmt = stmt.where(Project.name.ilike(f"%{search}%"))
    if owner_id is not None:
        stmt = stmt.where(Project.owner_id == owner_id)
    stmt = stmt.order_by(Project.created_at.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_project(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, project_id: uuid.UUID
) -> Project:
    await require_membership(db, workspace_id, user)
    return await _get_project_in_workspace(db, workspace_id, project_id)


async def update_project(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    project_id: uuid.UUID,
    payload: ProjectUpdate,
) -> Project:
    await require_membership(db, workspace_id, user)
    project = await _get_project_in_workspace(db, workspace_id, project_id)
    if payload.name is not None:
        project.name = payload.name
    if payload.description is not None:
        project.description = payload.description
    if payload.owner_id is not None:
        await _validate_assignee(db, workspace_id, payload.owner_id)
        project.owner_id = payload.owner_id
    await record_activity(db, workspace_id, user.id, "project.updated", "project", project.id)
    await db.commit()
    await db.refresh(project)
    return project


async def delete_project(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, project_id: uuid.UUID
) -> None:
    await require_manager(db, workspace_id, user)
    project = await _get_project_in_workspace(db, workspace_id, project_id)
    project.deleted_at = utcnow()
    # Detach its tasks instead of deleting them.
    result = await db.execute(
        select(Task).where(Task.project_id == project_id, Task.deleted_at.is_(None))
    )
    for task in result.scalars().all():
        task.project_id = None
        await _record_history(db, workspace_id, task.id, user.id, "task.project_removed", {})
    await record_activity(db, workspace_id, user.id, "project.deleted", "project", project.id)
    await db.commit()


# ---------------- Tasks ----------------


async def create_task(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: TaskCreate
) -> Task:
    await require_membership(db, workspace_id, user)
    if payload.project_id is not None:
        await _get_project_in_workspace(db, workspace_id, payload.project_id)
    await _validate_assignee(db, workspace_id, payload.assignee_id)
    labels = await _resolve_labels(db, workspace_id, payload.label_ids)

    task = Task(
        workspace_id=workspace_id,
        project_id=payload.project_id,
        title=payload.title,
        description=payload.description,
        status=payload.status,
        priority=payload.priority,
        assignee_id=payload.assignee_id,
        created_by_id=user.id,
        due_date=payload.due_date,
        labels=labels,
    )
    if payload.status == TaskStatus.DONE:
        task.completed_at = utcnow()
    db.add(task)
    await db.flush()
    await _record_history(
        db, workspace_id, task.id, user.id, "task.created",
        {"status": task.status.value, "priority": task.priority.value},
    )
    await record_activity(db, workspace_id, user.id, "task.created", "task", task.id)
    await db.commit()
    await db.refresh(task)
    # Reload labels after commit for a correct response payload.
    result = await db.execute(
        select(Task).options(selectinload(Task.labels)).where(Task.id == task.id)
    )
    created_task = result.scalar_one()

    # Phase 9: queue matching automations. Publishing never raises into the
    # caller and happens only after this transaction has committed.
    from app.automation import events as automation_events

    await automation_events.publish(
        db, workspace_id, "task.created", _task_event(created_task), actor_id=user.id,
        depth=automation_events.current_depth(),
        caused_by_execution_id=automation_events.current_execution_id(),
    )
    return created_task


async def list_tasks(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    status: TaskStatus | None = None,
    priority: TaskPriority | None = None,
    project_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
    label_id: uuid.UUID | None = None,
    search: str | None = None,
    sort: str = "created_desc",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Task], int]:
    await require_membership(db, workspace_id, user)

    stmt = (
        select(Task)
        .options(selectinload(Task.labels))
        .where(Task.workspace_id == workspace_id, Task.deleted_at.is_(None))
    )
    if status is not None:
        stmt = stmt.where(Task.status == status)
    if priority is not None:
        stmt = stmt.where(Task.priority == priority)
    if project_id is not None:
        stmt = stmt.where(Task.project_id == project_id)
    if assignee_id is not None:
        stmt = stmt.where(Task.assignee_id == assignee_id)
    if label_id is not None:
        stmt = stmt.where(Task.labels.any(Label.id == label_id))
    if search:
        stmt = stmt.where(
            or_(Task.title.ilike(f"%{search}%"), Task.description.ilike(f"%{search}%"))
        )

    count_stmt = select(func.count(Task.id)).where(
        Task.workspace_id == workspace_id, Task.deleted_at.is_(None)
    )
    if status is not None:
        count_stmt = count_stmt.where(Task.status == status)
    if priority is not None:
        count_stmt = count_stmt.where(Task.priority == priority)
    if project_id is not None:
        count_stmt = count_stmt.where(Task.project_id == project_id)
    if assignee_id is not None:
        count_stmt = count_stmt.where(Task.assignee_id == assignee_id)
    if label_id is not None:
        count_stmt = count_stmt.where(Task.labels.any(Label.id == label_id))
    if search:
        count_stmt = count_stmt.where(
            or_(Task.title.ilike(f"%{search}%"), Task.description.ilike(f"%{search}%"))
        )
    total = (await db.execute(count_stmt)).scalar_one()

    if sort == "due_date":
        stmt = stmt.order_by(Task.due_date.asc().nulls_last(), Task.created_at.desc())
    elif sort == "priority":
        # Portable priority ranking in SQL: urgent > high > medium > low.
        # Secondary rows with the same ids created earlier still sort stably.
        from sqlalchemy import case

        rank = case(
            (Task.priority == TaskPriority.URGENT, 0),
            (Task.priority == TaskPriority.HIGH, 1),
            (Task.priority == TaskPriority.MEDIUM, 2),
            else_=3,
        )
        stmt = stmt.order_by(rank.asc(), Task.created_at.desc())
    elif sort == "created_asc":
        stmt = stmt.order_by(Task.created_at.asc())
    else:
        stmt = stmt.order_by(Task.created_at.desc())

    result = await db.execute(stmt.limit(limit).offset(offset))
    tasks = list(result.scalars().unique().all())
    return tasks, total


async def get_task(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, task_id: uuid.UUID
) -> Task:
    await require_membership(db, workspace_id, user)
    return await _get_task_in_workspace(db, workspace_id, task_id)


async def update_task(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    task_id: uuid.UUID,
    payload: TaskUpdate,
) -> Task:
    await require_membership(db, workspace_id, user)
    task = await _get_task_in_workspace(db, workspace_id, task_id)
    changes: dict = {}

    if payload.project_id is not None and payload.project_id != task.project_id:
        await _get_project_in_workspace(db, workspace_id, payload.project_id)
        task.project_id = payload.project_id
        changes["project_id"] = str(payload.project_id)
    if payload.title is not None and payload.title != task.title:
        task.title = payload.title
        changes["title"] = payload.title
    if payload.description is not None and payload.description != task.description:
        task.description = payload.description
        changes["description"] = "updated"
    if payload.status is not None and payload.status != task.status:
        old = task.status.value
        task.status = payload.status
        changes["status"] = {"from": old, "to": payload.status.value}
        if payload.status == TaskStatus.DONE:
            task.completed_at = utcnow()
        elif old == "done":
            task.completed_at = None
    if payload.priority is not None and payload.priority != task.priority:
        task.priority = payload.priority
        changes["priority"] = payload.priority.value
    if payload.assignee_id is not None and payload.assignee_id != task.assignee_id:
        await _validate_assignee(db, workspace_id, payload.assignee_id)
        task.assignee_id = payload.assignee_id
        changes["assignee_id"] = str(payload.assignee_id)
    if payload.due_date is not None and payload.due_date != task.due_date:
        task.due_date = payload.due_date
        changes["due_date"] = payload.due_date.isoformat()
    if payload.label_ids is not None:
        task.labels = await _resolve_labels(db, workspace_id, payload.label_ids)
        changes["labels"] = [str(x) for x in payload.label_ids]

    if changes:
        await _record_history(db, workspace_id, task.id, user.id, "task.updated", changes)
    await db.commit()
    result = await db.execute(
        select(Task).options(selectinload(Task.labels)).where(Task.id == task.id)
    )
    updated_task = result.scalar_one()

    # Phase 9: publish real status changes and any update. The depth is the
    # causal depth of the acting execution (0 for humans), so a rule that
    # changes a task from its own action increments the chain observably.
    status_change = changes.get("status") if isinstance(changes.get("status"), dict) else None
    if status_change or changes:
        from app.automation import events as automation_events

        depth = automation_events.current_depth()
        caused_by = automation_events.current_execution_id()
        from_status = status_change["from"] if status_change else None
        await automation_events.publish(
            db, workspace_id, "task.updated",
            _task_event(updated_task, from_status=from_status), actor_id=user.id,
            depth=depth, caused_by_execution_id=caused_by,
        )
        if status_change:
            await automation_events.publish(
                db, workspace_id, "task.status_changed",
                _task_event(updated_task, from_status=from_status), actor_id=user.id,
                depth=depth, caused_by_execution_id=caused_by,
            )
    return updated_task


async def assign_task(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    task_id: uuid.UUID,
    assignee_id: uuid.UUID | None,
) -> Task:
    await require_membership(db, workspace_id, user)
    task = await _get_task_in_workspace(db, workspace_id, task_id)
    await _validate_assignee(db, workspace_id, assignee_id)
    old = str(task.assignee_id) if task.assignee_id else None
    task.assignee_id = assignee_id
    await _record_history(
        db, workspace_id, task.id, user.id, "task.assigned",
        {"from": old, "to": str(assignee_id) if assignee_id else None},
    )
    await db.commit()
    result = await db.execute(
        select(Task).options(selectinload(Task.labels)).where(Task.id == task.id)
    )
    assigned_task = result.scalar_one()

    from app.automation import events as automation_events

    await automation_events.publish(
        db, workspace_id, "task.updated", _task_event(assigned_task), actor_id=user.id,
        depth=automation_events.current_depth(),
        caused_by_execution_id=automation_events.current_execution_id(),
    )
    return assigned_task


async def set_task_labels(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    task_id: uuid.UUID,
    label_ids: list[uuid.UUID],
) -> Task:
    await require_membership(db, workspace_id, user)
    task = await _get_task_in_workspace(db, workspace_id, task_id)
    task.labels = await _resolve_labels(db, workspace_id, label_ids)
    await _record_history(
        db, workspace_id, task.id, user.id, "task.labels_changed",
        {"label_ids": [str(x) for x in label_ids]},
    )
    await db.commit()
    result = await db.execute(
        select(Task).options(selectinload(Task.labels)).where(Task.id == task.id)
    )
    return result.scalar_one()


async def delete_task(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, task_id: uuid.UUID
) -> None:
    """Manager-only soft delete. History rows are kept for audit."""
    await require_manager(db, workspace_id, user)
    task = await _get_task_in_workspace(db, workspace_id, task_id)
    task.deleted_at = utcnow()
    await _record_history(db, workspace_id, task.id, user.id, "task.deleted", {})
    await record_activity(db, workspace_id, user.id, "task.deleted", "task", task.id)
    await db.commit()


async def list_task_history(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, task_id: uuid.UUID
) -> list[TaskHistory]:
    await require_membership(db, workspace_id, user)
    await _get_task_in_workspace(db, workspace_id, task_id)
    result = await db.execute(
        select(TaskHistory)
        .where(TaskHistory.task_id == task_id, TaskHistory.workspace_id == workspace_id)
        .order_by(TaskHistory.created_at.asc())
    )
    return list(result.scalars().all())


# ---------------- Labels ----------------


async def create_label(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, name: str, color: str
) -> Label:
    await require_membership(db, workspace_id, user)
    existing = await db.execute(
        select(Label).where(Label.workspace_id == workspace_id, Label.name == name)
    )
    if existing.scalar_one_or_none() is not None:
        raise bad_request("A label with this name already exists in this workspace")
    label = Label(workspace_id=workspace_id, name=name, color=color)
    db.add(label)
    await record_activity(db, workspace_id, user.id, "label.created", "label", label.id)
    await db.commit()
    await db.refresh(label)
    return label


async def list_labels(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> list[Label]:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(Label).where(Label.workspace_id == workspace_id).order_by(Label.name.asc())
    )
    return list(result.scalars().all())


async def update_label(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    label_id: uuid.UUID,
    name: str | None,
    color: str | None,
) -> Label:
    await require_membership(db, workspace_id, user)
    label = await _get_label_in_workspace(db, workspace_id, label_id)
    if name is not None:
        label.name = name
    if color is not None:
        label.color = color
    await record_activity(db, workspace_id, user.id, "label.updated", "label", label.id)
    await db.commit()
    await db.refresh(label)
    return label


async def delete_label(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, label_id: uuid.UUID
) -> None:
    await require_manager(db, workspace_id, user)
    label = await _get_label_in_workspace(db, workspace_id, label_id)
    await db.delete(label)
    await record_activity(db, workspace_id, user.id, "label.deleted", "label", label_id)
    await db.commit()


# ---------------- Comments ----------------


async def create_comment(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, task_id: uuid.UUID, body: str
) -> Comment:
    await require_membership(db, workspace_id, user)
    task = await _get_task_in_workspace(db, workspace_id, task_id)
    comment = Comment(
        workspace_id=workspace_id, task_id=task.id, author_id=user.id, body=body
    )
    db.add(comment)
    await _record_history(db, workspace_id, task.id, user.id, "task.commented", {})
    await db.commit()
    await db.refresh(comment)
    return comment


async def list_comments(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, task_id: uuid.UUID
) -> list[Comment]:
    await require_membership(db, workspace_id, user)
    await _get_task_in_workspace(db, workspace_id, task_id)
    result = await db.execute(
        select(Comment)
        .where(
            Comment.task_id == task_id,
            Comment.workspace_id == workspace_id,
            Comment.deleted_at.is_(None),
        )
        .order_by(Comment.created_at.asc())
    )
    return list(result.scalars().all())


async def update_comment(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    task_id: uuid.UUID,
    comment_id: uuid.UUID,
    body: str,
) -> Comment:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(Comment).where(
            Comment.id == comment_id,
            Comment.task_id == task_id,
            Comment.workspace_id == workspace_id,
            Comment.deleted_at.is_(None),
        )
    )
    comment = result.scalar_one_or_none()
    if comment is None:
        raise not_found("Comment not found on this task")
    membership = await get_membership(db, workspace_id, user.id)
    if comment.author_id != user.id and membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only the author or a Manager can edit this comment")
    comment.body = body
    await db.commit()
    await db.refresh(comment)
    return comment


async def delete_comment(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    task_id: uuid.UUID,
    comment_id: uuid.UUID,
) -> None:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(Comment).where(
            Comment.id == comment_id,
            Comment.task_id == task_id,
            Comment.workspace_id == workspace_id,
            Comment.deleted_at.is_(None),
        )
    )
    comment = result.scalar_one_or_none()
    if comment is None:
        raise not_found("Comment not found on this task")
    membership = await get_membership(db, workspace_id, user.id)
    if comment.author_id != user.id and membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only the author or a Manager can delete this comment")
    comment.deleted_at = utcnow()
    await db.commit()
