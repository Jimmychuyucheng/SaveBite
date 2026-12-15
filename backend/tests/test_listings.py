"""測試附近貼文查詢；使用假資料庫和假照片服務，不連 RDS 或 S3。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from transactions import ListingUnavailableError

from app.db import get_conn
from app.dependencies.auth import get_current_user
from app.routers import listings as listings_module
from app.routers.listings import router
from app.services.cognito_jwt import AuthenticatedUser
from app.services.listings import (
    calculate_bounding_box,
    extend_listing_pickup_end,
    search_nearby_listings,
    withdraw_listing,
)
from app.services.redis import RedisUnavailableError
from app.services.sns import SNSUnavailableError

_USER_ID = UUID("123e4567-e89b-12d3-a456-426614174000")


class FakeConnection:
    """模擬 asyncpg Connection，保存查詢並回傳指定的貼文資料。"""

    def __init__(self, rows: list[dict[str, Any]], error: Exception | None = None) -> None:
        """保存測試資料或要模擬的資料庫錯誤。"""
        self.rows = rows
        self.error = error
        self.query: str | None = None
        self.args: tuple[Any, ...] = ()

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        """記錄 SQL 和參數；必要時模擬查詢途中資料庫斷線。"""
        self.query = query
        self.args = args
        if self.error:
            raise self.error
        return self.rows

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        """模擬讀取單筆貼文；沒有測試資料時回傳 None。"""
        self.query = query
        self.args = args
        if self.error:
            raise self.error
        if "INSERT INTO listings" in query and self.rows:
            return make_create_listing_row(args)
        return self.rows[0] if self.rows else None


class FakePhotoStorage:
    """模擬 S3 簽名服務，避免測試向真實 AWS 要求照片網址。"""

    def __init__(self) -> None:
        """記下每個 photo_key，供測試確認只有有照片的貼文會簽網址。"""
        self.photo_keys: list[str] = []

    async def create_read_url(self, photo_key: str) -> str:
        """回傳假照片 URL，模擬 PhotoStorageService 的讀取連結功能。"""
        self.photo_keys.append(photo_key)
        return f"https://s3.example.test/{photo_key}?signature=fake"


class FakeSNSNotificationService:
    """記錄新貼文通知參數，並可模擬 SNS 發送失敗。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.notifications: list[dict[str, Any]] = []

    async def publish_new_listing(self, **kwargs: Any) -> str:
        """模擬 SNS Publish 並保留傳入欄位供測試檢查。"""
        self.notifications.append(kwargs)
        if self.error:
            raise self.error
        return "fake-message-id"


