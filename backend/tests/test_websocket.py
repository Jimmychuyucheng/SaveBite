"""測試 WebSocket 驗證、區域訂閱與 Redis 事件轉送；不連 Cognito 或 Redis。"""

import asyncio
import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.routers import websocket as websocket_module
from app.routers.websocket import router
from app.services.cognito_jwt import CognitoJWTInvalidError
from app.services.redis import RedisUnavailableError


class FakeVerifier:
    """接受指定測試 Token，或模擬 Cognito 判定 Token 無效。"""

    async def verify_id_token(self, token: str) -> object:
        """假裝驗證 JWT；不下載 Cognito JWKS 或連 AWS。"""
        if token != "valid-test-token":
            raise CognitoJWTInvalidError("invalid token")
        return object()


class FakePubSub:
    """記錄區域訂閱並提供一則假 Redis 事件。"""

    def __init__(self, event: str | None = None) -> None:
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.event = event
        self.event_sent = False
        self.closed = False

    async def subscribe(self, *channels: str) -> None:
        """保存 Redis 頻道名稱，供測試確認 area: 前綴。"""
        self.subscribed.extend(channels)

    async def unsubscribe(self, *channels: str) -> None:
        """保存取消訂閱的頻道。"""
        self.unsubscribed.extend(channels)

    async def get_message(self, **kwargs: Any) -> dict[str, str] | None:
        """第一次讀取時回傳設定好的事件，其餘時間短暫等待。"""
        if self.event and not self.event_sent:
            self.event_sent = True
            return {"type": "message", "data": self.event}
        await asyncio.sleep(0.01)
        return None

    async def aclose(self) -> None:
        """記錄 WebSocket 中止時有回收 Pub/Sub 資源。"""
        self.closed = True


class FakeRedisService:
    """提供假 Pub/Sub，可模擬 Redis 連線或訂閱失敗。"""

    def __init__(self, *, unavailable: bool = False, event: dict[str, Any] | None = None) -> None:
        self.unavailable = unavailable
        self.pubsub = FakePubSub(json.dumps(event) if event else None)

    async def create_pubsub(self) -> FakePubSub:
        """模擬建立 Pub/Sub；測試故障路徑時丟出服務不可用錯誤。"""
        if self.unavailable:
            raise RedisUnavailableError("Redis unavailable")
        return self.pubsub

    async def subscribe(self, pubsub: FakePubSub, areas: set[str]) -> None:
        """把 geohash 區域轉為正式的 Redis channel 名稱。"""
        if areas:
            await pubsub.subscribe(*(f"area:{area}" for area in sorted(areas)))

    async def unsubscribe(self, pubsub: FakePubSub, areas: set[str]) -> None:
        """取消已不需要的 Redis channel。"""
        if areas:
            await pubsub.unsubscribe(*(f"area:{area}" for area in sorted(areas)))

    async def listen(self, pubsub: FakePubSub):
        """持續回傳假事件；沒有事件時短暫等待讓測試可正常斷線。"""
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=1,
            )
            if message:
                yield message["data"]

    async def close_pubsub(self, pubsub: FakePubSub) -> None:
        """關閉 WebSocket 專屬的假 Pub/Sub。"""
        await pubsub.aclose()


def make_client(redis_service: FakeRedisService) -> TestClient:
    """建立只有 WebSocket 路由的測試 app，替換 Cognito 和 Redis 外部服務。"""
    app = FastAPI()
    app.state.cognito_token_verifier = FakeVerifier()
    app.state.redis_realtime_service = redis_service
    app.include_router(router)
    return TestClient(app)


def test_websocket_authenticates_subscribes_and_forwards_redis_event() -> None:
    """確認登入後訂閱 area channel，且將該區 Redis 事件轉回瀏覽器。"""
    event = {
        "type": "listing_update",
        "listing_id": 81,
        "remaining": 4,
        "status": "active",
        "version": 2,
        "sent_at": "2026-12-13T12:00:00Z",
    }
    service = FakeRedisService(event=event)

    with make_client(service) as client:
        with client.websocket_connect("/ws") as websocket:
            websocket.send_json({"type": "auth", "token": "valid-test-token"})
            websocket.send_json({"type": "subscribe", "areas": ["wsqqq", "wsqqq"]})

            assert websocket.receive_json() == {"type": "mode", "mode": "push"}
            assert websocket.receive_json() == event

    assert service.pubsub.subscribed == ["area:wsqqq"]
    assert service.pubsub.closed is True


def test_websocket_closes_when_id_token_is_invalid() -> None:
    """確認無效 ID Token 會以 4401 關閉連線，且不接觸 Redis。"""
    service = FakeRedisService()

    with make_client(service) as client:
        with client.websocket_connect("/ws") as websocket:
            websocket.send_json({"type": "auth", "token": "wrong-token"})
            with pytest.raises(WebSocketDisconnect) as disconnect:
                websocket.receive_json()

    assert disconnect.value.code == 4401


def test_websocket_rejects_invalid_geohash_without_subscribing() -> None:
    """確認區域名稱不是五位 geohash5 時回錯誤訊息而不建立 Redis 訂閱。"""
    service = FakeRedisService()

    with make_client(service) as client:
        with client.websocket_connect("/ws") as websocket:
            websocket.send_json({"type": "auth", "token": "valid-test-token"})
            websocket.send_json({"type": "subscribe", "areas": ["bad-area"]})

            response = websocket.receive_json()
            assert response["type"] == "error"
            assert service.pubsub.subscribed == []


def test_websocket_switches_to_polling_when_redis_is_unavailable() -> None:
    """確認 Redis 不可用時先告知前端輪詢，再以 1013 結束 WebSocket。"""
    service = FakeRedisService(unavailable=True)

    with make_client(service) as client:
        with client.websocket_connect("/ws") as websocket:
            websocket.send_json({"type": "auth", "token": "valid-test-token"})
            assert websocket.receive_json() == {
                "type": "mode",
                "mode": "polling",
                "interval": 5,
            }
            with pytest.raises(WebSocketDisconnect) as disconnect:
                websocket.receive_json()

    assert disconnect.value.code == 1013


def test_websocket_heartbeat_ping_and_pong(monkeypatch: pytest.MonkeyPatch) -> None:
    """確認瀏覽器 ping 會收到 pong，且閒置連線會收到伺服器 ping。"""
    monkeypatch.setattr(websocket_module, "HEARTBEAT_INTERVAL_SECONDS", 0.15)
    service = FakeRedisService()

    with make_client(service) as client:
        with client.websocket_connect("/ws") as websocket:
            websocket.send_json({"type": "auth", "token": "valid-test-token"})
            assert websocket.receive_json() == {"type": "ping"}
            websocket.send_json({"type": "pong"})
            websocket.send_json({"type": "ping"})
            assert websocket.receive_json() == {"type": "pong"}
