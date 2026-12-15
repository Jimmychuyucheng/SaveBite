"""PostgreSQL Schema Migration 單元測試與資料庫整合測試。"""

from __future__ import annotations

import asyncpg
import pytest

from migrations.runner import apply_migrations, list_migration_files, resolve_database_url

EXPECTED_TABLES = {
    "users",
    "stores",
    "listings",
    "reservations",
    "subscriptions",
    "schema_migrations",
}


def test_initial_migration_file_exists_and_ordered():
    files = list_migration_files()
    names = [p.name for p in files]
    assert "001_initial_schema.sql" in names
    assert names == sorted(names)


@pytest.mark.db
async def test_apply_migrations_is_idempotent_and_creates_expected_tables():
    try:
        dsn = resolve_database_url()
        conn = await asyncpg.connect(dsn=dsn, timeout=2)
    except (RuntimeError, OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"本機 PostgreSQL 未啟動或 DATABASE_URL 未設定：{exc!r}")

    try:
        await apply_migrations(conn)
        second_run = await apply_migrations(conn)
        assert second_run == []

        rows = await conn.fetch(
            """
            SELECT tablename
            FROM pg_tables
            WHERE schemaname = 'public'
            """
        )
        tables = {row["tablename"] for row in rows}
        assert EXPECTED_TABLES.issubset(tables)
    finally:
        await conn.close()
