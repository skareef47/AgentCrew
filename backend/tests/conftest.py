import os
import sys
from pathlib import Path

# Tests run against an isolated temp SQLite DB, AUTH_MODE=disabled (no login provider).
BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("AUTH_MODE", "disabled")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./test_agentarena.db")

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

from app.database.base import Base  # noqa: E402
from app.main import app  # noqa: E402
from app.models import *  # noqa: E402,F401,F403  registers tables


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    # Phase 6 uploads would otherwise land in the real ./storage_files dir.
    import app.company_brain.storage as storage_module

    storage = storage_module.LocalStorage()
    storage.root = (tmp_path / "storage").resolve()
    storage.root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(storage_module, "_storage", storage)
    yield


@pytest_asyncio.fixture(scope="function")
async def db_engine(tmp_path):
    db_file = tmp_path / "test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def client(db_engine, monkeypatch):
    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    from app.database.session import get_db

    # Background dispatch (Phase 5 inline mode) resolves its session factory
    # dynamically — point it at this test DB too, or agent runs would hit
    # the dev database and fail with "no such table".
    import app.database.session as session_module

    monkeypatch.setattr(session_module, "async_session_factory", session_factory)

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