class FakeRedisRealtimeService:
    """記錄即時事件發布內容，並可模擬 Redis 不可用。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.events: list[dict[str, Any]] = []

    async def publish_listing_update(self, **kwargs: Any) -> None:
        """模擬 Redis Publish，保存事件欄位供 API 測試檢查。"""
        self.events.append(kwargs)
        if self.error:
            raise self.error


class FakeSchedulerService:
    """記錄到期排程請求，並可模擬 Scheduler 設定不足或呼叫失敗。"""

    def __init__(self, *, result: bool = True) -> None:
        self.result = result
        self.schedules: list[tuple[int, datetime]] = []
        self.reschedules: list[tuple[int, datetime]] = []
        self.cancellations: list[int] = []

    async def schedule_listing_expiration_async(
        self, listing_id: int, pickup_end: datetime
    ) -> bool:
        """保存貼文 ID 和截止時間，不呼叫真實 AWS Scheduler。"""
        self.schedules.append((listing_id, pickup_end))
        return self.result

    async def reschedule_listing_expiration_async(
        self, listing_id: int, pickup_end: datetime
    ) -> bool:
        """記錄截止時間延後後的排程更新，不呼叫真實 AWS。"""
        self.reschedules.append((listing_id, pickup_end))
        return self.result

    async def cancel_listing_expiration_async(self, listing_id: int) -> bool:
        """記錄提前下架後取消到期排程，不呼叫真實 AWS。"""
        self.cancellations.append(listing_id)
        return self.result


def make_row(
    *, photo_key: str | None = "photos/123e4567-e89b-12d3-a456-426614174000.jpg"
) -> dict[str, Any]:
    """建立符合 architecture Schema 的一筆貼文與店家查詢結果。"""
    now = datetime.now(UTC)
    return {
        "id": 17,
        "store_id": 4,
        "title": "今日麵包組",
        "food_type": "bread",
        "description": "當日出爐",
        "photo_key": photo_key,
        "quantity_total": 5,
        "remaining": 3,
        "price": 50,
        "original_price": 100,
        "pickup_start": now + timedelta(hours=1),
        "pickup_end": now + timedelta(hours=3),
        "conditions": "請自備袋子",
        "status": "active",
        "version": 1,
        "store_geohash5": "wsqqq",
        "store_name": "測試麵包店",
        "store_category": "麵包店",
        "store_address": "台北市測試路 1 號",
        "store_lat": 25.033,
        "store_lng": 121.565,
        "store_phone": None,
        "store_opening_hours": None,
        "distance_km": 1.234,
    }


def make_client(
    connection: FakeConnection,
    photo_storage: FakePhotoStorage,
    *,
    authenticated: bool = False,
    sns_service: FakeSNSNotificationService | None = None,
    redis_service: FakeRedisRealtimeService | None = None,
    scheduler_service: FakeSchedulerService | None = None,
) -> TestClient:
    """建立 listings API 測試 app，並以假連線和可選假登入者取代外部依賴。"""
    app = FastAPI()
    app.state.photo_storage_service = photo_storage
    app.state.sns_notification_service = sns_service or FakeSNSNotificationService()
    app.state.redis_realtime_service = redis_service or FakeRedisRealtimeService()
    app.state.scheduler_service = scheduler_service or FakeSchedulerService()

    async def override_connection():
        """讓測試 API 取得假資料庫連線，不讀 DATABASE_URL 或連線 RDS。"""
        yield connection

    app.dependency_overrides[get_conn] = override_connection
    if authenticated:
        # 直接提供已驗證使用者，避免測試真的下載 Cognito JWKS 或同步真實帳號。
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            sub=str(_USER_ID), email="user@example.test", name="測試使用者"
        )
    app.include_router(router)
    return TestClient(app)


def make_create_listing_row(args: tuple[Any, ...]) -> dict[str, Any]:
    """依 INSERT 參數建立模擬 PostgreSQL RETURNING 的新貼文資料。"""
    now = datetime.now(UTC)
    return {
        "id": 81,
        "store_id": args[1],
        "title": args[2],
        "food_type": args[3],
        "description": args[4],
        "photo_key": args[5],
        "quantity_total": args[6],
        "remaining": args[6],
        "price": args[7],
        "original_price": args[8],
        "pickup_start": args[9],
        "pickup_end": args[10],
        "conditions": args[11],
        "store_geohash5": "wsqqq",
        "status": "active",
        "version": 1,
        "created_at": now,
    }


def make_create_listing_payload(**overrides: Any) -> dict[str, Any]:
    """建立合法貼文請求範例，個別測試可覆寫欄位製造錯誤案例。"""
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "store_id": 4,
        "title": "今日麵包組",
        "food_type": "bread",
        "description": "當日出爐",
        "photo_key": "photos/123e4567-e89b-12d3-a456-426614174000.jpg",
        "quantity_total": 5,
        "price": 50,
        "original_price": 100,
        "pickup_start": (now + timedelta(hours=1)).isoformat(),
        "pickup_end": (now + timedelta(hours=3)).isoformat(),
        "conditions": "請自備袋子",
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    ("latitude", "longitude", "radius_km", "crosses", "all_longitudes"),
    [
        (25.0, 121.0, 2.0, False, False),
        (0.0, 179.9, 50.0, True, False),
        (89.9, 0.0, 30.0, False, True),
    ],
)
def test_calculate_bounding_box_handles_normal_dateline_and_pole_cases(
    latitude: float,
    longitude: float,
    radius_km: float,
    crosses: bool,
    all_longitudes: bool,
) -> None:
    """確認一般座標、跨日期變更線和接近極點的矩形範圍都可正確表示。"""
    box = calculate_bounding_box(latitude, longitude, radius_km)

    assert box.min_lat <= latitude <= box.max_lat
    assert box.crosses_antimeridian is crosses
    assert box.all_longitudes is all_longitudes


@pytest.mark.asyncio
async def test_search_uses_bounding_box_food_filter_and_distance_ordering() -> None:
    """確認查詢先縮小座標範圍、套用食物條件，並按距離排序。"""
    connection = FakeConnection([make_row()])

    rows = await search_nearby_listings(
        connection, latitude=25.0, longitude=121.0, radius_km=5.0, food_type="bread"
    )

    assert len(rows) == 1
    assert "JOIN stores AS s" in connection.query
    assert "l.status = 'active'" in connection.query
    assert "l.pickup_end > now()" in connection.query
    assert "ORDER BY distance_km" in connection.query
    assert connection.args[2] == 5.0
    assert connection.args[5] == "bread"


@pytest.mark.asyncio
async def test_extend_pickup_end_uses_owner_and_future_extension_conditions() -> None:
    """確認截止時間 SQL 限定店家擁有權，且只接受仍有效的延後時間。"""
    new_end = datetime.now(UTC) + timedelta(days=1)
    connection = FakeConnection([make_row()])

    result = await extend_listing_pickup_end(
        connection,
        owner_user_id=_USER_ID,
        listing_id=17,
        new_pickup_end=new_end,
    )

    assert result is not None
    assert "s.owner_user_id = $2" in connection.query
    assert "l.status IN ('active', 'sold_out')" in connection.query
    assert "$3 >= l.pickup_end" in connection.query
    assert "$3 > l.pickup_start" in connection.query
    assert "$3 > now()" in connection.query
    assert "version = version + CASE WHEN $3 > l.pickup_end THEN 1 ELSE 0 END" in connection.query
    assert connection.args == (17, _USER_ID, new_end)


def test_get_listings_returns_store_and_signed_photo_url() -> None:
    """確認公開查詢回傳貼文、店家、距離，以及有照片時的短效網址。"""
    connection = FakeConnection([make_row()])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get("/listings?lat=25.0&lng=121.0&radius_km=5&food_type=bread")

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["title"] == "今日麵包組"
    assert body["items"][0]["distance_km"] == 1.23
    assert body["items"][0]["photo_url"].startswith("https://s3.example.test/")
    assert body["items"][0]["store"]["name"] == "測試麵包店"
    assert photo_storage.photo_keys == [make_row()["photo_key"]]


def test_get_listings_without_photo_returns_null_photo_url() -> None:
    """確認貼文沒有 photo_key 時回傳 null，且不呼叫 S3 簽名服務。"""
    connection = FakeConnection([make_row(photo_key=None)])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get("/listings?lat=25.0&lng=121.0&radius_km=2")

    assert response.status_code == 200
    assert response.json()["items"][0]["photo_url"] is None
    assert photo_storage.photo_keys == []


@pytest.mark.parametrize(
    "query",
    [
        "lat=91&lng=121&radius_km=5",
        "lat=25&lng=181&radius_km=5",
        "lat=25&lng=121&radius_km=0",
        "lat=25&lng=121&radius_km=NaN",
    ],
)
def test_get_listings_rejects_invalid_search_parameters(query: str) -> None:
    """確認座標超出地球範圍或半徑不合理時回覆 422。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get(f"/listings?{query}")

    assert response.status_code == 422
    assert connection.query is None


