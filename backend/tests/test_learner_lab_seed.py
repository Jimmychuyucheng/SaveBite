"""以假資料庫檢查 A 的種子工具只在合適時執行。"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import seed_learner_lab


class FakeConnection:
    """模擬交易鎖與資料存在狀態，不連線資料庫。"""

    def __init__(self, values: list[bool]) -> None:
        self.values = iter(values)
        self.execute = AsyncMock()

    @asynccontextmanager
    async def transaction(self):
        """提供 asyncpg 的交易介面。"""
        yield

    async def fetchval(self, sql: str) -> bool:
        """依序回傳有效貼文與使用者店家是否存在。"""
        return next(self.values)


@pytest.mark.asyncio
async def test_seed_uses_a_tools_when_database_is_empty(monkeypatch) -> None:
    """使用 A 的店家匯入與貼文產生函式。"""
    stores = [object()]
    monkeypatch.setattr(seed_learner_lab, "load_open_data_file", Mock(return_value=(stores, 0)))
    upsert = AsyncMock(return_value=1)
    generate = AsyncMock(return_value=100)
    monkeypatch.setattr(seed_learner_lab, "upsert_stores", upsert)
    monkeypatch.setattr(seed_learner_lab, "seed_mock_listings", generate)
    connection = FakeConnection([False, False])
    assert await seed_learner_lab.prepare_seed(connection) == 100
    upsert.assert_awaited_once_with(connection, stores)
    assert generate.await_args.args == (connection, 100)
    connection.execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("values", [[True], [False, True]])
async def test_seed_skips_existing_data(values: list[bool], monkeypatch) -> None:
    """已有有效貼文或使用者店家時，保留現有資料。"""
    generate = AsyncMock()
    monkeypatch.setattr(seed_learner_lab, "seed_mock_listings", generate)
    assert await seed_learner_lab.prepare_seed(FakeConnection(values)) == 0
    generate.assert_not_awaited()
