"""用假連線檢查 A 的 seed 只寫入範例店家。"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from scripts import seed_learner_lab


class FakeConnection:
    """模擬資料庫中的範例店家與既有使用者店家。"""

    def __init__(self, *, active: bool = False, sample_ids: tuple[int, ...] = (10, 11)) -> None:
        self.active = active
        self.sample_ids = sample_ids
        self.execute = AsyncMock()
        self.executemany = AsyncMock()

    @asynccontextmanager
    async def transaction(self):
        """提供 A 的工具需要的交易介面。"""
        yield

    async def fetch(self, sql: str, refs: list[str]) -> list[dict[str, int]]:
        """只回傳依來源編號找出的範例店家，使用者店家編號 1 不在其中。"""
        assert "source = 'open_data'" in sql
        assert refs
        return [{"id": store_id} for store_id in self.sample_ids]

    async def fetchval(self, sql: str, ids: list[int]) -> bool:
        """檢查有效貼文時只能傳入範例店家編號。"""
        assert "store_id = ANY" in sql
        assert ids == list(self.sample_ids)
        return self.active


@pytest.mark.asyncio
async def test_seed_with_existing_user_store(monkeypatch) -> None:
    """即使有使用者店家，仍替範例店家產生貼文，且不寫到使用者店家。"""
    upsert = AsyncMock()
    monkeypatch.setattr(seed_learner_lab, "upsert_stores", upsert)
    connection = FakeConnection()
    assert await seed_learner_lab.prepare_seed(connection) == 100
    upsert.assert_awaited_once()
    records = connection.executemany.await_args.args[1]
    assert len(records) == 100
    assert {record[0] for record in records} <= {10, 11}


@pytest.mark.asyncio
async def test_seed_skips_existing_sample_listings(monkeypatch) -> None:
    """範例店家已有有效貼文時，不再重複產生。"""
    monkeypatch.setattr(seed_learner_lab, "upsert_stores", AsyncMock())
    connection = FakeConnection(active=True)
    assert await seed_learner_lab.prepare_seed(connection) == 0
    connection.executemany.assert_not_awaited()


@pytest.mark.asyncio
async def test_seed_reports_missing_sample_stores(monkeypatch) -> None:
    """找不到匯入的範例店家時回報錯誤。"""
    monkeypatch.setattr(seed_learner_lab, "upsert_stores", AsyncMock())
    with pytest.raises(RuntimeError, match="找不到已匯入"):
        await seed_learner_lab.prepare_seed(FakeConnection(sample_ids=()))
