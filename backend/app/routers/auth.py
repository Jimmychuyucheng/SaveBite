"""Cognito 註冊、Email 確認和登入的 HTTP 路由。

這個檔案負責定義瀏覽器可呼叫的網址、檢查輸入資料和整理 HTTP 回應；
真正的 Cognito 網路呼叫交給 services/cognito.py。
"""

from __future__ import annotations

import logging
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, SecretStr

from app.services.cognito import CognitoService, CognitoServiceError

logger = logging.getLogger(__name__)
# prefix 會加在下面每條路由前，所以網址會是 /auth/signup 等。
router = APIRouter(prefix="/auth", tags=["auth"])

# 這個格式檢查只擋明顯錯誤；Email 是否可用、密碼政策是否符合仍由 Cognito 判定。
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SignUpRequest(BaseModel):
    """註冊 API 的輸入格式；不符合欄位規則時 FastAPI 會先回 422。

    password 使用 SecretStr，避免除錯時意外把密碼以一般字串顯示出來。
    """

    email: str = Field(min_length=5, max_length=254)
    name: str = Field(min_length=1, max_length=256)
    password: SecretStr = Field(min_length=8, max_length=256)


class ConfirmRequest(BaseModel):
    """Email 確認 API 的輸入格式。

    Email 指向剛註冊的帳號，code 是 Cognito 寄到 Email 的驗證碼。
    """

    email: str = Field(min_length=5, max_length=254)
    code: str = Field(min_length=1, max_length=64)


class LoginRequest(BaseModel):
    """登入 API 的輸入格式；Email 和密碼會交給 Cognito 核對。"""

    email: str = Field(min_length=5, max_length=254)
    password: SecretStr = Field(min_length=8, max_length=256)


class RefreshRequest(BaseModel):
    """更新憑證時使用 SecretStr，避免意外在物件文字中顯示 Token。"""

    refresh_token: SecretStr = Field(min_length=1)


class SignUpResponse(BaseModel):
    """註冊 API 回給瀏覽器的結果和驗證碼寄送資訊。"""

    status: str
    message: str
    delivery_destination: str | None = None
    delivery_medium: str | None = None


class ConfirmResponse(BaseModel):
    """確認 Email 後回給瀏覽器的成功狀態和提示文字。"""

    status: str
    message: str


class LoginResponse(BaseModel):
    """登入成功時回給瀏覽器的 Cognito Token 和有效秒數。"""

    id_token: str
    access_token: str
    refresh_token: str | None = None
    expires_in: int | None = None
    token_type: str | None = None


def get_cognito_service(request: Request) -> CognitoService:
    """從 main.py 組裝好的 app.state 取出共用 Cognito 服務。

    FastAPI 會在執行路由函式前自動呼叫它，讓路由不用自己建立 SDK 用戶端。
    """
    return request.app.state.cognito_service


# 把服務型別和取得服務的方式包成 FastAPI 依賴，供三個路由共用。
CognitoDep = Annotated[CognitoService, Depends(get_cognito_service)]


def _validate_email(email: str) -> None:
    """檢查 Email 是否至少像一般電子郵件地址。

    這不是完整的 Email 驗證，只用來避免把明顯錯誤的輸入送去 Cognito。
    """
    if not _EMAIL_PATTERN.fullmatch(email):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Email 格式不正確",
        )


