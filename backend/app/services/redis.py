"""發布貼文即時事件，並管理 WebSocket 使用的 Redis Pub/Sub 連線。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import Settings

logger = logging.getLogger(__name__)
_PUBLISH_TIMEOUT_SECONDS = 0.2
_PUBLISH_COOLDOWN_SECONDS = 30


class RedisUnavailableError(Exception):
    """代表 Redis 無法連線或 Pub/Sub 操作失敗。"""


class RedisRealtimeService:
    """用共用 Redis client 發布貼文更新並管理多條 WebSocket 訂閱。"""

    def __init__(self, settings: Settings, redis_client: Any | None = None) -> None:
        """保存 REDIS_URL；測試時可注入假 client，避免連真 Redis。"""
        self._settings = settings
        self._client = redis_client
        self._publish_cooldown_until = 0.0

    def _get_client(self) -> Any:
        """第一次使用才建立 Redis client，連線網址由環境變數 REDIS_URL 提供。"""
        if self._client is None:
            try:
                # redis.asyncio 的 client 不會在這裡立刻連線，首次 ping/subscribe 才連網。
                self._client = Redis.from_url(
                    self._settings.redis_url,
                    decode_responses=True,
                    socket_connect_timeout=2,
                    socket_timeout=5,
                    health_check_interval=30,
                )
            except (RedisError, ValueError) as exc:
                raise RedisUnavailableError("Redis 設定無效或 client 建立失敗") from exc
        return self._client

    async def create_pubsub(self) -> Any:
        """為一條 WebSocket 建立獨立 Pub/Sub 訂閱物件，並先確認 Redis 可連線。"""
        client = self._get_client()
        try:
            await client.ping()
            return client.pubsub(ignore_subscribe_messages=True)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis 建立 WebSocket 訂閱失敗：%s", type(exc).__name__)
            raise RedisUnavailableError("Redis 暫時無法連線") from exc

    async def subscribe(self, pubsub: Any, areas: set[str]) -> None:
        """訂閱 geohash 區域頻道；只接受呼叫端已驗證格式的區域名稱。"""
        channels = {f"area:{area}" for area in areas}
        if not channels:
            return
        try:
            await pubsub.subscribe(*sorted(channels))
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis 訂閱區域失敗：%s", type(exc).__name__)
            raise RedisUnavailableError("Redis 訂閱區域失敗") from exc

    async def unsubscribe(self, pubsub: Any, areas: set[str]) -> None:
        """取消不再需要的區域頻道，避免連線改區域後繼續收到舊通知。"""
        channels = {f"area:{area}" for area in areas}
        if not channels:
            return
        try:
            await pubsub.unsubscribe(*sorted(channels))
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis 取消區域訂閱失敗：%s", type(exc).__name__)
            raise RedisUnavailableError("Redis 取消區域訂閱失敗") from exc

    async def listen(self, pubsub: Any) -> AsyncIterator[str]:
        """持續讀取 Redis 發布的文字事件，等待逾時時繼續等下一則。"""
        while True:
            try:
                # 每秒醒來一次，讓連線能及時處理關閉；沒有事件時 get_message 回傳 None。
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
            except (RedisError, OSError, TimeoutError) as exc:
                logger.warning("Redis 讀取 WebSocket 訊息失敗：%s", type(exc).__name__)
                raise RedisUnavailableError("Redis 訊息串流中斷") from exc

            if message and message.get("type") == "message":
                data = message.get("data")
                if isinstance(data, bytes):
                    yield data.decode("utf-8")
                elif isinstance(data, str):
                    yield data

    async def publish_listing_update(
        self,
        *,
        listing_id: int,
        geohash5: str,
        remaining: int,
        status: str,
        version: int,
    ) -> None:
        """發布資料庫已成功更新的貼文事件；失敗不改變 PostgreSQL 結果。

        發布最多等待 200 毫秒；Redis 故障後 30 秒內暫停重試，避免拖慢 API。
        """
        current_time = time.monotonic()
        if current_time < self._publish_cooldown_until:
            raise RedisUnavailableError("Redis 發布暫停中，等待冷卻時間結束")

        # 事件只攜帶地圖更新需要的狀態；RDS 才是詳細資料的正式來源。
        event = {
            "type": "listing_update",
            "listing_id": listing_id,
            "remaining": remaining,
            "status": status,
            "version": version,
            "sent_at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }
        channel = f"area:{geohash5}"
        try:
            # Redis 發布只做短暫等待；Redis 卡住時不讓已成功的資料庫 API 長時間掛住。
            await asyncio.wait_for(
                self._get_client().publish(
                    channel,
                    json.dumps(event, separators=(",", ":")),
                ),
                timeout=_PUBLISH_TIMEOUT_SECONDS,
            )
        except RedisUnavailableError:
            self._pause_publishing()
            raise
        except (RedisError, OSError, TimeoutError) as exc:
            self._pause_publishing()
            logger.warning("Redis 發布貼文事件失敗：%s", type(exc).__name__)
            raise RedisUnavailableError("Redis 發布貼文事件失敗") from exc

    def _pause_publishing(self) -> None:
        """記下 30 秒冷卻期限，短時間內不再向故障 Redis 發送請求。"""
        self._publish_cooldown_until = time.monotonic() + _PUBLISH_COOLDOWN_SECONDS

    async def close_pubsub(self, pubsub: Any) -> None:
        """WebSocket 斷線時關閉自己的 Pub/Sub 物件，回收 Redis 連線。"""
        try:
            await pubsub.aclose()
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("關閉 Redis Pub/Sub 時發生錯誤：%s", type(exc).__name__)

    async def close(self) -> None:
        """FastAPI 關閉時釋放共用 Redis client；從未連線則不需處理。"""
        if self._client is None:
            return
        try:
            await self._client.aclose()
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("關閉 Redis client 時發生錯誤：%s", type(exc).__name__)
