"""測試我的預約查詢 API；使用假登入者和假資料庫，不連 RDS。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from transactions import (
    DuplicateReservationError,
    ListingUnavailableError,
    ReservationConflictError,
)

from app.db import get_conn
from app.dependencies.auth import get_current_user
from app.routers import reservations as reservations_module
from app.routers.reservations import router
from app.services.cognito_jwt import AuthenticatedUser
from app.services.redis import RedisUnavailableError

_USER_ID = UUID("123e4567-e89b-12d3-a456-426614174000")


class FakeConnection:
    """記錄 SQL 與使用者參數，並回傳預先準備的假預約。"""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        error: Exception | None = None,
    ) -> None:
        self.rows = rows
        self.error = error
        self.query: str | None = None
        self.args: tuple[object, ...] = ()

    async def fetch(self, query: str, *args: object) -> list[dict[str, Any]]:
        """保存查詢內容，必要時模擬 RDS 連線錯誤。"""
        self.query = query
        self.args = args
        if self.error:
            raise self.error
        return self.rows

    async def fetchrow(self, query: str, *args: object) -> dict[str, Any] | None:
        """核銷後查詢公開貼文狀態，沿用假資料列。"""
        rows = await self.fetch(query, *args)
        return rows[0] if rows else None


class FakeSchedulerService:
    """記錄預約排程呼叫，避免測試建立 AWS Scheduler 資源。"""

    def __init__(self, *, result: bool = True, events: list[str] | None = None) -> None:
        self.result = result
        self.events = events if events is not None else []
        self.schedules: list[tuple[int, datetime]] = []
        self.cancellations: list[int] = []

    async def schedule_reservation_release_async(
        self, reservation_id: int, hold_until: datetime
    ) -> bool:
        """保存排程參數並回傳指定的假結果。"""
        self.events.append("scheduler")
        self.schedules.append((reservation_id, hold_until))
        return self.result

    async def cancel_reservation_release_async(self, reservation_id: int) -> bool:
        """記錄預約排程取消，不呼叫真實 AWS Scheduler。"""
        self.events.append("scheduler")
        self.cancellations.append(reservation_id)
        return self.result


class FakeRedisService:
    """記錄庫存更新事件，並可模擬 Redis 不可用。"""

    def __init__(self, *, error: bool = False, events: list[str] | None = None) -> None:
        self.error = error
        self.events = events if events is not None else []
        self.updates: list[dict[str, Any]] = []

    async def publish_listing_update(self, **kwargs: Any) -> None:
        """保存準備送往 area:{geohash5} 的欄位，不連真 Redis。"""
        self.events.append("redis")
        self.updates.append(kwargs)
        if self.error:
            raise RedisUnavailableError("Redis unavailable")


def make_reservation_row(reservation_id: int = 5) -> dict[str, Any]:
    """建立欄位符合 reservations/listings/stores Schema 的假資料。"""
    now = datetime.now(UTC)
    return {
        "reservation_id": reservation_id,
        "listing_id": 17,
        "qty": 2,
        "reservation_status": "held",
        "pickup_code": "AB2345",
        "hold_until": now + timedelta(minutes=20),
        "reservation_created_at": now,
        "reservation_updated_at": now,
        "listing_title": "今日麵包組",
        "food_type": "bread",
        "price": 50,
        "original_price": 100,
        "pickup_start": now + timedelta(minutes=10),
        "pickup_end": now + timedelta(hours=1),
        "store_name": "測試麵包店",
        "store_address": "台北市測試路 1 號",
    }


def make_client(
    connection: FakeConnection,
    *,
    authenticated: bool = True,
    user_sub: str = str(_USER_ID),
    scheduler_service: FakeSchedulerService | None = None,
    redis_service: FakeRedisService | None = None,
) -> TestClient:
    """建立只掛載 reservations router 的測試 app，替換真登入與 RDS 連線。"""
    app = FastAPI()
    app.state.settings = SimpleNamespace(reservation_hold_minutes=30)
    app.state.scheduler_service = scheduler_service or FakeSchedulerService()
    app.state.redis_realtime_service = redis_service or FakeRedisService()

    async def override_connection():
        """提供假連線，避免測試碰到 DATABASE_URL 或真實 RDS。"""
        yield connection

    app.dependency_overrides[get_conn] = override_connection
    if authenticated:
        # 直接提供已驗證使用者，讓測試專注在 API 和 SQL 範圍限制。
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            sub=user_sub,
            email="user@example.test",
            name="測試使用者",
        )
    app.include_router(router)
    return TestClient(app)


def test_list_my_reservations_returns_only_authenticated_user_scope() -> None:
    """確認成功回傳預約資料，且 SQL 使用登入者 sub 作為篩選條件。"""
    connection = FakeConnection([make_reservation_row()])

    with make_client(connection) as client:
        response = client.get("/me/reservations")

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["reservation_id"] == 5
    assert body["items"][0]["listing_title"] == "今日麵包組"
    assert "WHERE r.user_id = $1" in connection.query
    assert connection.args == (_USER_ID,)


def test_list_my_reservations_returns_empty_list_when_no_records() -> None:
    """確認尚未預約的使用者得到空陣列，不會被當成錯誤。"""
    connection = FakeConnection([])

    with make_client(connection) as client:
        response = client.get("/me/reservations")

    assert response.status_code == 200
    assert response.json() == {"items": [], "count": 0}


def test_list_my_reservations_requires_login() -> None:
    """確認未登入請求被拒絕，且沒有執行資料庫查詢。"""
    connection = FakeConnection([])

    with make_client(connection, authenticated=False) as client:
        response = client.get("/me/reservations")

    assert response.status_code == 401
    assert connection.query is None


def test_list_my_reservations_rejects_invalid_user_sub() -> None:
    """確認不是 UUID 格式的登入者 sub 不會被拿去查資料庫。"""
    connection = FakeConnection([])

    with make_client(connection, user_sub="not-a-uuid") as client:
        response = client.get("/me/reservations")

    assert response.status_code == 401
    assert connection.query is None


def test_list_my_reservations_maps_database_disconnect_to_503() -> None:
    """確認查詢時 RDS 連線失敗會回 503，而不是未處理的 500。"""
    connection = FakeConnection([], error=asyncpg.CannotConnectNowError("database restarting"))

    with make_client(connection) as client:
        response = client.get("/me/reservations")

    assert response.status_code == 503


def make_reservation_result(*, user_id: UUID, qty: int = 2) -> SimpleNamespace:
    """建立 A 的 ReservationResult 外觀，讓路由測試不碰 PostgreSQL。"""
    now = datetime.now(UTC)
    return SimpleNamespace(
        reservation_id=42,
        listing_id=17,
        user_id=user_id,
        qty=qty,
        pickup_code="AB2345",
        hold_until=now + timedelta(minutes=30),
        listing_change=SimpleNamespace(
            listing_id=17,
            remaining=3,
            status="active",
            version=8,
            geohash5="wsqqq",
        ),
    )


def test_create_reservation_commits_before_scheduler_and_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認路由呼叫 A 交易後，依序建立逾時排程和發布庫存事件。"""
    events: list[str] = []
    connection = FakeConnection([])
    scheduler = FakeSchedulerService(events=events)
    redis = FakeRedisService(events=events)

    async def fake_reserve_listing(connection_arg: Any, **kwargs: Any) -> SimpleNamespace:
        """取代 A 的 RDS 交易，記錄登入者和預約數量。"""
        assert connection_arg is connection
        assert kwargs == {
            "listing_id": 17,
            "user_id": _USER_ID,
            "qty": 2,
            "hold_minutes": 30,
        }
        events.append("database")
        return make_reservation_result(user_id=kwargs["user_id"], qty=kwargs["qty"])

    monkeypatch.setattr(reservations_module, "reserve_listing", fake_reserve_listing)

    with make_client(
        connection,
        scheduler_service=scheduler,
        redis_service=redis,
    ) as client:
        response = client.post("/listings/17/reservations", json={"qty": 2})

    assert response.status_code == 201
    body = response.json()
    assert body["reservation_id"] == 42
    assert body["pickup_code"] == "AB2345"
    assert body["scheduler_status"] == "scheduled"
    assert body["realtime_status"] == "published"
    assert scheduler.schedules[0][0] == 42
    assert redis.updates == [
        {
            "listing_id": 17,
            "geohash5": "wsqqq",
            "remaining": 3,
            "status": "active",
            "version": 8,
        }
    ]
    assert events == ["database", "scheduler", "redis"]


