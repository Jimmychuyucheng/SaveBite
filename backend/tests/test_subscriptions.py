"""測試 SNS 通知偏好 API；使用假登入者、假 RDS 和假 SNS，不連真實服務。"""

from decimal import Decimal
from uuid import UUID

import asyncpg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import get_conn
from app.dependencies.auth import get_current_user
from app.routers.subscriptions import get_sns_notification_service, router
from app.services.cognito_jwt import AuthenticatedUser
from app.services.sns import SNSUnavailableError
from app.services.stores import calculate_geohash5_cells, encode_geohash5

_USER_ID = UUID("123e4567-e89b-12d3-a456-426614174000")


class FakeConnection:
    """記錄訂閱偏好的 SQL，並可模擬已有 ARN 或資料庫連線錯誤。"""

    def __init__(
        self,
        *,
        existing_arn: str | None = None,
        error: Exception | None = None,
    ) -> None:
        self.existing_arn = existing_arn
        self.error = error
        self.queries: list[str] = []
        self.args: list[tuple[object, ...]] = []

    async def fetchrow(self, query: str, *args: object) -> dict[str, object] | None:
        """讀取既有 ARN，或模擬查詢時的資料庫斷線。"""
        self.queries.append(query)
        self.args.append(args)
        if self.error:
            raise self.error
        if "SELECT sns_subscription_arn" in query and self.existing_arn:
            return {"sns_subscription_arn": self.existing_arn}
        return None

    async def execute(self, query: str, *args: object) -> str:
        """模擬 upsert 偏好或保存 Subscription ARN。"""
        self.queries.append(query)
        self.args.append(args)
        if self.error:
            raise self.error
        return "UPDATE 1"


class FakeSNSService:
    """記錄 SNS 請求並可模擬確認信待處理或 SNS 故障。"""

    def __init__(
        self,
        *,
        confirmation_required: bool = True,
        error: Exception | None = None,
    ) -> None:
        self.confirmation_required = confirmation_required
        self.error = error
        self.calls: list[dict[str, object]] = []

    async def apply_email_subscription(
        self,
        *,
        email: str,
        previous_subscription_arn: str | None,
        filter_policy: dict[str, list[str]],
    ) -> tuple[str, bool]:
        """保存傳入的 Email 和 filter policy；不呼叫 AWS。"""
        self.calls.append(
            {
                "email": email,
                "previous_subscription_arn": previous_subscription_arn,
                "filter_policy": filter_policy,
            }
        )
        if self.error:
            raise self.error
        arn = previous_subscription_arn or "pending confirmation"
        return arn, self.confirmation_required


def make_client(
    connection: FakeConnection,
    sns_service: FakeSNSService,
    *,
    email: str | None = "user@example.test",
) -> TestClient:
    """建立通知偏好測試 app，替換 Token、RDS 和 SNS 三個外部節點。"""
    app = FastAPI()

    async def override_connection():
        """提供假資料庫連線，避免讀取 DATABASE_URL 或連線 RDS。"""
        yield connection

    async def override_user() -> AuthenticatedUser:
        """提供假 Cognito 登入者，避免驗證真實 JWT。"""
        return AuthenticatedUser(sub=str(_USER_ID), email=email, name="測試使用者")

    app.dependency_overrides[get_conn] = override_connection
    app.dependency_overrides[get_current_user] = override_user
    app.dependency_overrides[get_sns_notification_service] = lambda: sns_service
    app.include_router(router)
    return TestClient(app)


def make_payload(**overrides: object) -> dict[str, object]:
    """建立一份合法通知偏好，供測試覆寫半徑或食物種類。"""
    payload: dict[str, object] = {
        "lat": 25.033,
        "lng": 121.565,
        "radius_km": 2.0,
        "food_types": ["bread", "bento"],
    }
    payload.update(overrides)
    return payload


def test_calculate_geohash_cells_contains_center_and_nearby_area() -> None:
    """確認通知範圍包含中心格，並使用唯一的五字元格子。"""
    cells = calculate_geohash5_cells(25.033, 121.565, 2.0)

    assert encode_geohash5(25.033, 121.565) in cells
    assert len(cells) > 1
    assert len(cells) == len(set(cells))
    assert all(len(cell) == 5 for cell in cells)


