"""把已打包的 React 網頁掛到 FastAPI；沒有打包檔時不影響 API 開發。"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

# package-backend.sh 會把 frontend/dist 複製到這個位置，隨後端一起部署。
FRONTEND_STATIC_DIR = Path(__file__).resolve().parent / "static"


def mount_frontend(app: FastAPI, static_dir: Path = FRONTEND_STATIC_DIR) -> bool:
    """有 React 打包檔時註冊首頁和 /assets 靜態檔路徑，並回報是否成功。"""
    index_file = static_dir / "index.html"
    if not index_file.is_file():
        # 尚未 npm run build 時，保留純 API 模式，不讓啟動程序失敗。
        return False

    async def serve_index() -> FileResponse:
        """使用者開啟網站根網址時，回傳 React 的 HTML 入口。"""
        return FileResponse(index_file)

    # API 路由先註冊；這裡只處理首頁和打包產生的 /assets 檔案。
    app.add_api_route("/", serve_index, methods=["GET"], include_in_schema=False)
    app.mount(
        "/assets",
        StaticFiles(directory=static_dir / "assets"),
        name="frontend-assets",
    )
    return True
