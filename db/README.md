# db

SaveBite 獨立的資料庫管理模組（PostgreSQL 16 Schema 遷移與後續資料工具），以 `uv` 獨立管理相依套件，不依賴 `backend/`。

## 資料表概覽（依 `docs/ARCHITECTURE.md` §5 定案規格）

- `users`：使用者（主鍵為 Cognito `sub` UUID）
- `stores`：店家（開放資料匯入 `source = 'open_data'` 或提供者註冊 `source = 'user'`，含 `geohash5`）
- `listings`：剩食貼文（含 `remaining >= 0` 防線與樂觀版本號 `version`）
- `reservations`：預約紀錄（含部分唯一索引 `reservations_one_active_idx` 與安全網掃描索引 `reservations_held_until_idx`）
- `subscriptions`：區域通知訂閱（每人一筆 `user_id UNIQUE`，對應 SNS filter policy）

## 本機執行

先在 repo 根目錄確認 `.env` 已設定 `DATABASE_URL` 且已啟動 `docker compose up -d`。

```bash
cd db
uv sync

# 套用所有尚未執行的 SQL 遷移（冪等，可重複執行）
uv run python -m migrations.runner

# 或手動指定連線字串
uv run python -m migrations.runner --database-url postgresql://user:pass@localhost:5432/savebite
```

## 測試與 lint

```bash
cd db
uv run pytest -v
uv run ruff check .
uv run ruff format --check .
```
