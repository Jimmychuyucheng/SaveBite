"""EventBridge Scheduler 一次性排程管理（建立、更新、取消）。

對齊 docs/ARCHITECTURE.md §6.1–§6.3、§6.11 與 docs/CONSOLE_SETUP.md §7：
- 排程名稱固定為 `reservation-{id}`、`listing-{id}`（群組預設 `savebite`）
- 觸發時間統一延後 1 分鐘（避免時鐘誤差早於 hold_until / pickup_end 觸發）
- `ActionAfterCompletion=DELETE`（執行後自動刪除，不累積舊排程）
- 呼叫端應在資料庫交易 COMMIT 之後才呼叫本服務；所有方法皆採最佳努力（best-effort），
  即使 Scheduler API 暫時異常也不會讓主 API 回 500（仍有每 5 分鐘安全網掃描補救）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.config import Settings

logger = logging.getLogger(__name__)

# 延後 1 分鐘觸發，避免系統時鐘誤差讓 Lambda 早於到期時間執行
_TRIGGER_DELAY = timedelta(minutes=1)
_DEFAULT_MAX_RETRIES = 3


def reservation_schedule_name(reservation_id: int) -> str:
    """預約逾時釋出排程名稱。"""
    return f"reservation-{reservation_id}"


def listing_schedule_name(listing_id: int) -> str:
    """貼文到期下架排程名稱。"""
    return f"listing-{listing_id}"


def format_at_expression(run_at: datetime) -> str:
    """將時間轉為 EventBridge Scheduler `at(yyyy-mm-ddThh:mm:ss)`（UTC，不含時區後綴）。"""
    if run_at.tzinfo is None:
        utc_dt = run_at.replace(tzinfo=UTC)
    else:
        utc_dt = run_at.astimezone(UTC)
    return f"at({utc_dt.strftime('%Y-%m-%dT%H:%M:%S')})"


def _error_code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


class SchedulerService:
    """封裝 EventBridge Scheduler 建立、更新與刪除操作。"""

    def __init__(
        self,
        settings: Settings,
        *,
        client: Any | None = None,
        max_create_attempts: int = _DEFAULT_MAX_RETRIES,
    ) -> None:
        self._settings = settings
        self._client = client
        self._max_create_attempts = max(1, max_create_attempts)

    @property
    def is_configured(self) -> bool:
        """是否已具備建立排程所需的全部 AWS 設定（本機未建 runtime stack 時可能為空）。"""
        return bool(
            self._settings.release_lambda_arn
            and self._settings.scheduler_role_arn
            and self._settings.scheduler_dlq_arn
        )

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = boto3.client(
                "scheduler",
                region_name=self._settings.aws_region,
                config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}),
            )
        return self._client

    def _build_schedule_kwargs(
        self,
        *,
        name: str,
        run_at: datetime,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "Name": name,
            "GroupName": self._settings.scheduler_group,
            "ScheduleExpression": format_at_expression(run_at),
            "ScheduleExpressionTimezone": "UTC",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "ActionAfterCompletion": "DELETE",
            "Target": {
                "Arn": self._settings.release_lambda_arn,
                "RoleArn": self._settings.scheduler_role_arn,
                "Input": json.dumps(payload, separators=(",", ":")),
                "RetryPolicy": {
                    "MaximumRetryAttempts": 2,
                    "MaximumEventAgeInSeconds": 3600,
                },
                "DeadLetterConfig": {
                    "Arn": self._settings.scheduler_dlq_arn,
                },
            },
        }

    def _create_schedule(self, *, name: str, run_at: datetime, payload: dict[str, Any]) -> bool:
        if not self.is_configured:
            logger.warning(
                "Scheduler 未設定完整（缺少 Lambda/Role/DLQ ARN），略過建立排程 %s", name
            )
            return False

        kwargs = self._build_schedule_kwargs(name=name, run_at=run_at, payload=payload)
        client = self._get_client()

        for attempt in range(1, self._max_create_attempts + 1):
            try:
                client.create_schedule(**kwargs)
                return True
            except ClientError as exc:
                if _error_code(exc) == "ConflictException":
                    # 名稱固定，已存在視為冪等成功（ARCHITECTURE.md §6）
                    return True
                logger.warning(
                    "建立排程 %s 失敗（第 %d/%d 次）：%r",
                    name,
                    attempt,
                    self._max_create_attempts,
                    exc,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "建立排程 %s 發生例外（第 %d/%d 次）：%r",
                    name,
                    attempt,
                    self._max_create_attempts,
                    exc,
                )

        logger.error(
            "建立排程 %s 連續失敗 %d 次，改由每 5 分鐘安全網掃描補救",
            name,
            self._max_create_attempts,
        )
        return False

    def _delete_schedule(self, *, name: str) -> bool:
        if not self.is_configured:
            logger.debug("Scheduler 未設定完整，略過刪除排程 %s", name)
            return False

        client = self._get_client()
        try:
            client.delete_schedule(Name=name, GroupName=self._settings.scheduler_group)
            return True
        except ClientError as exc:
            if _error_code(exc) == "ResourceNotFoundException":
                # 可能已觸發並自動刪除，或原本就沒建立，視為正常
                return True
            logger.warning("刪除排程 %s 失敗（Lambda 具冪等性，不影響正確性）：%r", name, exc)
            return False
        except Exception as exc:  # noqa: BLE001
            logger.warning("刪除排程 %s 發生例外：%r", name, exc)
            return False

    # ---------- 公開同步 API ----------

    def schedule_reservation_release(self, reservation_id: int, hold_until: datetime) -> bool:
        """建立預約逾時釋出排程 `reservation-{id}`（時間＝hold_until + 1 分鐘）。"""
        return self._create_schedule(
            name=reservation_schedule_name(reservation_id),
            run_at=hold_until + _TRIGGER_DELAY,
            payload={"reservation_id": reservation_id},
        )

    def cancel_reservation_release(self, reservation_id: int) -> bool:
        """取消預約逾時釋出排程（使用者取消預約或店家核銷後呼叫）。"""
        return self._delete_schedule(name=reservation_schedule_name(reservation_id))

    def schedule_listing_expiration(self, listing_id: int, pickup_end: datetime) -> bool:
        """建立貼文到期下架排程 `listing-{id}`（時間＝pickup_end + 1 分鐘）。"""
        return self._create_schedule(
            name=listing_schedule_name(listing_id),
            run_at=pickup_end + _TRIGGER_DELAY,
            payload={"listing_id": listing_id},
        )

    def reschedule_listing_expiration(self, listing_id: int, new_pickup_end: datetime) -> bool:
        """更新貼文到期下架排程（PATCH 延後 pickup_end 時呼叫，§6.11）。"""
        name = listing_schedule_name(listing_id)
        if not self.is_configured:
            logger.warning("Scheduler 未設定完整，略過更新排程 %s", name)
            return False

        kwargs = self._build_schedule_kwargs(
            name=name,
            run_at=new_pickup_end + _TRIGGER_DELAY,
            payload={"listing_id": listing_id},
        )
        client = self._get_client()
        try:
            client.update_schedule(**kwargs)
            return True
        except ClientError as exc:
            if _error_code(exc) == "ResourceNotFoundException":
                return self._create_schedule(
                    name=name,
                    run_at=new_pickup_end + _TRIGGER_DELAY,
                    payload={"listing_id": listing_id},
                )
            logger.error("更新排程 %s 失敗：%r", name, exc)
            return False
        except Exception as exc:  # noqa: BLE001
            logger.error("更新排程 %s 發生例外：%r", name, exc)
            return False

    def cancel_listing_expiration(self, listing_id: int) -> bool:
        """取消貼文到期下架排程（例如貼文提前下架 withdrawn 時）。"""
        return self._delete_schedule(name=listing_schedule_name(listing_id))

    # ---------- FastAPI async 包裝（避免阻塞事件迴圈） ----------

    async def schedule_reservation_release_async(
        self, reservation_id: int, hold_until: datetime
    ) -> bool:
        return await asyncio.to_thread(
            self.schedule_reservation_release, reservation_id, hold_until
        )

    async def cancel_reservation_release_async(self, reservation_id: int) -> bool:
        return await asyncio.to_thread(self.cancel_reservation_release, reservation_id)

    async def schedule_listing_expiration_async(
        self, listing_id: int, pickup_end: datetime
    ) -> bool:
        return await asyncio.to_thread(self.schedule_listing_expiration, listing_id, pickup_end)

    async def reschedule_listing_expiration_async(
        self, listing_id: int, new_pickup_end: datetime
    ) -> bool:
        return await asyncio.to_thread(
            self.reschedule_listing_expiration, listing_id, new_pickup_end
        )

    async def cancel_listing_expiration_async(self, listing_id: int) -> bool:
        return await asyncio.to_thread(self.cancel_listing_expiration, listing_id)
