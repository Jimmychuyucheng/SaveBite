"""測試地圖範圍查詢，使用假資料庫，不連 AWS 或 PostgreSQL。"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import get_conn
from app.routers.listings import router


class FakeMapConnection:
    """保存 SQL 參數並回傳指定店家，供路由測試使用。"""

    def __init__(self) -> None:
        self.args = ()
        self.query = ""
        self.rows = [
            {
                "id": i,
                "name": f"店家 {i}",
                "category": None,
                "address": "測試地址",
                "lat": 25.03,
                "lng": 121.56,
                "phone": None,
                "opening_hours": None,
                "listing_count": 2,
            }
            for i in (1, 2)
        ]

    async def fetch(self, query, *args):
        """模擬查詢並記住範圍與分批參數。"""
        self.query, self.args = query, args
        return self.rows


def test_map_bounds_and_pagination():
    """跨越日期變更線時保留兩端經度，並回傳下一批游標。"""
    connection = FakeMapConnection()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_conn] = lambda: connection
    with TestClient(app) as client:
        response = client.get(
            "/listings/map",
            params={
                "south": 20,
                "north": 30,
                "west": 170,
                "east": -170,
                "limit": 1,
                "food_type": "bento",
            },
        )
    assert response.status_code == 200
    assert response.json()["next_after_id"] == 1
    assert response.json()["items"][0]["store"]["name"] == "店家 1"
    assert response.json()["items"][0]["listing_count"] == 2
    assert connection.args == (20, 30, 170, -170, 0, "bento", 2)
    assert "s.lng >= $3 OR s.lng <= $4" in connection.query


def test_map_rejects_reversed_latitudes():
    """南界高於北界時拒絕查詢。"""
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_conn] = lambda: FakeMapConnection()
    with TestClient(app) as client:
        response = client.get(
            "/listings/map", params={"south": 30, "north": 20, "west": 120, "east": 122}
        )
    assert response.status_code == 422
