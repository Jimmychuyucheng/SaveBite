"""防超賣與預約生命週期交易核心（依 docs/ARCHITECTURE.md §6.1–§6.3、§6.11）。

所有狀態異動皆以 PostgreSQL 原子條件 UPDATE（Row-level Lock）完成，
禁止先 SELECT 再 UPDATE 的天真寫法，確保高併發下超賣次數為 0。

本模組不依賴 FastAPI HTTP 物件，可供後端 API 與逾時釋出 Lambda 共用。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg

# 去除易混淆字元（0/O、1/I/L），方便現場口頭或視覺核對取餐碼
_PICKUP_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


class TransactionError(Exception):
    """交易層基礎例外。"""


class InvalidQuantityError(TransactionError):
    """預約數量無效（例如 <= 0 或 delta == 0）。"""


class ListingUnavailableError(TransactionError):
    """貼文庫存不足、已搶完、已過期、已下架或不存在（對應 HTTP 409）。"""


class DuplicateReservationError(TransactionError):
    """同一使用者對同一貼文已有進行中或已領取的預約（對應 HTTP 409）。"""


class ReservationConflictError(TransactionError):
    """預約狀態不符合操作條件，例如取餐碼錯誤、已逾時、已取消或非本人（對應 HTTP 409）。"""


class EarlyTriggerError(TransactionError):
    """排程提早於到期時間觸發；呼叫端（Lambda）應拋出例外觸發非同步重試。"""


@dataclass(frozen=True)
class ListingStateChange:
    """貼文庫存或狀態變更結果，供 COMMIT 後發布至 Redis `area:{geohash5}`。"""

    listing_id: int
    remaining: int
    status: str
    version: int
    geohash5: str


@dataclass(frozen=True)
class ReservationResult:
    """預約成功後的交易結果。"""

    reservation_id: int
    listing_id: int
    user_id: UUID
    qty: int
    pickup_code: str
    hold_until: datetime
    listing_change: ListingStateChange


@dataclass(frozen=True)
class ReleaseResult:
    """逾時釋出執行結果（冪等）。"""

    released: bool
    reason: str  # "released" | "already_finalized" | "not_found"
    listing_change: ListingStateChange | None = None


@dataclass(frozen=True)
class ExpireResult:
    """貼文到期下架執行結果（冪等）。"""

    expired: bool
    reason: str  # "expired" | "already_finalized" | "rescheduled" | "not_found"
    listing_change: ListingStateChange | None = None


def generate_pickup_code(length: int = 6) -> str:
    """產生現場核銷短碼（預設 6 碼大寫英數，例如 A3F9K2）。"""
    return "".join(secrets.choice(_PICKUP_CODE_ALPHABET) for _ in range(length))


async def reserve_listing(
    conn: asyncpg.Connection,
    *,
    listing_id: int,
    user_id: UUID,
    qty: int = 1,
    hold_minutes: int = 30,
    pickup_code: str | None = None,
) -> ReservationResult:
    """原子扣減庫存並寫入預約紀錄（ARCHITECTURE.md §6.1）。

    1. 單一條件 UPDATE 利用 PostgreSQL 列鎖原子檢查 status、pickup_end 與 remaining >= qty。
    2. 扣減後若 remaining 歸零，自動將 status 轉為 'sold_out'，並將 version + 1。
    3. 寫入 reservations，hold_until 取 now() + hold_minutes 與 pickup_end 較早者。
    4. 若違反 reservations_one_active_idx（同一人重複預約），整筆交易 ROLLBACK 還原庫存。
    """
    if qty <= 0:
        raise InvalidQuantityError(f"預約份數必須大於 0：{qty}")
    if hold_minutes <= 0:
        raise ValueError(f"hold_minutes 必須大於 0：{hold_minutes}")

    code = pickup_code or generate_pickup_code()

    async with conn.transaction():
        updated = await conn.fetchrow(
            """
            UPDATE listings l
            SET remaining  = l.remaining - $2,
                status     = CASE WHEN l.remaining - $2 = 0 THEN 'sold_out' ELSE l.status END,
                version    = l.version + 1,
                updated_at = now()
            FROM stores s
            WHERE l.id = $1
              AND s.id = l.store_id
              AND l.status = 'active'
              AND l.remaining >= $2
              AND now() < l.pickup_end
            RETURNING l.remaining, l.status, l.version, l.pickup_end, s.geohash5
            """,
            listing_id,
            qty,
        )
        if updated is None:
            raise ListingUnavailableError("貼文已搶完、已過期或不可預約")

        try:
            inserted = await conn.fetchrow(
                """
                INSERT INTO reservations (listing_id, user_id, qty, pickup_code, hold_until)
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
                updated["pickup_end"],
            )
        except asyncpg.UniqueViolationError as exc:
            if exc.constraint_name == "reservations_one_active_idx":
                raise DuplicateReservationError("您已預約過此剩食貼文") from exc
            raise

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
            geohash5=updated["geohash5"],
        ),
    )


