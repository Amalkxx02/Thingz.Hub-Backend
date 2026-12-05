from valkey.asyncio import Valkey
from uuid import UUID
from .config import settings

client = Valkey.from_url(settings.VALKEY_URL, decode_responses=True)


class CacheDB:
    def __init__(self) -> None:
        self._cache_db = client

    async def get(self, id: UUID | str) -> str | dict | None:
        value = await self._cache_db.get(str(id))
        return value

    async def set(
        self, id: UUID | str, value: str | dict, expire_seconds: int | None = None
    ) -> None:
        await self._cache_db.set(str(id), value, ex=expire_seconds)

    async def delete(self, id: UUID | str):
        await self._cache_db.delete(str(id))

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        count = await self._cache_db.incr(key)
        if count == 1:
            await self._cache_db.expire(key, ttl_seconds)
        return int(count)

    # def all(self) -> dict[UUID, str]:
    #     return self._cache_db


db = CacheDB()


def get_cache_db():
    return db
