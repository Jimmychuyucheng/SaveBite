"""觀光署餐飲開放資料匯入測試。"""

from __future__ import annotations

import csv
import random
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import pytest

from migrations.runner import apply_migrations, resolve_database_url
from seed.generate_mock_data import (
    build_mock_listing_tuple,
    create_hot_listing,
    make_loadtest_user,
    seed_loadtest_users,
    seed_mock_listings,
)
from seed.import_open_data import load_open_data_file, parse_store_record, upsert_stores
from transactions import encode_geohash

SAMPLE_JSON = Path(__file__).resolve().parents[1] / "seed" / "sample_restaurants.json"


def test_load_sample_restaurants_json():
    stores, skipped = load_open_data_file(SAMPLE_JSON)
    assert skipped == 0
    assert len(stores) == 12
    assert all(len(s.geohash5) == 5 for s in stores)


def test_load_open_data_city_filter_handles_tai_variants():
    stores_simplified, _ = load_open_data_file(SAMPLE_JSON, city_filter="台中市")
    stores_traditional, _ = load_open_data_file(SAMPLE_JSON, city_filter="臺中市")
    assert len(stores_simplified) == 4
    assert stores_simplified == stores_traditional


def test_parse_store_record_supports_tdx_v2_and_filters_bad_coords():
    tdx_record = {
        "RestaurantID": "TDX_001",
        "RestaurantName": "信義手作烘焙",
        "PostalAddress": {"City": "臺北市", "Town": "信義區", "StreetAddress": "松仁路100號"},
        "Position": {"PositionLat": 25.035, "PositionLon": 121.568},
        "Phone": "02-27201234",
        "OpenTime": "10:00-21:00",
        "Class": "烘焙",
    }
    parsed = parse_store_record(tdx_record)
    assert parsed is not None
    assert parsed.source_ref == "TDX_001"
    assert parsed.address == "臺北市信義區松仁路100號"
    assert parsed.geohash5 == encode_geohash(25.035, 121.568, precision=5)

    bad_coord = {**tdx_record, "Position": {"PositionLat": 0.0, "PositionLon": 0.0}}
    assert parse_store_record(bad_coord, taiwan_only=True) is None


def test_load_open_data_csv(tmp_path: Path):
    csv_path = tmp_path / "restaurants.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=["Id", "Name", "Add", "Px", "Py", "Tel", "Opentime"])
        writer.writeheader()
        writer.writerow(
            {
                "Id": "CSV_1",
                "Name": "測試餐盒店",
                "Add": "臺中市西區公益路1號",
                "Px": "120.663",
                "Py": "24.151",
                "Tel": "04-23200000",
                "Opentime": "11:00-20:00",
            }
        )
        writer.writerow(
            {
                "Id": "CSV_BAD",
                "Name": "無座標店",
                "Add": "臺中市西區公益路2號",
                "Px": "",
                "Py": "",
                "Tel": "",
                "Opentime": "",
            }
        )

    stores, skipped = load_open_data_file(csv_path)
    assert len(stores) == 1
    assert skipped == 1
    assert stores[0].source_ref == "CSV_1"


@pytest.mark.db
async def test_open_data_upsert_is_idempotent():
    try:
        dsn = resolve_database_url()
        conn = await asyncpg.connect(dsn=dsn, timeout=2)
    except (RuntimeError, OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"本機 PostgreSQL 未啟動或 DATABASE_URL 未設定：{exc!r}")

    try:
        await apply_migrations(conn)
        await conn.execute(
            "TRUNCATE TABLE reservations, listings, subscriptions, stores, users "
            "RESTART IDENTITY CASCADE"
        )
        stores, _ = load_open_data_file(SAMPLE_JSON)
        first = await upsert_stores(conn, stores)
        second = await upsert_stores(conn, stores)
        count = await conn.fetchval("SELECT COUNT(*) FROM stores WHERE source = 'open_data'")
        assert first == len(stores)
        assert second == len(stores)
        assert count == len(stores)
    finally:
        await conn.close()


def test_mock_generators_produce_valid_records():
    u1 = make_loadtest_user(1)
    u1_again = make_loadtest_user(1)
    u2 = make_loadtest_user(2)
    assert u1 == u1_again
    assert u1[0] != u2[0]

    rng = random.Random(42)
    now = datetime.now(UTC)
    record = build_mock_listing_tuple(store_id=1, rng=rng, now=now)
    assert record[5] == record[6] > 0
    assert record[7] >= 0
    assert record[10] > record[9]
    assert record[12] == "active"


@pytest.mark.db
async def test_seed_mock_listings_and_loadtest_users():
    try:
        dsn = resolve_database_url()
        conn = await asyncpg.connect(dsn=dsn, timeout=2)
    except (RuntimeError, OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"本機 PostgreSQL 未啟動或 DATABASE_URL 未設定：{exc!r}")

    try:
        await apply_migrations(conn)
        await conn.execute(
            "TRUNCATE TABLE reservations, listings, subscriptions, stores, users "
            "RESTART IDENTITY CASCADE"
        )
        stores, _ = load_open_data_file(SAMPLE_JSON)
        await upsert_stores(conn, stores)

        users = await seed_loadtest_users(conn, 25)
        await seed_loadtest_users(conn, 25)  # 驗證冪等
        created = await seed_mock_listings(conn, 20, rng=random.Random(42))
        hot_id = await create_hot_listing(conn, quantity=10)

        user_count = await conn.fetchval("SELECT COUNT(*) FROM users")
        listing_count = await conn.fetchval("SELECT COUNT(*) FROM listings")
        hot_remaining = await conn.fetchval("SELECT remaining FROM listings WHERE id = $1", hot_id)

        assert len(users) == 25
        assert user_count == 25
        assert created == 20
        assert listing_count == 21
        assert hot_remaining == 10
    finally:
        await conn.close()
