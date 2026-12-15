"""測試 S3 照片授權；使用假 boto3 client，不連線 AWS。"""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.dependencies.auth import get_current_user
from app.routers.uploads import router
from app.services.cognito_jwt import AuthenticatedUser
from app.services.s3 import (
    MAX_PHOTO_SIZE_BYTES,
    InvalidPhotoKeyError,
    PhotoStorageConfigurationError,
    PhotoStorageService,
    PhotoTooLargeError,
    UnsupportedPhotoTypeError,
)

_BUCKET = "savebite-photos-test"
_USER_ID = "123e4567-e89b-12d3-a456-426614174000"


class FakeS3Client:
    """記下 presign 呼叫參數並回傳假結果，避免任何 AWS 網路請求。"""

    def __init__(self) -> None:
        """建立呼叫紀錄清單，供測試驗證 S3 收到的限制條件。"""
        self.post_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []

    def generate_presigned_post(self, **kwargs: Any) -> dict[str, Any]:
        """模擬 boto3 產生 POST 表單網址並保留完整 policy 參數。"""
        self.post_calls.append(kwargs)
        return {
            "url": "https://s3.example.test/upload",
            "fields": {"key": kwargs["Key"], **kwargs["Fields"], "policy": "fake-policy"},
        }

    def generate_presigned_url(self, client_method: str, **kwargs: Any) -> str:
        """模擬 boto3 產生 GET 簽名連結並保留方法、物件路徑和有效時間。"""
        self.get_calls.append({"client_method": client_method, **kwargs})
        return "https://s3.example.test/read?signature=fake"


def make_settings(*, bucket: str | None = _BUCKET) -> Settings:
    """建立測試設定；不讀本機 .env，也不包含任何真實 AWS 憑證。"""
    return Settings(
        database_url="postgresql://test:test@127.0.0.1:5432/test",
        aws_region="us-east-1",
        photo_bucket=bucket,
    )


def make_client(photo_service: PhotoStorageService) -> TestClient:
    """建立僅掛載 uploads router 的測試 app，並略過真實登入與 RDS。"""
    app = FastAPI()
    app.state.photo_storage_service = photo_service
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        sub=_USER_ID,
        email="student@example.com",
        name="測試使用者",
    )
    app.include_router(router)
    return TestClient(app)


@pytest.mark.asyncio
async def test_upload_policy_limits_size_type_and_key() -> None:
    """確認上傳 policy 對照片大小、MIME 類型和伺服器產生的 key 都有限制。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)

    result = await service.create_upload_form("image/jpeg", MAX_PHOTO_SIZE_BYTES)

    call = fake_s3.post_calls[0]
    assert result["upload_url"] == "https://s3.example.test/upload"
    assert result["expires_in"] == 300
    assert result["max_file_size_bytes"] == MAX_PHOTO_SIZE_BYTES
    assert result["photo_key"].startswith("photos/")
    assert result["photo_key"].endswith(".jpg")
    assert UUID(result["photo_key"].removeprefix("photos/").removesuffix(".jpg"))
    assert call["Conditions"] == [
        {"Content-Type": "image/jpeg"},
        ["content-length-range", 1, MAX_PHOTO_SIZE_BYTES],
    ]
    assert call["Fields"]["Content-Type"] == "image/jpeg"
    assert call["ExpiresIn"] == 300


@pytest.mark.parametrize("content_type", ["image/gif", "image/svg+xml", "text/plain"])
@pytest.mark.asyncio
async def test_upload_rejects_unsupported_content_type(content_type: str) -> None:
    """確認白名單外的檔案類型不會取得任何上傳授權。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)

    with pytest.raises(UnsupportedPhotoTypeError):
        await service.create_upload_form(content_type, file_size=100)

    assert fake_s3.post_calls == []


@pytest.mark.parametrize("file_size", [0, MAX_PHOTO_SIZE_BYTES + 1])
@pytest.mark.asyncio
async def test_upload_rejects_invalid_size(file_size: int) -> None:
    """確認空檔案和超過 5 MiB 的檔案不會取得上傳授權。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)

    with pytest.raises(PhotoTooLargeError):
        await service.create_upload_form("image/png", file_size)

    assert fake_s3.post_calls == []


@pytest.mark.asyncio
async def test_missing_bucket_is_reported_before_signing() -> None:
    """確認沒有 PHOTO_BUCKET 時直接回設定錯誤，避免產生錯誤 AWS 呼叫。"""
    service = PhotoStorageService(make_settings(bucket=None), s3_client=FakeS3Client())

    with pytest.raises(PhotoStorageConfigurationError):
        await service.create_upload_form("image/webp", file_size=100)


@pytest.mark.asyncio
async def test_read_url_only_signs_generated_photo_keys() -> None:
    """確認照片 key 格式正確時產生 GET 網址，並使用一小時期限。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)
    photo_key = "photos/123e4567-e89b-12d3-a456-426614174000.webp"

    result = await service.create_read_url(photo_key)

    assert result == "https://s3.example.test/read?signature=fake"
    assert fake_s3.get_calls == [
        {
            "client_method": "get_object",
            "Params": {"Bucket": _BUCKET, "Key": photo_key},
            "ExpiresIn": 3600,
        }
    ]


@pytest.mark.asyncio
async def test_read_url_rejects_key_outside_photo_namespace() -> None:
    """確認無法用任意路徑要求後端代簽，避免讀取其他 S3 物件。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)

    with pytest.raises(InvalidPhotoKeyError):
        await service.create_read_url("private/secrets.txt")

    assert fake_s3.get_calls == []


def test_upload_route_returns_form_fields_for_authenticated_request() -> None:
    """確認受保護的上傳 API 回傳瀏覽器直接送到 S3 所需的表單資料。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)

    with make_client(service) as client:
        response = client.post(
            "/uploads/presign",
            json={"content_type": "image/webp", "file_size": 2048},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["upload_url"] == "https://s3.example.test/upload"
    assert body["content_type"] == "image/webp"
    assert body["max_file_size_bytes"] == MAX_PHOTO_SIZE_BYTES
    assert body["fields"]["Content-Type"] == "image/webp"


def test_upload_route_rejects_large_file() -> None:
    """確認上傳 API 在產生授權前拒絕超過上限的檔案。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)

    with make_client(service) as client:
        response = client.post(
            "/uploads/presign",
            json={"content_type": "image/jpeg", "file_size": MAX_PHOTO_SIZE_BYTES + 1},
        )

    assert response.status_code == 413
    assert fake_s3.post_calls == []


def test_upload_route_rejects_unsupported_type() -> None:
    """確認上傳 API 對未允許的 MIME 類型回覆 415。"""
    fake_s3 = FakeS3Client()
    service = PhotoStorageService(make_settings(), s3_client=fake_s3)

    with make_client(service) as client:
        response = client.post(
            "/uploads/presign",
            json={"content_type": "image/gif", "file_size": 2048},
        )

    assert response.status_code == 415
    assert fake_s3.post_calls == []
