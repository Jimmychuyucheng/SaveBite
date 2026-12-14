"""匯入交通部觀光署「餐飲－觀光資訊資料庫」至 stores 資料表。

支援格式：
1. 政府資料開放平台傳統 JSON（restaurant_C_f.json，含 XML_Head.Infos.Info 或 Infos.Info）
2. TDX / 觀光署 V2 JSON（頂層陣列或 {"Restaurants": [...]}）
3. CSV 檔案（欄位相容 Id/Name/Add/Px/Py 或 RestaurantID/RestaurantName/...）

用法（在 db/ 目錄）：
    uv run python -m seed.import_open_data --input seed/sample_restaurants.json
    uv run python -m seed.import_open_data --input /path/to/restaurant_C_f.json --city 臺中市
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg

from migrations.runner import resolve_database_url
from transactions import encode_geohash

logger = logging.getLogger(__name__)

# 台灣本島與離島（含金門、馬祖、澎湖、蘭嶼、綠島）合理經緯度範圍
_TW_LAT_RANGE = (21.5, 26.5)
_TW_LNG_RANGE = (118.0, 122.5)


@dataclass(frozen=True)
class OpenDataStore:
    """清洗後的開放資料店家紀錄，對應 stores 表欄位。"""

    source_ref: str
    name: str
    category: str | None
    address: str
    lat: float
    lng: float
    geohash5: str
    phone: str | None
    opening_hours: str | None


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _parse_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_raw_records(payload: Any) -> list[dict[str, Any]]:
    """從多種 JSON 包裝結構中取出店家陣列。"""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]

    if not isinstance(payload, dict):
        return []

    xml_head = payload.get("XML_Head")
    if isinstance(xml_head, dict):
        infos = xml_head.get("Infos")
        if isinstance(infos, dict) and isinstance(infos.get("Info"), list):
            return [item for item in infos["Info"] if isinstance(item, dict)]

    infos = payload.get("Infos")
    if isinstance(infos, dict) and isinstance(infos.get("Info"), list):
        return [item for item in infos["Info"] if isinstance(item, dict)]

    for key in ("Restaurants", "data", "records", "items"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]

    return []


def parse_store_record(
    raw: dict[str, Any],
    *,
    taiwan_only: bool = True,
) -> OpenDataStore | None:
    """將單筆原始 JSON/CSV 紀錄正規化為 OpenDataStore；缺漏或座標異常時回傳 None。"""
    source_ref = _clean_str(raw.get("Id") or raw.get("RestaurantID") or raw.get("id"))
    name = _clean_str(raw.get("Name") or raw.get("RestaurantName") or raw.get("name"))

    address_raw = raw.get("Add") or raw.get("Address") or raw.get("PostalAddress")
    if isinstance(address_raw, dict):
        parts = [
            _clean_str(address_raw.get("City")),
            _clean_str(address_raw.get("Town")),
            _clean_str(address_raw.get("StreetAddress")),
        ]
        address = "".join(p for p in parts if p)
    else:
        address = _clean_str(address_raw) or ""

    position = raw.get("Position") if isinstance(raw.get("Position"), dict) else {}
    lng = _parse_float(
        raw.get("Px")
        if raw.get("Px") is not None
        else (
            raw.get("PositionLon")
            if raw.get("PositionLon") is not None
            else position.get("PositionLon")
        )
    )
    lat = _parse_float(
        raw.get("Py")
        if raw.get("Py") is not None
        else (
            raw.get("PositionLat")
            if raw.get("PositionLat") is not None
            else position.get("PositionLat")
        )
    )

    if not source_ref or not name or not address or lat is None or lng is None:
        return None

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None

    if taiwan_only and not (
        _TW_LAT_RANGE[0] <= lat <= _TW_LAT_RANGE[1] and _TW_LNG_RANGE[0] <= lng <= _TW_LNG_RANGE[1]
    ):
        return None

    category = _clean_str(raw.get("Class") or raw.get("Category") or raw.get("Class1"))
    phone = _clean_str(raw.get("Tel") or raw.get("Phone"))
    opening_hours = _clean_str(raw.get("Opentime") or raw.get("OpenTime"))

    return OpenDataStore(
        source_ref=source_ref,
        name=name,
        category=category,
        address=address,
        lat=lat,
        lng=lng,
        geohash5=encode_geohash(lat, lng, precision=5),
        phone=phone,
        opening_hours=opening_hours,
    )


def load_open_data_file(
    path: Path,
    *,
    city_filter: str | None = None,
    limit: int | None = None,
    taiwan_only: bool = True,
) -> tuple[list[OpenDataStore], int]:
    """讀取並清洗開放資料檔案，回傳 (有效店家清單, 略過筆數)。"""
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            raw_records: list[dict[str, Any]] = list(csv.DictReader(fp))
    else:
        with path.open("r", encoding="utf-8-sig") as fp:
            payload = json.load(fp)
        raw_records = _extract_raw_records(payload)

    deduped: dict[str, OpenDataStore] = {}
    skipped = 0
    normalized_city = city_filter.replace("台", "臺") if city_filter else None

    for raw in raw_records:
        store = parse_store_record(raw, taiwan_only=taiwan_only)
        if store is None:
            skipped += 1
            continue
        if normalized_city and normalized_city not in store.address.replace("台", "臺"):
            continue
        deduped[store.source_ref] = store
        if limit is not None and len(deduped) >= limit:
            break

    return list(deduped.values()), skipped


async def upsert_stores(
    conn: asyncpg.Connection,
    stores: list[OpenDataStore],
    *,
    batch_size: int = 500,
) -> int:
    """冪等批次寫入 stores 表（依 (source, source_ref) upsert），回傳處理筆數。"""
    if not stores:
        return 0

    sql = """
        INSERT INTO stores (
            owner_user_id,
            source,
            source_ref,
            name,
            category,
            address,
            lat,
            lng,
            geohash5,
            phone,
            opening_hours
        )
        VALUES (NULL, 'open_data', $1, $2, $3, $4, $5, $6, $7, $8, $9)
        ON CONFLICT (source, source_ref) DO UPDATE
        SET name          = EXCLUDED.name,
            category      = EXCLUDED.category,
            address       = EXCLUDED.address,
            lat           = EXCLUDED.lat,
            lng           = EXCLUDED.lng,
            geohash5      = EXCLUDED.geohash5,
            phone         = EXCLUDED.phone,
            opening_hours = EXCLUDED.opening_hours
    """

    total = 0
    async with conn.transaction():
        for i in range(0, len(stores), batch_size):
            batch = stores[i : i + batch_size]
            records = [
                (
                    s.source_ref,
                    s.name,
                    s.category,
                    s.address,
                    s.lat,
                    s.lng,
                    s.geohash5,
                    s.phone,
                    s.opening_hours,
                )
                for s in batch
            ]
            await conn.executemany(sql, records)
            total += len(batch)

    return total


async def import_open_data(
    input_path: Path,
    *,
    database_url: str | None = None,
    city_filter: str | None = None,
    limit: int | None = None,
    taiwan_only: bool = True,
) -> tuple[int, int]:
    """讀取開放資料檔並匯入資料庫，回傳 (匯入筆數, 略過筆數)。"""
    stores, skipped = load_open_data_file(
        input_path,
        city_filter=city_filter,
        limit=limit,
        taiwan_only=taiwan_only,
    )
    dsn = resolve_database_url(database_url)
    conn = await asyncpg.connect(dsn=dsn)
    try:
        imported = await upsert_stores(conn, stores)
    finally:
        await conn.close()
    return imported, skipped


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="匯入交通部觀光署餐飲開放資料至 stores 表")
    parser.add_argument(
        "--input",
        type=Path,
        default=Path(__file__).resolve().parent / "sample_restaurants.json",
        help="開放資料檔案路徑（JSON 或 CSV，預設為內建範例檔）",
    )
    parser.add_argument(
        "--city",
        default=None,
        help="只匯入指定縣市（例：臺中市、臺北市；會自動相容台/臺）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="最多匯入幾筆店家（省略表示全部匯入）",
    )
    parser.add_argument(
        "--allow-global",
        action="store_true",
        help="停用台灣經緯度範圍過濾（預設僅保留台灣座標）",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL 連線字串（省略時讀取環境變數或根目錄 .env 的 DATABASE_URL）",
    )
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _parse_args()
    imported, skipped = asyncio.run(
        import_open_data(
            args.input,
            database_url=args.database_url,
            city_filter=args.city,
            limit=args.limit,
            taiwan_only=not args.allow_global,
        )
    )
    logger.info("匯入完成：成功 upsert %d 筆店家，略過 %d 筆缺漏或異常資料。", imported, skipped)


if __name__ == "__main__":
    main()