def test_create_reservation_keeps_success_when_external_services_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認排程和 Redis 故障不會撤銷已成功的預約交易。"""
    scheduler = FakeSchedulerService(result=False)
    redis = FakeRedisService(error=True)

    async def fake_reserve_listing(connection_arg: Any, **kwargs: Any) -> SimpleNamespace:
        return make_reservation_result(user_id=kwargs["user_id"], qty=kwargs["qty"])

    monkeypatch.setattr(reservations_module, "reserve_listing", fake_reserve_listing)

    with make_client(
        FakeConnection([]),
        scheduler_service=scheduler,
        redis_service=redis,
    ) as client:
        response = client.post("/listings/17/reservations", json={"qty": 1})

    assert response.status_code == 201
    assert response.json()["scheduler_status"] == "failed"
    assert response.json()["realtime_status"] == "failed"


def test_create_reservation_maps_conflicts_and_database_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認貼文不可預約、重複預約和資料庫故障會轉成清楚的 HTTP 狀態。"""

    async def unavailable(*args: Any, **kwargs: Any) -> None:
        raise ListingUnavailableError("not available")

    monkeypatch.setattr(reservations_module, "reserve_listing", unavailable)
    with make_client(FakeConnection([])) as client:
        response = client.post("/listings/17/reservations", json={"qty": 1})
    assert response.status_code == 409

    async def duplicate(*args: Any, **kwargs: Any) -> None:
        raise DuplicateReservationError("duplicate")

    monkeypatch.setattr(reservations_module, "reserve_listing", duplicate)
    with make_client(FakeConnection([])) as client:
        response = client.post("/listings/17/reservations", json={"qty": 1})
    assert response.status_code == 409

    async def database_unavailable(*args: Any, **kwargs: Any) -> None:
        raise asyncpg.CannotConnectNowError("database restarting")

    monkeypatch.setattr(reservations_module, "reserve_listing", database_unavailable)
    with make_client(FakeConnection([])) as client:
        response = client.post("/listings/17/reservations", json={"qty": 1})
    assert response.status_code == 503


