"""Geohash、取餐碼與防超賣交易核心測試。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest

from migrations.runner import apply_migrations, resolve_database_url
from transactions import (
    DuplicateReservationError,
    EarlyTriggerError,
    ListingUnavailableError,
    ReservationConflictError,
    adjust_listing_quantity,
    cancel_reservation,
    encode_geohash,
    expire_listing,
    generate_pickup_code,
    pickup_reservation,
    release_expired_reservation,
    reserve_listing,
)


def test_encode_geohash_taiwan_locations():
    # 台北 101 (wsqqq) 與台北車站 (wsqqm)
    assert encode_geohash(25.033964, 121.564468, precision=5) == "wsqqq"
    assert encode_geohash(25.0478, 121.5170, precision=5) == "wsqqm"
    taichung_hash = encode_geohash(24.1508, 120.6512, precision=5)
    assert len(taichung_hash) == 5
    assert taichung_hash.startswith("wsm")


def test_encode_geohash_rejects_invalid_coords():
    with pytest.raises(ValueError):
        encode_geohash(95.0, 121.5)
    with pytest.raises(ValueError):
        encode_geohash(25.0, 185.0)


def test_generate_pickup_code_format():
    code = generate_pickup_code(6)
    assert len(code) == 6
    assert all(ch not in "0O1IL" for ch in code)


@pytest.fixture
async def db_pool():
    try:
        dsn = resolve_database_url()
        pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=15, timeout=2)
    except (RuntimeError, OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"本機 PostgreSQL 未啟動或 DATABASE_URL 未設定：{exc!r}")

    async with pool.acquire() as conn:
        await apply_migrations(conn)

    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture
async def clean_tables(db_pool: asyncpg.Pool):
    """每次測試前清空業務資料表，確保測試隔離。"""
    async with db_pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE TABLE reservations, listings, subscriptions, stores, users "
            "RESTART IDENTITY CASCADE"
        )


async def _create_owner_store_and_listing(
    conn: asyncpg.Connection,
    *,
    quantity_total: int = 10,
    pickup_end_offset_minutes: int = 120,
):
    owner_id = uuid4()
    await conn.execute(
        "INSERT INTO users (id, display_name, email) VALUES ($1, $2, $3)",
        owner_id,
        "測試店家老闆",
        f"owner-{owner_id.hex[:8]}@savebite.local",
    )
    lat, lng = 24.1508, 120.6512
    store_id = await conn.fetchval(
        """
        INSERT INTO stores (owner_user_id, source, name, address, lat, lng, geohash5)
        VALUES ($1, 'user', '測試烘焙坊', '臺中市南屯區公益路100號', $2, $3, $4)
        RETURNING id
        """,
        owner_id,
        lat,
        lng,
        encode_geohash(lat, lng),
    )
    now = datetime.now(UTC)
    listing_id = await conn.fetchval(
        """
        INSERT INTO listings (
            store_id, title, food_type, quantity_total, remaining,
            price, pickup_start, pickup_end, status
        )
        VALUES ($1, '測試餐包', 'bread', $2, $2, 0, $3, $4, 'active')
        RETURNING id
        """,
        store_id,
        quantity_total,
        now - timedelta(minutes=10),
        now + timedelta(minutes=pickup_end_offset_minutes),
    )
    return owner_id, int(store_id), int(listing_id)


@pytest.mark.db
async def test_concurrent_reservations_zero_oversell(db_pool: asyncpg.Pool, clean_tables):
    """50 位使用者同時搶 10 份：剛好 10 人成功、40 人 409、remaining=0、超賣 0 次。"""
    user_ids = [uuid4() for _ in range(50)]
    async with db_pool.acquire() as conn:
        _, _, listing_id = await _create_owner_store_and_listing(conn, quantity_total=10)
        await conn.executemany(
            "INSERT INTO users (id, display_name, email) VALUES ($1, $2, $3)",
            [(uid, f"測試者{i}", f"user-{i}@savebite.local") for i, uid in enumerate(user_ids)],
        )

    async def attempt(uid):
        async with db_pool.acquire() as conn:
            return await reserve_listing(conn, listing_id=listing_id, user_id=uid, qty=1)

    results = await asyncio.gather(*(attempt(uid) for uid in user_ids), return_exceptions=True)

    succeeded = [r for r in results if not isinstance(r, Exception)]
    unavailable = [r for r in results if isinstance(r, ListingUnavailableError)]
    unexpected = [
        r
        for r in results
        if isinstance(r, Exception) and not isinstance(r, ListingUnavailableError)
    ]

    assert unexpected == []
    assert len(succeeded) == 10
    assert len(unavailable) == 40

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT remaining, status, version FROM listings WHERE id = $1", listing_id
        )
        res_count = await conn.fetchval(
            "SELECT COUNT(*) FROM reservations WHERE listing_id = $1 AND status = 'held'",
            listing_id,
        )
    assert row["remaining"] == 0
    assert row["status"] == "sold_out"
    assert row["version"] == 11  # 初始 1 + 10 次扣減
    assert res_count == 10


@pytest.mark.db
async def test_duplicate_reservation_rolls_back_inventory(db_pool: asyncpg.Pool, clean_tables):
    """同一人重複預約時應觸發 DuplicateReservationError 且不扣減庫存。"""
    uid = uuid4()
    async with db_pool.acquire() as conn:
        _, _, listing_id = await _create_owner_store_and_listing(conn, quantity_total=5)
        await conn.execute(
            "INSERT INTO users (id, display_name, email) VALUES ($1, $2, $3)",
            uid,
            "重複預約測試者",
            "dup@savebite.local",
        )
        first = await reserve_listing(conn, listing_id=listing_id, user_id=uid, qty=1)
        assert first.listing_change.remaining == 4

        with pytest.raises(DuplicateReservationError):
            await reserve_listing(conn, listing_id=listing_id, user_id=uid, qty=1)

        remaining = await conn.fetchval("SELECT remaining FROM listings WHERE id = $1", listing_id)
    assert remaining == 4


@pytest.mark.db
async def test_cancel_pickup_release_and_expire_lifecycle(db_pool: asyncpg.Pool, clean_tables):
    u1, u2 = uuid4(), uuid4()
    async with db_pool.acquire() as conn:
        owner_id, _, listing_id = await _create_owner_store_and_listing(conn, quantity_total=1)
        await conn.executemany(
            "INSERT INTO users (id, display_name, email) VALUES ($1, $2, $3)",
            [
                (u1, "使用者1", "u1@savebite.local"),
                (u2, "使用者2", "u2@savebite.local"),
            ],
        )

        # 1. u1 搶最後 1 份 → sold_out
        r1 = await reserve_listing(conn, listing_id=listing_id, user_id=u1, qty=1, hold_minutes=30)
        assert r1.listing_change.status == "sold_out"

        # 2. 尚未到期就呼叫逾時釋出 → EarlyTriggerError（供 Lambda 重試）
        with pytest.raises(EarlyTriggerError):
            await release_expired_reservation(conn, reservation_id=r1.reservation_id)

        # 3. u1 主動取消 → 庫存回復為 1 且狀態變回 active
        cancel_change = await cancel_reservation(conn, reservation_id=r1.reservation_id, user_id=u1)
        assert cancel_change.remaining == 1
        assert cancel_change.status == "active"

        # 4. u2 預約並由店家核銷（非擁有者或錯誤碼會失敗）
        r2 = await reserve_listing(conn, listing_id=listing_id, user_id=u2, qty=1, hold_minutes=30)
        with pytest.raises(ReservationConflictError):
            await pickup_reservation(
                conn,
                reservation_id=r2.reservation_id,
                pickup_code="WRONG1",
                store_owner_id=owner_id,
            )
        picked_id = await pickup_reservation(
            conn,
            reservation_id=r2.reservation_id,
            pickup_code=r2.pickup_code,
            store_owner_id=owner_id,
        )
        assert picked_id == r2.reservation_id

        # 5. 調整份數（加 2 份 → active，remaining=2）
        adj = await adjust_listing_quantity(
            conn, listing_id=listing_id, store_owner_id=owner_id, delta=2
        )
        assert adj.remaining == 2
        assert adj.status == "active"

        # 6. u1 再次預約並模擬已逾時 → 冪等釋出（呼叫兩次只加回一次）
        r3 = await reserve_listing(conn, listing_id=listing_id, user_id=u1, qty=1, hold_minutes=30)
        await conn.execute(
            "UPDATE reservations SET hold_until = now() - interval '1 minute' WHERE id = $1",
            r3.reservation_id,
        )
        rel1 = await release_expired_reservation(conn, reservation_id=r3.reservation_id)
        rel2 = await release_expired_reservation(conn, reservation_id=r3.reservation_id)
        assert rel1.released is True
        assert rel1.listing_change is not None
        assert rel1.listing_change.remaining == 2
        assert rel2.released is False
        assert rel2.reason == "already_finalized"

        # 7. 模擬貼文到期 → expire_listing 轉 expired
        await conn.execute(
            "UPDATE listings SET pickup_end = now() - interval '1 minute' WHERE id = $1",
            listing_id,
        )
        exp = await expire_listing(conn, listing_id=listing_id)
        assert exp.expired is True
        assert exp.listing_change is not None
        assert exp.listing_change.status == "expired"
