"""提供登入者查看自己預約紀錄的 API。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from pydantic import BaseModel, ConfigDict, Field
from transactions import (
    DuplicateReservationError,
    InvalidQuantityError,
    ListingUnavailableError,
    ReservationConflictError,
    cancel_reservation,
    pickup_reservation,
    reserve_listing,
)

from app.db import DB_UNAVAILABLE_ERRORS, DbConn
from app.dependencies.auth import CurrentUserDep
from app.services.redis import RedisRealtimeService, RedisUnavailableError
from app.services.reservations import get_reservation_listing_event, get_user_reservations
from app.services.scheduler import SchedulerService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["reservations"])


def get_scheduler_service(request: Request) -> SchedulerService:
    """取得 main.py 建立的 Scheduler 服務，避免每個 API 重複建立 AWS client。"""
    return request.app.state.scheduler_service


SchedulerDep = Annotated[SchedulerService, Depends(get_scheduler_service)]


def get_redis_realtime_service(request: Request) -> RedisRealtimeService:
    """取得 main.py 建立的 Redis 服務，供預約成功後發布庫存更新。"""
    return request.app.state.redis_realtime_service


RedisRealtimeDep = Annotated[RedisRealtimeService, Depends(get_redis_realtime_service)]


class UserReservationResponse(BaseModel):
    """我的預約清單中，每筆預約和對應貼文／店家的顯示欄位。"""

    reservation_id: int
    listing_id: int
    qty: int
    reservation_status: Literal["held", "picked_up", "released", "cancelled"]
    pickup_code: str
    hold_until: datetime
    reservation_created_at: datetime
    reservation_updated_at: datetime
    listing_title: str
    food_type: str
    price: int
    original_price: int | None
    pickup_start: datetime
    pickup_end: datetime
    store_name: str
    store_address: str
    store_geohash5: str | None = None


class UserReservationsResponse(BaseModel):
    """包裝預約清單和總筆數，方便前端顯示空清單狀態。"""

    items: list[UserReservationResponse]
    count: int


class ReservationCreateRequest(BaseModel):
    """瀏覽器建立預約時可提供的份數；保留時間由後端設定決定。"""

    model_config = ConfigDict(extra="forbid")

    qty: int = Field(default=1, gt=0, strict=True)


class ReservationCreateResponse(BaseModel):
    """建立預約後回給瀏覽器的取貨資訊與庫存更新結果。"""

    reservation_id: int
    listing_id: int
    qty: int
    pickup_code: str
    hold_until: datetime
    remaining: int
    listing_status: str
    version: int
    scheduler_status: Literal["scheduled", "failed"]
    realtime_status: Literal["published", "failed"]


class ReservationCancelResponse(BaseModel):
    """取消預約後回傳恢復的庫存與 Scheduler／Redis 處理狀態。"""

    reservation_id: int
    listing_id: int
    remaining: int
    listing_status: str
    version: int
    scheduler_status: Literal["cancelled", "failed"]
    realtime_status: Literal["published", "failed"]


class ReservationPickupRequest(BaseModel):
    """店家核銷時輸入的取貨碼；不接受瀏覽器指定店家擁有者。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    pickup_code: str = Field(min_length=1)


class ReservationPickupResponse(BaseModel):
    """取貨核銷成功後回傳結果和逾時排程取消狀態。"""

    reservation_id: int
    scheduler_status: Literal["cancelled", "failed"]
    realtime_status: Literal["published", "failed"]