def test_create_reservation_rejects_invalid_quantity_or_missing_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認份數格式錯誤或沒有登入時，不會呼叫資料庫交易。"""

    async def unexpected_call(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("驗證失敗時不應呼叫交易")

    monkeypatch.setattr(reservations_module, "reserve_listing", unexpected_call)
    with make_client(FakeConnection([])) as client:
        invalid_qty = client.post("/listings/17/reservations", json={"qty": 0})
        extra_user_id = client.post(
            "/listings/17/reservations",
            json={"qty": 1, "user_id": str(_USER_ID)},
        )

    with make_client(FakeConnection([]), authenticated=False) as client:
        unauthenticated = client.post("/listings/17/reservations", json={"qty": 1})

    with make_client(FakeConnection([]), user_sub="not-a-uuid") as client:
        invalid_sub = client.post("/listings/17/reservations", json={"qty": 1})

    assert invalid_qty.status_code == 422
    assert extra_user_id.status_code == 422
    assert unauthenticated.status_code == 401
    assert invalid_sub.status_code == 401


def test_cancel_reservation_commits_before_scheduler_and_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認取消資料庫交易成功後才取消排程並發布恢復庫存事件。"""
    events: list[str] = []
    connection = FakeConnection([])
    scheduler = FakeSchedulerService(events=events)
    redis = FakeRedisService(events=events)

    async def fake_cancel_reservation(connection_arg: Any, **kwargs: Any) -> SimpleNamespace:
        """取代 A 的取消交易，確認使用登入 Token 的使用者 UUID。"""
        assert connection_arg is connection
        assert kwargs == {"reservation_id": 42, "user_id": _USER_ID}
        events.append("database")
        return make_reservation_result(user_id=_USER_ID).listing_change

    monkeypatch.setattr(reservations_module, "cancel_reservation", fake_cancel_reservation)

    with make_client(
        connection,
        scheduler_service=scheduler,
        redis_service=redis,
    ) as client:
        response = client.delete("/reservations/42")

    assert response.status_code == 200
    assert response.json() == {
        "reservation_id": 42,
        "listing_id": 17,
        "remaining": 3,
        "listing_status": "active",
        "version": 8,
        "scheduler_status": "cancelled",
        "realtime_status": "published",
    }
    assert scheduler.cancellations == [42]
    assert redis.updates == [
        {
            "listing_id": 17,
            "geohash5": "wsqqq",
            "remaining": 3,
            "status": "active",
            "version": 8,
        }
    ]
    assert events == ["database", "scheduler", "redis"]


