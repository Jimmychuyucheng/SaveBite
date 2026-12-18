"""用暫存 React 打包檔確認 FastAPI 首頁和前端資源可被瀏覽器讀取。"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.frontend import mount_frontend


def test_mount_frontend_serves_index_and_assets(tmp_path: Path) -> None:
    """打包目錄存在時，首頁回傳 index.html，/assets 回傳檔案內容。"""
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    (tmp_path / "index.html").write_text("<html>SaveBite</html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok')", encoding="utf-8")

    app = FastAPI()
    assert mount_frontend(app, tmp_path) is True

    with TestClient(app) as client:
        assert client.get("/").text == "<html>SaveBite</html>"
        assert client.get("/assets/app.js").text == "console.log('ok')"


def test_mount_frontend_skips_when_build_is_missing(tmp_path: Path) -> None:
    """沒有 index.html 時不註冊首頁路由，純 API app 仍可建立。"""
    app = FastAPI()

    assert mount_frontend(app, tmp_path) is False

    with TestClient(app) as client:
        assert client.get("/").status_code == 404
