from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.app.config import settings
from backend.app.database import Base, get_db
from backend.app.main import app

test_database_url = URL.create(
    drivername="postgresql+asyncpg",
    username=settings.postgres_user,
    password=settings.postgres_password.get_secret_value(),
    host=settings.postgres_host,
    port=settings.postgres_port,
    database=f"{settings.postgres_db}_test",
)

test_engine = create_async_engine(
    test_database_url,
    pool_pre_ping=True,
)

TestSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session", autouse=True)
async def prepare_test_database(anyio_backend: str) -> AsyncGenerator[None, None]:
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)

    yield

    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)

    await test_engine.dispose()


@pytest.fixture
async def db_session(
    prepare_test_database: None,
) -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session
        await session.rollback()

    async with test_engine.begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            await connection.execute(table.delete())


@pytest.fixture
async def client(
    db_session: AsyncSession,
) -> AsyncGenerator[AsyncClient, None]:
    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as test_client:
        yield test_client

    app.dependency_overrides.pop(get_db, None)



# These existing tests build their own data and are not testing registration.
# New integration tests use the real service by default.
ISOLATED_TEST_MODULES = {
    "test_audit_ai.py",
    "test_audit_answers.py",
    "test_auth.py",
    "test_exam_number_search.py",
    "test_letter_check.py",
    "test_one_number.py",
    "test_oral_assessment.py",
    "test_security.py",
    "test_speech_reading.py",
    "test_student_profile.py",
    "test_task_answers.py",
    "test_tasks.py",
    "test_tasks_extended.py",
    "test_training.py",
}


@pytest.fixture(autouse=True)
def isolate_registration_audit(request, monkeypatch):
    if request.node.path.name not in ISOLATED_TEST_MODULES:
        return

    async def skip_audit_creation(self, user_id):
        return None

    monkeypatch.setattr(
        "backend.app.service.auth.AuditService.create_audit", skip_audit_creation
    )
