"""提供店家資料寫入與經緯度轉 geohash5 的資料庫服務。"""

from __future__ import annotations

import math
from uuid import UUID

import asyncpg

# 標準 Geohash 使用的 Base32 字母表，不含容易看錯的 i、l、o、0。
_GEOHASH_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"


def encode_geohash5(latitude: float, longitude: float) -> str:
    """將地圖座標編碼成 5 個字元的 Geohash，供區域頻道與通知篩選使用。

    每次依序把地球經緯度範圍切半，經度和緯度交替產生位元；
    每 5 個位元轉成一個 Base32 字元，取 5 個字元約代表數公里大小的格子。
    呼叫端需先驗證座標落在地球有效範圍內。
    """
    latitude_range = [-90.0, 90.0]
    longitude_range = [-180.0, 180.0]
    output: list[str] = []
    bit_value = 0
    current_character = 0
    use_longitude = True

    # 25 個位元可組成 5 個 Base32 字元；每一位都代表座標落在範圍哪一半。
    for _ in range(25):
        if use_longitude:
            bounds = longitude_range
            coordinate = longitude
        else:
            bounds = latitude_range
            coordinate = latitude

        midpoint = (bounds[0] + bounds[1]) / 2
        current_character <<= 1
        if coordinate >= midpoint:
            current_character |= 1
            bounds[0] = midpoint
        else:
            bounds[1] = midpoint

        bit_value += 1
        use_longitude = not use_longitude

        # Geohash 每 5 個位元轉成一個 Base32 字元。
        if bit_value == 5:
            output.append(_GEOHASH_BASE32[current_character])
            bit_value = 0
            current_character = 0

    return "".join(output)


def calculate_geohash5_cells(latitude: float, longitude: float, radius_km: float) -> list[str]:
    """取出通知範圍內代表性的 geohash5 格子，供 SNS filter policy 使用。

    在通知圓周的多個方位和半徑位置取樣，再把取樣點轉成 Geohash precision 5；
    這符合架構文件所述「格子是近似範圍」，可避免把整個矩形都當成通知區域。
    半徑由 API 限制在 5 公里內。結果去重並排序，讓相同偏好產生穩定內容。
    """
    earth_radius_km = 6371.0088
    center_latitude = math.radians(latitude)
    center_longitude = math.radians(longitude)
    angular_distance = radius_km / earth_radius_km
    cells = {encode_geohash5(latitude, longitude)}

    # 每圈每 15 度取一點，並取 1/4、1/2、3/4 和完整半徑，減少漏掉邊界格子的機會。
    for radius_fraction in (0.25, 0.5, 0.75, 1.0):
        sampled_distance = angular_distance * radius_fraction
        for bearing_degrees in range(0, 360, 15):
            bearing = math.radians(bearing_degrees)
            sampled_latitude = math.asin(
                math.sin(center_latitude) * math.cos(sampled_distance)
                + math.cos(center_latitude) * math.sin(sampled_distance) * math.cos(bearing)
            )
            sampled_longitude = center_longitude + math.atan2(
                math.sin(bearing) * math.sin(sampled_distance) * math.cos(center_latitude),
                math.cos(sampled_distance) - math.sin(center_latitude) * math.sin(sampled_latitude),
            )
            cells.add(
                encode_geohash5(
                    math.degrees(sampled_latitude),
                    (math.degrees(sampled_longitude) + 180.0) % 360.0 - 180.0,
                )
            )

    return sorted(cells)


async def create_store(
    connection: asyncpg.Connection,
    *,
    owner_user_id: UUID,
    name: str,
    category: str | None,
    address: str,
    latitude: float,
    longitude: float,
    phone: str | None,
    opening_hours: str | None,
) -> dict[str, object]:
    """建立由登入者擁有的店家，並回傳資料庫產生的 ID 和店家欄位。

    owner_user_id 由已驗證 Cognito Token 的 sub 轉成 UUID；來源固定為 user，
    geohash5 由座標計算，避免相信瀏覽器傳入的擁有者或地理格子。
    """
    geohash5 = encode_geohash5(latitude, longitude)
    row = await connection.fetchrow(
        """
        INSERT INTO stores (
            owner_user_id, source, source_ref, name, category, address,
            lat, lng, geohash5, phone, opening_hours
        )
        VALUES ($1, 'user', NULL, $2, $3, $4, $5, $6, $7, $8, $9)
        RETURNING id, owner_user_id, source, name, category, address,
                  lat, lng, geohash5, phone, opening_hours, created_at
        """,
        owner_user_id,
        name,
        category,
        address,
        latitude,
        longitude,
        geohash5,
        phone,
        opening_hours,
    )
    # PostgreSQL 的 INSERT ... RETURNING 應回傳新列；若沒有則交由呼叫端處理錯誤。
    if row is None:
        raise RuntimeError("建立店家後沒有收到資料庫回傳列")
    return dict(row)


async def get_owned_stores(connection: asyncpg.Connection, owner_user_id: UUID) -> list[dict]:
    """只列出目前登入者擁有的店家，供工作台在重新整理後載入。"""
    rows = await connection.fetch(
        """
        SELECT id, owner_user_id, source, name, category, address, lat, lng,
               geohash5, phone, opening_hours, created_at
        FROM stores WHERE owner_user_id = $1 ORDER BY id DESC
        """,
        owner_user_id,
    )
    return [dict(row) for row in rows]
