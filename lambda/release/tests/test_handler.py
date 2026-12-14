"""逾時釋出／到期下架／安全網掃描 Lambda 測試。"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pg8000.dbapi
import pytest

import index as release_lambda
from index import EarlyTriggerError, expire_listing, handler, release_reservation, sweep_overdue

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_local_database_url() -> str | None:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    env_file = REPO_ROOT / ".env"
    if not env_file.exists():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip()
    return None


@pytest.fixture
def pg_conn(monkeypatch: pytest.MonkeyPatch):
    dsn = _load_local_database_url()
    if not dsn:
        pytest.skip("未設定 DATABASE_URL")

    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.delenv("DB_HOST", raising=False)
    monkeypatch.delenv("DB_SECRET_ARN", raising=False)
    monkeypatch.delenv("REDIS_HOST", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)

    try:
        conn = release_lambda._connect_db()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"本機 PostgreSQL 未啟動：{exc!r}")

    cur = conn.cursor()
    try:
        cur.execute(
            "TRUNCATE TABLE reservations, listings, subscriptions, stores, users "
            "RESTART IDENTITY CASCADE"
        )
        conn.commit()
    except pg8000.dbapi.DatabaseError as exc:
        conn.rollback()
        conn.close()
        pytest.skip(f"資料表尚未建立（請先執行 db/migrations/runner.py）：{exc!r}")
    finally:
        cur.close()

    try:
        yield conn
    finally:
        conn.close()


def _seed_store_listing_and_user(
    conn: pg8000.dbapi.Connection,
    *,
    remaining: int = 0,
    quantity_total: int = 1,
    listing_status: str = "sold_out",
    pickup_end_delta_minutes: int = 120,
) -> tuple[int, str]:
    cur = conn.cursor()
    uid = str(uuid4())
    now = datetime.now(UTC)
    cur.execute(
        "INSERT INTO users (id, display_name, email) VALUES (%s, %s, %s)",
        (uid, "Lambda測試者", f"lambda-{uid[:8]}@savebite.local"),
    )
    cur.execute(
        """
        INSERT INTO stores (owner_user_id, source, name, address, lat, lng, geohash5)
        VALUES (NULL, 'open_data', '測試店', '臺中市西區公益路1號', 24.1508, 120.6512, 'wsm5h')
        RETURNING id
        """
    )
    store_id = int(cur.fetchone()[0])
    cur.execute(
        """
        INSERT INTO listings (
            store_id, title, food_type, quantity_total, remaining,
            price, pickup_start, pickup_end, status
        )
        VALUES (%s, '測試便當', 'bento', %s, %s, 0, %s, %s, %s)
        RETURNING id
        """,
        (
            store_id,
            quantity_total,
            remaining,
            now - timedelta(hours=1),
            now + timedelta(minutes=pickup_end_delta_minutes),
            listing_status,
        ),
    )
    listing_id = int(cur.fetchone()[0])
    conn.commit()
    cur.close()
    return listing_id, uid


def test_handler_ignores_unknown_event(monkeypatch: pytest.MonkeyPatch):
    class DummyConn:
        def close(self) -> None:
            pass

    monkeypatch.setattr(release_lambda, "_connect_db", lambda: DummyConn())
    result = handler({"foo": "bar"}, None)
    assert result["action"] == "ignored"


@pytest.mark.db
def test_release_reservation_early_trigger_and_idempotent(pg_conn: pg8000.dbapi.Connection):
    listing_id, uid = _seed_store_listing_and_user(pg_conn)
    now = datetime.now(UTC)
    cur = pg_conn.cursor()
    cur.execute(
        """
        INSERT INTO reservations (listing_id, user_id, qty, status, pickup_code, hold_until)
        VALUES (%s, %s, 1, 'held', 'A3F9K2', %s)
        RETURNING id
        """,
        (listing_id, uid, now + timedelta(minutes=10)),
    )
    res_id = int(cur.fetchone()[0])
    pg_conn.commit()

    # 1. 提早觸發 → 拋出 EarlyTriggerError（讓 Lambda 非同步重試）
    with pytest.raises(EarlyTriggerError):
        release_reservation(pg_conn, res_id)

    # 2. 改為已到期 → 釋出成功並把 sold_out 恢復為 active
    cur.execute(
        "UPDATE reservations SET hold_until = now() - interval '1 minute' WHERE id = %s",
        (res_id,),
    )
    pg_conn.commit()

    res1, change1 = release_reservation(pg_conn, res_id)
    assert res1["released"] is True
    assert change1 is not None
    assert change1["remaining"] == 1
    assert change1["status"] == "active"
    assert change1["geohash5"] == "wsm5h"

    # 3. 重複執行（冪等）→ 不再加回份數
    res2, change2 = release_reservation(pg_conn, res_id)
    assert res2["released"] is False
    assert res2["reason"] == "already_finalized"
    assert change2 is None

    cur.execute("SELECT remaining FROM listings WHERE id = %s", (listing_id,))
    assert cur.fetchone()[0] == 1
    cur.close()


@pytest.mark.db
def test_expire_listing_early_rescheduled_and_expired(pg_conn: pg8000.dbapi.Connection):
    # pickup_end 在 2 分鐘後（5 分鐘寬限內）→ EarlyTriggerError
    soon_id, _ = _seed_store_listing_and_user(
        pg_conn, remaining=2, quantity_total=2, listing_status="active", pickup_end_delta_minutes=2
    )
    with pytest.raises(EarlyTriggerError):
        expire_listing(pg_conn, soon_id)

    # pickup_end 在 30 分鐘後（代表已被 PATCH 延後）→ rescheduled 正常結束
    later_id, _ = _seed_store_listing_and_user(
        pg_conn,
        remaining=2,
        quantity_total=2,
        listing_status="active",
        pickup_end_delta_minutes=30,
    )
    res_later, change_later = expire_listing(pg_conn, later_id)
    assert res_later["expired"] is False
    assert res_later["reason"] == "rescheduled"
    assert change_later is None

    # pickup_end 已過去 → 轉為 expired
    past_id, _ = _seed_store_listing_and_user(
        pg_conn,
        remaining=2,
        quantity_total=2,
        listing_status="active",
        pickup_end_delta_minutes=-2,
    )
    res_past, change_past = expire_listing(pg_conn, past_id)
    assert res_past["expired"] is True
    assert change_past is not None
    assert change_past["status"] == "expired"


@pytest.mark.db
def test_sweep_overdue_handles_both_reservations_and_listings(pg_conn: pg8000.dbapi.Connection):
    # 一筆逾時超過 5 分鐘的預約（貼文仍未過期）
    active_listing_id, uid = _seed_store_listing_and_user(
        pg_conn,
        remaining=0,
        quantity_total=1,
        listing_status="sold_out",
        pickup_end_delta_minutes=60,
    )
    cur = pg_conn.cursor()
    cur.execute(
        """
        INSERT INTO reservations (listing_id, user_id, qty, status, pickup_code, hold_until)
        VALUES (%s, %s, 1, 'held', 'B7K2M9', now() - interval '10 minutes')
        """,
        (active_listing_id, uid),
    )
    pg_conn.commit()
    cur.close()

    # 一筆已過期超過 5 分鐘的貼文
    _seed_store_listing_and_user(
        pg_conn,
        remaining=3,
        quantity_total=3,
        listing_status="active",
        pickup_end_delta_minutes=-10,
    )

    summary, changes = sweep_overdue(pg_conn)
    assert summary["reservations_released"] == 1
    assert summary["listings_expired"] == 1
    assert summary["errors"] == 0
    assert len(changes) == 2

    # 再透過 handler 跑一次 sweep（冪等，應該都歸零）
    second = handler({"type": "sweep"}, None)
    assert second["reservations_released"] == 0
    assert second["listings_expired"] == 0
