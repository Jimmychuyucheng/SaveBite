"""測試店家建立 API 和 Geohash；使用假使用者／假資料庫，不連 Cognito 或 RDS。"""

from datetime import UTC, datetime
from uuid import UUID

import asyncpg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import get_conn
from app.dependencies.auth import get_current_user
from app.routers.stores import router
from app.services.cognito_jwt import AuthenticatedUser
from app.services.stores import encode_geohash5

_USER_ID = UUID("123e4567-e89b-12d3-a456-426614174000")


class FakeConnection:
    """記錄 INSERT 和參數，模擬 PostgreSQL 回傳建立後的店家。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.query: str | None = None
        self.args: tuple[object, ...] = ()

    async def fetchrow(self, query: str, *args: object) -> dict[str, object]:
        """保存 SQL 參數並回傳一筆模擬資料；也可指定資料庫錯誤。"""
        self.query = query
        self.args = args
        if self.error:
            raise self.error
        return {
            "id": 42,
            "owner_user_id": args[0],
            "source": "user",
            "name": args[1],
            "category": args[2],
            "address": args[3],
            "lat": args[4],
            "lng": args[5],
            "geohash5": args[6],
            "phone": args[7],
            "opening_hours": args[8],
            "created_at": datetime(2026, 12, 13, tzinfo=UTC),
        }


def make_client(connection: FakeConnection, *, authenticated: bool = True) -> TestClient:
    """建立只掛載 stores 路由的測試 app，並替換登入和資料庫依賴。"""
    app = FastAPI()

    async def override_connection():
        """提供假資料庫連線，避免測試連到真實 RDS。"""
        yield connection

    app.dependency_overrides[get_conn] = override_connection
    if authenticated:
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            sub=str(_USER_ID), email="user@example.test", name="測試使用者"
        )
    app.include_router(router)
    return TestClient(app)


def test_encode_geohash5_matches_known_coordinate() -> None:
    """確認台北座標會得到標準五字元 Geohash。"""
    assert encode_geohash5(25.033, 121.565) == "wsqqq"


def test_create_store_uses_authenticated_owner_and_generated_geohash() -> None:
    """確認成功建立時以 Token 的 sub 當擁有者，且後端自行計算 geohash。"""
    connection = FakeConnection()
    request_data = {
        "name": "測試麵包店",
        "category": "麵包店",
        "address": "台北市測試路 1 號",
        "lat": 25.033,
        "lng": 121.565,
        "phone": "02-12345678",
        "opening_hours": "09:00-18:00",
        "owner_user_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "geohash5": "wrong",
    }

    with make_client(connection) as client:
        response = client.post("/stores", json=request_data)

    assert response.status_code == 201
    body = response.json()
    assert body["id"] == 42
    assert body["source"] == "user"
    assert body["owner_user_id"] == str(_USER_ID)
    assert body["geohash5"] == "wsqqq"
    assert "owner_user_id, source, source_ref" in connection.query
    assert connection.args[0] == _USER_ID
    assert connection.args[6] == "wsqqq"


def test_create_store_requires_login() -> None:
    """確認未登入的瀏覽器不能建立店家，也不會執行資料庫寫入。"""
    connection = FakeConnection()

    with make_client(connection, authenticated=False) as client:
        response = client.post(
            "/stores",
            json={
                "name": "測試店",
                "address": "台北市",
                "lat": 25,
                "lng": 121,
            },
        )

    assert response.status_code == 401
    assert connection.query is None


@pytest.mark.parametrize(
    ("field", "value"),
    [("lat", 91), ("lng", 181), ("name", "   "), ("address", "")],
)
def test_create_store_rejects_invalid_required_fields(field: str, value: object) -> None:
    """確認空白名稱／地址或超出地球範圍的座標不會寫入資料庫。"""
    connection = FakeConnection()
    payload: dict[str, object] = {
        "name": "測試店",
        "address": "台北市",
        "lat": 25,
        "lng": 121,
    }
    payload[field] = value

    with make_client(connection) as client:
        response = client.post("/stores", json=payload)

    assert response.status_code == 422
    assert connection.query is None


def test_create_store_maps_database_disconnect_to_503() -> None:
    """確認 INSERT 途中資料庫無法使用時回覆 503。"""
    connection = FakeConnection(error=asyncpg.CannotConnectNowError("database restarting"))

    with make_client(connection) as client:
        response = client.post(
            "/stores",
            json={"name": "測試店", "address": "台北市", "lat": 25, "lng": 121},
        )

    assert response.status_code == 503
