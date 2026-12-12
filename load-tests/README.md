# load-tests

SaveBite 的 k6 壓測腳本，對應 [ARCHITECTURE.md](../docs/ARCHITECTURE.md) §2 驗收指標與 §9 實驗一～三。

## 安裝 k6

```bash
# macOS
brew install k6
```

## 壓測腳本一覽

| 檔案 | 對應實驗 | 說明 |
|---|---|---|
| `oversell.js` | §2 驗收、§9 實驗三 | 1,000 人同時搶 10 份，驗證剛好 10 人成功（201）、990 人衝突（409）、超賣 0 次 |
| `availability.js` | §9 實驗一、二 | 以固定速率持續探測 `/health` 或 `/listings`，量測終止 EC2／關閉 AZ／RDS 容錯移轉期間的錯誤率與失敗時間點 |
| `throughput.js` | §9 實驗三 | 階梯式加壓測試查詢吞吐量（比較 1 台 vs. 2 台 EC2 的 RPS 與 p95 延遲） |

> 壓測報告預設印在終端機（stdout）；若要另存 JSON 摘要檔，請先建立 `results/` 目錄並加上 `-e SUMMARY_FILE=./results/<檔名>.json`（`load-tests/results/` 已在 `.gitignore` 中排除，不會提交進 git）。

---

## 1. 防超賣壓測（`oversell.js`）

### 事前準備

1. 後端必須以 `APP_ENV=loadtest` 啟動（才會接受 `X-Loadtest-User-Id` header，見 §7.1）。
2. 在 `db/` 預先建立 1,000 位壓測使用者與目標貼文，並匯出使用者 UUID 清單：

```bash
mkdir -p load-tests/results
cd db
uv run python -m seed.generate_mock_data \
  --listings 20 \
  --loadtest-users 1000 \
  --hot-listing-qty 10 \
  --export-users-json ../load-tests/results/users.json
# 記下輸出的 hot_listing_id
```

### 執行壓測

```bash
cd load-tests
k6 run \
  -e BASE_URL=http://localhost:8000 \
  -e LISTING_ID=<hot_listing_id> \
  -e EXPECTED_QTY=10 \
  -e VUS=1000 \
  -e USERS_FILE=./results/users.json \
  oversell.js
```

驗收標準：
- `reserve_success_201` 剛好等於 `EXPECTED_QTY`（10）
- `reserve_error_other` 等於 0
- `teardown` 查詢該貼文最終 `remaining=0`、`status=sold_out`

### 實驗三：Naive Baseline 對照

- 若後端已掛載實驗三對照端點（`/loadtest/naive/listings/{id}/reservations`），可在上方指令加上 `-e STRATEGY=naive` 以 k6 直接對比超賣次數。
- 若要在資料庫層直接比較 `naive` vs. `atomic`（本機或 AWS EC2 Session Manager 皆可直接跑），請在 `db/` 執行：
  ```bash
  cd db
  uv run python -m transactions.benchmark_oversell --users 100 --qty 10 --pool-size 20
  ```

---

## 2. 高可用與故障恢復探測（`availability.js`）

```bash
cd load-tests

# 實驗一：運算層／AZ 故障（runtime stack 需設 NatGatewayCount=2）
k6 run \
  -e BASE_URL=http://<ALB_DNS> \
  -e MODE=health \
  -e RATE=10 \
  -e DURATION=5m \
  --out json=results/availability-raw.json \
  availability.js

# 實驗二：資料層／RDS 容錯移轉（runtime stack 需設 RdsMultiAz=true, NatGatewayCount=2）
k6 run \
  -e BASE_URL=http://<ALB_DNS> \
  -e MODE=listings \
  -e RATE=10 \
  -e DURATION=6m \
  --out json=results/rds-failover-raw.json \
  availability.js
```

所有失敗請求會即時印出 `[FAIL] <ISO 時間> status=...`，方便精確計算中斷起訖秒數。

---

## 3. 吞吐量基準壓測（`throughput.js`）

```bash
cd load-tests
k6 run \
  -e BASE_URL=http://<ALB_DNS> \
  -e MAX_VUS=100 \
  throughput.js
```
