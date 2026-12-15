"""僅在開發環境用 A 的工具準備店家與貼文，不建立真實帳號。"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
from pathlib import Path
from typing import Any

import asyncpg
from seed.generate_mock_data import seed_mock_listings
from seed.import_open_data import load_open_data_file, upsert_stores

SAMPLE_PATH = Path(__file__).resolve().parents[2] / "db" / "seed" / "sample_restaurants.json"


class SampleStoreConnection:
    """讓 A 的貼文工具只選範例店家，避免把測試貼文放到使用者店家。"""

    def __init__(self, connection: asyncpg.Connection, store_ids: list[int]) -> None:
        self.connection = connection
        self.store_ids = store_ids

    async def fetch(self, query: str) -> list[dict[str, int]]:
        """攔截 A 工具讀取所有店家的查詢，回傳範例店家編號。"""
        if " ".join(query.split()) != "SELECT id FROM stores ORDER BY id":
            raise ValueError("A 的 seed 查詢格式已變更，請先檢查")
        return [{"id": store_id} for store_id in self.store_ids]

    def transaction(self) -> Any:
        """沿用原連線的交易，讓貼文與店家一起成功或失敗。"""
        return self.connection.transaction()

    async def executemany(self, query: str, records: Any) -> Any:
        """將 A 工具產生的貼文寫入原連線。"""
        return await self.connection.executemany(query, records)


async def prepare_seed(connection: asyncpg.Connection) -> int:
    """在交易鎖內沿用 A 的匯入與貼文函式，避免兩台 EC2 重複產生。"""
    async with connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock($1)", 825359002)
        # 先匯入 A 的範例店家，保留使用者原本建立的店家。
        stores, _ = load_open_data_file(SAMPLE_PATH)
        if not stores:
            raise RuntimeError("A 的範例店家資料為空")
        await upsert_stores(connection, stores)
        refs = [store.source_ref for store in stores]
        rows = await connection.fetch(
            "SELECT id FROM stores WHERE source = 'open_data' AND source_ref = ANY($1::text[]) "
            "ORDER BY id",
            refs,
        )
        store_ids = [row["id"] for row in rows]
        if not store_ids:
            raise RuntimeError("找不到已匯入的範例店家")
        # 只檢查範例店家的有效貼文，避免其他店家阻止 seed 或重複新增。
        active = await connection.fetchval(
            "SELECT EXISTS(SELECT 1 FROM listings WHERE store_id = ANY($1::bigint[]) "
            "AND status = 'active' AND pickup_end > now())",
            store_ids,
        )
        if active:
            return 0
        # 沿用 A 的餐點範本；畫面測試不需要建立壓測帳號或搶購目標。
        sample_connection = SampleStoreConnection(connection, store_ids)
        return await seed_mock_listings(sample_connection, 100, rng=random.Random(42))


async def main() -> None:
    """只有明確開啟的開發環境才能寫入，連線資訊由執行環境提供。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-demo", action="store_true")
    args = parser.parse_args()
    if not args.confirm_demo or os.environ.get("APP_ENV") != "dev":
        raise SystemExit("僅限 APP_ENV=dev 且指定 --confirm-demo")
    connection = await asyncpg.connect(dsn=os.environ["DATABASE_URL"])
    try:
        count = await prepare_seed(connection)
        print(f"A 的示範資料準備完成，本次新增 {count} 篇貼文。")
    finally:
        await connection.close()


if __name__ == "__main__":
    asyncio.run(main())
