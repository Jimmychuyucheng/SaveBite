"""測試 SNS service 的建立／更新訂閱邏輯；不連 AWS。"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from botocore.exceptions import ClientError

from app.config import Settings
from app.services.sns import SNSNotificationService, SNSUnavailableError

_TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:savebite-new-listings"


class FakeSNSClient:
    """記錄 boto3 SNS 呼叫，並可模擬 API 錯誤。"""

    def __init__(
        self,
        *,
        error: Exception | None = None,
        subscription_arn: str = "pending confirmation",
        pending: str | None = "false",
        attributes_error: Exception | None = None,
    ) -> None:
        self.error = error
        self.subscription_arn = subscription_arn
        self.pending = pending
        self.attributes_error = attributes_error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def subscribe(self, **kwargs: Any) -> dict[str, str]:
        """模擬 SNS Subscribe，首次 Email 訂閱等待使用者確認。"""
        self.calls.append(("subscribe", kwargs))
        if self.error:
            raise self.error
        return {"SubscriptionArn": self.subscription_arn}

    def get_subscription_attributes(self, **kwargs: Any) -> dict[str, Any]:
        """模擬 SNS 回報 Email 是否已確認。"""
        self.calls.append(("get_subscription_attributes", kwargs))
        if self.attributes_error:
            raise self.attributes_error
        attributes = {"PendingConfirmation": self.pending} if self.pending else {}
        return {"Attributes": attributes}

    def list_subscriptions_by_topic(self, **kwargs: Any) -> dict[str, Any]:
        """模擬 SNS 訂閱清單的分頁結果。"""
        self.calls.append(("list_subscriptions_by_topic", kwargs))
        return {"Subscriptions": getattr(self, "subscriptions", [])}

    def set_subscription_attributes(self, **kwargs: Any) -> dict[str, str]:
        """模擬更新既有訂閱的 filter policy 屬性。"""
        self.calls.append(("set_subscription_attributes", kwargs))
        if self.error:
            raise self.error
        return {}

    def publish(self, **kwargs: Any) -> dict[str, str]:
        """模擬 SNS Publish，回傳假訊息編號。"""
        self.calls.append(("publish", kwargs))
        if self.error:
            raise self.error
        return {"MessageId": "fake-message-id"}


def make_service(client: FakeSNSClient) -> SNSNotificationService:
    """建立注入假 SNS client 的 service，避免 AWS 憑證或網路需求。"""
    settings = Settings(
        database_url="postgresql://savebite:test@localhost:5432/savebite",
        aws_region="us-east-1",
        sns_topic_arn=_TOPIC_ARN,
    )
    return SNSNotificationService(settings, sns_client=client)


def test_new_email_subscription_sets_topic_endpoint_and_filter_policy() -> None:
    """確認首次訂閱使用指定 Topic、Email 和 MessageAttributes filter policy。"""
    client = FakeSNSClient()
    service = make_service(client)

    subscription_arn, needs_confirmation = asyncio.run(
        service.apply_email_subscription(
            email="user@example.test",
            previous_subscription_arn=None,
            filter_policy={"geohash5": ["wsqqq"], "food_type": ["bread"]},
        )
    )

    assert subscription_arn == "pending confirmation"
    assert needs_confirmation is True
    operation, params = client.calls[0]
    assert operation == "subscribe"
    assert params["TopicArn"] == _TOPIC_ARN
    assert params["Protocol"] == "email"
    assert params["Endpoint"] == "user@example.test"
    assert params["Attributes"]["FilterPolicyScope"] == "MessageAttributes"
    assert json.loads(params["Attributes"]["FilterPolicy"]) == {
        "geohash5": ["wsqqq"],
        "food_type": ["bread"],
    }


def test_existing_subscription_updates_filter_without_new_subscribe() -> None:
    """確認已確認的訂閱沿用 ARN，分別更新 scope 和 filter policy。"""
    client = FakeSNSClient()
    service = make_service(client)
    existing_arn = "arn:aws:sns:us-east-1:123456789012:sub"

    subscription_arn, needs_confirmation = asyncio.run(
        service.apply_email_subscription(
            email="user@example.test",
            previous_subscription_arn=existing_arn,
            filter_policy={"geohash5": ["wsqqq"]},
        )
    )

    assert subscription_arn == existing_arn
    assert needs_confirmation is False
    assert len(client.calls) == 3
    assert [operation for operation, _ in client.calls] == [
        "set_subscription_attributes",
        "set_subscription_attributes",
        "get_subscription_attributes",
    ]
    assert client.calls[0][1]["AttributeName"] == "FilterPolicyScope"
    assert client.calls[0][1]["AttributeValue"] == "MessageAttributes"
    assert json.loads(client.calls[1][1]["AttributeValue"]) == {"geohash5": ["wsqqq"]}


@pytest.mark.parametrize("pending, expected", [("true", True), ("false", False)])
def test_subscription_arn_uses_actual_confirmation_status(pending: str, expected: bool) -> None:
    """SNS 即使回傳 ARN，也必須查詢屬性才能知道是否已確認。"""
    arn = "arn:aws:sns:us-east-1:123456789012:topic:subscription"
    client = FakeSNSClient(subscription_arn=arn, pending=pending)
    result = asyncio.run(
        make_service(client).apply_email_subscription(
            email="user@example.test",
            previous_subscription_arn=None,
            filter_policy={"geohash5": ["wsqqq"]},
        )
    )
    assert result == (arn, expected)
    assert client.calls[-1] == ("get_subscription_attributes", {"SubscriptionArn": arn})


def test_existing_pending_subscription_still_requires_confirmation() -> None:
    """已存 ARN 但尚未點信時，更新偏好後仍回報需要確認。"""
    client = FakeSNSClient(pending="true")
    arn = "arn:aws:sns:us-east-1:123456789012:topic:subscription"
    result = asyncio.run(
        make_service(client).apply_email_subscription(
            email="user@example.test",
            previous_subscription_arn=arn,
            filter_policy={"geohash5": ["wsqqq"]},
        )
    )
    assert result == (arn, True)
    assert not any(operation == "subscribe" for operation, _ in client.calls)


@pytest.mark.parametrize("pending", ["true", "false"])
def test_status_checks_without_changing_subscription(pending: str) -> None:
    """重新檢查只讀取 SNS，不建立訂閱或更改篩選條件。"""
    client = FakeSNSClient(pending=pending)
    arn = "arn:aws:sns:us-east-1:123456789012:topic:subscription"
    result = asyncio.run(make_service(client).confirmation_status("user@example.test", arn))
    assert result is (pending == "true")
    assert [operation for operation, _ in client.calls] == ["get_subscription_attributes"]


def test_pending_confirmation_marker_from_sns_list() -> None:
    """SNS 清單的 PendingConfirmation 不應當成正式 ARN 查詢。"""
    client = FakeSNSClient()
    client.subscriptions = [
        {
            "Protocol": "email",
            "Endpoint": "user@example.test",
            "SubscriptionArn": "PendingConfirmation",
        }
    ]
    result = asyncio.run(make_service(client).confirmation_status("user@example.test", None))
    assert result is True
    assert [operation for operation, _ in client.calls] == ["list_subscriptions_by_topic"]


def test_recovers_existing_email_subscription_after_database_reset() -> None:
    """RDS 遺失 ARN 時找回相同 Email，更新原訂閱並回報真正狀態。"""
    arn = "arn:aws:sns:us-east-1:123456789012:topic:subscription"
    conflict = ClientError(
        {
            "Error": {
                "Code": "InvalidParameter",
                "Message": (
                    "Invalid parameter: Attributes Reason: "
                    "Subscription already exists with different attributes"
                ),
            }
        },
        "Subscribe",
    )
    client = FakeSNSClient(error=conflict, pending="false")
    client.subscriptions = [
        {"Protocol": "email", "Endpoint": "other@example.test", "SubscriptionArn": "other"},
        {"Protocol": "email", "Endpoint": "user@example.test", "SubscriptionArn": arn},
    ]

    # 只有 Subscribe 模擬衝突，更新屬性仍可成功。
    def subscribe_conflict(**kwargs: Any) -> dict[str, str]:
        raise conflict

    client.subscribe = subscribe_conflict
    client.error = None
    result = asyncio.run(
        make_service(client).apply_email_subscription(
            email="user@example.test",
            previous_subscription_arn=None,
            filter_policy={"geohash5": ["wsqqq"]},
        )
    )
    assert result == (arn, False)
    updates = [params for op, params in client.calls if op == "set_subscription_attributes"]
    assert len(updates) == 2
    assert all(params["SubscriptionArn"] == arn for params in updates)


def test_deleted_subscription_is_recreated() -> None:
    """資料庫保留已刪除的 SNS 編號時，重新建立訂閱。"""
    arn = "arn:aws:sns:us-east-1:123456789012:topic:new"
    client = FakeSNSClient(subscription_arn=arn, pending="true")

    def missing_subscription(**kwargs: Any) -> dict[str, str]:
        raise ClientError({"Error": {"Code": "NotFound"}}, "SetSubscriptionAttributes")

    client.set_subscription_attributes = missing_subscription
    result = asyncio.run(
        make_service(client).apply_email_subscription(
            email="user@example.test",
            previous_subscription_arn="old-arn",
            filter_policy={"geohash5": ["wsqqq"]},
        )
    )
    assert result == (arn, True)
    assert any(operation == "subscribe" for operation, _ in client.calls)


@pytest.mark.parametrize("missing", [True, False])
def test_confirmation_lookup_failure_is_not_reported_as_confirmed(missing: bool) -> None:
    """查詢失敗或缺少屬性時回報服務錯誤，避免誤判已確認。"""
    error = ClientError({"Error": {"Code": "AuthorizationError"}}, "GetSubscriptionAttributes")
    client = FakeSNSClient(
        subscription_arn="arn:aws:sns:us-east-1:123456789012:topic:subscription",
        pending=None,
        attributes_error=None if missing else error,
    )
    with pytest.raises(SNSUnavailableError):
        asyncio.run(
            make_service(client).apply_email_subscription(
                email="user@example.test",
                previous_subscription_arn=None,
                filter_policy={"geohash5": ["wsqqq"]},
            )
        )


def test_sns_client_error_is_converted_to_safe_service_error() -> None:
    """確認 AWS SDK 錯誤不會把內部回應文字直接傳給 API 使用者。"""
    client = FakeSNSClient(
        error=ClientError(
            {"Error": {"Code": "AuthorizationError", "Message": "details"}},
            "Subscribe",
        )
    )
    service = make_service(client)

    with pytest.raises(SNSUnavailableError):
        asyncio.run(
            service.apply_email_subscription(
                email="user@example.test",
                previous_subscription_arn=None,
                filter_policy={"geohash5": ["wsqqq"]},
            )
        )


def test_publish_new_listing_sends_topic_message_and_filter_attributes() -> None:
    """確認新貼文寄到共用 Topic，並帶上訂閱篩選所需的兩項屬性。"""
    client = FakeSNSClient()
    service = make_service(client)
    pickup_start = datetime(2026, 12, 14, 10, tzinfo=UTC)
    pickup_end = datetime(2026, 12, 14, 12, tzinfo=UTC)

    message_id = asyncio.run(
        service.publish_new_listing(
            listing_id=81,
            title="今日麵包組",
            food_type="bread",
            geohash5="wsqqq",
            description="當日出爐",
            price=50,
            original_price=100,
            pickup_start=pickup_start,
            pickup_end=pickup_end,
        )
    )

    assert message_id == "fake-message-id"
    operation, params = client.calls[0]
    assert operation == "publish"
    assert params["TopicArn"] == _TOPIC_ARN
    assert params["Subject"] == "SaveBite 新貼文：今日麵包組"
    assert "今日麵包組" in params["Message"]
    assert params["MessageAttributes"] == {
        "geohash5": {"DataType": "String", "StringValue": "wsqqq"},
        "food_type": {"DataType": "String", "StringValue": "bread"},
    }


def test_publish_client_error_is_converted_to_safe_service_error() -> None:
    """確認 SNS Publish 權限或服務錯誤轉成不洩漏 AWS 詳情的錯誤。"""
    client = FakeSNSClient(
        error=ClientError(
            {"Error": {"Code": "AuthorizationError", "Message": "details"}},
            "Publish",
        )
    )
    service = make_service(client)

    with pytest.raises(SNSUnavailableError):
        asyncio.run(
            service.publish_new_listing(
                listing_id=81,
                title="今日麵包組",
                food_type="bread",
                geohash5="wsqqq",
                description=None,
                price=50,
                original_price=None,
                pickup_start=datetime(2026, 12, 14, 10, tzinfo=UTC),
                pickup_end=datetime(2026, 12, 14, 12, tzinfo=UTC),
            )
        )