def _raise_cognito_error(error: CognitoServiceError, action: str) -> None:
    """把 Cognito 錯誤代碼翻譯成瀏覽器可理解的 HTTP 錯誤。

    error 提供 AWS 錯誤代碼，action 只用於安全日誌；
    原始 AWS 訊息可能含內部細節，因此不直接回傳給瀏覽器。
    """
    # 每筆設定都是「Cognito 錯誤代碼 → HTTP 狀態碼和繁體中文提示」。
    messages: dict[str, tuple[int, str]] = {
        "ConfigurationMissing": (503, "Cognito 設定尚未完成"),
        "ServiceUnavailable": (503, "Cognito 暫時無法連線，請稍後再試"),
        "UsernameExistsException": (409, "此 Email 已註冊"),
        "InvalidPasswordException": (422, "密碼不符合 Cognito 的密碼規則"),
        "InvalidParameterException": (400, "輸入資料不符合 Cognito 要求"),
        "NotAuthorizedException": (401, "Email、密碼或驗證狀態不正確"),
        "UserNotFoundException": (401, "Email 或密碼不正確"),
        "UserNotConfirmedException": (403, "請先完成 Email 驗證"),
        "PasswordResetRequiredException": (403, "此帳號需要先重設密碼"),
        "CodeMismatchException": (400, "驗證碼不正確"),
        "ExpiredCodeException": (400, "驗證碼已過期，請重新取得驗證碼"),
        "TooManyRequestsException": (429, "操作太頻繁，請稍後再試"),
        "LimitExceededException": (429, "已達操作次數限制，請稍後再試"),
        "AuthenticationChallengeRequired": (501, "目前尚未支援 Cognito 的額外登入驗證流程"),
    }
    code, message = messages.get(
        error.error_code,
        (502, "Cognito 暫時無法完成要求，請稍後再試"),
    )
    # Log 只記動作和錯誤代碼，不記錄 Email、密碼、驗證碼或 Token
    logger.warning("Cognito %s 失敗，錯誤代碼：%s", action, error.error_code)
    raise HTTPException(status_code=code, detail=message) from error


@router.post("/signup", response_model=SignUpResponse, status_code=status.HTTP_202_ACCEPTED)
async def sign_up(payload: SignUpRequest, cognito: CognitoDep) -> SignUpResponse:
    """處理 POST /auth/signup：建立帳號並回覆驗證碼寄送狀態。

    payload 由 FastAPI 先依 SignUpRequest 檢查；cognito 由依賴注入。
    註冊成功回 202，讓瀏覽器知道要查看 Email；Cognito 錯誤交給統一轉換器。
    """
    # 先擋掉格式明顯錯誤的 Email，避免不必要的外部呼叫。
    _validate_email(payload.email)
    try:
        # SecretStr 需明確取出密碼，才能傳給 Cognito 服務層。
        result = await cognito.sign_up(
            email=payload.email,
            name=payload.name,
            password=payload.password.get_secret_value(),
        )
    except CognitoServiceError as exc:
        _raise_cognito_error(exc, "註冊")

    # Cognito 回報的確認狀態決定提示內容；驗證碼只由 Cognito 寄送。
    return SignUpResponse(
        status="confirmed" if result["user_confirmed"] else "confirmation_required",
        message=(
            "帳號已建立，請登入" if result["user_confirmed"] else "註冊已送出，請查看 Email 驗證碼"
        ),
        delivery_destination=result["delivery_destination"],
        delivery_medium=result["delivery_medium"],
    )


@router.post("/confirm", response_model=ConfirmResponse)
async def confirm_sign_up(payload: ConfirmRequest, cognito: CognitoDep) -> ConfirmResponse:
    """處理 POST /auth/confirm：請 Cognito 核對 Email 和驗證碼。

    驗證成功回覆 confirmed；錯誤碼由共用轉換器變成 HTTP 錯誤。
    """
    _validate_email(payload.email)
    try:
        await cognito.confirm_sign_up(email=payload.email, code=payload.code)
    except CognitoServiceError as exc:
        _raise_cognito_error(exc, "Email 確認")

    return ConfirmResponse(status="confirmed", message="Email 已確認，請登入")


@router.post("/login", response_model=LoginResponse)
async def login(payload: LoginRequest, cognito: CognitoDep) -> LoginResponse:
    """處理 POST /auth/login：驗證帳密並把 Cognito Token 交給瀏覽器。

    本路由不自行驗證密碼；它只負責檢查基本輸入、呼叫服務層和整理回應。
    """
    _validate_email(payload.email)
    try:
        result = await cognito.login(
            email=payload.email,
            password=payload.password.get_secret_value(),
        )
    except CognitoServiceError as exc:
        _raise_cognito_error(exc, "登入")

    # 用回應模型限制回傳欄位，避免把 Cognito 原始回應整包送到瀏覽器。
    return LoginResponse(**result)


@router.post("/refresh", response_model=LoginResponse)
async def refresh_login(payload: RefreshRequest, cognito: CognitoDep) -> LoginResponse:
    """讓瀏覽器使用更新憑證取得新的登入 Token；失敗時要求重新登入。"""
    try:
        result = await cognito.refresh(payload.refresh_token.get_secret_value())
    except CognitoServiceError as exc:
        _raise_cognito_error(exc, "更新登入憑證")
    return LoginResponse(**result)
