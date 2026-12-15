"""建立 S3 照片上傳表單與讀取連結；不讓圖片本體經過 FastAPI。"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from uuid import uuid4

import boto3
from botocore.exceptions import BotoCoreError

from app.config import Settings

logger = logging.getLogger(__name__)

# 1 MiB 定義為 1,048,576 bytes；5 MiB 是使用者確認的單張照片大小上限。
MAX_PHOTO_SIZE_BYTES = 5 * 1024 * 1024
UPLOAD_POST_EXPIRES_SECONDS = 5 * 60
READ_URL_EXPIRES_SECONDS = 60 * 60

# MIME 類型採白名單，副檔名由後端決定，不採用瀏覽器傳來的檔名。
PHOTO_TYPES: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}

# 讀取連結只簽發本服務建立的 photos/{UUID}.{副檔名} 物件。
_PHOTO_KEY_PATTERN = re.compile(
    r"^photos/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\.(jpg|png|webp)$"
)


def is_valid_photo_key(photo_key: str) -> bool:
    """只檢查 photo_key 是否符合本服務產生的格式，不會連線或查詢 S3。"""
    return _PHOTO_KEY_PATTERN.fullmatch(photo_key) is not None


class PhotoStorageError(Exception):
    """所有 S3 照片連結錯誤的共同父類別。"""


class PhotoStorageConfigurationError(PhotoStorageError):
    """後端沒有設定照片 Bucket，無法建立 S3 連結。"""


class PhotoStorageUnavailableError(PhotoStorageError):
    """後端建立 S3 簽名連結時發生 AWS SDK 錯誤。"""


class UnsupportedPhotoTypeError(PhotoStorageError):
    """上傳照片的 MIME 類型不在 JPEG、PNG、WebP 白名單中。"""


class PhotoTooLargeError(PhotoStorageError):
    """照片大小超過 5 MiB 上限，或傳入了不合理的大小。"""


class InvalidPhotoKeyError(PhotoStorageError):
    """讀取連結的物件路徑不是本服務產生的照片 key 格式。"""


class PhotoStorageService:
    """用 boto3 產生 S3 預簽 POST 表單與 GET 讀取網址。"""

    def __init__(self, settings: Settings, s3_client: Any | None = None) -> None:
        """保存設定；測試時可注入假 S3 client，避免呼叫 AWS。"""
        self._settings = settings
        self._s3_client = s3_client

    def _get_s3_client(self) -> Any:
        """第一次需要簽 URL 時才建立 boto3 client，讓測試可安全匯入 app。"""
        if self._s3_client is None:
            # boto3 會依標準憑證鏈尋找憑證；EC2 上應使用 Instance Profile。
            self._s3_client = boto3.client("s3", region_name=self._settings.aws_region)
        return self._s3_client

    def _get_bucket_name(self) -> str:
        """確認照片 Bucket 已設定；沒有設定時回報明確的後端設定錯誤。"""
        if not self._settings.photo_bucket:
            raise PhotoStorageConfigurationError("尚未設定 PHOTO_BUCKET")
        return self._settings.photo_bucket

    async def create_upload_form(self, content_type: str, file_size: int) -> dict[str, Any]:
        """產生 5 分鐘有效的表單式上傳授權，並由 S3 強制檢查大小與格式。

        接收瀏覽器回報的 MIME 類型和 byte 數；先在 API 檢查，再把相同限制
        寫入 S3 POST policy。成功時回傳 S3 的 url、fields 和 photo_key。
        """
        extension = PHOTO_TYPES.get(content_type)
        if extension is None:
            raise UnsupportedPhotoTypeError("只接受 JPEG、PNG 或 WebP 照片")
        if not isinstance(file_size, int) or file_size < 1 or file_size > MAX_PHOTO_SIZE_BYTES:
            raise PhotoTooLargeError("照片大小必須大於 0，且不可超過 5 MiB")

        bucket = self._get_bucket_name()
        photo_key = f"photos/{uuid4()}.{extension}"
        s3_client = self._get_s3_client()

        try:
            # POST policy 會由 S3 檢查實際上傳內容大小，而非只相信瀏覽器回報值。
            form = await asyncio.to_thread(
                s3_client.generate_presigned_post,
                Bucket=bucket,
                Key=photo_key,
                Fields={"Content-Type": content_type},
                Conditions=[
                    {"Content-Type": content_type},
                    ["content-length-range", 1, MAX_PHOTO_SIZE_BYTES],
                ],
                ExpiresIn=UPLOAD_POST_EXPIRES_SECONDS,
            )
        except BotoCoreError as exc:
            # 不記錄或回傳完整簽名資料，避免把臨時上傳授權寫進 Log。
            logger.warning("建立 S3 上傳表單失敗：%s", type(exc).__name__)
            raise PhotoStorageUnavailableError("目前無法建立照片上傳連結") from exc

        return {
            "upload_url": form["url"],
            "fields": form["fields"],
            "photo_key": photo_key,
            "content_type": content_type,
            "max_file_size_bytes": MAX_PHOTO_SIZE_BYTES,
            "expires_in": UPLOAD_POST_EXPIRES_SECONDS,
        }

    async def create_read_url(self, photo_key: str) -> str:
        """產生 1 小時有效的 GET 連結，供之後貼文查詢 API 顯示照片。"""
        if not is_valid_photo_key(photo_key):
            raise InvalidPhotoKeyError("照片路徑格式不正確")

        bucket = self._get_bucket_name()
        s3_client = self._get_s3_client()
        try:
            # 讀取 URL 由後端簽發；Bucket 保持私有，不建立公開圖片網址。
            return await asyncio.to_thread(
                s3_client.generate_presigned_url,
                "get_object",
                Params={"Bucket": bucket, "Key": photo_key},
                ExpiresIn=READ_URL_EXPIRES_SECONDS,
            )
        except BotoCoreError as exc:
            logger.warning("建立 S3 讀取網址失敗：%s", type(exc).__name__)
            raise PhotoStorageUnavailableError("目前無法建立照片讀取連結") from exc
