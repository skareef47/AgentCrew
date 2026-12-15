from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

settings = get_settings()

connect_args = {}
if settings.database_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False}

engine = create_async_engine(settings.database_url, echo=False, connect_args=connect_args)
async_session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def get_session_factory():
    """Module-level lookup so background dispatch (engine/worker) and tests
    resolve the CURRENT factory — tests rebind ``async_session_factory`` to
    their temp DB, and ``from ... import async_session_factory`` elsewhere
    would keep pointing at the dev DB."""
    import app.database.session as module

    return module.async_session_factory


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        yield session
