import os
from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

# Configure required settings before importing the FastAPI app
os.environ.setdefault("API_V1_STR", "/api/v1")
os.environ.setdefault("PROJECT_VERSION", "0.1.0")
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("JWT_ACCESS_KEY", "test-access-secret-key-at-least-32-chars")
os.environ.setdefault("JWT_ACCESS_TTL", "15")
os.environ.setdefault("JWT_REFRESH_KEY", "test-refresh-secret-key-at-least-32-chars")
os.environ.setdefault("JWT_REFRESH_TTL", "7")
os.environ.setdefault("PREFIX", "thz")
os.environ.setdefault("DEBUG", "false")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/testdb"
)
os.environ.setdefault("VALKEY_URL", "valkey://localhost:6379/0")
os.environ.setdefault("EMAIL_API_KEY", "test-email-api-key")
os.environ.setdefault("EMAIL_FROM_ADDRESS", "noreply@example.com")
os.environ.setdefault("EMAIL_FROM_NAME", "ThingzHub")
os.environ.setdefault("CORS_ORIGINS", '["http://localhost:3000"]')

import main  # noqa: E402
from app.core.cache import get_cache_db  # noqa: E402
from app.core.database import get_db  # noqa: E402


class InMemoryCacheDB:
    """In-memory CacheDB test double matching CacheDB's async interface."""

    def __init__(self) -> None:
        self.store: dict[str, str | bytes] = {}

    async def get(self, id: UUID) -> str | bytes | None:
        return self.store.get(str(id))

    async def set(
        self, id: UUID, value: str | dict, expire_seconds: int | None = None
    ) -> None:
        self.store[str(id)] = str(value)

    async def delete(self, id: UUID) -> None:
        self.store.pop(str(id), None)


@pytest.fixture()
def fake_cache() -> InMemoryCacheDB:
    return InMemoryCacheDB()


@pytest.fixture()
def fake_db() -> AsyncMock:
    db = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.close = AsyncMock()
    return db


@pytest.fixture()
def client(
    monkeypatch: pytest.MonkeyPatch,
    fake_db: AsyncMock,
    fake_cache: InMemoryCacheDB,
) -> TestClient:
    monkeypatch.setattr(main, "init_db", AsyncMock())

    async def override_get_db() -> AsyncGenerator[AsyncMock, None]:
        yield fake_db

    def override_get_cache_db() -> InMemoryCacheDB:
        return fake_cache

    main.app.dependency_overrides[get_db] = override_get_db
    main.app.dependency_overrides[get_cache_db] = override_get_cache_db

    with TestClient(main.app) as test_client:
        yield test_client

    main.app.dependency_overrides.clear()
