"""FastAPI 應用程式的組裝入口。

這個檔案把設定、資料庫生命週期、Cognito 服務和 API 路由接到同一個 FastAPI app。
本機啟動（在 backend/ 目錄）：uvicorn app.main:app --reload --port 8000
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

# 專案內的零件分成三組：設定、資料庫，以及提供網址窗口的路由。
from app.config import Settings, get_settings
from app.db import create_pool
from app.frontend import mount_frontend
from app.routers import (
    auth,
    health,
    listings,
    reservations,
    stores,
    subscriptions,
    uploads,
    websocket,
)

# 服務層負責和外部 Cognito 溝通；main.py 只建立它們並提供給全體路由共用。
from app.services.cognito import CognitoService
from app.services.cognito_jwt import CognitoTokenVerifier
from app.services.redis import RedisRealtimeService
from app.services.s3 import PhotoStorageService
from app.services.scheduler import SchedulerService
from app.services.sns import SNSNotificationService
from app.services.users import CognitoUserSyncService


def create_app(settings: Settings | None = None) -> FastAPI:
    """把後端需要的零件組成一個可啟動、可測試的 FastAPI app。

    一般啟動時從環境變數讀取設定；測試時可直接傳入假設定。
    函式回傳已接好資料庫生命週期、Cognito 服務和路由的 FastAPI app。
    """
    # 第一步：準備全程共用的設定，例如資料庫網址和 AWS Region。
    settings = settings or get_settings()

    # 第二步：統一設定日誌格式與等級，方便部署後查看後端發生什麼事。
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """管理 app 開始和結束時的資料庫資源。

        FastAPI 啟動時建立可重複借用的資料庫連線池；關閉時一定釋放連線。
        create_pool 使用 min_size=0，因此建立連線池本身不要求資料庫已可連線。
        """
        # 啟動階段：把連線池放進 app.state，之後資料庫依賴可從 app 取用。
        app.state.db_pool = await create_pool(settings)
        try:
            # yield 代表 app 開始正常處理請求；請求期間不會停在這裡。
            yield
        finally:
            # 關閉階段：不論 app 正常停止或發生例外，都關閉資料庫連線池。
            await app.state.db_pool.close()
            # Redis client 是延遲建立；若 WebSocket 曾連線，關閉時釋放共用連線。
            await app.state.redis_realtime_service.close()

    # 第三步：建立 FastAPI 容器，並註冊上面的啟動／關閉流程。
    app = FastAPI(title="SaveBite API", lifespan=lifespan)

    # 第四步：把共用設定和服務放在 app.state。
    # 路由透過 FastAPI dependency 取用這些物件，不必各自重複建立。
    app.state.settings = settings
    # CognitoService 會處理註冊、Email 確認和登入；用戶端等第一次呼叫時才建立。
    app.state.cognito_service = CognitoService(settings)
    # CognitoTokenVerifier 供需要登入的 API 驗證 ID Token，金鑰也會延遲取得。
    app.state.cognito_token_verifier = CognitoTokenVerifier(settings)
    # CognitoUserSyncService 在每個後端程序記住已寫入 users 的 Cognito 使用者。
    app.state.cognito_user_sync_service = CognitoUserSyncService()
    # PhotoStorageService 產生 S3 上傳／讀取授權；AWS client 第一次使用時才建立。
    app.state.photo_storage_service = PhotoStorageService(settings)
    # SNSNotificationService 建立／更新 Email 訂閱；AWS client 延遲到第一次呼叫才建立。
    app.state.sns_notification_service = SNSNotificationService(settings)
    # RedisRealtimeService 延遲建立網路連線，提供 WebSocket 訂閱 Redis 頻道。
    app.state.redis_realtime_service = RedisRealtimeService(settings)
    # SchedulerService 封裝一次性排程；AWS 呼叫發生在貼文或預約操作成功後。
    app.state.scheduler_service = SchedulerService(settings)

    # 第五步：把各 router 接到 app，提供認證、貼文、店家、照片、SNS 和即時連線功能。
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(listings.router)
    app.include_router(reservations.router)
    app.include_router(stores.router)
    app.include_router(subscriptions.router)
    app.include_router(uploads.router)
    # APIRouter 也能掛載 WebSocket 路徑，讓瀏覽器可以連到 /ws。
    app.include_router(websocket.router)

    # 部署套件若含 React 打包檔，就用同一個 FastAPI 網址提供首頁與靜態資源。
    # 本機開發尚未打包時不掛載，仍可用 Vite 開發伺服器預覽前端。
    mount_frontend(app)

    # 回傳已完成接線的 app；Uvicorn 啟動時會使用下方匯出的 app 物件。
    return app


# Uvicorn 以 app.main:app 啟動時，會使用這個已組好的應用程式。
app = create_app()
