"""實驗三（ARCHITECTURE.md §9）天真寫法（Naive Baseline）對照實作。

⚠️ 僅供實驗三效能與正確性對照使用，嚴禁在正式預約路徑呼叫！
本模組故意採用「先 SELECT 檢查、再無條件 UPDATE 扣減」的 TOCTOU 反模式，
並操作與正式表完全隔離的 exp_naive_listings / exp_naive_reservations，
用來在壓力測試中量化「沒有列鎖條件 UPDATE 時會發生多少次超賣」。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import asyncpg

from transactions.core import (
    InvalidQuantityError,
    ListingStateChange,
    ListingUnavailableError,
    ReservationResult,
    generate_pickup_code,
)


async def create_naive_listing(
    conn: asyncpg.Connection,
    *,
    store_id: int,
    quantity_total: int = 10,
    duration_hours: int = 6,
) -> int:
    """在實驗隔離表 exp_naive_listings 建立一筆測試貼文，回傳 listing_id。"""
    if quantity_total <= 0:
        raise InvalidQuantityError(f"份數必須大於 0：{quantity_total}")

    now = datetime.now(UTC)
    listing_id = await conn.fetchval(
        """
        INSERT INTO exp_naive_listings (
            store_id, title, food_type, quantity_total, remaining,
            price, pickup_start, pickup_end, status
        )
        VALUES ($1, $2, 'bento', $3, $3, 0, $4, $5, 'active')
        RETURNING id
        """,
        store_id,
        f"【實驗三 Naive 對照】限量便當（{quantity_total} 份）",
        quantity_total,
        now - timedelta(minutes=5),
        now + timedelta(hours=duration_hours),
    )
    assert listing_id is not None
    return int(listing_id)


async def reserve_listing_naive(
    conn: asyncpg.Connection,
    *,
    listing_id: int,
    user_id: UUID,
    qty: int = 1,
    hold_minutes: int = 30,
    pickup_code: str | None = None,
) -> ReservationResult:
    """天真寫法（先 SELECT 再 UPDATE）：高併發下會發生競態條件導致超賣。

    反模式說明：
    1. 先執行不加鎖的 SELECT 讀取 remaining，多個併發請求會同時看到 remaining >= qty。
    2. 應用層檢查通過後才送出 UPDATE（無 WHERE remaining >= qty 條件），
       導致多個請求疊加扣減，使 remaining 降為負數、實際預約筆數大於總份數。
    """
    if qty <= 0:
        raise InvalidQuantityError(f"預約份數必須大於 0：{qty}")
    if hold_minutes <= 0:
        raise ValueError(f"hold_minutes 必須大於 0：{hold_minutes}")

    # Step 1：不加 FOR UPDATE 的先讀檢查（TOCTOU 競態視窗起點）
    row = await conn.fetchrow(
        """
        SELECT l.remaining, l.status, l.pickup_end, s.geohash5, now() AS db_now
        FROM exp_naive_listings l
        JOIN stores s ON s.id = l.store_id
        WHERE l.id = $1
        """,
        listing_id,
    )
    if (
        row is None
        or row["status"] != "active"
        or row["remaining"] < qty
        or row["db_now"] >= row["pickup_end"]
    ):
        raise ListingUnavailableError("貼文已搶完、已過期或不可預約")

    code = pickup_code or generate_pickup_code()

    # Step 2：未檢查 remaining >= qty 直接扣減並寫入預約
    async with conn.transaction():
        updated = await conn.fetchrow(
            """
            UPDATE exp_naive_listings
            SET remaining  = remaining - $2,
                status     = CASE WHEN remaining - $2 <= 0 THEN 'sold_out' ELSE status END,
                version    = version + 1,
                updated_at = now()
            WHERE id = $1
            RETURNING remaining, status, version
            """,
            listing_id,
            qty,
        )
        assert updated is not None

        inserted = await conn.fetchrow(
            """
            INSERT INTO exp_naive_reservations (
                listing_id, user_id, qty, pickup_code, hold_until
            )
            VALUES (
                $1,
                $2,
                $3,
                $4,
                LEAST(now() + make_interval(mins => $5), $6)
            )
            RETURNING id, hold_until
            """,
            listing_id,
            user_id,
            qty,
            code,
            hold_minutes,
            row["pickup_end"],
        )

    assert inserted is not None
    return ReservationResult(
        reservation_id=inserted["id"],
        listing_id=listing_id,
        user_id=user_id,
        qty=qty,
        pickup_code=code,
        hold_until=inserted["hold_until"],
        listing_change=ListingStateChange(
            listing_id=listing_id,
            remaining=updated["remaining"],
            status=updated["status"],
            version=updated["version"],
            geohash5=row["geohash5"],
        ),
    )
