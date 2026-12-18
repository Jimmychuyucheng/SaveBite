"""提供目前登入者的預約清單查詢。"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import asyncpg


async def get_user_reservations(
    connection: asyncpg.Connection,
    *,
    user_id: UUID,
) -> list[dict[str, object]]:
    """查詢指定使用者的預約，並附上貼文與店家顯示資訊。

    user_id 必須由已驗證的 Cognito Token 取得，不能採用瀏覽器傳入的 ID。
    查詢只讀取資料，不改預約狀態，也不呼叫 Scheduler、Lambda 或 Redis。
    """
    rows = await connection.fetch(
        """
        SELECT
            r.id AS reservation_id,
            r.listing_id,
            r.qty,
            r.status AS reservation_status,
            r.pickup_code,
            r.hold_until,
            r.created_at AS reservation_created_at,
            r.updated_at AS reservation_updated_at,
            l.title AS listing_title,
            l.food_type,
            l.price,
            l.original_price,
            l.pickup_start,
            l.pickup_end,
            s.name AS store_name,
            s.address AS store_address,
            s.geohash5 AS store_geohash5
        FROM reservations AS r
        JOIN listings AS l ON l.id = r.listing_id
        JOIN stores AS s ON s.id = l.store_id
        WHERE r.user_id = $1
        ORDER BY r.created_at DESC, r.id DESC
        """,
        user_id,
    )
    # asyncpg.Record 轉成一般 dict，讓路由能直接建立回應資料模型。
    return [dict(row) for row in rows]


async def get_reservation_listing_event(
    connection: asyncpg.Connection, *, reservation_id: int
) -> dict[str, Any] | None:
    """核銷後讀取貼文的公開狀態，供區域即時更新使用，不包含取貨碼或個資。"""
    row = await connection.fetchrow(
        """
        SELECT l.id AS listing_id, s.geohash5, l.remaining, l.status, l.version
        FROM reservations AS r
        JOIN listings AS l ON l.id = r.listing_id
        JOIN stores AS s ON s.id = l.store_id
        WHERE r.id = $1
        """,
        reservation_id,
    )
    return dict(row) if row else None
