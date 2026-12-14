"""EventBridge Scheduler 服務單元測試（使用 fake boto3 client，不需連 AWS）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from botocore.exceptions import ClientError

from app.config import Settings
from app.services.scheduler import (
    SchedulerService,
    format_at_expression,
    listing_schedule_name,
    reservation_schedule_name,
)


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "SchedulerOp")


def _make_settings(*, configured: bool = True) -> Settings:
    if configured:
        return Settings(
            database_url="postgresql://savebite@localhost:5432/savebite",
            aws_region="us-east-1",
            release_lambda_arn="arn:aws:lambda:us-east-1:126811246350:function:savebite-release",
            scheduler_role_arn="arn:aws:iam::126811246350:role/LabRole",
            scheduler_group="savebite",
            scheduler_dlq_arn="arn:aws:sqs:us-east-1:126811246350:savebite-dlq",
        )
    return Settings(
        database_url="postgresql://savebite@localhost:5432/savebite",
        release_lambda_arn=None,
        scheduler_role_arn=None,
        scheduler_dlq_arn=None,
    )


class FakeSchedulerClient:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []
        self.deleted: list[dict[str, Any]] = []
        self.create_side_effects: list[Exception | None] = []
        self.update_side_effect: Exception | None = None
        self.delete_side_effect: Exception | None = None

    def create_schedule(self, **kwargs: Any) -> dict[str, Any]:
        if self.create_side_effects:
            exc = self.create_side_effects.pop(0)
            if exc is not None:
                raise exc
        self.created.append(kwargs)
        return {"ScheduleArn": f"arn:aws:scheduler:::schedule/{kwargs['Name']}"}

    def update_schedule(self, **kwargs: Any) -> dict[str, Any]:
        if self.update_side_effect is not None:
            raise self.update_side_effect
        self.updated.append(kwargs)
        return {"ScheduleArn": f"arn:aws:scheduler:::schedule/{kwargs['Name']}"}

    def delete_schedule(self, **kwargs: Any) -> dict[str, Any]:
        if self.delete_side_effect is not None:
            raise self.delete_side_effect
        self.deleted.append(kwargs)
        return {}


def test_format_at_expression_converts_timezone_to_utc():
    taipei = timezone(timedelta(hours=8))
    dt = datetime(2026, 12, 13, 14, 30, 45, tzinfo=taipei)
    assert format_at_expression(dt) == "at(2026-12-13T06:30:45)"
    assert reservation_schedule_name(42) == "reservation-42"
    assert listing_schedule_name(99) == "listing-99"


def test_schedule_reservation_adds_one_minute_delay_and_sets_dlq():
    fake = FakeSchedulerClient()
    svc = SchedulerService(_make_settings(), client=fake)
    hold_until = datetime(2026, 12, 13, 10, 0, 0, tzinfo=UTC)

    ok = svc.schedule_reservation_release(123, hold_until)
    assert ok is True
    assert len(fake.created) == 1
    req = fake.created[0]
    assert req["Name"] == "reservation-123"
    assert req["GroupName"] == "savebite"
    assert req["ScheduleExpression"] == "at(2026-12-13T10:01:00)"
    assert req["ScheduleExpressionTimezone"] == "UTC"
    assert req["FlexibleTimeWindow"] == {"Mode": "OFF"}
    assert req["ActionAfterCompletion"] == "DELETE"
    assert json.loads(req["Target"]["Input"]) == {"reservation_id": 123}
    assert req["Target"]["RetryPolicy"]["MaximumRetryAttempts"] == 2
    assert req["Target"]["DeadLetterConfig"]["Arn"].endswith(":savebite-dlq")


def test_create_conflict_and_delete_not_found_are_idempotent():
    fake = FakeSchedulerClient()
    fake.create_side_effects = [_client_error("ConflictException")]
    fake.delete_side_effect = _client_error("ResourceNotFoundException")
    svc = SchedulerService(_make_settings(), client=fake)

    assert svc.schedule_reservation_release(7, datetime(2026, 12, 13, 10, 0, tzinfo=UTC)) is True
    assert svc.cancel_reservation_release(7) is True


def test_create_retries_three_times_and_does_not_raise():
    fake = FakeSchedulerClient()
    fake.create_side_effects = [
        _client_error("ThrottlingException"),
        _client_error("ThrottlingException"),
        None,  # 第 3 次成功
    ]
    svc = SchedulerService(_make_settings(), client=fake, max_create_attempts=3)
    assert svc.schedule_listing_expiration(55, datetime(2026, 12, 13, 12, 0, tzinfo=UTC)) is True
    assert len(fake.created) == 1

    # 3 次都失敗時不拋例外，回傳 False 交給安全網掃描
    fake.create_side_effects = [
        _client_error("InternalServerException"),
        _client_error("InternalServerException"),
        _client_error("InternalServerException"),
    ]
    assert svc.schedule_listing_expiration(56, datetime(2026, 12, 13, 12, 0, tzinfo=UTC)) is False


def test_reschedule_falls_back_to_create_when_missing():
    fake = FakeSchedulerClient()
    fake.update_side_effect = _client_error("ResourceNotFoundException")
    svc = SchedulerService(_make_settings(), client=fake)

    ok = svc.reschedule_listing_expiration(88, datetime(2026, 12, 13, 15, 0, tzinfo=UTC))
    assert ok is True
    assert len(fake.created) == 1
    assert fake.created[0]["Name"] == "listing-88"
    assert fake.created[0]["ScheduleExpression"] == "at(2026-12-13T15:01:00)"


def test_unconfigured_scheduler_returns_false_gracefully():
    fake = FakeSchedulerClient()
    svc = SchedulerService(_make_settings(configured=False), client=fake)
    assert svc.is_configured is False
    assert svc.schedule_reservation_release(1, datetime(2026, 12, 13, 10, 0, tzinfo=UTC)) is False
    assert svc.cancel_reservation_release(1) is False
    assert fake.created == []
    assert fake.deleted == []
