"""集中管理 SaveBite 新貼文 SNS Email 訂閱與篩選條件。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings

logger = logging.getLogger(__name__)
_PENDING_CONFIRMATION = "pending confirmation"


def _is_pending(arn: str) -> bool:
    """SNS 不同 API 可能回傳有空格或無空格的待確認文字。"""
    return arn.lower().replace(" ", "") == "pendingconfirmation"


class SNSConfigurationError(Exception):
    """後端沒有設定新貼文 Topic ARN，無法向 SNS 建立訂閱。"""


class SNSUnavailableError(Exception):
    """SNS API 暫時無法使用，或目前執行身分沒有足夠權限。"""


class SNSNotificationService:
    """用 SNS 管理 Email 訂閱，並發布符合訂閱篩選條件的新貼文通知。"""

    def __init__(self, settings: Settings, sns_client: Any | None = None) -> None:
        """保存設定；測試可注入假 SNS client，避免連線 AWS。"""
        self._settings = settings
        self._sns_client = sns_client

    def _get_client(self) -> Any:
        """第一次呼叫時才建立 boto3 SNS client，使用 AWS 標準憑證鏈。"""
        if self._sns_client is None:
            self._sns_client = boto3.client("sns", region_name=self._settings.aws_region)
        return self._sns_client

    def _get_topic_arn(self) -> str:
        """確認 Topic ARN 由環境設定提供，不把固定 ARN 寫死在程式裡。"""
        if not self._settings.sns_topic_arn:
            raise SNSConfigurationError("尚未設定 SNS_TOPIC_ARN")
        return self._settings.sns_topic_arn

    async def _needs_confirmation(self, client: Any, subscription_arn: str) -> bool:
        """向 SNS 查詢真正的確認狀態；有 ARN 不代表 Email 已確認。"""
        if _is_pending(subscription_arn):
            return True
        result = await asyncio.to_thread(
            client.get_subscription_attributes,
            SubscriptionArn=subscription_arn,
        )
        pending = result.get("Attributes", {}).get("PendingConfirmation")
        # 查不到狀態時回報服務錯誤，避免誤告使用者已完成確認。
        if pending not in ("true", "false"):
            raise SNSUnavailableError("無法取得 SNS 訂閱確認狀態")
        return pending == "true"

    async def _find_subscription(self, client: Any, topic_arn: str, email: str) -> str | None:
        """資料庫遺失 ARN 時，從同一 Topic 找回登入者的 Email 訂閱。"""
        token = None
        while True:
            params = {"TopicArn": topic_arn}
            if token:
                params["NextToken"] = token
            page = await asyncio.to_thread(client.list_subscriptions_by_topic, **params)
            for item in page.get("Subscriptions", []):
                if item.get("Protocol") == "email" and item.get("Endpoint") == email:
                    return item.get("SubscriptionArn")
            token = page.get("NextToken")
            if not token:
                return None

    async def _update_subscription(
        self, client: Any, subscription_arn: str, policy_json: str
    ) -> tuple[str, bool]:
        """更新原訂閱的篩選條件，再向 SNS 查詢是否已確認。"""
        await asyncio.to_thread(
            client.set_subscription_attributes,
            SubscriptionArn=subscription_arn,
            AttributeName="FilterPolicyScope",
            AttributeValue="MessageAttributes",
        )
        await asyncio.to_thread(
            client.set_subscription_attributes,
            SubscriptionArn=subscription_arn,
            AttributeName="FilterPolicy",
            AttributeValue=policy_json,
        )
        return subscription_arn, await self._needs_confirmation(client, subscription_arn)

    async def confirmation_status(self, email: str, subscription_arn: str | None) -> bool | None:
        """唯讀查詢目前確認狀態；找不到訂閱時回傳 None。"""
        topic = self._get_topic_arn()
        client = self._get_client()
        try:
            arn = subscription_arn
            if not arn or _is_pending(arn):
                arn = await self._find_subscription(client, topic, email)
            if not arn:
                return None
            return await self._needs_confirmation(client, arn)
        except (BotoCoreError, ClientError) as exc:
            raise SNSUnavailableError("無法查詢 SNS 訂閱狀態") from exc

    async def apply_email_subscription(
        self,
        *,
        email: str,
        previous_subscription_arn: str | None,
        filter_policy: dict[str, list[str]],
    ) -> tuple[str, bool]:
        """建立 Email 訂閱或更新既有 filter policy，回傳 ARN 與是否需確認信。

        SNS SDK 是同步呼叫，因此放到背景執行緒，不阻塞 FastAPI event loop。
        第一次訂閱會寄確認信；即使已有 ARN，仍須查詢確認狀態。
        """
        topic_arn = self._get_topic_arn()
        client = self._get_client()
        policy_json = json.dumps(filter_policy, separators=(",", ":"), sort_keys=True)

        try:
            if previous_subscription_arn and not _is_pending(previous_subscription_arn):
                try:
                    return await self._update_subscription(
                        client, previous_subscription_arn, policy_json
                    )
                except ClientError as exc:
                    # SNS 已刪除舊訂閱時，重新建立或找回；權限錯誤仍照常回報。
                    if exc.response.get("Error", {}).get("Code") not in (
                        "NotFound",
                        "NotFoundException",
                    ):
                        raise

            # 新訂閱時直接附上 filter policy；SNS 會寄確認信給 Email 使用者。
            try:
                result = await asyncio.to_thread(
                    client.subscribe,
                    TopicArn=topic_arn,
                    Protocol="email",
                    Endpoint=email,
                    ReturnSubscriptionArn=True,
                    Attributes={
                        "FilterPolicyScope": "MessageAttributes",
                        "FilterPolicy": policy_json,
                    },
                )
            except ClientError as exc:
                # RDS 重建後 SNS 可能仍保留舊訂閱。只針對這種衝突找回 ARN。
                message = str(exc.response.get("Error", {}).get("Message", ""))
                if "subscription already exists with different attributes" not in message.lower():
                    raise
                existing = await self._find_subscription(client, topic_arn, email)
                if not existing:
                    raise
                if _is_pending(existing):
                    # 清單只顯示待確認時，請 SNS 回傳該訂閱的 ARN。
                    result = await asyncio.to_thread(
                        client.subscribe,
                        TopicArn=topic_arn,
                        Protocol="email",
                        Endpoint=email,
                        ReturnSubscriptionArn=True,
                    )
                    existing = result.get("SubscriptionArn") or _PENDING_CONFIRMATION
                if _is_pending(existing):
                    return existing, True
                return await self._update_subscription(client, existing, policy_json)
            subscription_arn = result.get("SubscriptionArn") or _PENDING_CONFIRMATION
            needs_confirmation = await self._needs_confirmation(client, subscription_arn)
        except (BotoCoreError, ClientError) as exc:
            # 不記錄 Email、filter policy 或任何 AWS 回應細節，避免 Log 帶出個資。
            logger.warning("SNS Email 訂閱操作失敗：%s", type(exc).__name__)
            raise SNSUnavailableError("SNS 訂閱操作失敗") from exc

        return subscription_arn, needs_confirmation

    async def publish_new_listing(
        self,
        *,
        listing_id: int,
        title: str,
        food_type: str,
        geohash5: str,
        description: str | None,
        price: int,
        original_price: int | None,
        pickup_start: Any,
        pickup_end: Any,
    ) -> str:
        """把新貼文通知發到共用 Topic，回傳 SNS 的 MessageId。

        geohash5 和 food_type 是篩選屬性，不是每位使用者的 Subscription ARN；SNS
        會依每個 Email 訂閱自己的 filter policy 決定是否寄出通知。
        """
        topic_arn = self._get_topic_arn()
        client = self._get_client()
        subject = f"SaveBite 新貼文：{title}"[:100]
        message_lines = [
            "SaveBite 有一則新的剩食貼文。",
            f"貼文編號：{listing_id}",
            f"標題：{title}",
            f"食物類別：{food_type}",
            f"優惠價格：{price} 元",
        ]
        if original_price is not None:
            message_lines.append(f"原價格：{original_price} 元")
        message_lines.extend(
            [
                f"領取時間：{pickup_start.isoformat()} 至 {pickup_end.isoformat()}",
                f"說明：{description or '店家沒有提供額外說明'}",
                "請開啟 SaveBite 查看貼文詳情。",
            ]
        )

        try:
            result = await asyncio.to_thread(
                client.publish,
                TopicArn=topic_arn,
                Subject=subject,
                Message="\n".join(message_lines),
                MessageAttributes={
                    "geohash5": {"DataType": "String", "StringValue": geohash5},
                    "food_type": {"DataType": "String", "StringValue": food_type},
                },
            )
        except (BotoCoreError, ClientError) as exc:
            # 不記錄貼文內文或 AWS 回應，避免 Log 洩漏內容或內部細節。
            logger.warning("SNS 新貼文通知發布失敗：%s", type(exc).__name__)
            raise SNSUnavailableError("SNS 新貼文通知發布失敗") from exc

        return str(result.get("MessageId", ""))
