"""驗證 Cognito ID Token，供 REST API 和 WebSocket 共用。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import jwt
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWTError

from app.config import Settings


@dataclass(frozen=True)
class AuthenticatedUser:
    """提供受保護 API 使用的基本登入者資料。

    sub 是 Cognito 使用者固定識別碼；email 和 name 可能缺少，
    所以設為可選欄位。這個物件只在 Token 驗證成功後建立。
    """

    sub: str
    email: str | None
    name: str | None


class CognitoJWTError(Exception):
    """所有 Cognito Token 驗證錯誤的共同父類別。"""


class CognitoJWTInvalidError(CognitoJWTError):
    """代表使用者交來的 Token 無效、格式錯誤、簽章錯誤或已過期。"""


class CognitoJWTConfigurationError(CognitoJWTError):
    """代表後端缺少 User Pool ID 或 App Client ID，無法開始驗證。"""


class CognitoJWTUnavailableError(CognitoJWTError):
    """代表 Token 驗證服務暫時連不到 Cognito 的公開金鑰網址。"""


class CognitoTokenVerifier:
    """集中執行 Cognito ID Token 的密碼學簽章和內容檢查。

    REST 受保護路由可透過登入依賴呼叫本類別；WebSocket 之後也能呼叫
    相同的 verify_id_token，避免兩種連線各自實作一套規則。
    """

    def __init__(self, settings: Settings, jwks_client: Any | None = None) -> None:
        """保存設定；測試可注入假 JWKS 用戶端以避免連線 AWS。"""
        self._settings = settings
        self._jwks_client = jwks_client

    def _get_jwks_client(self) -> PyJWKClient:
        """按 User Pool 建立 PyJWT 用戶端，讀取並快取 Cognito 公開金鑰。

        JWKS 網址由 AWS Region 和 User Pool ID 組成；不需要 AWS 私密憑證。
        缺少必要設定時回傳設定錯誤，不會嘗試下載金鑰。
        """
        if not self._settings.cognito_user_pool_id:
            raise CognitoJWTConfigurationError("缺少 Cognito User Pool ID")
        if not self._settings.cognito_app_client_id:
            raise CognitoJWTConfigurationError("缺少 Cognito App Client ID")

        if self._jwks_client is None:
            issuer = (
                f"https://cognito-idp.{self._settings.aws_region}.amazonaws.com/"
                f"{self._settings.cognito_user_pool_id}"
            )
            jwks_url = f"{issuer}/.well-known/jwks.json"
            self._jwks_client = PyJWKClient(
                jwks_url,
                cache_keys=True,
                lifespan=300,
                timeout=5,
            )
        return self._jwks_client

    async def verify_id_token(self, token: str) -> AuthenticatedUser:
        """完整驗證一張 ID Token，成功時回傳登入者基本資料。

        先依 Token 的 kid 找簽章公開金鑰，再檢查 RS256 簽章、
        User Pool 發行者、App Client audience、必要時間欄位及 token_use。
        網路取金鑰放在背景執行緒；Token 錯誤和連線故障會分別轉成不同錯誤。
        """
        jwks_client = self._get_jwks_client()
        issuer = (
            f"https://cognito-idp.{self._settings.aws_region}.amazonaws.com/"
            f"{self._settings.cognito_user_pool_id}"
        )

        try:
            # 取得金鑰需要網路 I/O，放到背景執行緒避免卡住 FastAPI。
            signing_key = await asyncio.to_thread(
                jwks_client.get_signing_key_from_jwt,
                token,
            )
            # decode 同時驗簽並核對標準欄位；只允許 RSA-SHA256 演算法。
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=self._settings.cognito_app_client_id,
                issuer=issuer,
                options={
                    "require": ["exp", "iat", "sub", "iss", "aud"],
                },
            )
        except PyJWKClientConnectionError as exc:
            raise CognitoJWTUnavailableError("無法取得 Cognito 公開金鑰") from exc
        except PyJWTError as exc:
            raise CognitoJWTInvalidError("Token 驗證失敗") from exc

        # 登入端點會回傳 ID Token；token_use 可防止 Access Token 被冒充使用。
        if claims.get("token_use") != "id":
            raise CognitoJWTInvalidError("Token 不是 ID Token")

        # 只把後端需要的身分欄位交給路由，不把所有 Token 內容外露。
        return AuthenticatedUser(
            sub=claims["sub"],
            email=claims.get("email"),
            name=claims.get("name"),
        )
