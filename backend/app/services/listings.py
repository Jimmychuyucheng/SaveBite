"""從 PostgreSQL 查詢附近仍有效的剩食貼文。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg

_EARTH_RADIUS_KM = 6371.0088


@dataclass(frozen=True)
class BoundingBox:
    """保存先篩資料用的經緯度矩形，以及經度是否跨越日期變更線。"""

    min_lat: float
    max_lat: float
    min_lng: float
    max_lng: float
    all_longitudes: bool
    crosses_antimeridian: bool


def _normalize_longitude(longitude: float) -> float:
    """把經度折回 -180 到 180 度之間，處理跨越日期變更線的範圍。"""
    return (longitude + 180.0) % 360.0 - 180.0


def calculate_bounding_box(latitude: float, longitude: float, radius_km: float) -> BoundingBox:
    """將中心點和半徑換成可先篩選店家的經緯度範圍。

    這個矩形只負責快速縮小資料範圍；最後仍會用球面距離精算，
    所以矩形角落超出圓形半徑的店家不會被回傳。
    """
    angular_radius = radius_km / _EARTH_RADIUS_KM
    latitude_radians = math.radians(latitude)
    latitude_delta = math.degrees(angular_radius)
    min_lat = max(-90.0, latitude - latitude_delta)
    max_lat = min(90.0, latitude + latitude_delta)

    # 若半徑涵蓋極點或整個地球，先不限制經度，避免漏掉日期變更線另一側的店家。
    reaches_pole = min_lat <= -90.0 or max_lat >= 90.0
    if reaches_pole or angular_radius >= math.pi:
        return BoundingBox(min_lat, max_lat, -180.0, 180.0, True, False)

    # 球面圓的經度半寬；cos 接近 0 時改用全經度，避免除以極小數。
    longitude_ratio = math.sin(angular_radius) / math.cos(latitude_radians)
    if abs(longitude_ratio) >= 1.0:
        return BoundingBox(min_lat, max_lat, -180.0, 180.0, True, False)

    longitude_delta = math.degrees(math.asin(abs(longitude_ratio)))
    min_lng = _normalize_longitude(longitude - longitude_delta)
    max_lng = _normalize_longitude(longitude + longitude_delta)
    return BoundingBox(
        min_lat=min_lat,
        max_lat=max_lat,
        min_lng=min_lng,
        max_lng=max_lng,
        all_longitudes=False,
        crosses_antimeridian=min_lng > max_lng,
    )


async def search_nearby_listings(
    connection: asyncpg.Connection,
    *,
    latitude: float,
    longitude: float,
    radius_km: float,
    food_type: str | None = None,
) -> list[dict[str, object]]:
    """用 bounding box 找候選貼文，再按精算距離回傳仍有效的貼文。

    connection 由 FastAPI 的 DbConn dependency 借出；座標、半徑和可選食物類型
    來自公開查詢參數。回傳內容包含貼文欄位、店家資訊和距離，不會包含 S3 簽名網址。
    """
    box = calculate_bounding_box(latitude, longitude, radius_km)

    # 先用店家座標矩形和貼文狀態縮小範圍，再在 PostgreSQL 計算球面距離。
    query = """
        WITH nearby_candidates AS (
            SELECT
                l.id,
                l.store_id,
                l.title,
                l.food_type,
                l.description,
                l.photo_key,
                l.quantity_total,
                l.remaining,
                l.price,
                l.original_price,
                l.pickup_start,
                l.pickup_end,
                l.conditions,
                l.status,
                l.version,
                s.name AS store_name,
                s.category AS store_category,
                s.address AS store_address,
                s.lat AS store_lat,
                s.lng AS store_lng,
                s.phone AS store_phone,
                s.opening_hours AS store_opening_hours,
                2.0 * $11 * atan2(
                    sqrt(least(1.0, greatest(0.0,
                        power(sin(radians(s.lat - $1) / 2.0), 2.0)
                        + cos(radians($1)) * cos(radians(s.lat))
                        * power(sin(radians(s.lng - $2) / 2.0), 2.0)
                    ))),
                    sqrt(1.0 - least(1.0, greatest(0.0,
                        power(sin(radians(s.lat - $1) / 2.0), 2.0)
                        + cos(radians($1)) * cos(radians(s.lat))
                        * power(sin(radians(s.lng - $2) / 2.0), 2.0)
                    )))
                ) AS distance_km
            FROM listings AS l
            JOIN stores AS s ON s.id = l.store_id
            WHERE l.status = 'active'
              AND l.pickup_end > now()
              AND s.lat BETWEEN $4 AND $5
              AND (
                    $7::boolean
                    OR (NOT $8::boolean AND s.lng BETWEEN $9 AND $10)
                    OR ($8::boolean AND (s.lng >= $9 OR s.lng <= $10))
              )
              AND ($6::text IS NULL OR l.food_type = $6)
        )
        SELECT *
        FROM nearby_candidates
        WHERE distance_km <= $3
        ORDER BY distance_km, pickup_end, id
    """

    rows = await connection.fetch(
        query,
        latitude,
        longitude,
        radius_km,
        box.min_lat,
        box.max_lat,
        food_type,
        box.all_longitudes,
        box.crosses_antimeridian,
        box.min_lng,
        box.max_lng,
        _EARTH_RADIUS_KM,
    )
    # asyncpg.Record 可轉成一般 dict，路由再把其中 photo_key 轉為短效 GET 網址。
    return [dict(row) for row in rows]


async def search_map_stores(
    connection: asyncpg.Connection,
    *,
    south: float,
    north: float,
    west: float,
    east: float,
    after_id: int,
    limit: int,
    food_type: str | None,
) -> list[dict[str, object]]:
    """查目前地圖範圍內有有效貼文的店家，每間店只回傳一次。

    跨越 180 度經線時，西界會大於東界，需分成左右兩段查詢。
    after_id 和 limit 用來分批讀取，避免大範圍一次回傳過多資料。
    """
    rows = await connection.fetch(
        """
        SELECT s.id, s.name, s.category, s.address, s.lat, s.lng,
               s.phone, s.opening_hours, count(l.id) AS listing_count
        FROM stores AS s
        JOIN listings AS l ON l.store_id = s.id
        WHERE s.id > $5
          AND s.lat BETWEEN $1 AND $2
          AND (($3::double precision <= $4::double precision AND s.lng BETWEEN $3 AND $4)
               OR ($3 > $4 AND (s.lng >= $3 OR s.lng <= $4)))
          AND l.status = 'active' AND l.pickup_end > now()
          AND ($6::text IS NULL OR l.food_type = $6)
        GROUP BY s.id
        ORDER BY s.id
        LIMIT $7
        """,
        south,
        north,
        west,
        east,
        after_id,
        food_type,
        limit,
    )
    return [dict(row) for row in rows]


async def get_listing_by_id(
    connection: asyncpg.Connection,
    listing_id: int,
) -> dict[str, object] | None:
    """依貼文 ID 讀取單筆貼文和店家資料；找不到時回傳 None。

    這是公開詳情查詢，因此保留資料目前的 status，讓瀏覽器能顯示售完或下架狀態；
    它不改資料，也不執行 A 負責的預約或庫存交易。
    """
    row = await connection.fetchrow(
        """
        SELECT
            l.id,
            l.store_id,
            l.title,
            l.food_type,
            l.description,
            l.photo_key,
            l.quantity_total,
            l.remaining,
            l.price,
            l.original_price,
            l.pickup_start,
            l.pickup_end,
            l.conditions,
            l.status,
            l.version,
            s.name AS store_name,
            s.category AS store_category,
            s.address AS store_address,
            s.lat AS store_lat,
            s.lng AS store_lng,
            s.phone AS store_phone,
            s.opening_hours AS store_opening_hours
        FROM listings AS l
        JOIN stores AS s ON s.id = l.store_id
        WHERE l.id = $1
        """,
        listing_id,
    )
    return dict(row) if row is not None else None


async def get_owned_listings(
    connection: asyncpg.Connection, owner_user_id: UUID
) -> list[dict[str, object]]:
    """一次查出登入者店家的貼文與店家資料，包含歷史貼文。"""
    rows = await connection.fetch(
        """
        SELECT l.id, l.store_id, l.title, l.food_type, l.description, l.photo_key,
               l.quantity_total, l.remaining, l.price, l.original_price,
               l.pickup_start, l.pickup_end, l.conditions, l.status, l.version,
               s.name AS store_name, s.category AS store_category,
               s.address AS store_address, s.lat AS store_lat, s.lng AS store_lng,
               s.phone AS store_phone, s.opening_hours AS store_opening_hours
        FROM listings l JOIN stores s ON s.id = l.store_id
        WHERE s.owner_user_id = $1 ORDER BY l.id DESC
        """,
        owner_user_id,
    )
    return [dict(row) for row in rows]


async def create_listing(
    connection: asyncpg.Connection,
    *,
    owner_user_id: UUID,
    store_id: int,
    title: str,
    food_type: str,
    description: str | None,
    photo_key: str | None,
    quantity_total: int,
    price: int,
    original_price: int | None,
    pickup_start: datetime,
    pickup_end: datetime,
    conditions: str | None,
) -> dict[str, object] | None:
    """只替該店擁有者新增貼文；店家不存在或不屬於登入者時回傳 None。

    INSERT ... SELECT 把「檢查店家擁有權」和「建立貼文」放在同一個 SQL，
    避免先檢查、後寫入之間店家歸屬被更動。庫存、狀態與版本使用 Schema 預設。
    本函式只操作 PostgreSQL，不呼叫 SNS 或 Redis；路由收到新增結果後再通知外部服務。
    """
    row = await connection.fetchrow(
        """
        WITH created_listing AS (
            INSERT INTO listings (
                store_id, title, food_type, description, photo_key,
                quantity_total, remaining, price, original_price,
                pickup_start, pickup_end, conditions
            )
            SELECT s.id, $3, $4, $5, $6, $7, $7, $8, $9, $10, $11, $12
            FROM stores AS s
            WHERE s.id = $2 AND s.owner_user_id = $1
            RETURNING id, store_id, title, food_type, description, photo_key,
                      quantity_total, remaining, price, original_price,
                      pickup_start, pickup_end, conditions, status, version, created_at
        )
        SELECT created_listing.*, s.geohash5 AS store_geohash5
        FROM created_listing
        JOIN stores AS s ON s.id = created_listing.store_id
        """,
        owner_user_id,
        store_id,
        title,
        food_type,
        description,
        photo_key,
        quantity_total,
        price,
        original_price,
        pickup_start,
        pickup_end,
        conditions,
    )
    return dict(row) if row is not None else None


async def update_listing_fields(
    connection: asyncpg.Connection,
    *,
    owner_user_id: UUID,
    listing_id: int,
    changes: dict[str, object],
) -> dict[str, object] | None:
    """只修改允許的貼文一般欄位，並確認登入者擁有該貼文的店家。

    欄位名稱只會從下方固定白名單加入 SQL；欄位值仍以參數傳入。
    數量、剩餘庫存、status 和 pickup_end 明確不在白名單，避免碰到預約或排程。
    每次成功修改都更新 updated_at、version 加一並回傳店家 geohash5；
    路由在此 SQL 成功後再發布 Redis 事件。
    """
    allowed_columns = {
        "title": "title",
        "food_type": "food_type",
        "description": "description",
        "photo_key": "photo_key",
        "price": "price",
        "original_price": "original_price",
        "conditions": "conditions",
    }
    unexpected_fields = set(changes) - set(allowed_columns)
    if unexpected_fields:
        raise ValueError("修改欄位不在允許清單內")

    # 欄位名稱來自程式內固定字典，因此不是使用者可注入的 SQL 片段。
    set_clauses: list[str] = []
    values: list[object] = [listing_id, owner_user_id]
    for field_name, column_name in allowed_columns.items():
        if field_name in changes:
            values.append(changes[field_name])
            set_clauses.append(f"{column_name} = ${len(values)}")

    # 每次內容修改都更新時間和版本；客戶端可以用 version 排除舊事件。
    set_clauses.extend(["updated_at = now()", "version = version + 1"])
    query = f"""
        UPDATE listings AS l
        SET {", ".join(set_clauses)}
        FROM stores AS s
        WHERE l.id = $1
          AND s.id = l.store_id
          AND s.owner_user_id = $2
        RETURNING l.id, l.store_id, l.title, l.food_type, l.description,
                  l.photo_key, l.quantity_total, l.remaining, l.price,
                  l.original_price, l.pickup_start, l.pickup_end, l.conditions,
                  l.status, l.version, l.updated_at, s.geohash5 AS store_geohash5
    """
    row = await connection.fetchrow(query, *values)
    return dict(row) if row is not None else None


async def extend_listing_pickup_end(
    connection: asyncpg.Connection,
    *,
    owner_user_id: UUID,
    listing_id: int,
    new_pickup_end: datetime,
) -> dict[str, object] | None:
    """只延後仍有效貼文的領取截止時間，並回傳發布事件所需的最新狀態。

    條件 UPDATE 會同時確認店家擁有權、截止時間沒有縮短、貼文仍可使用，
    避免和到期 Lambda 同時操作時把已結束貼文重新開放；相同時間可用來重試排程同步。
    """
    row = await connection.fetchrow(
        """
        UPDATE listings AS l
        SET pickup_end = GREATEST(l.pickup_end, $3),
            updated_at = CASE WHEN $3 > l.pickup_end THEN now() ELSE l.updated_at END,
            version = version + CASE WHEN $3 > l.pickup_end THEN 1 ELSE 0 END
        FROM stores AS s
        WHERE l.id = $1
          AND s.id = l.store_id
          AND s.owner_user_id = $2
          AND l.status IN ('active', 'sold_out')
          AND $3 >= l.pickup_end
          AND $3 > l.pickup_start
          AND $3 > now()
        RETURNING l.id, l.pickup_end, l.remaining, l.status, l.version,
                  s.geohash5 AS store_geohash5
        """,
        listing_id,
        owner_user_id,
        new_pickup_end,
    )
    return dict(row) if row is not None else None


async def withdraw_listing(
    connection: asyncpg.Connection,
    *,
    owner_user_id: UUID,
    listing_id: int,
) -> dict[str, object] | None:
    """提前下架店家自己的貼文，但保留已成立的預約。

    withdrawn 狀態也可再次回傳，讓呼叫端在排程刪除失敗時安全重試。
    已到期或不屬於該店家的貼文不會被更新。
    """
    row = await connection.fetchrow(
        """
        UPDATE listings AS l
        SET status = CASE
                         WHEN l.status IN ('active', 'sold_out') THEN 'withdrawn'
                         ELSE l.status
                     END,
            updated_at = CASE
                             WHEN l.status IN ('active', 'sold_out') THEN now()
                             ELSE l.updated_at
                         END,
            version = version + CASE
                                    WHEN l.status IN ('active', 'sold_out') THEN 1
                                    ELSE 0
                                END
        FROM stores AS s
        WHERE l.id = $1
          AND s.id = l.store_id
          AND s.owner_user_id = $2
          AND l.status IN ('active', 'sold_out', 'withdrawn')
        RETURNING l.id, l.remaining, l.status, l.version,
                  s.geohash5 AS store_geohash5
        """,
        listing_id,
        owner_user_id,
    )
    return dict(row) if row is not None else None
