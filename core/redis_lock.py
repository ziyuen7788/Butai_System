import uuid
import zlib
import asyncio
import random
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator
import asyncpg
import redis.asyncio as redis

from core.guards import GovernanceAccessError

logger = logging.getLogger("ButaiDCBot.Lock")

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

class LockAcquisitionError(GovernanceAccessError):
    def __init__(self, message: str = "⏳ 系統正在處理您的上一個請求，請勿重複點擊。"):
        super().__init__(message)

class HybridLockManager:
    def __init__(self, redis_client: redis.Redis | None, db_pool: asyncpg.Pool | None):
        self.redis = redis_client
        self.db = db_pool
        self._release_script = (
            self.redis.register_script(_RELEASE_LOCK_LUA) if self.redis else None
        )

    @staticmethod
    def _key_to_int64(resource_key: str) -> int:
        return zlib.crc32(resource_key.encode("utf-8"))

    @asynccontextmanager
    async def acquire(
        self,
        resource_key: str,
        ttl_ms: int = 5000,
        wait_timeout_ms: int = 0,
        error_msg: str = "⏳ 操作過於頻繁或系統正在處理中，請稍後再試。"
    ) -> AsyncGenerator[None, None]:
        full_key = f"butai:lock:{resource_key}"
        lock_token = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (wait_timeout_ms / 1000.0)

        if self.redis and self._release_script:
            acquired_redis = False
            try:
                while True:
                    is_set = await self.redis.set(
                        full_key, lock_token, nx=True, px=ttl_ms
                    )
                    if is_set:
                        acquired_redis = True
                        break
                    if wait_timeout_ms <= 0 or loop.time() >= deadline:
                        raise LockAcquisitionError(error_msg)
                    await asyncio.sleep(random.uniform(0.01, 0.03))
            except LockAcquisitionError:
                raise
            except Exception as redis_err:
                logger.error(
                    f"⚠️ Redis 鎖服務異常，自動降級至 Postgres 顧問鎖: {redis_err}"
                )
                acquired_redis = False

            if acquired_redis:
                try:
                    yield
                finally:
                    try:
                        await self._release_script(
                            keys=[full_key], args=[lock_token]
                        )
                    except Exception:
                        pass
                return

        if not self.db:
            raise RuntimeError("Redis 鎖不可用，且未設定 PostgreSQL 鎖池")

        lock_id = self._key_to_int64(full_key)
        async with self.db.acquire() as conn:
            async with conn.transaction():
                while True:
                    got_lock = await conn.fetchval(
                        "SELECT pg_try_advisory_xact_lock($1)", lock_id
                    )
                    if got_lock:
                        break
                    if wait_timeout_ms <= 0 or loop.time() >= deadline:
                        raise LockAcquisitionError(error_msg)
                    await asyncio.sleep(random.uniform(0.015, 0.04))
                yield