"""提供無需登入的附近貼文查詢 API。"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from transactions import (
    InvalidQuantityError,
    ListingUnavailableError,
    adjust_listing_quantity,
)

from app.db import DB_UNAVAILABLE_ERRORS, DbConn
from app.dependencies.auth import CurrentUserDep
from app.services.listings import (
    create_listing,
    extend_listing_pickup_end,
    get_listing_by_id,
    get_owned_listings,
    search_map_stores,
    search_nearby_listings,
    update_listing_fields,
    withdraw_listing,
)
from app.services.redis import RedisRealtimeService, RedisUnavailableError
from app.services.s3 import (
    InvalidPhotoKeyError,
    PhotoStorageService,
    PhotoStorageUnavailableError,
    is_valid_photo_key,
)
from app.services.scheduler import SchedulerService
from app.services.sns import (
    SNSConfigurationError,
    SNSNotificationService,
    SNSUnavailableError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/listings", tags=["listings"])


def get_sns_notification_service(request: Request) -> SNSNotificationService:
    """取出 main.py 放在 app.state 的共用 SNS 服務。"""
    return request.app.state.sns_notification_service


SNSNotificationDep = Annotated[
    SNSNotificationService,
    Depends(get_sns_notification_service),
]


def get_redis_realtime_service(request: Request) -> RedisRealtimeService:
    """取出 main.py 放在 app.state 的共用 Redis 發布服務。"""
    return request.app.state.redis_realtime_service


RedisRealtimeDep = Annotated[
    RedisRealtimeService,
    Depends(get_redis_realtime_service),
]


def get_scheduler_service(request: Request) -> SchedulerService:
    """取得 main.py 建立的共用排程服務，讓路由不必自己建立 AWS client。"""
    return request.app.state.scheduler_service


SchedulerDep = Annotated[SchedulerService, Depends(get_scheduler_service)]


class StoreInListingResponse(BaseModel):
    """地圖顯示貼文時需要的店家名稱、地址、座標和聯絡資訊。"""

    id: int
    name: str
    category: str | None
    address: str
    lat: float
    lng: float
    phone: str | None
    opening_hours: str | None


class ListingDetailResponse(BaseModel):
    """單筆貼文回傳欄位；photo_url 是短效網址，沒有照片時為 null。"""

    id: int
    store_id: int
    title: str
    food_type: str
    description: str | None
    photo_url: str | None
    quantity_total: int
    remaining: int
    price: int
    original_price: int | None
    pickup_start: datetime
    pickup_end: datetime
    conditions: str | None
    status: str
    version: int
    store: StoreInListingResponse


class ListingSummaryResponse(ListingDetailResponse):
    """附近貼文欄位加上和搜尋中心的距離。"""

    distance_km: float


class ListingsResponse(BaseModel):
    """附近貼文查詢結果清單與筆數。"""

    items: list[ListingSummaryResponse]
    count: int


class MapStoreResponse(BaseModel):
    """一個地圖標記包含店家資訊與符合篩選的有效貼文數。"""

    store: StoreInListingResponse
    listing_count: int


class MapStoresResponse(BaseModel):
    """地圖店家分批結果；有下一批時提供最後一間店的 ID。"""

    items: list[MapStoreResponse]
    next_after_id: int | None


class ListingCreateRequest(BaseModel):
    """店家新增貼文時允許瀏覽器提供的資料；狀態和剩餘庫存由後端決定。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    store_id: int = Field(gt=0)
    title: str = Field(min_length=1)
    food_type: str = Field(min_length=1)
    description: str | None = None
    photo_key: str | None = None
    quantity_total: int = Field(gt=0, strict=True)
    price: int = Field(ge=0, strict=True)
    original_price: int | None = Field(default=None, ge=0, strict=True)
    pickup_start: datetime
    pickup_end: datetime
    conditions: str | None = None

    @field_validator("description", "photo_key", "conditions")
    @classmethod
    def blank_optional_text_becomes_none(cls, value: str | None) -> str | None:
        """把空白選填文字轉成資料庫 NULL，讓資料格式一致。"""
        return value or None

    @field_validator("photo_key")
    @classmethod
    def photo_key_must_use_upload_format(cls, value: str | None) -> str | None:
        """只接受上傳服務產生的 key 格式；不在這裡呼叫 AWS 查物件是否存在。"""
        if value is not None and not is_valid_photo_key(value):
            raise ValueError("photo_key 必須是照片上傳 API 產生的格式")
        return value

    @model_validator(mode="after")
    def pickup_times_must_be_valid(self) -> ListingCreateRequest:
        """確認領取時間都包含時區，且結束時間晚於開始時間。"""
        if self.pickup_start.utcoffset() is None or self.pickup_end.utcoffset() is None:
            raise ValueError("領取時間必須包含時區")
        if self.pickup_end <= self.pickup_start:
            raise ValueError("領取結束時間必須晚於開始時間")
        return self