def test_get_listings_maps_database_connection_failure_to_503() -> None:
    """確認查詢途中 PostgreSQL 連線失敗時回覆可重試的 503。"""
    connection = FakeConnection([], error=asyncpg.CannotConnectNowError("database restarting"))
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get("/listings?lat=25&lng=121&radius_km=5")

    assert response.status_code == 503
    assert photo_storage.photo_keys == []


def test_get_listing_details_returns_store_status_and_photo_url() -> None:
    """確認詳情 API 回傳貼文、店家、當前狀態和簽名照片網址。"""
    row = make_row()
    row["status"] = "sold_out"
    connection = FakeConnection([row])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get("/listings/17")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == 17
    assert body["status"] == "sold_out"
    assert body["store"]["name"] == "測試麵包店"
    assert body["photo_url"].startswith("https://s3.example.test/")
    assert connection.args == (17,)


def test_get_listing_details_returns_404_when_missing() -> None:
    """確認資料庫沒有這個 ID 時，詳情 API 回覆 404。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get("/listings/999")

    assert response.status_code == 404
    assert photo_storage.photo_keys == []


def test_get_listing_details_rejects_non_positive_id() -> None:
    """確認貼文 ID 必須大於 0，無效路徑不會執行資料庫查詢。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get("/listings/0")

    assert response.status_code == 422
    assert connection.query is None


def test_get_listing_details_maps_database_failure_to_503() -> None:
    """確認詳情查詢途中資料庫連線失敗會回覆 503。"""
    connection = FakeConnection([], error=asyncpg.CannotConnectNowError("database restarting"))
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.get("/listings/17")

    assert response.status_code == 503
    assert photo_storage.photo_keys == []


