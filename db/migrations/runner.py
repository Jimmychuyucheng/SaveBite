"""輕量級 PostgreSQL SQL 遷移執行器（基於 asyncpg）。

用法（在 db/ 目錄）：
    uv run python -m migrations.runner
    uv run python -m migrations.runner --database-url postgresql://...

特性：
- 依檔名排序執行 `db/migrations/*.sql`（例如 001_initial_schema.sql）
- 以 `schema_migrations` 表記錄已套用的版本，支援冪等重複執行
- 使用 PostgreSQL advisory lock，避免多台主機同時執行造成競爭
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path

import asyncpg

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent
REPO_ROOT = MIGRATIONS_DIR.parents[1]
# 固定整數鎖 ID（避免與其他程式衝突）
_MIGRATION_LOCK_ID = 825359001


def resolve_database_url(database_url: str | None = None) -> str:
    """依優先順序取得 DATABASE_URL：參數 > 環境變數 > repo 根目錄 .env。"""
    if database_url:
        return database_url

    if "DATABASE_URL" not in os.environ:
        env_file = REPO_ROOT / ".env"
        if env_file.exists():
            from dotenv import load_dotenv

            load_dotenv(env_file, override=False)

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("未設定 DATABASE_URL，請透過 --database-url、環境變數或根目錄 .env 提供")
    return dsn


def list_migration_files(migrations_dir: Path = MIGRATIONS_DIR) -> list[Path]:
    """依檔名字典序回傳所有 .sql 遷移檔案。"""
    return sorted(p for p in migrations_dir.glob("*.sql") if p.is_file())


async def apply_migrations(
    conn: asyncpg.Connection,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[str]:
    """在既有連線上升級尚未套用的 SQL 遷移檔，回傳本次新套用的版本名稱清單。"""
    await conn.execute("SELECT pg_advisory_lock($1)", _MIGRATION_LOCK_ID)
    try:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version     TEXT PRIMARY KEY,
                applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )

        rows = await conn.fetch("SELECT version FROM schema_migrations")
        applied_versions = {row["version"] for row in rows}

        newly_applied: list[str] = []
        for path in list_migration_files(migrations_dir):
            version = path.name
            if version in applied_versions:
                continue

            sql = path.read_text(encoding="utf-8")
            logger.info("套用遷移：%s", version)
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES ($1)",
                    version,
                )
            newly_applied.append(version)

        return newly_applied
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", _MIGRATION_LOCK_ID)


async def run_migrations(
    database_url: str | None = None,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[str]:
    """連線至 PostgreSQL 並執行所有待套用的遷移。"""
    dsn = resolve_database_url(database_url)
    conn = await asyncpg.connect(dsn=dsn)
    try:
        return await apply_migrations(conn, migrations_dir=migrations_dir)
    finally:
        await conn.close()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="執行 SaveBite PostgreSQL 結構遷移")
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL 連線字串（省略時從環境變數或根目錄 .env 的 DATABASE_URL 讀取）",
    )
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _parse_args()
    applied = asyncio.run(run_migrations(database_url=args.database_url))
    if applied:
        logger.info("遷移完成，本次套用 %d 個版本：%s", len(applied), ", ".join(applied))
    else:
        logger.info("資料庫已是最新版本，無需套用遷移。")


if __name__ == "__main__":
    main()
