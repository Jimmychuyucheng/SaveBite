"""提供登入者建立或更新 SNS 區域 Email 通知偏好的 API。"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db import DB_UNAVAILABLE_ERRORS, DbConn
from app.dependencies.auth import CurrentUserDep
from app.services.sns import SNSConfigurationError, SNSNotificationService, SNSUnavailableError
from app.services.stores import calculate_geohash5_cells
from app.services.subscriptions import (
    get_subscription_arn,
    get_subscription_preferences,
    save_subscription_arn,
    save_subscription_preferences,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])


class SubscriptionRequest(BaseModel):
    """瀏覽器送來的通知中心座標、半徑和可選食物類型。"""

    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    radius_km: Decimal = Field(gt=0, le=5, decimal_places=1)
    food_types: list[str] | None = Field(default=None, max_length=150)

    @field_validator("food_types")
    @classmethod
    def food_types_must_be_nonblank_and_unique(
        cls,
        values: list[str] | None,
    ) -> list[str] | None:
        """NULL 代表所有食物類別；若有指定清單，就整理空白並去除重複值。"""
        if values is None:
            return None
        normalized = [value.strip() for value in values]
        if not normalized or any(not value for value in normalized):
            raise ValueError("食物類型清單不可為空或包含空白項目")
        return sorted(set(normalized))


class SubscriptionResponse(BaseModel):
    """回報偏好已保存，以及使用者是否還要確認 SNS 寄來的 Email。"""

    message: str
    confirmation_required: bool
    geohash5_cells: list[str]


@router.get("")
async def read_notification_preferences(
    user: CurrentUserDep, connection: DbConn
) -> SubscriptionRequest | None:
    """讀取自己的通知設定供畫面回填，不提供 SNS 內部編號。"""
    try:
        row = await get_subscription_preferences(connection, UUID(user.sub))
    except DB_UNAVAILABLE_ERRORS as exc:
        raise HTTPException(status_code=503, detail="目前無法查詢通知偏好") from exc
    return SubscriptionRequest(**row) if row else None


def get_sns_notification_service(request: Request) -> SNSNotificationService:
    """取出 main.py 放在 app.state 的共用 SNS 服務。"""
    return request.app.state.sns_notification_service


SNSNotificationDep = Annotated[
    SNSNotificationService,
    Depends(get_sns_notification_service),
]


@router.get("/status")
async def notification_confirmation_status(
    user: CurrentUserDep, connection: DbConn, sns_service: SNSNotificationDep
) -> dict[str, bool | None]:
    """供畫面重新檢查確認信狀態，不建立訂閱或修改偏好。"""
    if not user.email:
        raise HTTPException(status_code=401, detail="登入資料缺少 Email，請重新登入")
    try:
        arn = await get_subscription_arn(connection, UUID(user.sub))
        pending = await sns_service.confirmation_status(user.email, arn)
    except (SNSConfigurationError, SNSUnavailableError) as exc:
        raise HTTPException(status_code=503, detail="目前無法查詢 Email 訂閱狀態") from exc
    except DB_UNAVAILABLE_ERRORS as exc:
        raise HTTPException(status_code=503, detail="目前無法查詢 Email 訂閱狀態") from exc
    return {"confirmation_required": pending}


@router.post("", response_model=SubscriptionResponse)
async def save_notification_preferences(
    payload: SubscriptionRequest,
    user: CurrentUserDep,
    connection: DbConn,
    sns_service: SNSNotificationDep,
) -> SubscriptionResponse:
    """把登入者偏好存入 RDS，再建立或更新該 Email 的 SNS filter policy。"""
    if not user.email:
        # Email 來自已驗證的 Cognito ID Token，不接受瀏覽器自行替使用者指定收件者。
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料缺少 Email，請重新登入",
        )

    # geohash5 範圍由後端計算，瀏覽器不能自行擴大 Email 通知區域。
    geohash_cells = calculate_geohash5_cells(
        payload.lat,
        payload.lng,
        float(payload.radius_km),
    )
    filter_policy: dict[str, list[str]] = {"geohash5": geohash_cells}
    if payload.food_types is not None:
        filter_policy["food_type"] = payload.food_types

    # SNS filter policy 的組合數不能超過 150；地理格數乘上類別數要符合限制。
    combination_count = len(geohash_cells) * (len(payload.food_types) if payload.food_types else 1)
    if combination_count > 150:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="通知區域與食物類型組合太多，請縮小範圍或減少類型",
        )

    user_id = UUID(user.sub)
    try:
        # 先保存最新偏好；SNS 暫時故障時，使用者資料不會因此遺失。
        previous_arn = await get_subscription_arn(connection, user_id)
        await save_subscription_preferences(
            connection,
            user_id=user_id,
            latitude=payload.lat,
            longitude=payload.lng,
            radius_km=payload.radius_km,
            food_types=payload.food_types,
            geohash5_cells=geohash_cells,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("讀取或保存 SNS 偏好時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法保存通知偏好，請稍後再試",
        ) from exc

    try:
        subscription_arn, confirmation_required = await sns_service.apply_email_subscription(
            email=user.email,
            previous_subscription_arn=previous_arn,
            filter_policy=filter_policy,
        )
    except (SNSConfigurationError, SNSUnavailableError) as exc:
        # 偏好已存入 RDS；SNS 待恢復後，使用者重送相同請求即可再次同步。
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="通知偏好已保存，但目前無法同步 Email 訂閱，請稍後重試",
        ) from exc

    try:
        # SNS 回傳 ARN 或 pending confirmation 狀態後，再寫回同一筆使用者資料。
        await save_subscription_arn(
            connection,
            user_id=user_id,
            subscription_arn=subscription_arn,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        logger.warning("保存 SNS Subscription ARN 時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="SNS 訂閱已送出，但目前無法保存訂閱狀態，請稍後重試",
        ) from exc

    message = (
        "通知偏好已保存，請到 Email 點選 SNS 確認信完成訂閱"
        if confirmation_required
        else "通知偏好已保存並更新"
    )
    return SubscriptionResponse(
        message=message,
        confirmation_required=confirmation_required,
        geohash5_cells=geohash_cells,
    )
