"""封裝 Cognito User Pool 的註冊、Email 確認與登入呼叫。

API 路由呼叫這裡的非同步方法；本服務再用 boto3 呼叫 AWS，
並把 SDK 的回應和錯誤整理成後端容易處理的資料。
"""

from __future__ import annotations

import asyncio
import logging
from threading import Lock
from typing import Any

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings

logger = logging.getLogger(__name__)
# 本模組記錄必要的錯誤代碼；不可把密碼、驗證碼或 Token 寫入日誌。


class CognitoServiceError(Exception):
    """把 Cognito SDK 錯誤轉成 API 路由可辨識的錯誤代碼。"""

    def __init__(self, error_code: str) -> None:
        """保存錯誤代碼，讓路由能選擇對應的 HTTP 狀態和訊息。"""
        self.error_code = error_code
        super().__init__(error_code)


class CognitoService:
    """集中管理 Cognito API 呼叫，避免路由直接依賴 AWS SDK 細節。

    boto3 是同步 SDK；本服務把網路呼叫移到背景執行緒，
    所以 FastAPI 的非同步請求不會因等待 Cognito 而阻塞整個事件迴圈。
    """

    def __init__(self, settings: Settings) -> None:
        """保存共用設定並準備延遲建立 boto3 用戶端所需的欄位。"""
        self._settings = settings
        self._client: Any | None = None
        self._client_lock = Lock()

    def _get_client(self) -> Any:
        """第一次需要 Cognito 時才建立並重用 boto3 用戶端。

        延遲建立可讓沒有 AWS 呼叫的測試或健康檢查不必連線；
        Lock 則避免多個請求同時建立重複用戶端。
        """
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    if not self._settings.cognito_app_client_id:
                        raise CognitoServiceError("ConfigurationMissing")

                    # Cognito 這三個公開驗證 API 不需要 AWS IAM 憑證
                    self._client = boto3.client(
                        "cognito-idp",
                        region_name=self._settings.aws_region,
                        config=Config(signature_version=UNSIGNED),
                    )
        return self._client

    def _call_sync(self, operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """執行單次同步 boto3 操作，供 _call 放進背景執行緒。

        operation 是 boto3 方法名稱，arguments 是該方法需要的參數；
        回傳 boto3 原始回應，後續由各公開方法整理。
        """
        client = self._get_client()
        return getattr(client, operation)(**arguments)

    async def _call(self, operation: str, **arguments: Any) -> dict[str, Any]:
        """非同步呼叫 Cognito，並把 AWS 錯誤轉為 CognitoServiceError。

        成功時回傳 boto3 原始資料；失敗時只保留錯誤代碼供路由翻譯，
        不將敏感請求內容放進例外訊息或日誌。
        """
        try:
            return await asyncio.to_thread(self._call_sync, operation, arguments)
        except ClientError as exc:
            # 只保留錯誤代碼，不記錄密碼、驗證碼或 Token
            error_code = exc.response.get("Error", {}).get("Code", "UnknownError")
            raise CognitoServiceError(error_code) from exc
        except BotoCoreError as exc:
            logger.warning("Cognito 連線或設定錯誤：%s", type(exc).__name__)
            raise CognitoServiceError("ServiceUnavailable") from exc

    def _client_id(self) -> str:
        """取得呼叫 Cognito 必需的 App Client ID，缺少時明確報設定錯誤。"""
        client_id = self._settings.cognito_app_client_id
        if not client_id:
            raise CognitoServiceError("ConfigurationMissing")
        return client_id

    async def sign_up(self, email: str, name: str, password: str) -> dict[str, Any]:
        """向 Cognito 建立使用者，並整理 Email 驗證碼的寄送資訊。

        輸入是註冊表單的 Email、姓名和密碼；輸出只包含帳號是否已確認、
        驗證碼寄送目的地及寄送方式，不回傳密碼。
        """
        # Cognito 以 Email 作為 Username，並同時寫入 email、name 兩個使用者屬性。
        response = await self._call(
            "sign_up",
            ClientId=self._client_id(),
            Username=email,
            Password=password,
            UserAttributes=[
                {"Name": "email", "Value": email},
                {"Name": "name", "Value": name},
            ],
        )
        # 只取前端需要的寄送資訊，避免把整份 AWS 回應直接暴露給瀏覽器。
        delivery = response.get("CodeDeliveryDetails", {})
        return {
            "user_confirmed": response.get("UserConfirmed", False),
            "delivery_destination": delivery.get("Destination"),
            "delivery_medium": delivery.get("DeliveryMedium"),
        }

    async def confirm_sign_up(self, email: str, code: str) -> None:
        """將使用者輸入的 Email 驗證碼交給 Cognito 核對。

        成功時沒有額外資料要回傳；失敗時 _call 會轉成可辨識的服務錯誤。
        """
        await self._call(
            "confirm_sign_up",
            ClientId=self._client_id(),
            Username=email,
            ConfirmationCode=code,
        )

    async def login(self, email: str, password: str) -> dict[str, Any]:
        """以 Email 和密碼登入，並整理 Cognito 簽發的 Token。

        登入流程使用 USER_PASSWORD_AUTH。成功時回傳 ID、Access 和可選的
        Refresh Token；如果 Cognito 要求目前未支援的額外驗證，回報明確錯誤。
        """
        response = await self._call(
            "initiate_auth",
            ClientId=self._client_id(),
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": email, "PASSWORD": password},
        )
        result = response.get("AuthenticationResult")
        if not result or not result.get("IdToken") or not result.get("AccessToken"):
            # 例如 Cognito 要求額外挑戰時，先明確回報尚未支援的流程
            raise CognitoServiceError("AuthenticationChallengeRequired")

        return {
            "id_token": result["IdToken"],
            "access_token": result["AccessToken"],
            "refresh_token": result.get("RefreshToken"),
            "expires_in": result.get("ExpiresIn"),
            "token_type": result.get("TokenType"),
        }

    async def refresh(self, refresh_token: str) -> dict[str, Any]:
        """用有效的更新憑證換取新的 ID Token；輪替時一併回傳新憑證。"""
        response = await self._call(
            "get_tokens_from_refresh_token",
            ClientId=self._client_id(),
            RefreshToken=refresh_token,
        )
        result = response.get("AuthenticationResult")
        if not result or not result.get("IdToken") or not result.get("AccessToken"):
            raise CognitoServiceError("AuthenticationChallengeRequired")
        return {
            "id_token": result["IdToken"],
            "access_token": result["AccessToken"],
            "refresh_token": result.get("RefreshToken") or refresh_token,
            "expires_in": result.get("ExpiresIn"),
            "token_type": result.get("TokenType"),
        }