def test_cancel_reservation_keeps_success_when_scheduler_or_redis_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認外部服務失敗不會撤銷已提交的預約取消與庫存恢復。"""

    async def fake_cancel_reservation(connection_arg: Any, **kwargs: Any) -> SimpleNamespace:
        return make_reservation_result(user_id=kwargs["user_id"]).listing_change

    monkeypatch.setattr(reservations_module, "cancel_reservation", fake_cancel_reservation)
    scheduler = FakeSchedulerService(result=False)
    redis = FakeRedisService(error=True)

    with make_client(
        FakeConnection([]),
        scheduler_service=scheduler,
        redis_service=redis,
    ) as client:
        response = client.delete("/reservations/42")

    assert response.status_code == 200
    assert response.json()["scheduler_status"] == "failed"
    assert response.json()["realtime_status"] == "failed"


def test_cancel_reservation_maps_conflict_and_database_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認不能取消的預約回 409，資料庫暫時不可用回 503。"""

    async def conflict(*args: Any, **kwargs: Any) -> None:
        raise ReservationConflictError("not cancellable")

    monkeypatch.setattr(reservations_module, "cancel_reservation", conflict)
    scheduler = FakeSchedulerService()
    redis = FakeRedisService()
    with make_client(
        FakeConnection([]),
        scheduler_service=scheduler,
        redis_service=redis,
    ) as client:
        conflict_response = client.delete("/reservations/42")

    async def database_unavailable(*args: Any, **kwargs: Any) -> None:
        raise asyncpg.CannotConnectNowError("database restarting")

    monkeypatch.setattr(reservations_module, "cancel_reservation", database_unavailable)
    with make_client(FakeConnection([])) as client:
        unavailable_response = client.delete("/reservations/42")

    assert conflict_response.status_code == 409
    assert scheduler.cancellations == []
    assert redis.updates == []
    assert unavailable_response.status_code == 503


