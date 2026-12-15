"""在 Learner Lab 的 EC2 上，以唯讀／可清理方式檢查 SaveBite 外部連線。

建議透過 Systems Manager Session Manager 執行：先載入 /etc/savebite/env，
切換到 /opt/savebite/backend，再把 backend 與 db 加入 PYTHONPATH 執行本檔。

這支程式不建立使用者、不上傳照片、不寄 SNS Email、不建立 Scheduler 排程，
也不修改資料庫資料；Redis 只在無效且唯一的測試頻道發布一筆訊息。
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings
from app.db import create_pool
from app.services.redis import RedisRealtimeService
from app.services.s3 import PhotoStorageService

# AWS 呼叫設定短逾時，測試失敗時不必等很久；不會重試而造成重複操作。
_AWS_TIMEOUTS = Config(
    connect_timeout=5,
    read_timeout=5,
    retries={"max_attempts": 1},
)

# 資料庫遷移後應存在的主要資料表；只查詢名稱，不讀取或修改資料列。
_REQUIRED_TABLES = ("users", "stores", "listings", "reservations", "subscriptions")


class SmokeCheckError(Exception):
    """提供可安全顯示給使用者的檢查失敗原因，不包含密碼或完整連線網址。"""


def _aws_client(service_name: str, region: str):
    """使用 EC2 Instance Profile 建立指定 AWS 服務的 client。"""
    return boto3.client(service_name, region_name=region, config=_AWS_TIMEOUTS)


def _error_summary(error: Exception) -> str:
    """只顯示安全錯誤摘要，不輸出例外全文或任何連線憑證。"""
    if isinstance(error, SmokeCheckError):
        return str(error)
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code", "AWSClientError")
        return f"AWS 回應 {code}"
    if isinstance(error, (BotoCoreError, URLError, TimeoutError, OSError)):
        return f"連線或 AWS SDK 錯誤：{type(error).__name__}"
    return type(error).__name__


def _print_result(name: str, error: Exception | None = None) -> bool:
    """印出單項檢查結果並回傳是否成功，供最後計算總結果。"""
    if error is None:
        print(f"[通過] {name}")
        return True
    print(f"[失敗] {name}：{_error_summary(error)}")
    return False


def check_application_health() -> None:
    """確認這台 EC2 上的 FastAPI 程序有回應本機健康檢查路徑。"""
    request = Request("http://127.0.0.1:8000/health", method="GET")
    with urlopen(request, timeout=5) as response:
        if response.status != 200:
            raise SmokeCheckError(f"/health 回傳 HTTP {response.status}")


def check_public_listings_api() -> None:
    """呼叫公開查詢 API，確認執行中的 FastAPI 能透過路由查詢 RDS。"""
    # 使用沒有個人資料的測試座標；即使沒有貼文，API 仍會執行資料庫查詢。
    request = Request(
        "http://127.0.0.1:8000/listings?lat=0&lng=0&radius_km=0.1",
        method="GET",
    )
    with urlopen(request, timeout=10) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not isinstance(body.get("items"), list) or not isinstance(body.get("count"), int):
        raise SmokeCheckError("公開貼文 API 回應格式不正確")


def check_aws_identity(settings: Settings) -> None:
    """確認 EC2 的 Instance Profile 能取得 AWS 呼叫身分，不輸出帳號或 ARN。"""
    credentials = boto3.Session().get_credentials()
    if credentials is None or credentials.method != "iam-role":
        raise SmokeCheckError("AWS 憑證來源不是 EC2 Instance Profile")

    identity = _aws_client("sts", settings.aws_region).get_caller_identity()
    if not identity.get("Arn"):
        raise SmokeCheckError("AWS 沒有回傳執行身分")


def check_cognito_public_keys(settings: Settings) -> None:
    """確認 Cognito 設定存在，且 EC2 能讀到該 User Pool 的公開簽章金鑰。"""
    if not settings.cognito_user_pool_id or not settings.cognito_app_client_id:
        raise SmokeCheckError("缺少 Cognito User Pool 或 App Client 設定")

    issuer = (
        f"https://cognito-idp.{settings.aws_region}.amazonaws.com/{settings.cognito_user_pool_id}"
    )
    request = Request(f"{issuer}/.well-known/jwks.json", method="GET")
    with urlopen(request, timeout=8) as response:
        document = json.loads(response.read().decode("utf-8"))

    if not document.get("keys"):
        raise SmokeCheckError("Cognito JWKS 回應沒有公開金鑰")


def check_sns_topic(settings: Settings) -> None:
    """以唯讀方式確認 EC2 能連到設定的新貼文 SNS Topic。"""
    if not settings.sns_topic_arn:
        raise SmokeCheckError("缺少 SNS_TOPIC_ARN")

    result = _aws_client("sns", settings.aws_region).get_topic_attributes(
        TopicArn=settings.sns_topic_arn
    )
    if result.get("Attributes", {}).get("TopicArn") != settings.sns_topic_arn:
        raise SmokeCheckError("SNS 回傳的 Topic ARN 與設定不一致")


def check_scheduler_group(settings: Settings) -> None:
    """以唯讀方式確認 Scheduler 群組可查詢；不建立或刪除排程。"""
    if not all(
        (
            settings.scheduler_group,
            settings.scheduler_role_arn,
            settings.scheduler_dlq_arn,
            settings.release_lambda_arn,
        )
    ):
        raise SmokeCheckError("Scheduler 群組、Role、DLQ 或 Lambda 設定不完整")

    result = _aws_client("scheduler", settings.aws_region).get_schedule_group(
        Name=settings.scheduler_group
    )
    if result.get("Name") != settings.scheduler_group:
        raise SmokeCheckError("Scheduler 回傳的群組名稱與設定不一致")


async def check_s3_bucket_and_upload_form(settings: Settings) -> None:
    """確認 Bucket 可查詢，並呼叫後端正式服務產生照片上傳表單。"""
    if not settings.photo_bucket:
        raise SmokeCheckError("缺少 PHOTO_BUCKET")

    # HeadBucket 是唯讀連線檢查；不會列出或修改任何照片。
    s3_client = _aws_client("s3", settings.aws_region)
    await asyncio.to_thread(s3_client.head_bucket, Bucket=settings.photo_bucket)

    # 這會呼叫後端實際使用的簽名程式，但不會真的把照片傳到 S3。
    form = await PhotoStorageService(settings).create_upload_form("image/png", 1)
    if not form.get("upload_url") or not form.get("fields") or not form.get("photo_key"):
        raise SmokeCheckError("後端未能產生完整的 S3 上傳表單")


def check_release_lambda(settings: Settings) -> None:
    """以唯讀方式確認 Scheduler 設定指向的逾時處理 Lambda 存在。"""
    if not settings.release_lambda_arn:
        raise SmokeCheckError("缺少 RELEASE_LAMBDA_ARN")

    result = _aws_client("lambda", settings.aws_region).get_function_configuration(
        FunctionName=settings.release_lambda_arn
    )
    if result.get("State") not in (None, "Active"):
        raise SmokeCheckError("逾時處理 Lambda 目前不是 Active 狀態")


async def check_database(settings: Settings) -> None:
    """使用正式後端的連線池查詢 PostgreSQL 版本和必要資料表，不寫入資料。"""
    pool = await create_pool(settings)
    try:
        async with pool.acquire(timeout=settings.db_connect_timeout_seconds) as connection:
            version = await connection.fetchval("SHOW server_version")
            missing_tables = []
            for table in _REQUIRED_TABLES:
                exists = await connection.fetchval("SELECT to_regclass($1)", f"public.{table}")
                if exists is None:
                    missing_tables.append(table)

        if not str(version).startswith("16"):
            raise SmokeCheckError("資料庫不是預期的 PostgreSQL 16")
        if missing_tables:
            raise SmokeCheckError("缺少資料表，請先執行 migration：" + ", ".join(missing_tables))
    finally:
        await pool.close()


async def check_redis(settings: Settings) -> None:
    """透過後端 Redis 服務對唯一測試頻道發布訊息，再訂閱並驗證收到的內容。"""
    service = RedisRealtimeService(settings)
    pubsub = None
    try:
        # 使用不符合 geohash 格式的唯一名稱，避免正常 WebSocket 使用者收到測試訊息。
        test_area = f"smoke_{secrets.token_hex(6)}"
        listing_id = 2_000_000_000 + secrets.randbelow(1_000_000_000)
        pubsub = await service.create_pubsub()
        await service.subscribe(pubsub, {test_area})

        # 等 Redis 完成訂閱後再發布，避免測試事件早於訂閱抵達。
        await asyncio.sleep(0.5)
        await service.publish_listing_update(
            listing_id=listing_id,
            geohash5=test_area,
            remaining=1,
            status="active",
            version=1,
        )

        # 限時等待後端服務從 Redis 訂閱連線讀回自己的測試事件。
        message = await asyncio.wait_for(service.listen(pubsub).__anext__(), timeout=5)
        event = json.loads(message)
        if event.get("type") != "listing_update" or event.get("listing_id") != listing_id:
            raise SmokeCheckError("Redis 收到的事件內容與剛發布的測試事件不符")
    finally:
        if pubsub is not None:
            await service.close_pubsub(pubsub)
        await service.close()


async def main() -> int:
    """依序檢查後端和服務連線；全部成功回傳 0，任一失敗回傳 1。"""
    print("SaveBite Learner Lab 服務連線檢查開始（不建立使用者、不寄信、不寫入照片或資料列）")
    try:
        settings = Settings()
    except Exception as error:  # 避免 Pydantic 錯誤內容意外包含環境設定值。
        _print_result("讀取後端環境設定", SmokeCheckError(f"設定無效：{type(error).__name__}"))
        return 1

    failures = 0

    # 同步檢查各 AWS API；逐項捕捉錯誤，讓一次執行能列出多個問題。
    synchronous_checks = (
        ("EC2 上 FastAPI /health", check_application_health),
        ("FastAPI 公開貼文查詢與 RDS", check_public_listings_api),
        ("AWS Instance Profile 身分", lambda: check_aws_identity(settings)),
        ("Cognito 公開 JWKS 網址", lambda: check_cognito_public_keys(settings)),
        ("SNS 新貼文 Topic（唯讀）", lambda: check_sns_topic(settings)),
        ("EventBridge Scheduler 群組（唯讀）", lambda: check_scheduler_group(settings)),
        ("逾時處理 Lambda（唯讀）", lambda: check_release_lambda(settings)),
    )
    for name, check in synchronous_checks:
        try:
            check()
            failures += not _print_result(name)
        except Exception as error:  # 顯示安全摘要並繼續其他獨立檢查。
            failures += not _print_result(name, error)

    # 資料庫與 Redis 使用非同步 client，直接走正式服務所使用的程式庫。
    asynchronous_checks = (
        ("RDS PostgreSQL 連線與 Schema", check_database),
        ("Redis 後端 Pub/Sub 發布與接收", check_redis),
        ("S3 Bucket 與後端上傳表單", check_s3_bucket_and_upload_form),
    )
    for name, check in asynchronous_checks:
        try:
            await check(settings)
            failures += not _print_result(name)
        except Exception as error:
            failures += not _print_result(name, error)

    passed = len(synchronous_checks) + len(asynchronous_checks) - failures
    print(f"檢查完成：{passed} 項通過，{failures} 項失敗。")
    print("注意：本程式不會寄 SNS Email、建立 Scheduler、建立 Cognito 使用者或實際上傳照片。")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