@router.post(
    "/listings/{listing_id}/reservations",
    response_model=ReservationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_reservation(
    request: Request,
    listing_id: Annotated[int, Path(gt=0)],
    payload: ReservationCreateRequest,
    user: CurrentUserDep,
    connection: DbConn,
    scheduler_service: SchedulerDep,
    redis_service: RedisRealtimeDep,
) -> ReservationCreateResponse:
    """用 A 的原子交易建立預約，成功提交後再安排逾時處理和即時通知。"""
    try:
        # 使用 Token 的 sub 作為使用者 ID；不採用瀏覽器傳來的 user_id。
        user_id = UUID(user.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
        ) from exc

    settings = request.app.state.settings
    try:
        # A 的函式會在內部開啟 RDS 交易，原子扣庫存並新增預約；回傳前交易已提交。
        result = await reserve_listing(
            connection,
            listing_id=listing_id,
            user_id=user_id,
            qty=payload.qty,
            hold_minutes=settings.reservation_hold_minutes,
        )
    except InvalidQuantityError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="預約份數必須大於 0",
        ) from exc
    except DuplicateReservationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="你已預約過這份貼文",
        ) from exc
    except ListingUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="貼文已售完、已過期或目前無法預約",
        ) from exc
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("建立預約時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法建立預約，請稍後再試",
        ) from exc

    # reserve_listing 回傳代表資料庫交易已提交；現在才建立 hold_until 到期排程。
    scheduler_status: Literal["scheduled", "failed"] = "scheduled"
    scheduled = await scheduler_service.schedule_reservation_release_async(
        result.reservation_id,
        result.hold_until,
    )
    if not scheduled:
        scheduler_status = "failed"
        logger.warning("預約 %s 已建立，但逾時釋出排程未建立", result.reservation_id)

    # 將原子交易回傳的最新庫存狀態發布給該區域的 WebSocket 訂閱者。
    change = result.listing_change
    realtime_status: Literal["published", "failed"] = "published"
    try:
        await redis_service.publish_listing_update(
            listing_id=change.listing_id,
            geohash5=change.geohash5,
            remaining=change.remaining,
            status=change.status,
            version=change.version,
        )
    except RedisUnavailableError as exc:
        realtime_status = "failed"
        logger.warning(
            "預約 %s 已建立，但 Redis 庫存事件未發布：%s",
            result.reservation_id,
            type(exc).__name__,
        )

    # 回傳取貨碼只給此次已驗證的預約者；其他使用者只能在自己的清單看到它。
    return ReservationCreateResponse(
        reservation_id=result.reservation_id,
        listing_id=result.listing_id,
        qty=result.qty,
        pickup_code=result.pickup_code,
        hold_until=result.hold_until,
        remaining=change.remaining,
        listing_status=change.status,
        version=change.version,
        scheduler_status=scheduler_status,
        realtime_status=realtime_status,
    )


@router.delete(
    "/reservations/{reservation_id}",
    response_model=ReservationCancelResponse,
)
async def cancel_user_reservation(
    reservation_id: Annotated[int, Path(gt=0)],
    user: CurrentUserDep,
    connection: DbConn,
    scheduler_service: SchedulerDep,
    redis_service: RedisRealtimeDep,
) -> ReservationCancelResponse:
    """取消登入者自己的預約；交易提交後再取消排程並發布恢復庫存事件。"""
    try:
        # 只用 Cognito Token 的 sub 決定預約擁有者，不接受瀏覽器指定其他 user_id。
        user_id = UUID(user.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
        ) from exc

    try:
        # A 的交易函式會原子取消預約並加回庫存；回傳前資料庫交易已提交。
        change = await cancel_reservation(
            connection,
            reservation_id=reservation_id,
            user_id=user_id,
        )
    except ReservationConflictError as exc:
        # 不存在、不是本人、已取消、已領取或已逾時的預約都不能再次取消。
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="預約不存在、已無法取消，或不屬於目前登入者",
        ) from exc
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("取消預約時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法取消預約，請稍後再試",
        ) from exc

    # 資料庫已確認預約取消後才刪除排程；若排程仍觸發，Lambda 也會因狀態不是 held 而安全略過。
    scheduler_status: Literal["cancelled", "failed"] = "cancelled"
    cancelled = await scheduler_service.cancel_reservation_release_async(reservation_id)
    if not cancelled:
        scheduler_status = "failed"
        logger.warning("預約 %s 已取消，但逾時排程未能取消", reservation_id)

    # 把交易結果中恢復後的庫存狀態送給該區域的 WebSocket 訂閱者。
    realtime_status: Literal["published", "failed"] = "published"
    try:
        await redis_service.publish_listing_update(
            listing_id=change.listing_id,
            geohash5=change.geohash5,
            remaining=change.remaining,
            status=change.status,
            version=change.version,
        )
    except RedisUnavailableError as exc:
        realtime_status = "failed"
        logger.warning(
            "預約 %s 已取消，但 Redis 庫存事件未發布：%s",
            reservation_id,
            type(exc).__name__,
        )

    return ReservationCancelResponse(
        reservation_id=reservation_id,
        listing_id=change.listing_id,
        remaining=change.remaining,
        listing_status=change.status,
        version=change.version,
        scheduler_status=scheduler_status,
        realtime_status=realtime_status,
    )


