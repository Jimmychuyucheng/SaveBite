"""讓已登入的瀏覽器透過 WebSocket 接收 Redis 區域事件。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Literal

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.cognito_jwt import (
    CognitoJWTConfigurationError,
    CognitoJWTInvalidError,
    CognitoJWTUnavailableError,
    CognitoTokenVerifier,
)
from app.services.redis import RedisRealtimeService, RedisUnavailableError

logger = logging.getLogger(__name__)
router = APIRouter()

# 架構文件舉例為 25 格但標示上限待定；這個值先作暫行保護，前端串接前要確認。
MAX_AREAS_PER_CONNECTION = 25
HEARTBEAT_INTERVAL_SECONDS = 30
_GEOHASH5_PATTERN = re.compile(r"^[0123456789bcdefghjkmnpqrstuvwxyz]{5}$")


class AuthMessage(BaseModel):
    """WebSocket 握手後第一則訊息，必須攜帶 Cognito ID Token。"""

    model_config = ConfigDict(extra="forbid")

    type: Literal["auth"]
    token: str = Field(min_length=1)


class SubscribeMessage(BaseModel):
    """請求替目前連線設定要收聽的 geohash5 區域清單。"""

    model_config = ConfigDict(extra="forbid")

    type: Literal["subscribe"]
    areas: list[str] = Field(max_length=MAX_AREAS_PER_CONNECTION)

    @field_validator("areas")
    @classmethod
    def areas_must_be_unique_geohash5(cls, values: list[str]) -> list[str]:
        """只接受五字元 geohash5，並移除重複區域避免重複訂閱。"""
        unique_areas = list(dict.fromkeys(values))
        if any(not _GEOHASH5_PATTERN.fullmatch(area) for area in unique_areas):
            raise ValueError("areas 必須是五字元 geohash5")
        return unique_areas


class PingMessage(BaseModel):
    """瀏覽器心跳訊息；後端以 pong 回覆維持 ALB 閒置連線。"""

    model_config = ConfigDict(extra="forbid")

    type: Literal["ping"]


class PongMessage(BaseModel):
    """瀏覽器回覆伺服器 ping 的心跳訊息。"""

    model_config = ConfigDict(extra="forbid")

    type: Literal["pong"]


@router.websocket("/ws")
async def websocket_updates(websocket: WebSocket) -> None:
    """驗證登入 Token、訂閱區域 Redis 頻道，並把事件送回瀏覽器。"""
    await websocket.accept()

    # WebSocket 瀏覽器不能像 REST 一樣帶 Authorization header，因此先等 auth 訊息。
    try:
        raw_auth = await asyncio.wait_for(websocket.receive_json(), timeout=5)
        auth_message = AuthMessage.model_validate(raw_auth)
    except (TimeoutError, WebSocketDisconnect, ValidationError, ValueError):
        await websocket.close(code=4401, reason="請在 5 秒內提供有效登入訊息")
        return

    verifier: CognitoTokenVerifier = websocket.app.state.cognito_token_verifier
    try:
        # 重用 REST API 使用的驗證器，確保檢查同一個 Cognito ID Token 規則。
        await verifier.verify_id_token(auth_message.token)
    except CognitoJWTInvalidError:
        await websocket.close(code=4401, reason="登入憑證無效或已過期")
        return
    except (CognitoJWTConfigurationError, CognitoJWTUnavailableError):
        # 這是後端設定或 Cognito 公開金鑰服務問題，不代表使用者 Token 有錯。
        await websocket.close(code=1011, reason="目前無法驗證登入憑證")
        return

    redis_service: RedisRealtimeService = websocket.app.state.redis_realtime_service
    try:
        # 先確認 Redis 可用；若不可用，告訴前端切換到 API 輪詢模式再關閉 WS。
        pubsub = await redis_service.create_pubsub()
    except RedisUnavailableError:
        await _send_polling_mode(websocket)
        await websocket.close(code=1013, reason="即時服務暫時不可用")
        return

    subscribed_areas: set[str] = set()
    event_queue: asyncio.Queue[str | None] = asyncio.Queue()
    listener_task: asyncio.Task[None] | None = None

    async def read_redis_events() -> None:
        """把 Redis 事件放進佇列，讓 WebSocket 主流程同時等訊息和使用者操作。"""
        try:
            async for event_text in redis_service.listen(pubsub):
                await event_queue.put(event_text)
        except RedisUnavailableError:
            # None 是內部停止標記，主流程收到後會通知前端改用輪詢。
            await event_queue.put(None)

    # 兩個等待工作跨迴圈沿用，只有完成後才重建。若每輪都取消「等瀏覽器訊息」的工作，
    # Redis 事件或心跳逾時剛好發生時，瀏覽器送來的訊息（例如換訂閱區域）可能被丟掉。
    receive_task: asyncio.Task[Any] | None = None
    event_task: asyncio.Task[str | None] | None = None
    try:
        while True:
            # 同時等待瀏覽器指令或 Redis 事件；先完成的一方先處理，另一個留到下一輪繼續等。
            if receive_task is None or receive_task.done():
                receive_task = asyncio.create_task(websocket.receive_json())
            if event_task is None or event_task.done():
                event_task = asyncio.create_task(event_queue.get())
            done, _ = await asyncio.wait(
                {receive_task, event_task},
                return_when=asyncio.FIRST_COMPLETED,
                timeout=HEARTBEAT_INTERVAL_SECONDS,
            )
            if not done:
                # 閒置連線每 30 秒主動 ping，維持低於 ALB 的 60 秒閒置時間。
                await websocket.send_json({"type": "ping"})
                continue

            if receive_task in done:
                try:
                    browser_message = receive_task.result()
                    message_type = (
                        browser_message.get("type") if isinstance(browser_message, dict) else None
                    )
                    if message_type == "ping":
                        PingMessage.model_validate(browser_message)
                        await websocket.send_json({"type": "pong"})
                    elif message_type == "pong":
                        PongMessage.model_validate(browser_message)
                    elif message_type == "subscribe":
                        subscribe_message = SubscribeMessage.model_validate(browser_message)
                        next_areas = set(subscribe_message.areas)
                        # 區域清單代表目前完整訂閱集合；先取消舊區，再訂閱新區。
                        await redis_service.unsubscribe(pubsub, subscribed_areas - next_areas)
                        await redis_service.subscribe(pubsub, next_areas - subscribed_areas)
                        subscribed_areas = next_areas
                        if listener_task is None:
                            listener_task = asyncio.create_task(read_redis_events())
                        await websocket.send_json({"type": "mode", "mode": "push"})
                    else:
                        await websocket.send_json(
                            {"type": "error", "message": "只接受 subscribe 或 ping 訊息"}
                        )
                except ValidationError:
                    await websocket.send_json(
                        {"type": "error", "message": "訊息格式錯誤，請確認區域格式與數量"}
                    )
                except RedisUnavailableError:
                    await _send_polling_mode(websocket)
                    await websocket.close(code=1013, reason="Redis 訂閱暫時中斷")
                    return

            if event_task in done:
                event_text = event_task.result()
                if event_text is None:
                    await _send_polling_mode(websocket)
                    await websocket.close(code=1013, reason="Redis 訊息串流中斷")
                    return
                try:
                    event_data: Any = json.loads(event_text)
                except json.JSONDecodeError:
                    logger.warning("略過格式錯誤的 Redis 即時事件")
                    continue
                if isinstance(event_data, dict):
                    await websocket.send_json(event_data)
    except WebSocketDisconnect:
        # 瀏覽器正常關閉分頁或網路中斷時，進入 finally 釋放 Redis 訂閱。
        return
    finally:
        # 連線結束時才取消仍在等待的工作，避免留下背景工作。
        leftover = [task for task in (receive_task, event_task, listener_task) if task is not None]
        for task in leftover:
            task.cancel()
        try:
            if leftover:
                # 用 asyncio.wait 而不是 gather：外層連線本身被取消時，gather 會吞掉取消來源，
                # 讓 ASGI 伺服器（或 TestClient）以為是非預期的取消。
                await asyncio.wait(leftover)
        finally:
            # 即使等待期間連線被取消，也要關閉這條連線專屬的 Redis Pub/Sub，避免連線外洩。
            await redis_service.close_pubsub(pubsub)


async def _send_polling_mode(websocket: WebSocket) -> None:
    """告訴前端 Redis 不可用，暫以每 5 秒 REST 查詢作為即時更新退路。"""
    try:
        await websocket.send_json({"type": "mode", "mode": "polling", "interval": 5})
    except (RuntimeError, WebSocketDisconnect):
        # 若瀏覽器已先斷線，就不再讓降級通知造成第二個錯誤。
        return
