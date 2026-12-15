"""測試 Cognito 使用者同步；使用假連線池，不需要真實 PostgreSQL。"""

from typing import Any
from uuid import UUID

import asyncpg
import pytest

from app.config import Settings
from app.services.cognito_jwt import AuthenticatedUser
from app.services.users import (
    CognitoUserSyncInvalidError,
    CognitoUserSyncService,
    CognitoUserSyncUnavailableError,
)

_USER_ID = "123e4567-e89b-12d3-a456-426614174000"


class FakeConnection:
    """保存 SQL 呼叫內容，讓測試不用真的寫入資料庫。"""

    def __init__(self) -> None:
        """準備空紀錄，後續供測試檢查 SQL 及參數。"""
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> str:
        """模擬 asyncpg 的 execute，記下收到的 SQL 和參數。"""
        self.executed.append((query, args))
        return "INSERT 0 1"


class FakePool:
    """模擬 asyncpg 連線池，可選擇在借出連線時故意失敗。"""

    def __init__(self, error: Exception | None = None) -> None:
        """保存要回傳的假連線和可選的連線錯誤。"""
        self.connection = FakeConnection()
        self.error = error
        self.acquire_count = 0
        self.release_count = 0

    async def acquire(self, **options: float) -> FakeConnection:
        """模擬借出連線；若指定錯誤則模擬資料庫暫時無法連線。"""
        self.acquire_count += 1
        if self.error:
            raise self.error
        return self.connection

    async def release(self, connection: FakeConnection) -> None:
        """模擬歸還連線，並留下計數供測試確認。"""
        self.release_count += 1


@pytest.fixture
def settings() -> Settings:
    """提供不連外的測試資料庫網址與短連線逾時。"""
    return Settings(
        database_url="postgresql://test:test@127.0.0.1:5432/test",
        db_connect_timeout_seconds=1,
    )


def make_user(
    *,
    sub: str = _USER_ID,
    email: str | None = "student@example.com",
    name: str | None = "測試使用者",
) -> AuthenticatedUser:
    """建立 JWT 驗證成功後會交付的使用者資料，可指定錯誤欄位測試防護。"""
    return AuthenticatedUser(sub=sub, email=email, name=name)


@pytest.mark.asyncio
async def test_sync_upserts_once_and_caches_user(settings: Settings) -> None:
    """確認首次呼叫寫入 users，重複請求會使用記憶體快取略過 SQL。"""
    pool = FakePool()
    service = CognitoUserSyncService()
    user = make_user()

    await service.sync_user(pool=pool, settings=settings, user=user)
    await service.sync_user(pool=pool, settings=settings, user=user)

    assert pool.acquire_count == 1
    assert pool.release_count == 1
    assert len(pool.connection.executed) == 1
    query, args = pool.connection.executed[0]
    assert "ON CONFLICT (id) DO UPDATE" in query
    assert args == (UUID(_USER_ID), "測試使用者", "student@example.com")


@pytest.mark.parametrize(
    "user",
    [
        make_user(sub="not-a-uuid"),
        make_user(email=None),
        make_user(name=None),
    ],
)
@pytest.mark.asyncio
async def test_invalid_identity_is_rejected_without_database_access(
    settings: Settings,
    user: AuthenticatedUser,
) -> None:
    """確認 sub 或資料庫必填欄位缺少時會拒絕，且不借資料庫連線。"""
    pool = FakePool()
    service = CognitoUserSyncService()

    with pytest.raises(CognitoUserSyncInvalidError):
        await service.sync_user(pool=pool, settings=settings, user=user)

    assert pool.acquire_count == 0


@pytest.mark.asyncio
async def test_database_connection_failure_is_reported_as_unavailable(
    settings: Settings,
) -> None:
    """確認 RDS 連線失敗被轉成可讓 API 回 503 的同步錯誤。"""
    pool = FakePool(error=asyncpg.CannotConnectNowError("database starting"))
    service = CognitoUserSyncService()

    with pytest.raises(CognitoUserSyncUnavailableError):
        await service.sync_user(pool=pool, settings=settings, user=make_user())

    assert pool.connection.executed == []
    assert pool.release_count == 0