async def pickup_reservation(
    conn: asyncpg.Connection,
    *,
    reservation_id: int,
    pickup_code: str,
    store_owner_id: UUID,
) -> int:
    """店家輸入取餐碼核銷預約（ARCHITECTURE.md §6.2）。

    僅限該店家擁有者，且須在保留時間（hold_until）內核銷。
    """
    row = await conn.fetchrow(
        """
        UPDATE reservations r
        SET status     = 'picked_up',
            updated_at = now()
        FROM listings l, stores s
        WHERE r.id = $1
          AND r.pickup_code = $2
          AND r.status = 'held'
          AND now() < r.hold_until
          AND l.id = r.listing_id
          AND s.id = l.store_id
          AND s.owner_user_id = $3
        RETURNING r.id
        """,
        reservation_id,
        pickup_code,
        store_owner_id,
    )
    if row is None:
        raise ReservationConflictError("取餐碼錯誤、預約已逾時、已領取，或非此店家擁有者")
    return row["id"]


async def cancel_reservation(
    conn: asyncpg.Connection,
    *,
    reservation_id: int,
    user_id: UUID,
) -> ListingStateChange:
    """使用者取消自己的預約並原子加回庫存（ARCHITECTURE.md §6.2）。

    注意：不可與逾時釋出共用 SQL，因為使用者是在 hold_until 之前主動取消。
    """
    async with conn.transaction():
        cancelled = await conn.fetchrow(
            """
            UPDATE reservations
            SET status     = 'cancelled',
                updated_at = now()
            WHERE id = $1
              AND user_id = $2
              AND status = 'held'
            RETURNING listing_id, qty
            """,
            reservation_id,
            user_id,
        )
        if cancelled is None:
            raise ReservationConflictError("預約不存在、已領取、已釋出、已取消，或非本人預約")

        updated = await conn.fetchrow(
            """
            UPDATE listings l
            SET remaining  = l.remaining + $2,
                status     = CASE
                               WHEN l.status = 'sold_out' AND now() < l.pickup_end
                               THEN 'active'
                               ELSE l.status
                             END,
                version    = l.version + 1,
                updated_at = now()
            FROM stores s
            WHERE l.id = $1
              AND s.id = l.store_id
            RETURNING l.remaining, l.status, l.version, s.geohash5
            """,
            cancelled["listing_id"],
            cancelled["qty"],
        )

    assert updated is not None
    return ListingStateChange(
        listing_id=cancelled["listing_id"],
        remaining=updated["remaining"],
        status=updated["status"],
        version=updated["version"],
        geohash5=updated["geohash5"],
    )


async def release_expired_reservation(
    conn: asyncpg.Connection,
    *,
    reservation_id: int,
) -> ReleaseResult:
    """逾時釋出預約（冪等，供 Lambda 與安全網掃描使用，ARCHITECTURE.md §6.3）。

    若更新為 0 列且該筆預約仍為 held 但 hold_until > now()（排程提早觸發），
    拋出 EarlyTriggerError 讓 Lambda 非同步重試，避免份數永遠卡住。
    """
    async with conn.transaction():
        released = await conn.fetchrow(
            """
            UPDATE reservations
            SET status     = 'released',
                updated_at = now()
            WHERE id = $1
              AND status = 'held'
              AND hold_until <= now()
            RETURNING listing_id, qty
            """,
            reservation_id,
        )

        if released is None:
            current = await conn.fetchrow(
                """
                SELECT status, hold_until, now() AS db_now
                FROM reservations
                WHERE id = $1
                """,
                reservation_id,
            )
            if current is None:
                return ReleaseResult(released=False, reason="not_found")
            if current["status"] != "held":
                return ReleaseResult(released=False, reason="already_finalized")
            if current["hold_until"] > current["db_now"]:
                raise EarlyTriggerError(
                    f"預約 {reservation_id} 尚未到期"
                    f"（hold_until={current['hold_until']}），等待重試"
                )
            return ReleaseResult(released=False, reason="already_finalized")

        updated = await conn.fetchrow(
            """
            UPDATE listings l
            SET remaining  = l.remaining + $2,
                status     = CASE
                               WHEN l.status = 'sold_out' AND now() < l.pickup_end
                               THEN 'active'
                               ELSE l.status
                             END,
                version    = l.version + 1,
                updated_at = now()
            FROM stores s
            WHERE l.id = $1
              AND s.id = l.store_id
            RETURNING l.remaining, l.status, l.version, s.geohash5
            """,
            released["listing_id"],
            released["qty"],
        )

    assert updated is not None
    return ReleaseResult(
        released=True,
        reason="released",
        listing_change=ListingStateChange(
            listing_id=released["listing_id"],
            remaining=updated["remaining"],
            status=updated["status"],
            version=updated["version"],
            geohash5=updated["geohash5"],
        ),
    )


