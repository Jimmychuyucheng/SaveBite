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

    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def subscribe(self, **kwargs: Any) -> dict[str, str]:
        """模擬 SNS Subscribe，首次 Email 訂閱等待使用者確認。"""
        self.calls.append(("subscribe", kwargs))
        if self.error:
            raise self.error
        return {"SubscriptionArn": "pending confirmation"}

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
    assert len(client.calls) == 2
    assert all(operation == "set_subscription_attributes" for operation, _ in client.calls)
    assert client.calls[0][1]["AttributeName"] == "FilterPolicyScope"
    assert client.calls[0][1]["AttributeValue"] == "MessageAttributes"
    assert json.loads(client.calls[1][1]["AttributeValue"]) == {"geohash5": ["wsqqq"]}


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
