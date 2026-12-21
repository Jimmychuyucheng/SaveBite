"""實際連線本機 PostgreSQL（需要先 docker compose up -d）。連不上時略過。"""

import asyncpg
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import DbConn
from app.main import create_app
from app.services.listings import search_map_stores

pytestmark = pytest.mark.db


@pytest.fixture
def settings() -> Settings:
    return Settings()  # 讀 .env 或環境變數


@pytest.fixture
async def _require_db(settings: Settings) -> None:
    try:
        conn = await asyncpg.connect(settings.database_url, timeout=2)
    except (OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"本機 PostgreSQL 未啟動或 DATABASE_URL 設定錯誤：{exc!r}")
    await conn.close()


@pytest.mark.usefixtures("_require_db")
def test_get_conn_queries_database(settings: Settings):
    app = create_app(settings)

    @app.get("/_test/db")
    async def _uses_db(conn: DbConn):
        return {"version": await conn.fetchval("SHOW server_version")}

    with TestClient(app) as client:
        resp = client.get("/_test/db")
    assert resp.status_code == 200
    # 本機與 RDS 都用 PostgreSQL 16
    assert resp.json()["version"].startswith("16")


@pytest.mark.usefixtures("_require_db")
async def test_map_store_query_with_postgresql(settings: Settings):
    """用真實 PostgreSQL 檢查經度參數型別，涵蓋一般及跨日期線範圍。"""
    conn = await asyncpg.connect(settings.database_url, timeout=2)
    try:
        for west, east in ((121.54, 121.59), (170.0, -170.0)):
            rows = await search_map_stores(
                conn,
                south=20.0,
                north=30.0,
                west=west,
                east=east,
                after_id=0,
                limit=10,
                food_type=None,
            )
            assert isinstance(rows, list)
    finally:
        await conn.close()
