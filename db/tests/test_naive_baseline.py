"""實驗三 Naive Baseline 對照測試：驗證隔離表遷移與高併發確實會產生超賣。"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import asyncpg
import pytest

from migrations.runner import apply_migrations, list_migration_files, resolve_database_url
from transactions import (
    ListingUnavailableError,
    create_naive_listing,
    encode_geohash,
    reserve_listing_naive,
)


def test_naive_experiment_migration_file_ordered_after_initial():
    names = [p.name for p in list_migration_files()]
    assert "001_initial_schema.sql" in names
    assert "002_experiment_naive_tables.sql" in names
    assert names.index("001_initial_schema.sql") < names.index("002_experiment_naive_tables.sql")


@pytest.mark.db
async def test_naive_baseline_reproduces_oversell_under_concurrency():
    """50 位使用者同時用天真寫法搶 10 份：預期發生超賣（成功數 > 10 且 remaining < 0）。"""
    try:
        dsn = resolve_database_url()
        pool = await asyncpg.create_pool(dsn=dsn, min_size=5, max_size=25, timeout=2)
    except (RuntimeError, OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"本機 PostgreSQL 未啟動或 DATABASE_URL 未設定：{exc!r}")

    try:
        async with pool.acquire() as conn:
            await apply_migrations(conn)
            await conn.execute(
                "TRUNCATE TABLE exp_naive_reservations, exp_naive_listings, "
                "reservations, listings, subscriptions, stores, users RESTART IDENTITY CASCADE"
            )
            lat, lng = 24.1508, 120.6512
            store_id = int(
                await conn.fetchval(
                    """
                    INSERT INTO stores (owner_user_id, source, name, address, lat, lng, geohash5)
                    VALUES (NULL, 'open_data', 'Naive測試店', '臺中市南屯區公益路1號', $1, $2, $3)
                    RETURNING id
                    """,
                    lat,
                    lng,
                    encode_geohash(lat, lng),
                )
            )
            listing_id = await create_naive_listing(conn, store_id=store_id, quantity_total=10)
            user_ids = [uuid4() for _ in range(50)]
            await conn.executemany(
                "INSERT INTO users (id, display_name, email) VALUES ($1, $2, $3)",
                [
                    (uid, f"測試者{i}", f"naive-{i}@savebite.local")
                    for i, uid in enumerate(user_ids)
                ],
            )

        async def attempt(uid):
            async with pool.acquire() as conn:
                return await reserve_listing_naive(conn, listing_id=listing_id, user_id=uid, qty=1)

        results = await asyncio.gather(*(attempt(uid) for uid in user_ids), return_exceptions=True)
        succeeded = [r for r in results if not isinstance(r, Exception)]
        unexpected = [
            r
            for r in results
            if isinstance(r, Exception) and not isinstance(r, ListingUnavailableError)
        ]

        async with pool.acquire() as conn:
            final_remaining = await conn.fetchval(
                "SELECT remaining FROM exp_naive_listings WHERE id = $1", listing_id
            )

        assert unexpected == []
        # 天真寫法在 25 條連線併發下應出現超賣（至少大於 10 筆成功、餘量變負）
        assert len(succeeded) > 10
        assert final_remaining < 0
    finally:
        await pool.close()