@router.post(
    "/reservations/{reservation_id}/pickup",
    response_model=ReservationPickupResponse,
)
async def pickup_user_reservation(
    reservation_id: Annotated[int, Path(gt=0)],
    payload: ReservationPickupRequest,
    user: CurrentUserDep,
    connection: DbConn,
    scheduler_service: SchedulerDep,
    redis_service: RedisRealtimeDep,
) -> ReservationPickupResponse:
    """讓店家擁有者以取貨碼核銷，成功後移除該預約的逾時排程。"""
    try:
        # 交易會用登入者 sub 比對貼文所屬店家的 owner_user_id。
        store_owner_id = UUID(user.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
        ) from exc

    try:
        # A 的函式會確認店家擁有權、取貨碼和 hold_until，並將預約標記為已取貨。
        picked_up_id = await pickup_reservation(
            connection,
            reservation_id=reservation_id,
            pickup_code=payload.pickup_code,
            store_owner_id=store_owner_id,
        )
    except ReservationConflictError as exc:
        # 錯誤取貨碼、非店家擁有者或預約已結束都以衝突回覆。
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="取貨碼錯誤、預約已逾時，或目前登入者不是此店家擁有者",
        ) from exc
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("核銷取貨時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法完成取貨核銷，請稍後再試",
        ) from exc

    # 取貨不再扣庫存；發布公開貼文事件，讓顧客重新查自己的預約狀態。
    cancelled = await scheduler_service.cancel_reservation_release_async(picked_up_id)
    scheduler_status: Literal["cancelled", "failed"] = "cancelled" if cancelled else "failed"
    if not cancelled:
        logger.warning("預約 %s 已核銷，但逾時排程未能取消", picked_up_id)

    realtime_status: Literal["published", "failed"] = "failed"
    try:
        event = await get_reservation_listing_event(connection, reservation_id=picked_up_id)
        if event:
            await redis_service.publish_listing_update(**event)
            realtime_status = "published"
    except (*DB_UNAVAILABLE_ERRORS, RedisUnavailableError) as exc:
        # 核銷已成功，通知失敗交由前端定期補查。
        logger.warning("預約 %s 已核銷，但即時更新失敗：%s", picked_up_id, type(exc).__name__)

    return ReservationPickupResponse(
        reservation_id=picked_up_id,
        scheduler_status=scheduler_status,
        realtime_status=realtime_status,
    )


@router.get("/me/reservations", response_model=UserReservationsResponse)
async def list_my_reservations(
    user: CurrentUserDep,
    connection: DbConn,
) -> UserReservationsResponse:
    """只回傳目前已登入使用者自己的預約，不接受瀏覽器指定 user_id。"""
    try:
        # JWT 驗證已完成；sub 格式與資料庫 users.id 相同，使用它限制查詢範圍。
        user_id = UUID(user.sub)
        rows = await get_user_reservations(connection, user_id=user_id)
    except ValueError as exc:
        # 若驗證依賴交來的 sub 不是 UUID，就拒絕查詢，避免錯誤身分繼續使用。
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
        ) from exc
    except DB_UNAVAILABLE_ERRORS as exc:
        # RDS 暫時無法查詢時回 503，讓瀏覽器知道稍後可以重試。
        logger.warning("查詢個人預約時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法查詢預約，請稍後再試",
        ) from exc

    # 將 SQL 欄位轉成穩定的 API 回應；沒有預約時回傳空陣列和 0。
    items = [UserReservationResponse(**row) for row in rows]
    return UserReservationsResponse(items=items, count=len(items))
