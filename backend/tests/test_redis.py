"""測試 Redis Pub/Sub client 封裝；使用假 Redis，不連實際 endpoint。"""

import asyncio
import json
from typing import Any

import pytest
from redis.exceptions import RedisError

from app.config import Settings
from app.services.redis import RedisRealtimeService, RedisUnavailableError


class FakePubSub:
    """記錄假 Redis 訂閱操作並依序回傳測試訊息。"""

    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.closed = False
        self.messages: list[dict[str, Any]] = [
            {"type": "message", "data": b'{"type":"listing_update"}'},
            {"type": "subscribe", "data": 1},
        ]

    async def subscribe(self, *channels: str) -> None:
        """記錄加上的頻道。"""
        self.subscribed.extend(channels)

    async def unsubscribe(self, *channels: str) -> None:
        """記錄移除的頻道。"""
        self.unsubscribed.extend(channels)

    async def get_message(self, **kwargs: Any) -> dict[str, Any] | None:
        """依序回傳假事件，再回傳空值模擬等待。"""
        if self.messages:
            return self.messages.pop(0)
        await asyncio.sleep(0.01)
        return None

    async def aclose(self) -> None:
        """記錄此訂閱物件已關閉。"""
        self.closed = True


class FakeRedisClient:
    """提供假 ping 與 Pub/Sub 物件。"""

    def __init__(self, *, publish_error: Exception | None = None) -> None:
        self.pubsub_client = FakePubSub()
        self.pinged = False
        self.closed = False
        self.publish_error = publish_error
        self.published: list[tuple[str, str]] = []

    async def ping(self) -> bool:
        """模擬 Redis 連線檢查成功。"""
        self.pinged = True
        return True

    def pubsub(self, *, ignore_subscribe_messages: bool) -> FakePubSub:
        """回傳記錄訂閱操作的假物件。"""
        return self.pubsub_client

    async def publish(self, channel: str, message: str) -> int:
        """記錄發送的頻道和 JSON 事件，或模擬 Redis 故障。"""
        self.published.append((channel, message))
        if self.publish_error:
            raise self.publish_error
        return 1

    async def aclose(self) -> None:
        """記錄共用 Redis client 已關閉。"""
        self.closed = True


def test_redis_service_manages_channels_and_reads_text_event() -> None:
    """確認服務建立連線、轉換 area channel、解碼事件並釋放資源。"""
    settings = Settings(database_url="postgresql://user:pass@localhost/db")
    client = FakeRedisClient()
    service = RedisRealtimeService(settings, redis_client=client)

    async def run_service() -> None:
        pubsub = await service.create_pubsub()
        await service.subscribe(pubsub, {"wsqqq"})
        await service.unsubscribe(pubsub, {"wsqqp"})

        events = service.listen(pubsub)
        first_event = await anext(events)
        await events.aclose()
        await service.close_pubsub(pubsub)
        await service.close()

        assert first_event == '{"type":"listing_update"}'

    asyncio.run(run_service())

    assert client.pinged is True
    assert client.pubsub_client.subscribed == ["area:wsqqq"]
    assert client.pubsub_client.unsubscribed == ["area:wsqqp"]
    assert client.pubsub_client.closed is True
    assert client.closed is True


def test_redis_service_publishes_versioned_listing_event() -> None:
    """確認事件送到店家區域頻道並包含前端比對所需欄位。"""
    settings = Settings(database_url="postgresql://user:pass@localhost/db")
    client = FakeRedisClient()
    service = RedisRealtimeService(settings, redis_client=client)

    asyncio.run(
        service.publish_listing_update(
            listing_id=81,
            geohash5="wsqqq",
            remaining=4,
            status="active",
            version=2,
        )
    )

    channel, event_json = client.published[0]
    event = json.loads(event_json)
    assert channel == "area:wsqqq"
    assert event["type"] == "listing_update"
    assert event["listing_id"] == 81
    assert event["remaining"] == 4
    assert event["status"] == "active"
    assert event["version"] == 2
    assert event["sent_at"].endswith("Z")


def test_redis_publish_failure_activates_cooldown() -> None:
    """確認 Redis 發布失敗後進入冷卻期，不連續重打故障服務。"""
    settings = Settings(database_url="postgresql://user:pass@localhost/db")
    client = FakeRedisClient(publish_error=RedisError("Redis unavailable"))
    service = RedisRealtimeService(settings, redis_client=client)

    async def publish_once() -> None:
        await service.publish_listing_update(
            listing_id=81,
            geohash5="wsqqq",
            remaining=4,
            status="active",
            version=2,
        )

    with pytest.raises(RedisUnavailableError):
        asyncio.run(publish_once())
    with pytest.raises(RedisUnavailableError):
        asyncio.run(publish_once())

    assert len(client.published) == 1
