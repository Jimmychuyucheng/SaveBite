"""實驗三對照基準腳本：直接對 PostgreSQL 比較 Naive vs. Atomic 防超賣效果。

同時適用於本機 Docker PostgreSQL 與 AWS EC2（Session Manager 直連 RDS）。

用法（在 db/ 目錄）：
    uv run python -m transactions.benchmark_oversell --users 100 --qty 10 --pool-size 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import asyncpg

from migrations.runner import resolve_database_url
from seed.generate_mock_data import seed_loadtest_users
from transactions.core import ListingUnavailableError, reserve_listing
from transactions.naive import create_naive_listing, reserve_listing_naive


@dataclass(frozen=True)
class BenchmarkResult:
    strategy: str
    users: int
    initial_qty: int
    succeeded: int
    conflicts: int
    other_errors: int
    final_remaining: int
    oversold_count: int
    elapsed_ms: float


async def _run_single_experiment(
    pool: asyncpg.Pool,
    *,
    strategy: str,
    user_ids: list[UUID],
    store_id: int,
    qty: int,
    keep_data: bool,
) -> BenchmarkResult:
    async with pool.acquire() as conn:
        if strategy == "naive":
            listing_id = await create_naive_listing(conn, store_id=store_id, quantity_total=qty)
            listing_table = "exp_naive_listings"
            res_table = "exp_naive_reservations"
        else:
            now = datetime.now(UTC)
            listing_id = int(
                await conn.fetchval(
                    """
                    INSERT INTO listings (
                        store_id, title, food_type, quantity_total, remaining,
                        price, pickup_start, pickup_end, status
                    )
                    VALUES ($1, $2, 'bento', $3, $3, 0, $4, $5, 'active')
                    RETURNING id
                    """,
                    store_id,
                    f"【實驗三 Atomic 對照】限量便當（{qty} 份）",
                    qty,
                    now - timedelta(minutes=5),
                    now + timedelta(hours=6),
                )
            )
            listing_table = "listings"
            res_table = "reservations"

    async def attempt(uid: UUID):
        async with pool.acquire() as conn:
            if strategy == "naive":
                return await reserve_listing_naive(conn, listing_id=listing_id, user_id=uid, qty=1)
            return await reserve_listing(conn, listing_id=listing_id, user_id=uid, qty=1)

    t0 = time.perf_counter()
    results = await asyncio.gather(*(attempt(uid) for uid in user_ids), return_exceptions=True)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    succeeded = sum(1 for r in results if not isinstance(r, Exception))
    conflicts = sum(1 for r in results if isinstance(r, ListingUnavailableError))
    other_errors = sum(
        1
        for r in results
        if isinstance(r, Exception) and not isinstance(r, ListingUnavailableError)
    )

    async with pool.acquire() as conn:
        final_remaining = int(
            await conn.fetchval(f"SELECT remaining FROM {listing_table} WHERE id = $1", listing_id)
        )
        if not keep_data:
            await conn.execute(f"DELETE FROM {res_table} WHERE listing_id = $1", listing_id)
            await conn.execute(f"DELETE FROM {listing_table} WHERE id = $1", listing_id)

    return BenchmarkResult(
        strategy=strategy,
        users=len(user_ids),
        initial_qty=qty,
        succeeded=succeeded,
        conflicts=conflicts,
        other_errors=other_errors,
        final_remaining=final_remaining,
        oversold_count=max(0, succeeded - qty),
        elapsed_ms=round(elapsed_ms, 1),
    )


async def run_comparison(
    *,
    database_url: str | None = None,
    users: int = 100,
    qty: int = 10,
    pool_size: int = 20,
    keep_data: bool = False,
) -> list[BenchmarkResult]:
    dsn = resolve_database_url(database_url)
    pool = await asyncpg.create_pool(dsn=dsn, min_size=min(2, pool_size), max_size=pool_size)
    try:
        async with pool.acquire() as conn:
            store_id = await conn.fetchval("SELECT id FROM stores ORDER BY id LIMIT 1")
            if store_id is None:
                raise RuntimeError("stores 表為空，請先執行 seed.import_open_data 匯入店家")
            user_ids = await seed_loadtest_users(conn, users)

        naive_res = await _run_single_experiment(
            pool,
            strategy="naive",
            user_ids=user_ids,
            store_id=int(store_id),
            qty=qty,
            keep_data=keep_data,
        )
        atomic_res = await _run_single_experiment(
            pool,
            strategy="atomic",
            user_ids=user_ids,
            store_id=int(store_id),
            qty=qty,
            keep_data=keep_data,
        )
        return [naive_res, atomic_res]
    finally:
        await pool.close()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="實驗三：Naive vs. Atomic 防超賣對照測試")
    parser.add_argument("--users", type=int, default=100, help="併發搶購人數（預設 100）")
    parser.add_argument("--qty", type=int, default=10, help="初始份數（預設 10）")
    parser.add_argument("--pool-size", type=int, default=20, help="連線池併發連線數（預設 20）")
    parser.add_argument("--keep-data", action="store_true", help="保留實驗產生的測試貼文與預約")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式輸出結果")
    parser.add_argument("--database-url", default=None, help="PostgreSQL 連線字串")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    results = asyncio.run(
        run_comparison(
            database_url=args.database_url,
            users=args.users,
            qty=args.qty,
            pool_size=args.pool_size,
            keep_data=args.keep_data,
        )
    )
    if args.json:
        print(json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2))
        return

    print("\n================ 實驗三：Naive vs. Atomic 防超賣對照 ================")
    print(
        f"{'策略':<10} {'搶購人數':>8} {'份數':>6} {'成功':>6} {'衝突':>6} "
        f"{'最終餘量':>8} {'超賣數':>6} {'耗時(ms)':>10}"
    )
    print("-" * 69)
    for r in results:
        print(
            f"{r.strategy:<10} {r.users:>8} {r.initial_qty:>6} {r.succeeded:>6} "
            f"{r.conflicts:>6} {r.final_remaining:>8} {r.oversold_count:>6} {r.elapsed_ms:>10.1f}"
        )
    print("=" * 69)


if __name__ == "__main__":
    main()
