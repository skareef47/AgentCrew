from contextlib import asynccontextmanager

import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import agents as agents_api
from app.api.v1 import analytics as analytics_api
from app.api.v1 import auth as auth_api
from app.api.v1 import automations as automations_api
from app.api.v1 import communication as communication_api
from app.api.v1 import computers as computers_api
from app.api.v1 import integrations as integrations_api
from app.api.v1 import knowledge as knowledge_api
from app.api.v1 import mail as mail_api
from app.api.v1 import project_tasks as project_tasks_api
from app.api.v1 import push as push_api
from app.api.v1 import websockets as websockets_api
from app.api.v1 import workspaces as workspaces_api
from app.core.config import get_settings
from app.middleware.errors import register_error_handlers

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Scheduled routines (trigger=schedule) and agent schedules poll
    # in-process in inline mode. In ARQ mode the worker runs the same polls
    # (run_scheduled_routines / run_agent_schedules).
    tasks: list[asyncio.Task] = []
    if settings.agent_execution_mode != "arq":
        from app.automation.scheduler import routine_loop
        from app.services.approval_notifier import push_loop
        from app.services.schedule_service import schedule_loop

        tasks.append(asyncio.create_task(routine_loop()))
        tasks.append(asyncio.create_task(schedule_loop()))
        tasks.append(asyncio.create_task(push_loop()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
register_error_handlers(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_api.router, prefix=settings.api_v1_prefix)
app.include_router(workspaces_api.router, prefix=settings.api_v1_prefix)
app.include_router(project_tasks_api.router, prefix=settings.api_v1_prefix)
app.include_router(communication_api.router, prefix=settings.api_v1_prefix)
app.include_router(agents_api.router, prefix=settings.api_v1_prefix)
app.include_router(computers_api.router, prefix=settings.api_v1_prefix)
app.include_router(knowledge_api.router, prefix=settings.api_v1_prefix)
app.include_router(integrations_api.router, prefix=settings.api_v1_prefix)
app.include_router(mail_api.router, prefix=settings.api_v1_prefix)
app.include_router(push_api.router, prefix=settings.api_v1_prefix)
app.include_router(analytics_api.router, prefix=settings.api_v1_prefix)
app.include_router(automations_api.router, prefix=settings.api_v1_prefix)
app.include_router(websockets_api.router, prefix=settings.api_v1_prefix)


@app.get("/health")
async def health():
    return {"status": "ok", "service": settings.app_name, "phase": 11}


@app.get("/")
async def root():
    return {
        "service": settings.app_name,
        "docs": "/docs",
        "api_v1": settings.api_v1_prefix,
        "phase": 9,
    }
