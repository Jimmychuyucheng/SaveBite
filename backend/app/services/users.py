"""把已驗證的 Cognito 使用者同步到 PostgreSQL 的 users 資料表。"""

from __future__ import annotations

from uuid import UUID

import asyncpg

from app.config import Settings
from app.db import DB_UNAVAILABLE_ERRORS
from app.services.cognito_jwt import AuthenticatedUser


class CognitoUserSyncError(Exception):
    """所有 Cognito 使用者同步錯誤的共同父類別。"""


class CognitoUserSyncInvalidError(CognitoUserSyncError):
    """Token 身分缺少資料庫必填欄位，或 sub 不是合法 UUID。"""


class CognitoUserSyncUnavailableError(CognitoUserSyncError):
    """資料庫目前無法連線或執行查詢。"""


class CognitoUserSyncService:
    """驗證後寫入／更新 users，並快取這個程序已同步過的使用者。"""

    def __init__(self) -> None:
        """建立空的程序內快取；服務重啟後會重新從資料庫確認使用者。"""
        self._synced_user_ids: set[UUID] = set()

    async def sync_user(
        self,
        *,
        pool: asyncpg.Pool,
        settings: Settings,
        user: AuthenticatedUser,
    ) -> None:
        """以 Cognito sub 為主鍵 upsert 使用者，成功後記住此 sub。

        參數 pool 是 app 啟動時建立的 PostgreSQL 連線池；settings 提供連線逾時；
        user 是 JWT 驗證器已確認簽章和用途後產生的身分資料。函式沒有回傳值。
        """
        try:
            # Schema 的 users.id 型別是 UUID；先轉型，避免把不合法字串送到 SQL。
            user_id = UUID(user.sub)
        except (ValueError, AttributeError) as exc:
            raise CognitoUserSyncInvalidError("Cognito sub 不是有效 UUID") from exc

        # Schema 將 email 和 display_name 設為 NOT NULL，因此缺少時不可寫入。
        if not user.email or not user.name:
            raise CognitoUserSyncInvalidError("Token 缺少 email 或 name")

        # 本程序已成功寫過的使用者不必每個 API 請求都再更新一次資料庫。
        if user_id in self._synced_user_ids:
            return

        try:
            # 只在需要同步時借用連線；JWT 錯誤的請求不會碰到資料庫。
            connection = await pool.acquire(timeout=settings.db_connect_timeout_seconds)
        except DB_UNAVAILABLE_ERRORS as exc:
            raise CognitoUserSyncUnavailableError("無法取得資料庫連線") from exc

        try:
            # id 使用 Cognito sub；若使用者已存在，更新 Email 和顯示名稱。
            await connection.execute(
                """
                INSERT INTO users (id, display_name, email)
                VALUES ($1, $2, $3)
                ON CONFLICT (id) DO UPDATE
                SET display_name = EXCLUDED.display_name,
                    email = EXCLUDED.email
                """,
                user_id,
                user.name,
                user.email,
            )
        except DB_UNAVAILABLE_ERRORS as exc:
            raise CognitoUserSyncUnavailableError("資料庫暫時無法完成使用者同步") from exc
        finally:
            # 不論 SQL 成功或失敗，都將借來的連線歸還連線池。
            await pool.release(connection)

        # 只有 SQL 成功後才快取，失敗的請求之後仍能重新嘗試。
        self._synced_user_ids.add(user_id)