def test_post_listings_creates_post_for_authenticated_store_owner() -> None:
    """確認登入者能替自己的店家建立貼文，庫存、狀態和版本由後端／Schema 提供。"""
    connection = FakeConnection([{}])
    photo_storage = FakePhotoStorage()
    sns_service = FakeSNSNotificationService()
    redis_service = FakeRedisRealtimeService()
    scheduler_service = FakeSchedulerService()

    with make_client(
        connection,
        photo_storage,
        authenticated=True,
        sns_service=sns_service,
        redis_service=redis_service,
        scheduler_service=scheduler_service,
    ) as client:
        response = client.post("/listings", json=make_create_listing_payload())

    assert response.status_code == 201
    body = response.json()
    assert body["id"] == 81
    assert body["store_id"] == 4
    assert body["remaining"] == body["quantity_total"] == 5
    assert body["status"] == "active"
    assert body["version"] == 1
    assert body["notification_status"] == "sent"
    assert body["realtime_status"] == "published"
    assert body["scheduler_status"] == "scheduled"
    assert "s.owner_user_id = $1" in connection.query
    assert "store_geohash5" in connection.query
    assert connection.args[0] == _USER_ID
    assert connection.args[1] == 4
    assert sns_service.notifications[0]["geohash5"] == "wsqqq"
    assert sns_service.notifications[0]["food_type"] == "bread"
    assert redis_service.events[0] == {
        "listing_id": 81,
        "geohash5": "wsqqq",
        "remaining": 5,
        "status": "active",
        "version": 1,
    }
    assert scheduler_service.schedules == [(81, datetime.fromisoformat(body["pickup_end"]))]
    assert photo_storage.photo_keys == []


def test_post_listings_stays_created_when_scheduler_is_unavailable() -> None:
    """確認排程建立失敗不會讓已寫入資料庫的貼文變成 API 錯誤。"""
    scheduler_service = FakeSchedulerService(result=False)

    with make_client(
        FakeConnection([{}]),
        FakePhotoStorage(),
        authenticated=True,
        scheduler_service=scheduler_service,
    ) as client:
        response = client.post("/listings", json=make_create_listing_payload())

    assert response.status_code == 201
    assert response.json()["scheduler_status"] == "failed"
    assert scheduler_service.schedules[0][0] == 81


def test_post_listings_keeps_created_post_when_sns_publish_fails() -> None:
    """確認 SNS 故障時貼文仍成功建立，並在回應中標出通知失敗。"""
    connection = FakeConnection([{}])
    sns_service = FakeSNSNotificationService(error=SNSUnavailableError("SNS unavailable"))

    with make_client(
        connection,
        FakePhotoStorage(),
        authenticated=True,
        sns_service=sns_service,
    ) as client:
        response = client.post("/listings", json=make_create_listing_payload())

    assert response.status_code == 201
    assert response.json()["id"] == 81
    assert response.json()["notification_status"] == "failed"


def test_post_listings_keeps_created_post_when_redis_publish_fails() -> None:
    """確認 Redis 故障時貼文仍建立成功，並在回應標示即時事件未發布。"""
    connection = FakeConnection([{}])
    redis_service = FakeRedisRealtimeService(error=RedisUnavailableError("Redis unavailable"))

    with make_client(
        connection,
        FakePhotoStorage(),
        authenticated=True,
        redis_service=redis_service,
    ) as client:
        response = client.post("/listings", json=make_create_listing_payload())

    assert response.status_code == 201
    assert response.json()["realtime_status"] == "failed"


