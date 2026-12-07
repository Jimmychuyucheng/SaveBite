"""生成 SaveBite 模擬剩食貼文與壓測使用者資料。

觀光署餐飲資料庫僅包含店家基本資訊，本腳本負責：
1. 依既有 stores 隨機生成符合台灣情境的剩食貼文（listings）
2. 產生決定性 UUID 的壓測使用者（users，供 APP_ENV=loadtest 的 X-Loadtest-User-Id 使用）
3. 可選建立一筆高併發防超賣壓測專用的目標貼文（例如 10 份供 1,000 人搶）

用法（在 db/ 目錄）：
    uv run python -m seed.generate_mock_data --listings 100 --loadtest-users 1000 --seed 42
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import asyncpg

from migrations.runner import resolve_database_url

logger = logging.getLogger(__name__)

# 固定 namespace，讓壓測使用者 UUID 在本機、雲端、k6 之間完全可重現
_LOADTEST_UUID_NAMESPACE = UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")


@dataclass(frozen=True)
class FoodTemplate:
    """餐點模擬範本（food_type 與 ARCHITECTURE.md §6.9 對齊）。"""

    food_type: str
    titles: tuple[str, ...]
    original_price_range: tuple[int, int]
    descriptions: tuple[str, ...]
    conditions: tuple[str, ...]


FOOD_TEMPLATES: tuple[FoodTemplate, ...] = (
    FoodTemplate(
        food_type="bento",
        titles=(
            "今日晚餐愛心便當",
            "主廚特製低脂健康餐盒",
            "打烊前限量招牌排骨飯",
            "現做蔬食五穀餐盒",
            "會議多訂精緻便當",
        ),
        original_price_range=(90, 180),
        descriptions=(
            "當日現做尚未售完，食材新鮮，建議兩小時內食用完畢。",
            "活動結束剩餘全新未拆封餐盒，歡迎自備環保袋領取。",
            "打烊前惜食分享，口味隨機搭配。",
        ),
        conditions=(
            "請自備環保袋，現場出示取餐碼核銷",
            "每人限領 1 份，逾時自動釋出給下一位",
            "領取時請向櫃檯人員報取餐碼",
        ),
    ),
    FoodTemplate(
        food_type="bread",
        titles=(
            "今日現烤手作餐包組",
            "打烊惜食歐式麵包福袋",
            "全麥吐司與可頌組合",
            "職人酸種麵包切片包",
            "經典波羅與蔥花麵包袋",
        ),
        original_price_range=(80, 220),
        descriptions=(
            "當日下午出爐，室溫可放隔日早餐，烤過更香脆。",
            "內含 2～3 款人氣麵包，恕不挑款。",
            "當日未售完新鮮烘焙品，減少食物浪費。",
        ),
        conditions=(
            "現場出示取餐碼即可領取，建議自備購物袋",
            "無特殊條件，歡迎惜食夥伴前來領取",
        ),
    ),
    FoodTemplate(
        food_type="dessert",
        titles=(
            "手作戚風蛋糕切塊組",
            "每日限量泡芙與布丁盒",
            "司康與瑪德蓮惜食小盒",
        ),
        original_price_range=(100, 240),
        descriptions=(
            "冷藏保存新鮮甜點，領取後建議盡速冷藏或食用。",
            "當日櫃位剩餘手作點心，品質與原價品相同。",
        ),
        conditions=(
            "需冷藏品項，建議自備保冷袋",
            "現場報取餐碼領取",
        ),
    ),
    FoodTemplate(
        food_type="produce",
        titles=(
            "當季醜蔬果惜食箱",
            "有機葉菜與根莖類組合",
            "熟成即食水果分享袋",
        ),
        original_price_range=(120, 250),
        descriptions=(
            "外觀略有擦傷但不影響風味，適合今明兩日烹調。",
            "產地直送多餘鮮果，已達最佳熟成度。",
        ),
        conditions=(
            "請自備環保提袋",
            "每人限預約 1 組",
        ),
    ),
    FoodTemplate(
        food_type="beverage",
        titles=(
            "當日現煮冷泡茶兩瓶組",
            "手沖單品冰咖啡分享杯",
            "鮮果氣泡飲打烊特惠",
        ),
        original_price_range=(70, 150),
        descriptions=(
            "當日新鮮沖煮未售完飲品，冷藏保存。",
            "無糖或微糖隨機提供，現場領取。",
        ),
        conditions=(
            "請於保留時間內至門市領取",
            "歡迎自備環保提袋",
        ),
    ),
)


def make_loadtest_user(index: int) -> tuple[UUID, str, str]:
    """產生第 index 號（1-based）決定性壓測使用者 (id, display_name, email)。"""
    user_id = uuid5(_LOADTEST_UUID_NAMESPACE, f"savebite.loadtest.user.{index}")
    return user_id, f"壓測使用者{index:04d}", f"loadtest-{index:04d}@savebite.local"


def build_mock_listing_tuple(
    store_id: int,
    rng: random.Random,
    *,
    now: datetime,
) -> tuple[Any, ...]:
    """為指定店家隨機生成一筆剩食貼文參數 tuple。"""
    template = rng.choice(FOOD_TEMPLATES)
    title = rng.choice(template.titles)
    description = rng.choice(template.descriptions)
    conditions = rng.choice(template.conditions)

    original_price = rng.randrange(
        template.original_price_range[0],
        template.original_price_range[1] + 1,
        10,
    )
    # 約 40% 免費分享，60% 惜食銅板價（原價 3～5 折，十元為單位）
    if rng.random() < 0.4:
        price = 0
    else:
        discount = rng.uniform(0.3, 0.5)
        price = max(10, int(round(original_price * discount / 10.0)) * 10)

    quantity_total = rng.randint(2, 15)
    remaining = quantity_total

    # 領取時段：現在起算 -30 分鐘 ~ +30 分鐘開始，持續 2 ~ 6 小時（確保目前為 active）
    start_offset_min = rng.randint(-30, 30)
    duration_hours = rng.randint(2, 6)
    pickup_start = now + timedelta(minutes=start_offset_min)
    pickup_end = max(now + timedelta(hours=2), pickup_start + timedelta(hours=duration_hours))

    return (
        store_id,
        title,
        template.food_type,
        description,
        None,  # photo_key（模擬資料不佔用 S3）
        quantity_total,
        remaining,
        price,
        original_price,
        pickup_start,
        pickup_end,
        conditions,
        "active",
    )


async def seed_loadtest_users(
    conn: asyncpg.Connection,
    count: int,
    *,
    batch_size: int = 500,
) -> list[UUID]:
    """冪等寫入 count 位壓測使用者至 users 表，回傳 UUID 清單。"""
    if count <= 0:
        return []

    users = [make_loadtest_user(i) for i in range(1, count + 1)]
    sql = """
        INSERT INTO users (id, display_name, email)
        VALUES ($1, $2, $3)
        ON CONFLICT (id) DO NOTHING
    """
    async with conn.transaction():
        for i in range(0, len(users), batch_size):
            await conn.executemany(sql, users[i : i + batch_size])

    return [u[0] for u in users]


async def seed_mock_listings(
    conn: asyncpg.Connection,
    count: int,
    *,
    rng: random.Random,
    batch_size: int = 500,
) -> int:
    """從現有 stores 隨機挑選店家，批次建立 count 筆 active 剩食貼文。"""
    if count <= 0:
        return 0

    store_rows = await conn.fetch("SELECT id FROM stores ORDER BY id")
    if not store_rows:
        raise RuntimeError(
            "stores 資料表為空，請先執行 uv run python -m seed.import_open_data 匯入店家"
        )

    store_ids = [row["id"] for row in store_rows]
    now = datetime.now(UTC)

    records = [build_mock_listing_tuple(rng.choice(store_ids), rng, now=now) for _ in range(count)]
    sql = """
        INSERT INTO listings (
            store_id,
            title,
            food_type,
            description,
            photo_key,
            quantity_total,
            remaining,
            price,
            original_price,
            pickup_start,
            pickup_end,
            conditions,
            status
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
    """
    async with conn.transaction():
        for i in range(0, len(records), batch_size):
            await conn.executemany(sql, records[i : i + batch_size])

    return len(records)


async def create_hot_listing(
    conn: asyncpg.Connection,
    *,
    quantity: int = 10,
    duration_hours: int = 6,
) -> int:
    """建立一筆壓測專用目標貼文（例如 1,000 人同時搶 10 份），回傳 listing_id。"""
    store_id = await conn.fetchval("SELECT id FROM stores ORDER BY id LIMIT 1")
    if store_id is None:
        raise RuntimeError("stores 資料表為空，請先匯入店家")

    now = datetime.now(UTC)
    listing_id = await conn.fetchval(
        """
        INSERT INTO listings (
            store_id,
            title,
            food_type,
            description,
            quantity_total,
            remaining,
            price,
            original_price,
            pickup_start,
            pickup_end,
            conditions,
            status
        )
        VALUES ($1, $2, 'bento', $3, $4, $4, 0, 120, $5, $6, $7, 'active')
        RETURNING id
        """,
        store_id,
        f"【壓測專用】限量愛心便當（{quantity} 份）",
        "高併發防超賣壓測目標貼文",
        quantity,
        now,
        now + timedelta(hours=duration_hours),
        "每人限領 1 份",
    )
    assert listing_id is not None
    return int(listing_id)


async def run_seed(
    *,
    database_url: str | None = None,
    listings_count: int = 100,
    loadtest_users_count: int = 1000,
    hot_listing_qty: int | None = 10,
    seed: int = 42,
    export_users_json: Path | None = None,
) -> dict[str, Any]:
    """執行完整模擬資料寫入，回傳摘要資訊。"""
    dsn = resolve_database_url(database_url)
    rng = random.Random(seed)

    conn = await asyncpg.connect(dsn=dsn)
    try:
        user_ids = await seed_loadtest_users(conn, loadtest_users_count)
        created_listings = await seed_mock_listings(conn, listings_count, rng=rng)
        hot_listing_id = (
            await create_hot_listing(conn, quantity=hot_listing_qty)
            if hot_listing_qty is not None and hot_listing_qty > 0
            else None
        )
    finally:
        await conn.close()

    if export_users_json is not None and user_ids:
        payload = json.dumps([str(uid) for uid in user_ids], indent=2)

        def _write_json() -> None:
            export_users_json.parent.mkdir(parents=True, exist_ok=True)
            export_users_json.write_text(payload, encoding="utf-8")

        await asyncio.to_thread(_write_json)

    return {
        "loadtest_users": len(user_ids),
        "listings_created": created_listings,
        "hot_listing_id": hot_listing_id,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成 SaveBite 模擬剩食貼文與壓測使用者")
    parser.add_argument("--listings", type=int, default=100, help="要生成的隨機剩食貼文筆數")
    parser.add_argument(
        "--loadtest-users",
        type=int,
        default=1000,
        help="要生成的壓測使用者數量（預設 1000）",
    )
    parser.add_argument(
        "--hot-listing-qty",
        type=int,
        default=10,
        help="壓測專用目標貼文份數（設為 0 表示不建立，預設 10）",
    )
    parser.add_argument("--seed", type=int, default=42, help="隨機種子（確保結果可重現）")
    parser.add_argument(
        "--export-users-json",
        type=Path,
        default=None,
        help="將壓測使用者 UUID 清單輸出為 JSON 檔（供 k6 腳本使用）",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL 連線字串（省略時讀取環境變數或根目錄 .env 的 DATABASE_URL）",
    )
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _parse_args()
    summary = asyncio.run(
        run_seed(
            database_url=args.database_url,
            listings_count=args.listings,
            loadtest_users_count=args.loadtest_users,
            hot_listing_qty=args.hot_listing_qty if args.hot_listing_qty > 0 else None,
            seed=args.seed,
            export_users_json=args.export_users_json,
        )
    )
    logger.info(
        "模擬資料生成完成：壓測使用者 %d 筆、隨機貼文 %d 筆、壓測目標 listing_id=%s",
        summary["loadtest_users"],
        summary["listings_created"],
        summary["hot_listing_id"],
    )


if __name__ == "__main__":
    main()
