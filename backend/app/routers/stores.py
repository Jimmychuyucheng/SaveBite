"""提供登入後建立店家的 API 路由。"""

from __future__ import annotations

import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db import DB_UNAVAILABLE_ERRORS, DbConn
from app.dependencies.auth import CurrentUserDep
from app.services.stores import create_store, get_owned_stores

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/stores", tags=["stores"])


class StoreCreateRequest(BaseModel):
    """瀏覽器建立店家時提供的基本資料；擁有者和 geohash 不由瀏覽器指定。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1)
    category: str | None = None
    address: str = Field(min_length=1)
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    phone: str | None = None
    opening_hours: str | None = None

    @field_validator("category", "phone", "opening_hours")
    @classmethod
    def blank_optional_text_becomes_none(cls, value: str | None) -> str | None:
        """將空白選填欄位整理成資料庫的 NULL，而不是空字串。"""
        return value or None


class StoreCreateResponse(BaseModel):
    """建立店家成功後回給瀏覽器的資料。"""

    id: int
    owner_user_id: UUID
    source: str
    name: str
    category: str | None
    address: str
    lat: float
    lng: float
    geohash5: str
    phone: str | None
    opening_hours: str | None
    created_at: datetime


@router.get("", response_model=list[StoreCreateResponse])
async def list_owned_stores(user: CurrentUserDep, connection: DbConn) -> list[StoreCreateResponse]:
    """讓工作台取得登入者自己的店家，擁有者由驗證後的 Token 決定。"""
    try:
        rows = await get_owned_stores(connection, UUID(user.sub))
    except DB_UNAVAILABLE_ERRORS as exc:
        raise HTTPException(status_code=503, detail="目前無法查詢店家") from exc
    return [StoreCreateResponse(**row) for row in rows]


@router.post("", response_model=StoreCreateResponse, status_code=status.HTTP_201_CREATED)
async def register_store(
    payload: StoreCreateRequest,
    user: CurrentUserDep,
    connection: DbConn,
) -> StoreCreateResponse:
    """驗證登入者後建立店家；擁有者 ID 一律取自已驗證 Token 的 sub。"""
    try:
        # JWT 驗證依賴已確認 sub，並確保使用者 ID 符合資料庫 UUID 格式。
        owner_user_id = UUID(user.sub)
        row = await create_store(
            connection,
            owner_user_id=owner_user_id,
            name=payload.name,
            category=payload.category,
            address=payload.address,
            latitude=payload.lat,
            longitude=payload.lng,
            phone=payload.phone,
            opening_hours=payload.opening_hours,
        )
    except DB_UNAVAILABLE_ERRORS as exc:
        # 寫入期間資料庫連線中斷時回 503，讓瀏覽器知道可稍後重試。
        logger.warning("建立店家時資料庫不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法建立店家，請稍後再試",
        ) from exc

    return StoreCreateResponse(**row)
