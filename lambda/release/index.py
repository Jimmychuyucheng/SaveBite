"""SaveBite 逾時釋出預約、到期下架貼文與安全網掃描 Lambda（ARCHITECTURE.md §6.3）。

Handler：`index.handler`（與 infra/cloudformation/runtime.yaml 一致）
Runtime：Python 3.12（使用純 Python 驅動 pg8000 與 redis，無二進位跨平台打包問題）

支援事件格式：
1. 預約逾時釋出：{"reservation_id": 123}
2. 貼文到期下架：{"listing_id": 456}
3. 每 5 分鐘安全網掃描：{"type": "sweep"}
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlparse

import boto3
import pg8000.dbapi
import redis
from botocore.config import Config

logger = logging.getLogger(__name__)
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())

# 冷啟動時快取 Secrets Manager 取得的 DB 帳密；認證失敗時會清除重抓一次
_cached_db_creds: tuple[str, str] | None = None


class EarlyTriggerError(Exception):
    """排程提早觸發（尚未到期），拋出此例外讓 Lambda 非同步重試（約 1 分鐘後）。"""


def _fetch_db_credentials(*, force_refresh: bool = False) -> tuple[str, str]:
    """取得 PostgreSQL 帳密（AWS 環境走 Secrets Manager，本機測試走 DATABASE_URL / DB_USER）。"""
    global _cached_db_creds

    secret_arn = os.environ.get("DB_SECRET_ARN")
    if secret_arn:
        if _cached_db_creds is not None and not force_refresh:
            return _cached_db_creds

        sm = boto3.client(
            "secretsmanager",
            config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 2}),
        )
        secret_str = sm.get_secret_value(SecretId=secret_arn)["SecretString"]
        secret = json.loads(secret_str)
        _cached_db_creds = (secret["username"], secret["password"])
        return _cached_db_creds

    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        parsed = urlparse(database_url)
        return unquote(parsed.username or ""), unquote(parsed.password or "")

    return os.environ["DB_USER"], os.environ["DB_PASSWORD"]


def _get_db_connection_params() -> dict[str, Any]:
    """解析 DB 連線主機、埠號與資料庫名稱。"""
    if os.environ.get("DB_HOST"):
        return {
            "host": os.environ["DB_HOST"],
            "port": int(os.environ.get("DB_PORT", "5432")),
            "database": os.environ.get("DB_NAME", "savebite"),
        }

    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        parsed = urlparse(database_url)
        return {
            "host": parsed.hostname or "127.0.0.1",
            "port": parsed.port or 5432,
            "database": (parsed.path or "/savebite").lstrip("/"),
        }

    raise RuntimeError("缺少 DB_HOST 或 DATABASE_URL 環境變數")


def _connect_db() -> pg8000.dbapi.Connection:
    """建立 PostgreSQL 連線；若遇 RDS 密碼輪替導致驗證失敗，清快取重試一次。"""
    params = _get_db_connection_params()
    has_secret_arn = bool(os.environ.get("DB_SECRET_ARN"))

    user, password = _fetch_db_credentials()
    try:
        conn = pg8000.dbapi.connect(
            user=user,
            password=password,
            timeout=5,
            **params,
        )
    except pg8000.dbapi.DatabaseError as exc:
        if has_secret_arn and "28P01" in str(exc):
            logger.warning("RDS 密碼驗證失敗，重新從 Secrets Manager 讀取密碼並重試")
            user, password = _fetch_db_credentials(force_refresh=True)
            conn = pg8000.dbapi.connect(
                user=user,
                password=password,
                timeout=5,
                **params,
            )
        else:
            raise

    conn.autocommit = False
    return conn


def _publish_listing_updates(changes: list[dict[str, Any]]) -> int:
    """將庫存／狀態變動發布至 Redis Pub/Sub（失敗僅記錄 WARNING，不影響釋出結果）。"""
    if not changes:
        return 0

    redis_host = os.environ.get("REDIS_HOST")
    redis_url = os.environ.get("REDIS_URL")
    if not redis_host and not redis_url:
        return 0

    client: redis.Redis | None = None
    published = 0
    try:
        if redis_host:
            client = redis.Redis(
                host=redis_host,
                port=int(os.environ.get("REDIS_PORT", "6379")),
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
        else:
            assert redis_url is not None
            client = redis.Redis.from_url(
                redis_url,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )

        for change in changes:
            channel = f"area:{change['geohash5']}"
            payload = json.dumps(
                {
                    "type": "listing_update",
                    "listing_id": change["listing_id"],
                    "remaining": change["remaining"],
                    "status": change["status"],
                    "version": change["version"],
                    "sent_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                },
                separators=(",", ":"),
            )
            client.publish(channel, payload)
            published += 1
    except Exception as exc:  # noqa: BLE001  Redis 失敗不應導致釋出重試
        logger.warning("Redis 發布失敗（已忽略，交由前端輪詢或下次推送補齊）：%r", exc)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    return published


def release_reservation(
    conn: pg8000.dbapi.Connection,
    reservation_id: int,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """逾時釋出單筆預約（冪等，ARCHITECTURE.md §6.3）。"""
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE reservations
            SET status     = 'released',
                updated_at = now()
            WHERE id = %s
              AND status = 'held'
              AND hold_until <= now()
            RETURNING listing_id, qty
            """,
            (reservation_id,),
        )
        released = cur.fetchone()

        if released is None:
            cur.execute(
                """
                SELECT status, hold_until, now() AS db_now
                FROM reservations
                WHERE id = %s
                """,
                (reservation_id,),
            )
            current = cur.fetchone()
            conn.rollback()

            if current is None:
                logger.warning("查無預約紀錄：reservation_id=%s", reservation_id)
                return {
                    "action": "release_reservation",
                    "reservation_id": reservation_id,
                    "released": False,
                    "reason": "not_found",
                }, None

            status, hold_until, db_now = current
            if status != "held":
                return {
                    "action": "release_reservation",
                    "reservation_id": reservation_id,
                    "released": False,
                    "reason": "already_finalized",
                }, None

            if hold_until > db_now:
                raise EarlyTriggerError(
                    f"預約 {reservation_id} 尚未到期（hold_until={hold_until}），拋出例外觸發重試"
                )

            return {
                "action": "release_reservation",
                "reservation_id": reservation_id,
                "released": False,
                "reason": "already_finalized",
            }, None

        listing_id, qty = int(released[0]), int(released[1])
        cur.execute(
            """
            UPDATE listings l
            SET remaining  = l.remaining + %s,
                status     = CASE
                               WHEN l.status = 'sold_out' AND now() < l.pickup_end
                               THEN 'active'
                               ELSE l.status
                             END,
                version    = l.version + 1,
                updated_at = now()
            FROM stores s
            WHERE l.id = %s
              AND s.id = l.store_id
            RETURNING l.remaining, l.status, l.version, s.geohash5
            """,
            (qty, listing_id),
        )
        updated = cur.fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()

    assert updated is not None
    change = {
        "listing_id": listing_id,
        "remaining": int(updated[0]),
        "status": str(updated[1]),
        "version": int(updated[2]),
        "geohash5": str(updated[3]),
    }
    return {
        "action": "release_reservation",
        "reservation_id": reservation_id,
        "released": True,
        "reason": "released",
        "listing_id": listing_id,
        "qty": qty,
    }, change