def test_post_subscription_saves_preferences_and_requests_email_confirmation() -> None:
    """確認首次訂閱會保存 DB 偏好、傳入 Token Email 和地理 filter。"""
    connection = FakeConnection()
    sns_service = FakeSNSService()

    with make_client(connection, sns_service) as client:
        response = client.post("/subscriptions", json=make_payload())

    assert response.status_code == 200
    body = response.json()
    assert body["confirmation_required"] is True
    assert "請到 Email" in body["message"]
    assert encode_geohash5(25.033, 121.565) in body["geohash5_cells"]
    assert len(connection.queries) == 3
    assert "INSERT INTO subscriptions" in connection.queries[1]
    assert "UPDATE subscriptions" in connection.queries[2]
    assert connection.args[1][0] == _USER_ID
    assert isinstance(connection.args[1][3], Decimal)
    assert sns_service.calls[0]["email"] == "user@example.test"
    policy = sns_service.calls[0]["filter_policy"]
    assert "geohash5" in policy
    assert policy["food_type"] == ["bento", "bread"]


def test_post_subscription_updates_existing_confirmed_subscription() -> None:
    """確認已有確認完成的 SNS ARN 時沿用 ARN 更新偏好，不重複建立訂閱。"""
    connection = FakeConnection(existing_arn="arn:aws:sns:us-east-1:123456789012:sub")
    sns_service = FakeSNSService(confirmation_required=False)

    with make_client(connection, sns_service) as client:
        response = client.post("/subscriptions", json=make_payload(food_types=None))

    assert response.status_code == 200
    assert response.json()["confirmation_required"] is False
    assert sns_service.calls[0]["previous_subscription_arn"] == connection.existing_arn
    assert "food_type" not in sns_service.calls[0]["filter_policy"]
    assert connection.args[-1][1] == connection.existing_arn


def test_post_subscription_rejects_missing_email_before_side_effects() -> None:
    """登入者 Token 沒有 Email 時，不保存偏好也不呼叫 SNS。"""
    connection = FakeConnection()
    sns_service = FakeSNSService()

    with make_client(connection, sns_service, email=None) as client:
        response = client.post("/subscriptions", json=make_payload())

    assert response.status_code == 401
    assert connection.queries == []
    assert sns_service.calls == []


@pytest.mark.parametrize(
    "payload",
    [
        {"radius_km": 0},
        {"radius_km": 5.1},
        {"radius_km": 2.05},
        {"lat": 91},
        {"lng": 181},
        {"food_types": []},
        {"food_types": ["bread", "   "]},
        {"unknown": "ignore me"},
    ],
)
def test_post_subscription_rejects_invalid_preferences(payload: dict[str, object]) -> None:
    """確認半徑、座標和食物類型錯誤時不會寫入資料庫或呼叫 SNS。"""
    connection = FakeConnection()
    sns_service = FakeSNSService()

    with make_client(connection, sns_service) as client:
        response = client.post("/subscriptions", json=make_payload(**payload))

    assert response.status_code == 422
    assert connection.queries == []
    assert sns_service.calls == []


def test_post_subscription_rejects_filter_policy_over_150_combinations() -> None:
    """確認地理格子與食物類型組合超出 SNS 限制時不呼叫外部服務。"""
    connection = FakeConnection()
    sns_service = FakeSNSService()
    many_food_types = [f"type-{index}" for index in range(150)]

    with make_client(connection, sns_service) as client:
        response = client.post(
            "/subscriptions",
            json=make_payload(radius_km=5, food_types=many_food_types),
        )

    assert response.status_code == 422
    assert connection.queries == []
    assert sns_service.calls == []


def test_post_subscription_saves_preferences_if_sns_is_temporarily_unavailable() -> None:
    """確認 SNS 暫時故障時偏好仍保存，並清楚回覆可重試。"""
    connection = FakeConnection()
    sns_service = FakeSNSService(error=SNSUnavailableError("SNS temporary issue"))

    with make_client(connection, sns_service) as client:
        response = client.post("/subscriptions", json=make_payload())

    assert response.status_code == 503
    assert "偏好已保存" in response.json()["detail"]
    assert len(connection.queries) == 2
    assert "INSERT INTO subscriptions" in connection.queries[1]


def test_post_subscription_maps_database_failure_to_503() -> None:
    """確認讀取既有訂閱時 RDS 斷線會回 503，且不呼叫 SNS。"""
    connection = FakeConnection(error=asyncpg.CannotConnectNowError("database restarting"))
    sns_service = FakeSNSService()

    with make_client(connection, sns_service) as client:
        response = client.post("/subscriptions", json=make_payload())

    assert response.status_code == 503
    assert sns_service.calls == []
