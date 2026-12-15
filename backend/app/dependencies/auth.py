"""提供 REST API 共用的登入者驗證依賴。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.services.cognito_jwt import (
    AuthenticatedUser,
    CognitoJWTConfigurationError,
    CognitoJWTInvalidError,
    CognitoJWTUnavailableError,
    CognitoTokenVerifier,
)
from app.services.users import (
    CognitoUserSyncInvalidError,
    CognitoUserSyncService,
    CognitoUserSyncUnavailableError,
)

# FastAPI 從 Authorization: Bearer ... 解析憑證。
# auto_error=False 讓下面的函式能統一回覆我們自己的繁體中文 401 訊息。
_bearer_scheme = HTTPBearer(auto_error=False)

# 這個型別別名讓受保護路由能用 user: CurrentUserDep 宣告「此路由需要登入」。
BearerCredentials = Annotated[
    HTTPAuthorizationCredentials | None,
    Depends(_bearer_scheme),
]


async def get_current_user(
    request: Request,
    credentials: BearerCredentials,
) -> AuthenticatedUser:
    """驗證目前 HTTP 請求的登入身分，供受保護 API 共用。

    FastAPI 自動提供 request 和解析後的 Bearer 憑證。
    成功時回傳 ID Token 的 sub、Email、姓名；沒有或無效的 Token 回 401。
    驗證設定缺漏或暫時無法取得 Cognito 公開金鑰時回 503。
    """
    if credentials is None:
        # 沒帶 Authorization 憑證時，不呼叫驗證器，直接要求先登入。
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="請先登入",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # main.py 啟動時已把共用驗證器放進 app.state，這裡取出來使用。
    verifier: CognitoTokenVerifier = request.app.state.cognito_token_verifier
    try:
        # 真正的簽章和 Token 欄位檢查由服務層集中處理。
        # 先驗明 Token，再把可信任的身分資料同步到 RDS，最後才交給路由。
        user = await verifier.verify_id_token(credentials.credentials)
        user_sync_service: CognitoUserSyncService = request.app.state.cognito_user_sync_service
        await user_sync_service.sync_user(
            pool=request.app.state.db_pool,
            settings=request.app.state.settings,
            user=user,
        )
        return user
    except CognitoJWTInvalidError as exc:
        # Token 本身有問題是使用者憑證錯誤，回 401 要求重新登入。
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入憑證無效或已過期，請重新登入",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except (CognitoJWTConfigurationError, CognitoJWTUnavailableError) as exc:
        # 後端設定或金鑰服務暫時不可用，不應誤說使用者密碼錯誤。
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法驗證登入憑證，請稍後再試",
        ) from exc
    except CognitoUserSyncInvalidError as exc:
        # 有效 Token 若缺少資料庫必要身分欄位，也不能交給業務 API 繼續操作。
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入資料不完整，請重新登入",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except CognitoUserSyncUnavailableError as exc:
        # RDS 暫時不可用時回 503，讓呼叫端知道稍後可重試。
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="目前無法同步使用者資料，請稍後再試",
        ) from exc


# 路由參數只要標註 CurrentUserDep，FastAPI 就會先執行 get_current_user。
CurrentUserDep = Annotated[AuthenticatedUser, Depends(get_current_user)]
