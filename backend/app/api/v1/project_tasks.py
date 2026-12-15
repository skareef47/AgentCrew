"""Phase 3 API: projects, tasks, labels, comments.

Route shape:
  /api/v1/workspaces/{workspace_id}/projects[...]
  /api/v1/workspaces/{workspace_id}/tasks[...]
  /api/v1/workspaces/{workspace_id}/labels[...]
List responses include pagination headers: X-Total-Count, and follow
?limit=&offset= query params.
"""
import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.project_task import TaskPriority, TaskStatus
from app.models.workspace import User
from app.schemas.project_task import (
    CommentCreate,
    CommentOut,
    CommentUpdate,
    HistoryOut,
    LabelOut,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    TaskAssign,
    TaskCreate,
    TaskLabelSet,
    TaskOut,
    TaskUpdate,
)
from app.security.identity import get_current_user
from app.services import project_task_service as svc

router = APIRouter(tags=["projects-tasks"])


def _set_total(response: Response, total: int) -> None:
    response.headers["X-Total-Count"] = str(total)


# ---------------- Projects ----------------


@router.post(
    "/workspaces/{workspace_id}/projects",
    response_model=ProjectOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    workspace_id: uuid.UUID,
    payload: ProjectCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.create_project(db, workspace_id, current_user, payload)


@router.get("/workspaces/{workspace_id}/projects", response_model=list[ProjectOut])
async def list_projects(
    workspace_id: uuid.UUID,
    search: str | None = Query(default=None),
    owner_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_projects(
        db, workspace_id, current_user, search=search, owner_id=owner_id, limit=limit, offset=offset
    )


@router.get("/workspaces/{workspace_id}/projects/{project_id}", response_model=ProjectOut)
async def get_project(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_project(db, workspace_id, current_user, project_id)


@router.patch("/workspaces/{workspace_id}/projects/{project_id}", response_model=ProjectOut)
async def update_project(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_project(db, workspace_id, current_user, project_id, payload)


@router.delete(
    "/workspaces/{workspace_id}/projects/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_project(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only. Soft delete; tasks are detached, not deleted."""
    await svc.delete_project(db, workspace_id, current_user, project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Tasks ----------------


@router.post(
    "/workspaces/{workspace_id}/tasks",
    response_model=TaskOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_task(
    workspace_id: uuid.UUID,
    payload: TaskCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.create_task(db, workspace_id, current_user, payload)


@router.get("/workspaces/{workspace_id}/tasks", response_model=list[TaskOut])
async def list_tasks(
    workspace_id: uuid.UUID,
    response: Response,
    status_filter: TaskStatus | None = Query(default=None, alias="status"),
    priority: TaskPriority | None = Query(default=None),
    project_id: uuid.UUID | None = Query(default=None),
    assignee_id: uuid.UUID | None = Query(default=None),
    label_id: uuid.UUID | None = Query(default=None),
    search: str | None = Query(default=None),
    sort: str = Query(default="created_desc"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    tasks, total = await svc.list_tasks(
        db,
        workspace_id,
        current_user,
        status=status_filter,
        priority=priority,
        project_id=project_id,
        assignee_id=assignee_id,
        label_id=label_id,
        search=search,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    _set_total(response, total)
    return tasks


@router.get("/workspaces/{workspace_id}/tasks/{task_id}", response_model=TaskOut)
async def get_task(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_task(db, workspace_id, current_user, task_id)


@router.patch("/workspaces/{workspace_id}/tasks/{task_id}", response_model=TaskOut)
async def update_task(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    payload: TaskUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_task(db, workspace_id, current_user, task_id, payload)


@router.post("/workspaces/{workspace_id}/tasks/{task_id}/assign", response_model=TaskOut)
async def assign_task(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    payload: TaskAssign,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.assign_task(db, workspace_id, current_user, task_id, payload.assignee_id)


@router.post("/workspaces/{workspace_id}/tasks/{task_id}/labels", response_model=TaskOut)
async def set_task_labels(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    payload: TaskLabelSet,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.set_task_labels(db, workspace_id, current_user, task_id, payload.label_ids)


@router.delete(
    "/workspaces/{workspace_id}/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_task(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only. Soft delete."""
    await svc.delete_task(db, workspace_id, current_user, task_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/workspaces/{workspace_id}/tasks/{task_id}/history",
    response_model=list[HistoryOut],
)
async def list_task_history(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_task_history(db, workspace_id, current_user, task_id)


# ---------------- Labels ----------------


@router.post(
    "/workspaces/{workspace_id}/labels",
    response_model=LabelOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_label(
    workspace_id: uuid.UUID,
    payload: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    name = (payload.get("name") or "").strip()
    if not name:
        from app.core.errors import bad_request

        raise bad_request("name is required")
    color = payload.get("color") or "#6b7382"
    return await svc.create_label(db, workspace_id, current_user, name, color)


@router.get("/workspaces/{workspace_id}/labels", response_model=list[LabelOut])
async def list_labels(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_labels(db, workspace_id, current_user)


@router.patch("/workspaces/{workspace_id}/labels/{label_id}", response_model=LabelOut)
async def update_label(
    workspace_id: uuid.UUID,
    label_id: uuid.UUID,
    payload: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_label(
        db, workspace_id, current_user, label_id, payload.get("name"), payload.get("color")
    )


@router.delete(
    "/workspaces/{workspace_id}/labels/{label_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_label(
    workspace_id: uuid.UUID,
    label_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only."""
    await svc.delete_label(db, workspace_id, current_user, label_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Comments ----------------


@router.post(
    "/workspaces/{workspace_id}/tasks/{task_id}/comments",
    response_model=CommentOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_comment(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    payload: CommentCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.create_comment(db, workspace_id, current_user, task_id, payload.body)


@router.get(
    "/workspaces/{workspace_id}/tasks/{task_id}/comments",
    response_model=list[CommentOut],
)
async def list_comments(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_comments(db, workspace_id, current_user, task_id)


@router.patch(
    "/workspaces/{workspace_id}/tasks/{task_id}/comments/{comment_id}",
    response_model=CommentOut,
)
async def update_comment(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    comment_id: uuid.UUID,
    payload: CommentUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_comment(db, workspace_id, current_user, task_id, comment_id, payload.body)


@router.delete(
    "/workspaces/{workspace_id}/tasks/{task_id}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_comment(
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    comment_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_comment(db, workspace_id, current_user, task_id, comment_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