def expire_listing(
    conn: pg8000.dbapi.Connection,
    listing_id: int,
    *,
    early_window_minutes: int = 5,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """貼文到期下架（冪等，ARCHITECTURE.md §6.3）。"""
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE listings l
            SET status     = 'expired',
                version    = l.version + 1,
                updated_at = now()
            FROM stores s
            WHERE l.id = %s
              AND s.id = l.store_id
              AND l.status IN ('active', 'sold_out')
              AND l.pickup_end <= now()
            RETURNING l.remaining, l.status, l.version, s.geohash5
            """,
            (listing_id,),
        )
        updated = cur.fetchone()

        if updated is not None:
            conn.commit()
            change = {
                "listing_id": listing_id,
                "remaining": int(updated[0]),
                "status": str(updated[1]),
                "version": int(updated[2]),
                "geohash5": str(updated[3]),
            }
            return {
                "action": "expire_listing",
                "listing_id": listing_id,
                "expired": True,
                "reason": "expired",
            }, change

        cur.execute(
            """
            SELECT status,
                   pickup_end,
                   (pickup_end <= now() + make_interval(mins => %s)) AS within_early_window
            FROM listings
            WHERE id = %s
            """,
            (early_window_minutes, listing_id),
        )
        current = cur.fetchone()
        conn.rollback()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()

    if current is None:
        logger.warning("查無貼文紀錄：listing_id=%s", listing_id)
        return {
            "action": "expire_listing",
            "listing_id": listing_id,
            "expired": False,
            "reason": "not_found",
        }, None

    status, pickup_end, within_early_window = current
    if status not in ("active", "sold_out"):
        return {
            "action": "expire_listing",
            "listing_id": listing_id,
            "expired": False,
            "reason": "already_finalized",
        }, None

    if within_early_window:
        raise EarlyTriggerError(
            f"貼文 {listing_id} 尚未到期（pickup_end={pickup_end}），拋出例外觸發重試"
        )

    return {
        "action": "expire_listing",
        "listing_id": listing_id,
        "expired": False,
        "reason": "rescheduled",
    }, None


def sweep_overdue(
    conn: pg8000.dbapi.Connection,
    *,
    grace_minutes: int = 5,
    limit: int = 500,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """安全網掃描：補救漏觸發的逾時預約與到期貼文（每筆各自交易，ARCHITECTURE.md §6.3）。"""
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id
            FROM reservations
            WHERE status = 'held'
              AND hold_until <= now() - make_interval(mins => %s)
            ORDER BY hold_until
            LIMIT %s
            """,
            (grace_minutes, limit),
        )
        overdue_reservation_ids = [int(r[0]) for r in cur.fetchall()]

        cur.execute(
            """
            SELECT id
            FROM listings
            WHERE status IN ('active', 'sold_out')
              AND pickup_end <= now() - make_interval(mins => %s)
            ORDER BY pickup_end
            LIMIT %s
            """,
            (grace_minutes, limit),
        )
        overdue_listing_ids = [int(r[0]) for r in cur.fetchall()]
        conn.rollback()
    finally:
        cur.close()

    changes: list[dict[str, Any]] = []
    released_count = 0
    expired_count = 0
    error_count = 0

    for res_id in overdue_reservation_ids:
        try:
            result, change = release_reservation(conn, res_id)
            if result["released"]:
                released_count += 1
            if change is not None:
                changes.append(change)
        except Exception as exc:  # noqa: BLE001  單筆失敗不中斷其餘掃描
            error_count += 1
            logger.exception("安全網釋出預約失敗 reservation_id=%s：%r", res_id, exc)

    for list_id in overdue_listing_ids:
        try:
            result, change = expire_listing(conn, list_id)
            if result["expired"]:
                expired_count += 1
            if change is not None:
                changes.append(change)
        except Exception as exc:  # noqa: BLE001
            error_count += 1
            logger.exception("安全網下架貼文失敗 listing_id=%s：%r", list_id, exc)

    return {
        "action": "sweep",
        "overdue_reservations_scanned": len(overdue_reservation_ids),
        "reservations_released": released_count,
        "overdue_listings_scanned": len(overdue_listing_ids),
        "listings_expired": expired_count,
        "errors": error_count,
    }, changes


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda 進入點。"""
    event = event or {}
    event_type = event.get("type")

    conn = _connect_db()
    changes: list[dict[str, Any]] = []
    try:
        if event_type == "sweep":
            result, changes = sweep_overdue(conn)
        elif "reservation_id" in event:
            result, change = release_reservation(conn, int(event["reservation_id"]))
            if change is not None:
                changes.append(change)
        elif "listing_id" in event:
            result, change = expire_listing(conn, int(event["listing_id"]))
            if change is not None:
                changes.append(change)
        else:
            logger.warning("收到未知事件格式，略過處理：%s", json.dumps(event, default=str))
            return {"action": "ignored", "event": event}
    finally:
        conn.close()

    published = _publish_listing_updates(changes)
    result["redis_published"] = published
    logger.info("%s", json.dumps(result, ensure_ascii=False, default=str))
    return result
