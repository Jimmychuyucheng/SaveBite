# db

SaveBite 獨立的資料庫管理模組（PostgreSQL 16 Schema 遷移、防超賣交易核心、開放資料匯入與模擬資料生成），以 `uv` 獨立管理相依套件，不依賴 `backend/`。

## 目錄結構

```
db/
├── migrations/          # SQL 遷移檔與冪等執行器
│   ├── 001_initial_schema.sql
│   └── runner.py
├── transactions/        # 防超賣與預約生命週期原子交易核心、Geohash 工具
│   ├── core.py
│   └── geohash.py
├── seed/                # 觀光署餐飲開放資料匯入與模擬資料生成
│   ├── import_open_data.py
│   ├── generate_mock_data.py
│   └── sample_restaurants.json
└── tests/               # 單元測試與 PostgreSQL 整合／併發測試
```

## 本機執行

先在 repo 根目錄確認 `.env` 已設定 `DATABASE_URL` 且已啟動 `docker compose up -d`。

```bash
cd db
uv sync

# 1. 套用所有尚未執行的 SQL 遷移（冪等，可重複執行）
uv run python -m migrations.runner

# 2. 匯入觀光署餐飲開放資料（先用內建範例檔；真實資料改指 restaurant_C_f.json）
uv run python -m seed.import_open_data --input seed/sample_restaurants.json
# 支援縣市篩選與筆數限制（自動相容「台/臺」）：
# uv run python -m seed.import_open_data --input /path/to/restaurant_C_f.json --city 臺中市 --limit 500

# 3. 生成模擬剩食貼文、1,000 位決定性壓測使用者與壓測目標貼文
uv run python -m seed.generate_mock_data --listings 100 --loadtest-users 1000 --hot-listing-qty 10
# 若要同時輸出 UUID 清單給 k6 壓測腳本：
# uv run python -m seed.generate_mock_data --export-users-json ../load-tests/users.json
```

## 交易核心介面（`transactions`）

供後端 API（FastAPI）與逾時釋出 Lambda 共用，所有操作皆為原子條件 `UPDATE`（對齊 `docs/ARCHITECTURE.md` §6.1–§6.3、§6.11）：

- `reserve_listing`：原子扣減庫存並寫入預約紀錄（單人重複預約時整筆 ROLLBACK）
- `pickup_reservation`：店家驗證取餐碼核銷
- `cancel_reservation`：使用者取消預約並原子加回庫存
- `release_expired_reservation`：冪等逾時釋出（排程提早觸發時拋出 `EarlyTriggerError` 供 Lambda 重試）
- `expire_listing`：冪等貼文到期下架
- `adjust_listing_quantity`：店家調整貼文總份數與剩餘份數
- `find_overdue_reservation_ids` / `find_overdue_listing_ids`：安全網掃描查詢
- `reserve_listing_naive`（僅實驗三對照用）：先 `SELECT` 再無條件 `UPDATE` 的天真寫法，操作隔離表 `exp_naive_listings` / `exp_naive_reservations`（`002_experiment_naive_tables.sql`），不影響正式表防線。

### 實驗三：Naive vs. Atomic 直接對照基準

```bash
cd db
uv run python -m transactions.benchmark_oversell --users 100 --qty 10 --pool-size 20
```

## 測試與 lint

```bash
cd db
uv run pytest -v          # 含 50 人同時搶 10 份的 0 超賣併發測試
uv run ruff check .
uv run ruff format --check .
```

## AWS EC2（Session Manager）執行方式

`scripts/package-backend.sh` 會將 `backend/` 與 `db/` 一併打包部署至 EC2 的 `/opt/savebite/`，且 EC2 虛擬環境 `/opt/savebite/venv` 已含 `asyncpg`，可直接載入 `/etc/savebite/env`（含 RDS `DATABASE_URL`）執行遷移與匯入：

```bash
sudo bash -c '
  set -a && source /etc/savebite/env && set +a
  cd /opt/savebite/db
  /opt/savebite/venv/bin/python -m migrations.runner
  /opt/savebite/venv/bin/python -m seed.import_open_data --input seed/sample_restaurants.json
  /opt/savebite/venv/bin/python -m seed.generate_mock_data --listings 100 --loadtest-users 1000 --hot-listing-qty 10
'
```