async def expire_listing(
    conn: asyncpg.Connection,
    *,
    listing_id: int,
    early_window_minutes: int = 5,
) -> ExpireResult:
    """貼文到期下架（冪等，供 Lambda 與安全網掃描使用，ARCHITECTURE.md §6.3）。"""
    updated = await conn.fetchrow(
        """
        UPDATE listings l
        SET status     = 'expired',
            version    = l.version + 1,
            updated_at = now()
        FROM stores s
        WHERE l.id = $1
          AND s.id = l.store_id
          AND l.status IN ('active', 'sold_out')
          AND l.pickup_end <= now()
        RETURNING l.remaining, l.status, l.version, s.geohash5
        """,
        listing_id,
    )
    if updated is not None:
        return ExpireResult(
            expired=True,
            reason="expired",
            listing_change=ListingStateChange(
                listing_id=listing_id,
                remaining=updated["remaining"],
                status=updated["status"],
                version=updated["version"],
                geohash5=updated["geohash5"],
            ),
        )

    current = await conn.fetchrow(
        """
        SELECT status,
               pickup_end,
               now() AS db_now,
               (pickup_end <= now() + make_interval(mins => $2)) AS within_early_window
        FROM listings
        WHERE id = $1
        """,
        listing_id,
        early_window_minutes,
    )
    if current is None:
        return ExpireResult(expired=False, reason="not_found")
    if current["status"] not in ("active", "sold_out"):
        return ExpireResult(expired=False, reason="already_finalized")
    if current["within_early_window"]:
        raise EarlyTriggerError(
            f"貼文 {listing_id} 尚未到期（pickup_end={current['pickup_end']}），等待重試"
        )
    return ExpireResult(expired=False, reason="rescheduled")


async def adjust_listing_quantity(
    conn: asyncpg.Connection,
    *,
    listing_id: int,
    store_owner_id: UUID,
    delta: int,
) -> ListingStateChange:
    """店家調整貼文總份數與剩餘份數（ARCHITECTURE.md §6.11）。

    不可將剩餘份數減到小於 0（不能低於已預約的量）。
    """
    if delta == 0:
        raise InvalidQuantityError("調整份數 delta 不可為 0")

    updated = await conn.fetchrow(
        """
        UPDATE listings l
        SET quantity_total = l.quantity_total + $2,
            remaining      = l.remaining + $2,
            status         = CASE
                               WHEN now() < l.pickup_end THEN
                                 CASE WHEN l.remaining + $2 = 0 THEN 'sold_out' ELSE 'active' END
                               ELSE l.status
                             END,
            version        = l.version + 1,
            updated_at     = now()
        FROM stores s
        WHERE l.id = $1
          AND s.id = l.store_id
          AND s.owner_user_id = $3
          AND l.status IN ('active', 'sold_out')
          AND l.quantity_total + $2 > 0
          AND l.remaining + $2 >= 0
        RETURNING l.remaining, l.status, l.version, s.geohash5
        """,
        listing_id,
        delta,
        store_owner_id,
    )
    if updated is None:
        raise ListingUnavailableError(
            "無法調整份數：貼文已結束、非店家擁有者，或減量超過目前剩餘份數"
        )

    return ListingStateChange(
        listing_id=listing_id,
        remaining=updated["remaining"],
        status=updated["status"],
        version=updated["version"],
        geohash5=updated["geohash5"],
    )


async def find_overdue_reservation_ids(
    conn: asyncpg.Connection,
    *,
    grace_minutes: int = 5,
    limit: int = 500,
) -> list[int]:
    """安全網掃描：找出超過寬限期仍未釋出的逾時預約 ID（ARCHITECTURE.md §6.3）。"""
    rows = await conn.fetch(
        """
        SELECT id
        FROM reservations
        WHERE status = 'held'
          AND hold_until <= now() - make_interval(mins => $1)
        ORDER BY hold_until
        LIMIT $2
        """,
        grace_minutes,
        limit,
    )
    return [row["id"] for row in rows]


async def find_overdue_listing_ids(
    conn: asyncpg.Connection,
    *,
    grace_minutes: int = 5,
    limit: int = 500,
) -> list[int]:
    """安全網掃描：找出超過寬限期仍未下架的到期貼文 ID（ARCHITECTURE.md §6.3）。"""
    rows = await conn.fetch(
        """
        SELECT id
        FROM listings
        WHERE status IN ('active', 'sold_out')
          AND pickup_end <= now() - make_interval(mins => $1)
        ORDER BY pickup_end
        LIMIT $2
        """,
        grace_minutes,
        limit,
    )
    return [row["id"] for row in rows]
