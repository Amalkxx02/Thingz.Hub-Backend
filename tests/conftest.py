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
from app.core.database import get_db, get_session_maker  # noqa: E402
from app.core.ws_manager import ws_manager  # noqa: E402


class InMemoryCacheDB:
    """In-memory CacheDB test double matching CacheDB's async interface."""

    def __init__(self) -> None:
        self.store: dict[str, str | bytes] = {}
        self.ttls: dict[str, int | None] = {}
        self.counters: dict[str, int] = {}

    async def get(self, id: UUID | str) -> str | bytes | None:
        return self.store.get(str(id))

    async def set(
        self, id: UUID | str, value: str | dict, expire_seconds: int | None = None
    ) -> None:
        self.store[str(id)] = str(value)
        self.ttls[str(id)] = expire_seconds

    async def delete(self, id: UUID | str) -> None:
        self.store.pop(str(id), None)
        self.ttls.pop(str(id), None)
        self.counters.pop(str(id), None)

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        self.ttls[key] = ttl_seconds
        return self.counters[key]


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
def fake_session_maker(fake_db: AsyncMock):
    class FakeSessionContext:
        async def __aenter__(self):
            return fake_db

        async def __aexit__(self, *args):
            return False

    return lambda: FakeSessionContext()


@pytest.fixture()
def client(
    monkeypatch: pytest.MonkeyPatch,
    fake_db: AsyncMock,
    fake_cache: InMemoryCacheDB,
    fake_session_maker,
) -> TestClient:
    monkeypatch.setattr(main, "init_db", AsyncMock())
    ws_manager.connected_clients.clear()
    ws_manager.connected_devices.clear()
    ws_manager.device_owners.clear()

    async def override_get_db() -> AsyncGenerator[AsyncMock, None]:
        yield fake_db

    def override_get_cache_db() -> InMemoryCacheDB:
        return fake_cache

    def override_get_session_maker():
        return fake_session_maker

    main.app.dependency_overrides[get_db] = override_get_db
    main.app.dependency_overrides[get_cache_db] = override_get_cache_db
    main.app.dependency_overrides[get_session_maker] = override_get_session_maker

    with TestClient(main.app) as test_client:
        yield test_client

    ws_manager.connected_clients.clear()
    ws_manager.connected_devices.clear()
    ws_manager.device_owners.clear()
    main.app.dependency_overrides.clear()
