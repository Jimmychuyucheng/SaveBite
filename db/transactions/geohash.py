"""純 Python Geohash 編碼工具（無額外套件依賴）。

用於計算店家所在位置的 geohash5（約 4.9 km × 4.9 km），
對應 Redis 推播頻道 `area:{geohash5}` 與 SNS filter policy（ARCHITECTURE.md §6.4、§6.9）。
"""

from __future__ import annotations

_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"


def encode_geohash(lat: float, lng: float, precision: int = 5) -> str:
    """將 WGS84 經緯度編碼為指定精度的 geohash 字串。"""
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"緯度超出範圍 [-90, 90]：{lat}")
    if not (-180.0 <= lng <= 180.0):
        raise ValueError(f"經度超出範圍 [-180, 180]：{lng}")
    if precision <= 0:
        raise ValueError(f"precision 必須大於 0：{precision}")

    lat_min, lat_max = -90.0, 90.0
    lng_min, lng_max = -180.0, 180.0

    geohash: list[str] = []
    bit = 0
    ch = 0
    is_even = True

    while len(geohash) < precision:
        if is_even:
            mid = (lng_min + lng_max) / 2.0
            if lng >= mid:
                ch = (ch << 1) | 1
                lng_min = mid
            else:
                ch = ch << 1
                lng_max = mid
        else:
            mid = (lat_min + lat_max) / 2.0
            if lat >= mid:
                ch = (ch << 1) | 1
                lat_min = mid
            else:
                ch = ch << 1
                lat_max = mid

        is_even = not is_even
        bit += 1

        if bit == 5:
            geohash.append(_BASE32[ch])
            bit = 0
            ch = 0

    return "".join(geohash)
