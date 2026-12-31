import asyncio
import pytest
from core.redis_lock import HybridLockManager, LockAcquisitionError

class FakeRedis:
    """模擬記憶體版原子 Redis，供免外部網路快速單元壓力測試"""
    def __init__(self):
        self._store = {}

    def register_script(self, script: str):
        async def _run(keys, args):
            if self._store.get(keys[0]) == args[0]:
                del self._store[keys[0]]
                return 1
            return 0
        return _run

    async def set(self, key: str, value: str, nx: bool = False, px: int = 5000):
        if nx and key in self._store:
            return False
        self._store[key] = value
        return True

@pytest.mark.asyncio
async def test_100_concurrent_clicks_only_one_succeeds():
    """高併發壓力測試：模擬 100 個協程同一毫秒搶按同一按鈕，僅允許 1 個進入"""
    lock_mgr = HybridLockManager(FakeRedis(), db_pool=None)
    success_count = 0
    blocked_count = 0

    async def worker():
        nonlocal success_count, blocked_count
        try:
            async with lock_mgr.acquire("stress:btn:user_1", ttl_ms=2000, wait_timeout_ms=0):
                success_count += 1
                await asyncio.sleep(0.05)  # 模擬資料庫寫入耗時
        except LockAcquisitionError:
            blocked_count += 1

    await asyncio.gather(*(worker() for _ in range(100)))
    assert success_count == 1
    assert blocked_count == 99