def test_post_listings_rejects_store_not_owned_by_current_user() -> None:
    """確認店家不存在或不屬於登入者時回 404，且不會回傳貼文成功。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.post("/listings", json=make_create_listing_payload())

    assert response.status_code == 404
    assert "owner_user_id = $1" in connection.query


def test_post_listings_requires_login() -> None:
    """確認未登入時不能建立貼文，也不會執行資料庫寫入。"""
    connection = FakeConnection([{}])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.post("/listings", json=make_create_listing_payload())

    assert response.status_code == 401
    assert connection.query is None


@pytest.mark.parametrize(
    "changes",
    [
        {"quantity_total": 0},
        {"price": -1},
        {"original_price": -1},
        {"photo_key": "../private.jpg"},
        {"pickup_end": "2026-12-13T08:00:00"},
        {"pickup_start": "2026-12-13T10:00:00+00:00", "pickup_end": "2026-12-13T09:00:00+00:00"},
        {"remaining": 0},
        {"status": "withdrawn"},
    ],
)
def test_post_listings_rejects_invalid_or_server_managed_fields(changes: dict[str, Any]) -> None:
    """確認數量／價格／照片路徑／領取時間錯誤或瀏覽器自填管理欄位都會回 422。"""
    connection = FakeConnection([{}])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.post(
            "/listings",
            json=make_create_listing_payload(**changes),
        )

    assert response.status_code == 422
    assert connection.query is None


def test_post_listings_maps_database_disconnect_to_503() -> None:
    """確認建立貼文時 RDS 暫時不可用會回覆可重試的 503。"""
    connection = FakeConnection([{}], error=asyncpg.CannotConnectNowError("database restarting"))
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.post("/listings", json=make_create_listing_payload())

    assert response.status_code == 503


def test_patch_listing_updates_allowed_fields_for_owner() -> None:
    """確認本人可改一般欄位，且 SQL 會增加版本但不動庫存或排程欄位。"""
    row = make_row()
    row.update(
        {"title": "改好的麵包組", "price": 40, "version": 2, "updated_at": datetime.now(UTC)}
    )
    connection = FakeConnection([row])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.patch(
            "/listings/17",
            json={"title": "改好的麵包組", "price": 40},
        )

    assert response.status_code == 200
    assert response.json()["title"] == "改好的麵包組"
    assert response.json()["price"] == 40
    assert response.json()["version"] == 2
    assert response.json()["realtime_status"] == "published"
    assert "s.owner_user_id = $2" in connection.query
    assert "version = version + 1" in connection.query
    assert "s.geohash5 AS store_geohash5" in connection.query
    assert "remaining =" not in connection.query
    assert "pickup_end =" not in connection.query
    assert "status =" not in connection.query
    assert connection.args == (17, _USER_ID, "改好的麵包組", 40)


def test_patch_listing_can_clear_optional_text() -> None:
    """確認使用者可用 null 清除貼文的選填說明。"""
    row = make_row()
    row.update({"description": None, "version": 2, "updated_at": datetime.now(UTC)})
    connection = FakeConnection([row])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.patch("/listings/17", json={"description": None})

    assert response.status_code == 200
    assert response.json()["description"] is None
    assert connection.args == (17, _USER_ID, None)


def test_patch_listing_rejects_missing_or_unowned_listing() -> None:
    """確認貼文不存在或不是本人店家所有時回 404。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.patch("/listings/17", json={"title": "新標題"})

    assert response.status_code == 404
    assert "s.owner_user_id = $2" in connection.query


def test_patch_listing_requires_login() -> None:
    """確認未登入不能修改貼文，也不會執行資料庫更新。"""
    connection = FakeConnection([make_row()])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage) as client:
        response = client.patch("/listings/17", json={"title": "新標題"})

    assert response.status_code == 401
    assert connection.query is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"title": None},
        {"title": "   "},
        {"price": -1},
        {"photo_key": "not-a-photo-key"},
        {"status": "withdrawn"},
        {"remaining": 0},
        {"quantity_total": 0},
        {"pickup_end": "2026-12-14T10:00:00+00:00"},
    ],
)
def test_patch_listing_rejects_empty_invalid_and_protected_fields(
    payload: dict[str, Any],
) -> None:
    """確認空修改、無效值及涉及預約／排程的欄位都會回 422。"""
    connection = FakeConnection([make_row()])
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.patch("/listings/17", json=payload)

    assert response.status_code == 422
    assert connection.query is None


def test_patch_listing_maps_database_disconnect_to_503() -> None:
    """確認修改貼文時 RDS 暫時不可用會回覆 503。"""
    connection = FakeConnection(
        [make_row()], error=asyncpg.CannotConnectNowError("database restarting")
    )
    photo_storage = FakePhotoStorage()

    with make_client(connection, photo_storage, authenticated=True) as client:
        response = client.patch("/listings/17", json={"title": "新標題"})

    assert response.status_code == 503


def test_quantity_adjustment_calls_transaction_then_publishes_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認店家份數修改呼叫 A 的原子交易，再通知 Redis 最新庫存。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()
    redis_service = FakeRedisRealtimeService()

    async def fake_adjust_listing_quantity(connection_arg: Any, **kwargs: Any) -> Any:
        """取代 A 的資料庫交易並回傳庫存快照。"""
        assert connection_arg is connection
        assert kwargs == {"listing_id": 17, "store_owner_id": _USER_ID, "delta": -2}
        return SimpleNamespace(
            listing_id=17,
            remaining=3,
            status="active",
            version=9,
            geohash5="wsqqq",
        )

    monkeypatch.setattr(listings_module, "adjust_listing_quantity", fake_adjust_listing_quantity)

    with make_client(
        connection,
        photo_storage,
        authenticated=True,
        redis_service=redis_service,
    ) as client:
        response = client.post(
            "/listings/17/quantity-adjustments",
            json={"delta": -2},
        )

    assert response.status_code == 200
    assert response.json() == {
        "listing_id": 17,
        "remaining": 3,
        "status": "active",
        "version": 9,
        "realtime_status": "published",
    }
    assert redis_service.events == [
        {
            "listing_id": 17,
            "geohash5": "wsqqq",
            "remaining": 3,
            "status": "active",
            "version": 9,
        }
    ]


