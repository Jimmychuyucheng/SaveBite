"""保存使用者在 PostgreSQL 的 SNS 區域通知偏好。"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import asyncpg


async def get_subscription_preferences(
    connection: asyncpg.Connection, user_id: UUID
) -> dict | None:
    """讀取登入者保存的通知偏好，不回傳 SNS 訂閱編號。"""
    row = await connection.fetchrow(
        "SELECT lat, lng, radius_km, food_types FROM subscriptions WHERE user_id = $1",
        user_id,
    )
    return dict(row) if row else None


async def get_subscription_arn(
    connection: asyncpg.Connection,
    user_id: UUID,
) -> str | None:
    """讀取目前使用者已保存的 SNS Subscription ARN，尚未建立時回傳 None。"""
    row = await connection.fetchrow(
        "SELECT sns_subscription_arn FROM subscriptions WHERE user_id = $1",
        user_id,
    )
    return str(row["sns_subscription_arn"]) if row and row["sns_subscription_arn"] else None


async def save_subscription_preferences(
    connection: asyncpg.Connection,
    *,
    user_id: UUID,
    latitude: float,
    longitude: float,
    radius_km: Decimal,
    food_types: list[str] | None,
    geohash5_cells: list[str],
) -> None:
    """新增或更新偏好，但保留既有 ARN，供 SNS 端同步更新後再回存 ARN。"""
    await connection.execute(
        """
        INSERT INTO subscriptions (
            user_id, lat, lng, radius_km, food_types,
            geohash5_cells, sns_subscription_arn
        )
        VALUES ($1, $2, $3, $4, $5, $6, NULL)
        ON CONFLICT (user_id) DO UPDATE SET
            lat = EXCLUDED.lat,
            lng = EXCLUDED.lng,
            radius_km = EXCLUDED.radius_km,
            food_types = EXCLUDED.food_types,
            geohash5_cells = EXCLUDED.geohash5_cells,
            updated_at = now()
        """,
        user_id,
        latitude,
        longitude,
        radius_km,
        food_types,
        geohash5_cells,
    )


async def save_subscription_arn(
    connection: asyncpg.Connection,
    *,
    user_id: UUID,
    subscription_arn: str,
) -> None:
    """把 SNS 回傳或 pending confirmation 狀態保存到使用者偏好資料列。"""
    await connection.execute(
        """
        UPDATE subscriptions
        SET sns_subscription_arn = $2, updated_at = now()
        WHERE user_id = $1
        """,
        user_id,
        subscription_arn,
    )