def test_pickup_reservation_uses_store_owner_and_cancels_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認核銷後取消排程並發布公開貼文事件，不重扣庫存。"""
    events: list[str] = []
    event = {
        "listing_id": 17,
        "geohash5": "wsqqq",
        "remaining": 3,
        "status": "active",
        "version": 8,
    }
    connection = FakeConnection([event])
    scheduler = FakeSchedulerService(events=events)
    redis = FakeRedisService(events=events)

    async def fake_pickup_reservation(connection_arg: Any, **kwargs: Any) -> int:
        """取代 A 的核銷交易，確認店家 ID 和取貨碼來源。"""
        assert connection_arg is connection
        assert kwargs == {
            "reservation_id": 42,
            "pickup_code": "AB2345",
            "store_owner_id": _USER_ID,
        }
        events.append("database")
        return 42

    monkeypatch.setattr(reservations_module, "pickup_reservation", fake_pickup_reservation)

    with make_client(
        connection,
        scheduler_service=scheduler,
        redis_service=redis,
    ) as client:
        response = client.post(
            "/reservations/42/pickup",
            json={"pickup_code": " AB2345 "},
        )

    assert response.status_code == 200
    assert response.json() == {
        "reservation_id": 42,
        "scheduler_status": "cancelled",
        "realtime_status": "published",
    }
    assert scheduler.cancellations == [42]
    assert redis.updates == [event]
    assert events == ["database", "scheduler", "redis"]


def test_pickup_reservation_maps_conflict_and_database_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認取貨碼／擁有權衝突回 409，資料庫故障回 503。"""

    async def conflict(*args: Any, **kwargs: Any) -> None:
        raise ReservationConflictError("wrong code or owner")

    monkeypatch.setattr(reservations_module, "pickup_reservation", conflict)
    scheduler = FakeSchedulerService()
    with make_client(FakeConnection([]), scheduler_service=scheduler) as client:
        conflict_response = client.post(
            "/reservations/42/pickup",
            json={"pickup_code": "AB2345"},
        )

    async def database_unavailable(*args: Any, **kwargs: Any) -> None:
        raise asyncpg.CannotConnectNowError("database restarting")

    monkeypatch.setattr(reservations_module, "pickup_reservation", database_unavailable)
    with make_client(FakeConnection([])) as client:
        unavailable_response = client.post(
            "/reservations/42/pickup",
            json={"pickup_code": "AB2345"},
        )

    assert conflict_response.status_code == 409
    assert unavailable_response.status_code == 503
    assert scheduler.cancellations == []


def test_pickup_reservation_keeps_success_when_schedule_cancellation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認 Scheduler 取消失敗不會把已核銷的取貨改成失敗。"""

    async def fake_pickup_reservation(*args: Any, **kwargs: Any) -> int:
        return kwargs["reservation_id"]

    monkeypatch.setattr(reservations_module, "pickup_reservation", fake_pickup_reservation)
    scheduler = FakeSchedulerService(result=False)
    with make_client(FakeConnection([]), scheduler_service=scheduler) as client:
        response = client.post(
            "/reservations/42/pickup",
            json={"pickup_code": "AB2345"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "reservation_id": 42,
        "scheduler_status": "failed",
        "realtime_status": "failed",
    }
    assert scheduler.cancellations == [42]


def test_pickup_keeps_success_when_realtime_publish_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redis 故障時，已完成的核銷仍成功，讓前端之後補查。"""

    async def fake_pickup(*args: Any, **kwargs: Any) -> int:
        return kwargs["reservation_id"]

    monkeypatch.setattr(reservations_module, "pickup_reservation", fake_pickup)
    event = {
        "listing_id": 17,
        "geohash5": "wsqqq",
        "remaining": 3,
        "status": "active",
        "version": 8,
    }
    redis = FakeRedisService(error=True)
    with make_client(FakeConnection([event]), redis_service=redis) as client:
        response = client.post("/reservations/42/pickup", json={"pickup_code": "AB2345"})
    assert response.status_code == 200
    assert response.json()["realtime_status"] == "failed"
    assert redis.updates == [event]


def test_pickup_reservation_rejects_bad_identity_or_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認 UUID 格式錯誤、空取貨碼和多傳欄位不會呼叫交易。"""

    async def unexpected_call(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("驗證失敗時不應呼叫取貨交易")

    monkeypatch.setattr(reservations_module, "pickup_reservation", unexpected_call)
    with make_client(FakeConnection([]), user_sub="not-a-uuid") as client:
        invalid_sub = client.post(
            "/reservations/42/pickup",
            json={"pickup_code": "AB2345"},
        )

    with make_client(FakeConnection([])) as client:
        empty_code = client.post("/reservations/42/pickup", json={"pickup_code": " "})
        extra_field = client.post(
            "/reservations/42/pickup",
            json={"pickup_code": "AB2345", "store_owner_id": str(_USER_ID)},
        )

    assert invalid_sub.status_code == 401
    assert empty_code.status_code == 422
    assert extra_field.status_code == 422
