# lambda/release

SaveBite 逾時釋出預約、到期下架貼文與每 5 分鐘安全網掃描 Lambda（對齊 [ARCHITECTURE.md](../../docs/ARCHITECTURE.md) §6.3）。

- **Runtime**：Python 3.12（`uv` 獨立管理依賴，使用純 Python 驅動 `pg8000` 與 `redis`，無跨平台二進位打包問題）
- **Handler**：`index.handler`（對應 `infra/cloudformation/runtime.yaml` 的 `savebite-release`）

## 支援的事件格式

| 觸發來源 | Payload | 行為 |
|---|---|---|
| EventBridge Scheduler（`reservation-{id}`） | `{"reservation_id": 123}` | 冪等將逾時 `held` 預約改為 `released` 並加回庫存；若提早觸發（`hold_until > now()`）拋出 `EarlyTriggerError` 觸發 Lambda 非同步重試 |
| EventBridge Scheduler（`listing-{id}`） | `{"listing_id": 456}` | 冪等將到期貼文改為 `expired`；5 分鐘內提早觸發拋出 `EarlyTriggerError`，已被 PATCH 延後則正常結束 |
| EventBridge Rule（`savebite-sweep`，每 5 分鐘） | `{"type": "sweep"}` | 掃描超過 5 分鐘寬限期仍未處理的逾時預約與到期貼文（每次最多各 500 筆），逐筆執行相同冪等邏輯 |

DB 交易 COMMIT 後會以短逾時（0.5 秒）發布 `listing_update` 至 Redis `area:{geohash5}`；Redis 失敗僅記錄 WARNING，不影響釋出正確性。

## 搭配的後端排程管理（EventBridge Scheduler）

後端服務 [scheduler.py](../../backend/app/services/scheduler.py) 提供 `SchedulerService`，供預約／取消／核銷／發布與修改貼文 API 在 COMMIT 後呼叫：

- `schedule_reservation_release(reservation_id, hold_until)`：建立 `reservation-{id}`（時間＝`hold_until + 1 分鐘`）
- `cancel_reservation_release(reservation_id)`：取消 `reservation-{id}`（不存在視為成功）
- `schedule_listing_expiration(listing_id, pickup_end)`：建立 `listing-{id}`（時間＝`pickup_end + 1 分鐘`）
- `reschedule_listing_expiration(listing_id, new_pickup_end)`：更新 `listing-{id}`（不存在時自動改為建立）
- `cancel_listing_expiration(listing_id)`：取消 `listing-{id}`

## 本機測試與打包

```bash
# 1. 測試與 lint（有啟動 docker compose 與完成 db 遷移時會一併跑 PostgreSQL 整合測試）
cd lambda/release
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest -v

# 2. 本機試打包（驗證 zip 產物，不需 AWS 憑證）
cd ../..
scripts/package-lambda.sh --local-only
```

## 部署至 AWS

### 方式一：透過 CloudFormation 一次部署（推薦）

```bash
# 1. 分別打包上傳 backend/ + db/ 與 lambda/release/
scripts/package-backend.sh
scripts/package-lambda.sh

# 2. 建立 savebite-runtime（同時部署 EC2、RDS、自動執行 Migration 與正式 Lambda）
aws cloudformation create-stack --profile savebite-lab --region us-east-1 \
  --stack-name savebite-runtime \
  --template-body file://infra/cloudformation/runtime.yaml \
  --parameters ParameterKey=AppArtifactKey,ParameterValue=<AppArtifactKey> \
               ParameterKey=LambdaArtifactKey,ParameterValue=<LambdaArtifactKey> \
               ParameterKey=NatGatewayCount,ParameterValue=1 \
  --tags Key=project,Value=savebite
```

### 方式二：`savebite-runtime` 已存在時快速更新 Lambda

```bash
scripts/package-lambda.sh --deploy
```
