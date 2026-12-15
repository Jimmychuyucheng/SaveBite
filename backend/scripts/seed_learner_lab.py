"""僅在開發環境用 A 的工具準備店家與貼文，不建立真實帳號。"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
from pathlib import Path

import asyncpg
from seed.generate_mock_data import seed_mock_listings
from seed.import_open_data import load_open_data_file, upsert_stores

SAMPLE_PATH = Path(__file__).resolve().parents[2] / "db" / "seed" / "sample_restaurants.json"


async def prepare_seed(connection: asyncpg.Connection) -> int:
    """在交易鎖內沿用 A 的匯入與貼文函式，避免兩台 EC2 重複產生。"""
    async with connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock($1)", 825359002)
        # 已有有效貼文就保留，不在每次開機重複新增。
        active = await connection.fetchval(
            "SELECT EXISTS(SELECT 1 FROM listings WHERE status = 'active' AND pickup_end > now())"
        )
        if active:
            return 0
        # 有使用者建立的店家時不自動替他們建立測試貼文。
        user_stores = await connection.fetchval(
            "SELECT EXISTS(SELECT 1 FROM stores WHERE source = 'user')"
        )
        if user_stores:
            return 0
        stores, _ = load_open_data_file(SAMPLE_PATH)
        await upsert_stores(connection, stores)
        # 沿用 A 的餐點範本；畫面測試不需要建立壓測帳號或搶購目標。
        return await seed_mock_listings(connection, 100, rng=random.Random(42))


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
