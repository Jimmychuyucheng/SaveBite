"""測試 Cognito ID Token 驗證；使用本機假金鑰，不連線 AWS。"""

import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.dependencies.auth import CurrentUserDep
from app.services.cognito_jwt import CognitoTokenVerifier
from app.services.users import CognitoUserSyncService

_ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_testpool"
_CLIENT_ID = "test-app-client"
_USER_ID = "123e4567-e89b-12d3-a456-426614174000"


class FakeConnection:
    """記下 SQL 和參數，模擬資料庫執行但不連線 PostgreSQL。"""

    def __init__(self) -> None:
        """準備空清單，供測試檢查是否執行 upsert。"""
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> str:
        """保存 SQL 與參數，回傳 asyncpg 常見的執行結果文字。"""
        self.executed.append((query, args))
        return "INSERT 0 1"


class FakePool:
    """提供假資料庫連線，讓登入整合測試不需要啟動 RDS 或 PostgreSQL。"""

    def __init__(self) -> None:
        """建立一條假連線並統計借出與歸還次數。"""
        self.connection = FakeConnection()
        self.acquire_count = 0
        self.release_count = 0

    async def acquire(self, **options: float) -> FakeConnection:
        """模擬借出連線；接受正式連線池使用的 timeout 選項。"""
        self.acquire_count += 1
        return self.connection

    async def release(self, connection: FakeConnection) -> None:
        """模擬將連線歸還連線池。"""
        self.release_count += 1


class FakeJwksClient:
    """模擬 Cognito 的 JWKS 用戶端，完全不發出網路請求。

    不論收到哪個測試 Token，都回傳指定公開金鑰；
    真正的簽章比對仍由 PyJWT 執行。
    """

    def __init__(self, public_key: Any) -> None:
        """保存測試信任的公開金鑰，供驗證器取得。"""
        self._public_key = public_key

    def get_signing_key_from_jwt(self, token: str) -> SimpleNamespace:
        """提供 PyJWT 預期的 key 物件，模擬 JWKS 的 kid 查找結果。"""
        return SimpleNamespace(key=self._public_key)


@pytest.fixture
def key_pair() -> tuple[Any, Any]:
    """產生短期測試用 RSA 私鑰和公鑰，不讀取或使用 AWS 金鑰。"""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


def make_token(
    private_key: Any,
    *,
    issuer: str = _ISSUER,
    audience: str = _CLIENT_ID,
    token_use: str = "id",
    expires_at: int | None = None,
) -> str:
    """簽發 RS256 測試 Token，允許刻意改錯欄位來測拒絕流程。

    私鑰只在測試程序記憶體中使用；預設 Token 有正確 issuer、audience 和期限。
    """
    now = int(time.time())
    claims = {
        "iss": issuer,
        "aud": audience,
        "sub": _USER_ID,
        "email": "student@example.com",
        "name": "測試使用者",
        "token_use": token_use,
        "iat": now,
        "exp": expires_at if expires_at is not None else now + 300,
    }
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "test-key"})


def make_client(verifier: CognitoTokenVerifier) -> TestClient:
    """建立最小測試 API，讓請求經過真正的 CurrentUserDep。

    /private 只存在於測試 app，用來觀察驗證成功後路由收到的登入者資料。
    """
    app = FastAPI()
    app.state.cognito_token_verifier = verifier
    app.state.cognito_user_sync_service = CognitoUserSyncService()
    app.state.db_pool = FakePool()
    app.state.settings = Settings(
        database_url="postgresql://test:test@127.0.0.1:5432/test",
        db_connect_timeout_seconds=1,
        aws_region="us-east-1",
        cognito_user_pool_id="us-east-1_testpool",
        cognito_app_client_id=_CLIENT_ID,
    )

    @app.get("/private")
    async def private_route(user: CurrentUserDep) -> dict[str, str | None]:
        """模擬受保護 API：只回傳驗證器交付的基本使用者身分。"""
        return {"sub": user.sub, "email": user.email, "name": user.name}

    return TestClient(app)


def make_verifier(public_key: Any) -> CognitoTokenVerifier:
    """建立正式驗證器，但把金鑰查詢替換成不連網的假用戶端。"""
    settings = Settings(
        database_url="postgresql://test:test@127.0.0.1:5432/test",
        aws_region="us-east-1",
        cognito_user_pool_id="us-east-1_testpool",
        cognito_app_client_id=_CLIENT_ID,
    )
    return CognitoTokenVerifier(settings, jwks_client=FakeJwksClient(public_key))


def test_valid_id_token_allows_request(key_pair: tuple[Any, Any]) -> None:
    """確認正確簽章、issuer、audience、token_use 和期限會放行請求。"""
    private_key, public_key = key_pair
    token = make_token(private_key)

    with make_client(make_verifier(public_key)) as client:
        response = client.get("/private", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {
        "sub": _USER_ID,
        "email": "student@example.com",
        "name": "測試使用者",
    }
    pool: FakePool = client.app.state.db_pool
    assert pool.acquire_count == 1
    assert pool.release_count == 1
    assert pool.connection.executed[0][1] == (
        UUID(_USER_ID),
        "測試使用者",
        "student@example.com",
    )


def test_missing_token_is_rejected(key_pair: tuple[Any, Any]) -> None:
    """確認受保護 API 沒收到 Authorization Token 時會回 401。"""
    _, public_key = key_pair

    with make_client(make_verifier(public_key)) as client:
        response = client.get("/private")

    assert response.status_code == 401


@pytest.mark.parametrize(
    "token_options",
    [
        {"audience": "wrong-app-client"},
        {"issuer": "https://wrong.example.com/pool"},
        {"token_use": "access"},
        {"expires_at": 1},
    ],
)
def test_invalid_id_token_is_rejected(
    key_pair: tuple[Any, Any],
    token_options: dict[str, Any],
) -> None:
    """逐一確認錯誤 audience、issuer、用途或過期時間都會回 401。"""
    private_key, public_key = key_pair
    token = make_token(private_key, **token_options)

    with make_client(make_verifier(public_key)) as client:
        response = client.get("/private", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


def test_wrong_signature_is_rejected(
    key_pair: tuple[Any, Any],
) -> None:
    """確認 Token 即使欄位正確，只要簽章不是受信任金鑰也會回 401。"""
    _, trusted_public_key = key_pair
    other_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_token(other_private_key)

    with make_client(make_verifier(trusted_public_key)) as client:
        response = client.get("/private", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