def test_quantity_adjustment_maps_invalid_change_and_database_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認無法調整份數回 409，資料庫故障回 503。"""

    async def unavailable(*args: Any, **kwargs: Any) -> None:
        raise ListingUnavailableError("too many reserved")

    monkeypatch.setattr(listings_module, "adjust_listing_quantity", unavailable)
    with make_client(FakeConnection([]), FakePhotoStorage(), authenticated=True) as client:
        conflict = client.post("/listings/17/quantity-adjustments", json={"delta": -4})

    async def database_error(*args: Any, **kwargs: Any) -> None:
        raise asyncpg.CannotConnectNowError("database restarting")

    monkeypatch.setattr(listings_module, "adjust_listing_quantity", database_error)
    with make_client(FakeConnection([]), FakePhotoStorage(), authenticated=True) as client:
        unavailable_response = client.post("/listings/17/quantity-adjustments", json={"delta": 1})

    assert conflict.status_code == 409
    assert unavailable_response.status_code == 503


def test_quantity_adjustment_rejects_invalid_input_and_missing_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認零份數、額外欄位和未登入請求都不會呼叫交易。"""

    async def unexpected_call(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("驗證失敗時不應呼叫份數交易")

    monkeypatch.setattr(listings_module, "adjust_listing_quantity", unexpected_call)
    with make_client(FakeConnection([]), FakePhotoStorage(), authenticated=True) as client:
        zero_delta = client.post("/listings/17/quantity-adjustments", json={"delta": 0})
        extra_field = client.post(
            "/listings/17/quantity-adjustments",
            json={"delta": 1, "owner_user_id": str(_USER_ID)},
        )

    with make_client(FakeConnection([]), FakePhotoStorage()) as client:
        unauthenticated = client.post("/listings/17/quantity-adjustments", json={"delta": 1})

    assert zero_delta.status_code == 422
    assert extra_field.status_code == 422
    assert unauthenticated.status_code == 401


def test_quantity_adjustment_reports_redis_failure_without_undoing_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認 Redis 故障只回報通知失敗，不撤銷已完成的份數調整。"""

    async def fake_adjust_listing_quantity(*args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(
            listing_id=17,
            remaining=6,
            status="active",
            version=10,
            geohash5="wsqqq",
        )

    monkeypatch.setattr(listings_module, "adjust_listing_quantity", fake_adjust_listing_quantity)
    redis_service = FakeRedisRealtimeService(error=RedisUnavailableError("offline"))

    with make_client(
        FakeConnection([]),
        FakePhotoStorage(),
        authenticated=True,
        redis_service=redis_service,
    ) as client:
        response = client.post("/listings/17/quantity-adjustments", json={"delta": 1})

    assert response.status_code == 200
    assert response.json()["remaining"] == 6
    assert response.json()["realtime_status"] == "failed"


def test_extend_listing_pickup_end_updates_database_scheduler_and_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認截止時間先更新資料庫，再同步排程並發布 Redis 貼文事件。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()
    new_end = datetime.now(UTC) + timedelta(days=2)
    updated_row = make_row()
    updated_row.update(
        {
            "pickup_end": new_end,
            "version": 11,
            "store_geohash5": "wsqqq",
        }
    )

    async def fake_extend_listing_pickup_end(connection_arg: Any, **kwargs: Any) -> dict[str, Any]:
        """取代資料庫更新，檢查目前登入者和新截止時間。"""
        assert connection_arg is connection
        assert kwargs == {
            "owner_user_id": _USER_ID,
            "listing_id": 17,
            "new_pickup_end": new_end,
        }
        return updated_row

    monkeypatch.setattr(
        listings_module,
        "extend_listing_pickup_end",
        fake_extend_listing_pickup_end,
    )
    scheduler = FakeSchedulerService()
    redis_service = FakeRedisRealtimeService()

    with make_client(
        connection,
        photo_storage,
        authenticated=True,
        redis_service=redis_service,
        scheduler_service=scheduler,
    ) as client:
        response = client.patch(
            "/listings/17/pickup-end",
            json={"pickup_end": new_end.isoformat()},
        )

    assert response.status_code == 200
    assert response.json() == {
        "listing_id": 17,
        "pickup_end": new_end.isoformat().replace("+00:00", "Z"),
        "remaining": 3,
        "status": "active",
        "version": 11,
        "scheduler_status": "rescheduled",
        "realtime_status": "published",
    }
    assert scheduler.reschedules == [(17, new_end)]
    assert redis_service.events[0]["version"] == 11
    assert redis_service.events[0]["remaining"] == 3


def test_extend_listing_pickup_end_maps_conflict_and_database_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認不符合延後條件回 409，RDS 故障回 503 且不碰 Scheduler。"""

    async def no_matching_listing(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(listings_module, "extend_listing_pickup_end", no_matching_listing)
    scheduler = FakeSchedulerService()
    with make_client(
        FakeConnection([]),
        FakePhotoStorage(),
        authenticated=True,
        scheduler_service=scheduler,
    ) as client:
        conflict = client.patch(
            "/listings/17/pickup-end",
            json={"pickup_end": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
        )

    async def database_failure(*args: Any, **kwargs: Any) -> None:
        raise asyncpg.CannotConnectNowError("database restarting")

    monkeypatch.setattr(listings_module, "extend_listing_pickup_end", database_failure)
    with make_client(
        FakeConnection([]),
        FakePhotoStorage(),
        authenticated=True,
        scheduler_service=scheduler,
    ) as client:
        unavailable = client.patch(
            "/listings/17/pickup-end",
            json={"pickup_end": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
        )

    assert conflict.status_code == 409
    assert unavailable.status_code == 503
    assert scheduler.reschedules == []


def test_extend_listing_pickup_end_reports_external_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認排程或 Redis 失敗會回報狀態，但保留已完成的資料庫更新。"""
    new_end = datetime.now(UTC) + timedelta(days=3)
    updated_row = make_row()
    updated_row.update({"pickup_end": new_end, "store_geohash5": "wsqqq"})

    async def fake_extend(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return updated_row

    monkeypatch.setattr(listings_module, "extend_listing_pickup_end", fake_extend)
    scheduler = FakeSchedulerService(result=False)
    redis_service = FakeRedisRealtimeService(error=RedisUnavailableError("offline"))

    with make_client(
        FakeConnection([]),
        FakePhotoStorage(),
        authenticated=True,
        redis_service=redis_service,
        scheduler_service=scheduler,
    ) as client:
        response = client.patch(
            "/listings/17/pickup-end",
            json={"pickup_end": new_end.isoformat()},
        )

    assert response.status_code == 200
    assert response.json()["scheduler_status"] == "failed"
    assert response.json()["realtime_status"] == "failed"


def test_extend_listing_pickup_end_rejects_invalid_request_and_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認無時區時間、多餘欄位和未登入請求不會更新資料庫。"""

    async def unexpected_call(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("驗證失敗時不應呼叫截止時間更新")

    monkeypatch.setattr(listings_module, "extend_listing_pickup_end", unexpected_call)
    with make_client(FakeConnection([]), FakePhotoStorage(), authenticated=True) as client:
        missing_timezone = client.patch(
            "/listings/17/pickup-end", json={"pickup_end": "2027-01-01T12:00:00"}
        )
        extra_field = client.patch(
            "/listings/17/pickup-end",
            json={
                "pickup_end": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
                "status": "withdrawn",
            },
        )

    with make_client(FakeConnection([]), FakePhotoStorage()) as client:
        unauthenticated = client.patch(
            "/listings/17/pickup-end",
            json={"pickup_end": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
        )

    assert missing_timezone.status_code == 422
    assert extra_field.status_code == 422
    assert unauthenticated.status_code == 401


@pytest.mark.asyncio
async def test_withdraw_listing_sql_limits_owner_and_preserves_reservations() -> None:
    """確認下架 SQL 只更新貼文狀態並允許同一店家安全重試。"""
    connection = FakeConnection([make_row()])

    result = await withdraw_listing(
        connection,
        owner_user_id=_USER_ID,
        listing_id=17,
    )

    assert result is not None
    assert "s.owner_user_id = $2" in connection.query
    assert "l.status IN ('active', 'sold_out', 'withdrawn')" in connection.query
    assert "version = version + CASE" in connection.query
    assert "UPDATE reservations" not in connection.query
    assert connection.args == (17, _USER_ID)


def test_withdraw_listing_updates_state_then_cancels_schedule_and_publishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認提前下架成功後取消貼文排程並發布 withdrawn 狀態。"""
    connection = FakeConnection([])
    photo_storage = FakePhotoStorage()
    updated_row = make_row()
    updated_row.update(
        {
            "status": "withdrawn",
            "version": 12,
            "store_geohash5": "wsqqq",
        }
    )

    async def fake_withdraw_listing(connection_arg: Any, **kwargs: Any) -> dict[str, Any]:
        """取代貼文資料更新，確認只能以登入者身分執行。"""
        assert connection_arg is connection
        assert kwargs == {"owner_user_id": _USER_ID, "listing_id": 17}
        return updated_row

    monkeypatch.setattr(listings_module, "withdraw_listing", fake_withdraw_listing)
    scheduler = FakeSchedulerService()
    redis_service = FakeRedisRealtimeService()

    with make_client(
        connection,
        photo_storage,
        authenticated=True,
        redis_service=redis_service,
        scheduler_service=scheduler,
    ) as client:
        response = client.post("/listings/17/withdraw")

    assert response.status_code == 200
    assert response.json() == {
        "listing_id": 17,
        "remaining": 3,
        "status": "withdrawn",
        "version": 12,
        "scheduler_status": "cancelled",
        "realtime_status": "published",
    }
    assert scheduler.cancellations == [17]
    assert redis_service.events == [
        {
            "listing_id": 17,
            "geohash5": "wsqqq",
            "remaining": 3,
            "status": "withdrawn",
            "version": 12,
        }
    ]


def test_withdraw_listing_maps_unavailable_and_database_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認無法下架回 409，RDS 故障回 503 且不呼叫外部服務。"""

    async def no_matching_listing(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(listings_module, "withdraw_listing", no_matching_listing)
    scheduler = FakeSchedulerService()
    redis_service = FakeRedisRealtimeService()
    with make_client(
        FakeConnection([]),
        FakePhotoStorage(),
        authenticated=True,
        scheduler_service=scheduler,
        redis_service=redis_service,
    ) as client:
        conflict = client.post("/listings/17/withdraw")

    async def database_failure(*args: Any, **kwargs: Any) -> None:
        raise asyncpg.CannotConnectNowError("database restarting")

    monkeypatch.setattr(listings_module, "withdraw_listing", database_failure)
    with make_client(
        FakeConnection([]),
        FakePhotoStorage(),
        authenticated=True,
        scheduler_service=scheduler,
        redis_service=redis_service,
    ) as client:
        unavailable = client.post("/listings/17/withdraw")

    assert conflict.status_code == 409
    assert unavailable.status_code == 503
    assert scheduler.cancellations == []
    assert redis_service.events == []


def test_withdraw_listing_keeps_database_state_when_scheduler_or_redis_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認排程或 Redis 故障會回報狀態，不會復原已下架貼文。"""
    updated_row = make_row()
    updated_row.update({"status": "withdrawn", "store_geohash5": "wsqqq"})

    async def fake_withdraw(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return updated_row

    monkeypatch.setattr(listings_module, "withdraw_listing", fake_withdraw)
    scheduler = FakeSchedulerService(result=False)
    redis_service = FakeRedisRealtimeService(error=RedisUnavailableError("offline"))

    with make_client(
        FakeConnection([]),
        FakePhotoStorage(),
        authenticated=True,
        scheduler_service=scheduler,
        redis_service=redis_service,
    ) as client:
        response = client.post("/listings/17/withdraw")

    assert response.status_code == 200
    assert response.json()["status"] == "withdrawn"
    assert response.json()["scheduler_status"] == "failed"
    assert response.json()["realtime_status"] == "failed"


def test_withdraw_listing_requires_login_and_valid_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """確認未登入或非正整數貼文編號不會執行下架更新。"""

    async def unexpected_call(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("驗證失敗時不應下架貼文")

    monkeypatch.setattr(listings_module, "withdraw_listing", unexpected_call)
    with make_client(FakeConnection([]), FakePhotoStorage()) as client:
        unauthenticated = client.post("/listings/17/withdraw")

    with make_client(FakeConnection([]), FakePhotoStorage(), authenticated=True) as client:
        invalid_id = client.post("/listings/0/withdraw")

    assert unauthenticated.status_code == 401
    assert invalid_id.status_code == 422
