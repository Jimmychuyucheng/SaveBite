"""測試 Cognito API 的輸入、回應和錯誤轉換；不呼叫真實 AWS。"""

import asyncio
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.routers.auth import get_cognito_service
from app.services.cognito import CognitoService, CognitoServiceError


class FakeCognitoService:
    """模擬 CognitoService，讓 API 測試不會連 AWS 或保存敏感輸入。

    測試可設定成功回應或錯誤；呼叫紀錄只保存操作種類和非敏感欄位。
    """

    def __init__(self) -> None:
        """準備固定的假成功回應、錯誤欄位和安全的呼叫紀錄。"""
        self.signup_result = {
            "user_confirmed": False,
            "delivery_destination": "a***@example.com",
            "delivery_medium": "EMAIL",
        }
        self.login_result = {
            "id_token": "test-id-token",
            "access_token": "test-access-token",
            "refresh_token": "test-refresh-token",
            "expires_in": 3600,
            "token_type": "Bearer",
        }
        self.error: CognitoServiceError | None = None
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def sign_up(self, email: str, name: str, password: str) -> dict[str, object]:
        """模擬建立帳號；只記 Email 和姓名，不把密碼保存到呼叫紀錄。"""
        self.calls.append(("signup", {"email": email, "name": name}))
        if self.error:
            raise self.error
        return self.signup_result

    async def confirm_sign_up(self, email: str, code: str) -> None:
        """模擬驗證 Email；只記 Email，不把驗證碼保存到呼叫紀錄。"""
        self.calls.append(("confirm", {"email": email}))
        if self.error:
            raise self.error

    async def login(self, email: str, password: str) -> dict[str, object]:
        """模擬登入並回傳固定測試 Token；密碼不會寫入呼叫紀錄。"""
        self.calls.append(("login", {"email": email}))
        if self.error:
            raise self.error
        return self.login_result

    async def refresh(self, refresh_token: str) -> dict[str, object]:
        """模擬換發憑證，不將更新憑證寫進呼叫紀錄。"""
        self.calls.append(("refresh", {}))
        if self.error:
            raise self.error
        return self.login_result


def make_client(fake: FakeCognitoService) -> TestClient:
    """建立可發 HTTP 測試請求的 FastAPI，並注入假 Cognito 服務。

    這讓下面測到真正的路由和 HTTP 回應，但外部 Cognito 呼叫會被替換。
    """
    settings = Settings(
        database_url="postgresql://test:test@127.0.0.1:5432/test",
        cognito_app_client_id="test-client-id",
    )
    app = create_app(settings)
    app.dependency_overrides[get_cognito_service] = lambda: fake
    return TestClient(app)


def test_signup_returns_confirmation_required() -> None:
    """確認註冊路由會呼叫服務並提示查看 Email 驗證碼。

    同時檢查 HTTP 202、回應中的寄送方式，以及呼叫服務時不記錄密碼。
    """
    fake = FakeCognitoService()
    with make_client(fake) as client:
        response = client.post(
            "/auth/signup",
            json={
                "email": "student@example.com",
                "name": "測試使用者",
                "password": "testpass1",
            },
        )

    assert response.status_code == 202
    assert response.json()["status"] == "confirmation_required"
    assert response.json()["delivery_medium"] == "EMAIL"
    assert fake.calls == [("signup", {"email": "student@example.com", "name": "測試使用者"})]


def test_confirm_returns_confirmed() -> None:
    """確認驗證碼成功時應回 HTTP 200 和 confirmed 狀態。"""
    fake = FakeCognitoService()
    with make_client(fake) as client:
        response = client.post(
            "/auth/confirm",
            json={"email": "student@example.com", "code": "123456"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "confirmed"
    assert fake.calls == [("confirm", {"email": "student@example.com"})]


def test_login_returns_tokens_from_cognito() -> None:
    """登入成功時應只透過回應模型傳回預期 Token 欄位。"""
    fake = FakeCognitoService()
    with make_client(fake) as client:
        response = client.post(
            "/auth/login",
            json={"email": "student@example.com", "password": "testpass1"},
        )

    assert response.status_code == 200
    assert response.json()["id_token"] == "test-id-token"
    assert response.json()["expires_in"] == 3600
    assert fake.calls == [("login", {"email": "student@example.com"})]


def test_refresh_returns_new_tokens_and_maps_invalid_credentials() -> None:
    """更新憑證成功時回傳新 Token，失效時要求重新登入。"""
    fake = FakeCognitoService()
    with make_client(fake) as client:
        response = client.post("/auth/refresh", json={"refresh_token": "test-refresh"})
        assert response.status_code == 200
        assert response.json()["id_token"] == "test-id-token"
        fake.error = CognitoServiceError("NotAuthorizedException")
        response = client.post("/auth/refresh", json={"refresh_token": "expired"})
    assert response.status_code == 401


def test_refresh_preserves_or_rotates_refresh_token() -> None:
    """Cognito 未輪替時保留舊更新憑證，有輪替時採用新憑證。"""
    settings = Settings(
        database_url="postgresql://test:test@localhost/test", cognito_app_client_id="test-client"
    )
    service = CognitoService(settings)
    call = AsyncMock(
        side_effect=[
            {"AuthenticationResult": {"IdToken": "id", "AccessToken": "access"}},
            {
                "AuthenticationResult": {
                    "IdToken": "id2",
                    "AccessToken": "access2",
                    "RefreshToken": "new",
                }
            },
        ]
    )
    service._call = call
    assert asyncio.run(service.refresh("old"))["refresh_token"] == "old"
    assert asyncio.run(service.refresh("old"))["refresh_token"] == "new"
    call.assert_awaited_with(
        "get_tokens_from_refresh_token", ClientId="test-client", RefreshToken="old"
    )


def test_signup_maps_existing_user_error() -> None:
    """確認已存在帳號的 Cognito 錯誤會轉成友善的 HTTP 409。"""
    fake = FakeCognitoService()
    fake.error = CognitoServiceError("UsernameExistsException")
    with make_client(fake) as client:
        response = client.post(
            "/auth/signup",
            json={
                "email": "student@example.com",
                "name": "測試使用者",
                "password": "testpass1",
            },
        )

    assert response.status_code == 409
    assert response.json()["detail"] == "此 Email 已註冊"


def test_login_rejects_invalid_email_before_calling_cognito() -> None:
    """確認格式明顯錯誤的 Email 先被路由拒絕，不會呼叫 Cognito。"""
    fake = FakeCognitoService()
    with make_client(fake) as client:
        response = client.post(
            "/auth/login",
            json={"email": "not-an-email", "password": "testpass1"},
        )

    assert response.status_code == 422
    assert fake.calls == []
