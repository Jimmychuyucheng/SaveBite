"""定義照片上傳授權 API；瀏覽器取得表單後直接把照片送到 S3。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.dependencies.auth import CurrentUserDep
from app.services.s3 import (
    PhotoStorageConfigurationError,
    PhotoStorageService,
    PhotoStorageUnavailableError,
    PhotoTooLargeError,
    UnsupportedPhotoTypeError,
)

# 所有照片上傳授權網址都放在 /uploads 底下。
router = APIRouter(prefix="/uploads", tags=["uploads"])


class UploadPresignRequest(BaseModel):
    """瀏覽器申請上傳授權時提供的 MIME 類型和檔案大小（bytes）。"""

    content_type: str = Field(min_length=1, max_length=100)
    file_size: int = Field(gt=0, strict=True)


class UploadPresignResponse(BaseModel):
    """回傳瀏覽器直接上傳 S3 所需的 URL、表單欄位和物件 key。"""

    upload_url: str
    fields: dict[str, str]
    photo_key: str
    content_type: str
    max_file_size_bytes: int
    expires_in: int


def get_photo_storage_service(request: Request) -> PhotoStorageService:
    """取出 main.py 放在 app.state 的共用 S3 照片服務。"""
    return request.app.state.photo_storage_service


PhotoStorageDep = Annotated[PhotoStorageService, Depends(get_photo_storage_service)]


@router.post("/presign", response_model=UploadPresignResponse)
async def create_upload_presign(
    payload: UploadPresignRequest,
    _user: CurrentUserDep,
    photo_storage: PhotoStorageDep,
) -> UploadPresignResponse:
    """驗證登入者和圖片規格後，回傳 S3 表單式上傳授權。

    CurrentUserDep 會先驗證 Cognito ID Token；只有通過驗證的使用者，
    才能取得上傳授權。照片內容不會傳入這個 API。
    """
    try:
        result = await photo_storage.create_upload_form(
            content_type=payload.content_type,
            file_size=payload.file_size,
        )
    except UnsupportedPhotoTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="只接受 JPEG、PNG 或 WebP 照片",
        ) from exc
    except PhotoTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="照片大小必須大於 0，且不可超過 5 MiB",
        ) from exc
    except PhotoStorageConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="照片儲存服務尚未完成設定",
        ) from exc
    except PhotoStorageUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法建立照片上傳連結，請稍後再試",
        ) from exc

    return UploadPresignResponse(**result)
