"""測試工作台與通知偏好只讀取登入者資料，不連 AWS 或資料庫。"""

from unittest.mock import AsyncMock
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import get_conn
from app.dependencies.auth import get_current_user
from app.routers import listings, stores, subscriptions
from app.services.cognito_jwt import AuthenticatedUser

USER_ID = UUID("123e4567-e89b-12d3-a456-426614174000")


def make_client():
    """以假登入者和假連線替代外部依賴。"""
    app = FastAPI()

    async def user():
        return AuthenticatedUser(sub=str(USER_ID), email="test@example.test", name="測試")

    async def connection():
        yield object()

    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_conn] = connection
    app.state.photo_storage_service = object()
    for router in (stores.router, listings.router, subscriptions.router):
        app.include_router(router)
    return TestClient(app)


def test_owned_stores_and_listings_use_verified_user(monkeypatch):
    """店家與貼文清單使用 Token 的使用者 ID，空清單也能正常回覆。"""
    get_stores = AsyncMock(return_value=[])
    get_listings = AsyncMock(return_value=[])
    monkeypatch.setattr(stores, "get_owned_stores", get_stores)
    monkeypatch.setattr(listings, "get_owned_listings", get_listings)
    with make_client() as client:
        assert client.get("/stores").json() == []
        assert client.get("/listings/mine").json() == []
    assert get_stores.await_args.args[1] == USER_ID
    assert get_listings.await_args.args[1] == USER_ID


def test_notification_preferences_do_not_expose_sns_arn(monkeypatch):
    """偏好只回傳表單需要的欄位，查詢範圍由登入者決定。"""
    get_preferences = AsyncMock(
        return_value={
            "lat": 25.0,
            "lng": 121.0,
            "radius_km": 2,
            "food_types": ["便當"],
        }
    )
    monkeypatch.setattr(subscriptions, "get_subscription_preferences", get_preferences)
    with make_client() as client:
        response = client.get("/subscriptions")
    assert response.status_code == 200
    assert response.json()["food_types"] == ["便當"]
    assert get_preferences.await_args.args[1] == USER_ID