class ListingCreateResponse(BaseModel):
    """新增貼文後回傳的資料；照片網址可再透過詳情 API 取得。"""

    id: int
    store_id: int
    title: str
    food_type: str
    description: str | None
    photo_key: str | None
    quantity_total: int
    remaining: int
    price: int
    original_price: int | None
    pickup_start: datetime
    pickup_end: datetime
    conditions: str | None
    status: str
    version: int
    created_at: datetime
    notification_status: Literal["sent", "failed"]
    realtime_status: Literal["published", "failed"]
    scheduler_status: Literal["scheduled", "failed"]


class ListingUpdateRequest(BaseModel):
    """允許店家修改的安全欄位；不接受庫存、狀態或領取截止時間。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str | None = None
    food_type: str | None = None
    description: str | None = None
    photo_key: str | None = None
    price: int | None = Field(default=None, ge=0, strict=True)
    original_price: int | None = Field(default=None, ge=0, strict=True)
    conditions: str | None = None

    @field_validator("title", "food_type")
    @classmethod
    def required_text_cannot_be_blank_or_null(cls, value: str | None) -> str:
        """若有修改標題或食物類別，不能把必要欄位清空。"""
        if value is None or not value:
            raise ValueError("此欄位不能為空")
        return value

    @field_validator("price")
    @classmethod
    def price_cannot_be_null(cls, value: int | None) -> int:
        """若有修改售價，不允許用 null 清除必填價格。"""
        if value is None:
            raise ValueError("售價不能為空")
        return value

    @field_validator("description", "photo_key", "conditions")
    @classmethod
    def blank_optional_text_becomes_none(cls, value: str | None) -> str | None:
        """讓選填文字可透過 null 或空白字串清除。"""
        return value or None

    @field_validator("photo_key")
    @classmethod
    def photo_key_must_use_upload_format(cls, value: str | None) -> str | None:
        """只接受照片上傳服務產生的 key 格式，不呼叫 AWS 檢查物件。"""
        if value is not None and not is_valid_photo_key(value):
            raise ValueError("photo_key 必須是照片上傳 API 產生的格式")
        return value


class ListingUpdateResponse(BaseModel):
    """貼文一般欄位修改成功後回傳的貼文資料。"""

    id: int
    store_id: int
    title: str
    food_type: str
    description: str | None
    photo_key: str | None
    quantity_total: int
    remaining: int
    price: int
    original_price: int | None
    pickup_start: datetime
    pickup_end: datetime
    conditions: str | None
    status: str
    version: int
    updated_at: datetime
    realtime_status: Literal["published", "failed"]


class ListingQuantityAdjustmentRequest(BaseModel):
    """店家以正負差額增加或減少貼文份數。"""

    model_config = ConfigDict(extra="forbid")

    delta: int = Field(strict=True)

    @field_validator("delta")
    @classmethod
    def delta_cannot_be_zero(cls, value: int) -> int:
        """零代表沒有調整，不應送進資料庫交易。"""
        if value == 0:
            raise ValueError("delta 不可為 0")
        return value


class ListingQuantityAdjustmentResponse(BaseModel):
    """回傳原子調整後的庫存快照和即時通知狀態。"""

    listing_id: int
    remaining: int
    status: str
    version: int
    realtime_status: Literal["published", "failed"]


class ListingPickupEndExtensionRequest(BaseModel):
    """店家要延後到哪個有時區的日期時間。"""

    model_config = ConfigDict(extra="forbid")

    pickup_end: datetime

    @field_validator("pickup_end")
    @classmethod
    def pickup_end_must_include_timezone(cls, value: datetime) -> datetime:
        """拒絕沒有時區的時間，避免伺服器誤把本地時間當成 UTC。"""
        if value.utcoffset() is None:
            raise ValueError("pickup_end 必須包含時區")
        return value


class ListingPickupEndExtensionResponse(BaseModel):
    """回傳延後後的截止時間，以及排程和即時通知結果。"""

    listing_id: int
    pickup_end: datetime
    remaining: int
    status: str
    version: int
    scheduler_status: Literal["rescheduled", "failed"]
    realtime_status: Literal["published", "failed"]


class ListingWithdrawResponse(BaseModel):
    """提前下架後回傳狀態、排程取消和即時通知結果。"""

    listing_id: int
    remaining: int
    status: Literal["withdrawn"]
    version: int
    scheduler_status: Literal["cancelled", "failed"]
    realtime_status: Literal["published", "failed"]


@router.get("", response_model=ListingsResponse)
async def get_nearby_listings(
    request: Request,
    connection: DbConn,
    latitude: Annotated[float, Query(alias="lat", ge=-90, le=90)],
    longitude: Annotated[float, Query(alias="lng", ge=-180, le=180)],
    radius_km: Annotated[float, Query(gt=0, allow_inf_nan=False)],
    food_type: str | None = None,
) -> ListingsResponse:
    """依地圖中心座標查附近有效貼文；此公開 API 不要求登入。

    lat、lng 和 radius_km 是查詢中心與搜尋範圍；food_type 可省略。
    查詢服務只回傳 active 且尚未到 pickup_end 的貼文，並按距離排序。
    """
    try:
        rows = await search_nearby_listings(
            connection,
            latitude=latitude,
            longitude=longitude,
            radius_km=radius_km,
            food_type=food_type,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        # 查詢途中連線中斷時回 503，避免把暫時性 RDS 故障當成程式錯誤。
        logger.warning("附近貼文查詢時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法查詢貼文，請稍後再試",
        ) from exc

    photo_storage: PhotoStorageService = request.app.state.photo_storage_service
    # 同一批結果的 GET 簽名互相獨立，平行產生以免每張照片逐一等待。
    photo_urls = await asyncio.gather(
        *(
            _create_photo_url(
                photo_storage,
                listing_id=int(row["id"]),
                photo_key=row["photo_key"],
            )
            for row in rows
        )
    )

    # 把 SQL 的扁平欄位整理成前端好使用的「貼文 + 店家」巢狀 JSON。
    items = [
        ListingSummaryResponse(
            **_listing_response_fields(row, photo_url),
            distance_km=round(float(row["distance_km"]), 2),
        )
        for row, photo_url in zip(rows, photo_urls, strict=True)
    ]
    return ListingsResponse(items=items, count=len(items))


@router.get("/map", response_model=MapStoresResponse)
async def get_map_stores(
    connection: DbConn,
    south: Annotated[float, Query(ge=-90, le=90)],
    north: Annotated[float, Query(ge=-90, le=90)],
    west: Annotated[float, Query(ge=-180, le=180)],
    east: Annotated[float, Query(ge=-180, le=180)],
    after_id: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
    food_type: str | None = None,
) -> MapStoresResponse:
    """依目前畫面四邊的經緯度查店家，拖曳與縮放地圖時可重新查詢。"""
    if south > north:
        raise HTTPException(status_code=422, detail="南界不能大於北界")
    try:
        # 多查一筆，用來判斷是否還有下一批。
        rows = await search_map_stores(
            connection,
            south=south,
            north=north,
            west=west,
            east=east,
            after_id=after_id,
            limit=limit + 1,
            food_type=food_type,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("地圖店家查詢時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="目前無法查詢地圖店家") from exc
    has_more = len(rows) > limit
    page = rows[:limit]
    return MapStoresResponse(
        items=[
            MapStoreResponse(
                store=StoreInListingResponse(**row), listing_count=row["listing_count"]
            )
            for row in page
        ],
        next_after_id=int(page[-1]["id"]) if has_more else None,
    )


@router.get("/mine", response_model=list[ListingDetailResponse])
async def list_owned_listings(
    request: Request, user: CurrentUserDep, connection: DbConn
) -> list[ListingDetailResponse]:
    """取得登入者店家的所有貼文，供工作台查看、修改與下架。"""
    try:
        rows = await get_owned_listings(connection, UUID(user.sub))
    except DB_UNAVAILABLE_ERRORS as exc:
        raise HTTPException(status_code=503, detail="目前無法查詢店家貼文") from exc
    storage = request.app.state.photo_storage_service
    urls = await asyncio.gather(
        *(
            _create_photo_url(storage, listing_id=int(row["id"]), photo_key=row["photo_key"])
            for row in rows
        )
    )
    return [
        ListingDetailResponse(**_listing_response_fields(row, url))
        for row, url in zip(rows, urls, strict=True)
    ]


@router.get("/{listing_id}", response_model=ListingDetailResponse)
async def get_listing_details(
    request: Request,
    connection: DbConn,
    listing_id: Annotated[int, Path(gt=0)],
) -> ListingDetailResponse:
    """依 ID 回傳單筆貼文和店家詳情；此公開 API 不要求登入。"""
    try:
        row = await get_listing_by_id(connection, listing_id)
    except DB_UNAVAILABLE_ERRORS as exc:
        # 查詢途中連線中斷時回 503，讓瀏覽器稍後重試。
        logger.warning("單筆貼文查詢時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法查詢貼文，請稍後再試",
        ) from exc

    if row is None:
        # ID 不存在或已因資料關聯刪除時，使用一般資源查無結果的 404。
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="找不到這筆貼文",
        )

    photo_storage: PhotoStorageService = request.app.state.photo_storage_service
    photo_url = await _create_photo_url(
        photo_storage,
        listing_id=listing_id,
        photo_key=row["photo_key"],
    )
    return ListingDetailResponse(**_listing_response_fields(row, photo_url))


@router.post("", response_model=ListingCreateResponse, status_code=status.HTTP_201_CREATED)
async def publish_listing(
    payload: ListingCreateRequest,
    user: CurrentUserDep,
    connection: DbConn,
    sns_service: SNSNotificationDep,
    redis_service: RedisRealtimeDep,
    scheduler_service: SchedulerDep,
) -> ListingCreateResponse:
    """讓店家擁有者建立貼文，寫入 RDS 後分別盡力發布 SNS 和 Redis 事件。

    user 由 Cognito JWT 依賴提供；服務層會在同一個 SQL 中確認店家歸屬並新增貼文。
    Scheduler、SNS 或 Redis 失敗都不會撤銷已建立的貼文，回應會分別標示結果，避免使用者重送。
    """
    try:
        row = await create_listing(
            connection,
            owner_user_id=UUID(user.sub),
            store_id=payload.store_id,
            title=payload.title,
            food_type=payload.food_type,
            description=payload.description,
            photo_key=payload.photo_key,
            quantity_total=payload.quantity_total,
            price=payload.price,
            original_price=payload.original_price,
            pickup_start=payload.pickup_start,
            pickup_end=payload.pickup_end,
            conditions=payload.conditions,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        # 寫入時資料庫連線中斷要回 503，讓呼叫端知道可以稍後重試。
        logger.warning("建立貼文時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法建立貼文，請稍後再試",
        ) from exc

    if row is None:
        # 以相同回應處理店家不存在或不屬於登入者，避免洩漏店家是否存在。
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="找不到可使用的店家",
        )

    # 貼文已成功寫進 RDS 後，才請 Scheduler 在 pickup_end 後叫醒逾時 Lambda。
    # Scheduler 採最佳努力；若未設定或 AWS 暫時失敗，安全網掃描仍可補處理。
    scheduler_status: Literal["scheduled", "failed"] = "scheduled"
    scheduled = await scheduler_service.schedule_listing_expiration_async(
        int(row["id"]), row["pickup_end"]
    )
    if not scheduled:
        scheduler_status = "failed"
        logger.warning("貼文 %s 已建立，但到期排程未建立", row["id"])

    notification_status: Literal["sent", "failed"] = "sent"
    try:
        # 只有資料庫確定新增成功後才寄通知；geohash 由 stores 資料取得，不相信瀏覽器。
        await sns_service.publish_new_listing(
            listing_id=int(row["id"]),
            title=str(row["title"]),
            food_type=str(row["food_type"]),
            geohash5=str(row["store_geohash5"]),
            description=row["description"],
            price=int(row["price"]),
            original_price=(
                int(row["original_price"]) if row["original_price"] is not None else None
            ),
            pickup_start=row["pickup_start"],
            pickup_end=row["pickup_end"],
        )
    except (SNSConfigurationError, SNSUnavailableError) as exc:
        # 貼文已存在，通知失敗只記錄並回報狀態；不回 5xx 讓呼叫端誤以為貼文沒建立。
        notification_status = "failed"
        logger.warning("貼文 %s 已建立，但 SNS 通知未送出：%s", row["id"], type(exc).__name__)

    # RDS 寫入成功後發布即時事件；Redis 故障不會撤銷或誤報 RDS 的結果。
    realtime_status = await _publish_listing_update(redis_service, row)

    # SQL 回傳的店家 geohash 只供 SNS 篩選使用，不把內部欄位送給瀏覽器。
    response_fields = {key: value for key, value in row.items() if key != "store_geohash5"}
    response_fields["notification_status"] = notification_status
    response_fields["realtime_status"] = realtime_status
    response_fields["scheduler_status"] = scheduler_status
    return ListingCreateResponse(**response_fields)


@router.patch("/{listing_id}", response_model=ListingUpdateResponse)
async def edit_listing(
    listing_id: Annotated[int, Path(gt=0)],
    payload: ListingUpdateRequest,
    user: CurrentUserDep,
    connection: DbConn,
    redis_service: RedisRealtimeDep,
) -> ListingUpdateResponse:
    """讓貼文擁有者修改一般內容欄位；不修改庫存、狀態或領取截止時間。

    這些未開放欄位會涉及預約交易或 A 負責的排程；本路由只為允許修改的欄位發布事件。
    """
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        # 空內容沒有任何可修改欄位，避免徒增資料庫版本號。
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="至少提供一個要修改的欄位",
        )

    try:
        row = await update_listing_fields(
            connection,
            owner_user_id=UUID(user.sub),
            listing_id=listing_id,
            changes=changes,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        # 寫入途中資料庫連線中斷時回 503，讓呼叫端稍後重試。
        logger.warning("修改貼文時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法修改貼文，請稍後再試",
        ) from exc

    if row is None:
        # 不透露貼文不存在，還是登入者無權修改。
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="找不到可修改的貼文",
        )

    realtime_status = await _publish_listing_update(redis_service, row)
    response_fields = {key: value for key, value in row.items() if key != "store_geohash5"}
    response_fields["realtime_status"] = realtime_status
    return ListingUpdateResponse(**response_fields)


@router.post(
    "/{listing_id}/quantity-adjustments",
    response_model=ListingQuantityAdjustmentResponse,
)
async def adjust_listing_quantity_api(
    listing_id: Annotated[int, Path(gt=0)],
    payload: ListingQuantityAdjustmentRequest,
    user: CurrentUserDep,
    connection: DbConn,
    redis_service: RedisRealtimeDep,
) -> ListingQuantityAdjustmentResponse:
    """使用 A 的原子交易調整份數，成功後發布最新庫存到 Redis。"""
    try:
        # 使用 Cognito Token 的 sub 當店家擁有者 ID，不接受瀏覽器指定 owner。
        store_owner_id = UUID(user.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
        ) from exc

    try:
        # A 會同時調整 quantity_total 和 remaining，避免與預約交易互相覆蓋。
        change = await adjust_listing_quantity(
            connection,
            listing_id=listing_id,
            store_owner_id=store_owner_id,
            delta=payload.delta,
        )
    except InvalidQuantityError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="份數調整量不能是 0",
        ) from exc
    except ListingUnavailableError as exc:
        # 包括非店家擁有者、已結束貼文，或減量超過尚未預約的份數。
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="目前無法調整份數，請確認貼文狀態和可減少的數量",
        ) from exc
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("調整貼文份數時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法調整份數，請稍後再試",
        ) from exc

    # 只有資料庫交易成功後才通知地圖上的使用者最新庫存。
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
            "貼文 %s 份數已調整，但 Redis 事件未發布：%s",
            change.listing_id,
            type(exc).__name__,
        )

    return ListingQuantityAdjustmentResponse(
        listing_id=change.listing_id,
        remaining=change.remaining,
        status=change.status,
        version=change.version,
        realtime_status=realtime_status,
    )


@router.patch(
    "/{listing_id}/pickup-end",
    response_model=ListingPickupEndExtensionResponse,
)
async def extend_listing_pickup_end_api(
    listing_id: Annotated[int, Path(gt=0)],
    payload: ListingPickupEndExtensionRequest,
    user: CurrentUserDep,
    connection: DbConn,
    scheduler_service: SchedulerDep,
    redis_service: RedisRealtimeDep,
) -> ListingPickupEndExtensionResponse:
    """延後貼文領取截止時間，並同步更新到期排程和 Redis 狀態。"""
    try:
        # 店家擁有者身分只從已驗證 Token 取得，不採用瀏覽器傳入的 ID。
        owner_user_id = UUID(user.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
        ) from exc

    try:
        # SQL 只接受更晚時間；相同時間可安全重試排程同步，不會重複增加 version。
        row = await extend_listing_pickup_end(
            connection,
            owner_user_id=owner_user_id,
            listing_id=listing_id,
            new_pickup_end=payload.pickup_end,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("延後貼文截止時間時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法修改領取截止時間，請稍後再試",
        ) from exc

    if row is None:
        # 不透露貼文是否存在；也拒絕非本人、已結束或沒有真正延後的請求。
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="無法延後截止時間，請確認貼文屬於本人且尚未結束，並提供不早於目前截止時間的時間",
        )

    # 先更新資料庫成功，再讓 Scheduler 按新時間執行到期 Lambda。
    scheduled = await scheduler_service.reschedule_listing_expiration_async(
        listing_id, row["pickup_end"]
    )
    scheduler_status: Literal["rescheduled", "failed"] = "rescheduled" if scheduled else "failed"
    if not scheduled:
        logger.warning("貼文 %s 已延後，但到期排程沒有更新", listing_id)

    # 將資料庫最新狀態發布給正在訂閱該區域的使用者。
    realtime_status = await _publish_listing_update(redis_service, row)
    return ListingPickupEndExtensionResponse(
        listing_id=int(row["id"]),
        pickup_end=row["pickup_end"],
        remaining=int(row["remaining"]),
        status=str(row["status"]),
        version=int(row["version"]),
        scheduler_status=scheduler_status,
        realtime_status=realtime_status,
    )


@router.post(
    "/{listing_id}/withdraw",
    response_model=ListingWithdrawResponse,
)
async def withdraw_listing_api(
    listing_id: Annotated[int, Path(gt=0)],
    user: CurrentUserDep,
    connection: DbConn,
    scheduler_service: SchedulerDep,
    redis_service: RedisRealtimeDep,
) -> ListingWithdrawResponse:
    """提前下架本人店家的貼文，取消到期排程並通知地圖訂閱者。"""
    try:
        # 店家擁有者身分一律從已驗證 Token 取得，不接受瀏覽器自稱 owner。
        owner_user_id = UUID(user.sub)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
        ) from exc

    try:
        # 資料庫只改貼文狀態，不取消任何使用者已成立的 reservations。
        row = await withdraw_listing(
            connection,
            owner_user_id=owner_user_id,
            listing_id=listing_id,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("提前下架貼文時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法下架貼文，請稍後再試",
        ) from exc

    if row is None:
        # 不透露貼文是否存在；已到期貼文也不能被改成 withdrawn。
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="找不到可下架的貼文，或目前登入者不是店家擁有者",
        )

    # 貼文狀態已存入資料庫，現在取消不再需要的自動到期排程。
    cancelled = await scheduler_service.cancel_listing_expiration_async(listing_id)
    scheduler_status: Literal["cancelled", "failed"] = "cancelled" if cancelled else "failed"
    if not cancelled:
        logger.warning("貼文 %s 已下架，但到期排程未能取消", listing_id)

    # 下架狀態和目前 remaining 發布到 Redis；既有預約仍可繼續取貨。
    realtime_status = await _publish_listing_update(redis_service, row)
    return ListingWithdrawResponse(
        listing_id=int(row["id"]),
        remaining=int(row["remaining"]),
        status="withdrawn",
        version=int(row["version"]),
        scheduler_status=scheduler_status,
        realtime_status=realtime_status,
    )


async def _publish_listing_update(
    redis_service: RedisRealtimeService,
    row: dict[str, Any],
) -> Literal["published", "failed"]:
    """將已寫入 RDS 的貼文狀態交給 Redis；服務故障只影響即時通知狀態。"""
    try:
        await redis_service.publish_listing_update(
            listing_id=int(row["id"]),
            geohash5=str(row["store_geohash5"]),
            remaining=int(row["remaining"]),
            status=str(row["status"]),
            version=int(row["version"]),
        )
    except RedisUnavailableError as exc:
        logger.warning("貼文 %s 已寫入 RDS，但即時事件未發布：%s", row["id"], type(exc).__name__)
        return "failed"
    return "published"


async def _create_photo_url(
    photo_storage: PhotoStorageService,
    *,
    listing_id: int,
    photo_key: object,
) -> str | None:
    """為有效 photo_key 簽發讀取網址；無照片或路徑格式錯誤時回傳 null。"""
    if not photo_key:
        return None
    try:
        return await photo_storage.create_read_url(str(photo_key))
    except InvalidPhotoKeyError:
        # 舊資料若不是本服務產生的 key 格式，不讓單張壞圖片使整份清單失敗。
        logger.warning("貼文 %s 的照片路徑格式不正確，略過照片網址", listing_id)
        return None
    except PhotoStorageUnavailableError as exc:
        # S3 簽名服務暫時不可用時回 503，不回傳未簽名的私有 Bucket 路徑。
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法建立照片讀取連結，請稍後再試",
        ) from exc


def _listing_response_fields(row: dict[str, Any], photo_url: str | None) -> dict[str, Any]:
    """將共用的 SQL 欄位整理成貼文詳情與附近清單都可使用的回應資料。"""
    return {
        "id": int(row["id"]),
        "store_id": int(row["store_id"]),
        "title": str(row["title"]),
        "food_type": str(row["food_type"]),
        "description": row["description"],
        "photo_url": photo_url,
        "quantity_total": int(row["quantity_total"]),
        "remaining": int(row["remaining"]),
        "price": int(row["price"]),
        "original_price": row["original_price"],
        "pickup_start": row["pickup_start"],
        "pickup_end": row["pickup_end"],
        "conditions": row["conditions"],
        "status": str(row["status"]),
        "version": int(row["version"]),
        "store": {
            "id": int(row["store_id"]),
            "name": str(row["store_name"]),
            "category": row["store_category"],
            "address": str(row["store_address"]),
            "lat": float(row["store_lat"]),
            "lng": float(row["store_lng"]),
            "phone": row["store_phone"],
            "opening_hours": row["store_opening_hours"],
        },
    }
