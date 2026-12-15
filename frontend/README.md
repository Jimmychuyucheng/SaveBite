# SaveBite 前端

React 顯示畫面，FastAPI 處理登入、資料庫、S3、SNS、Redis 和排程。地圖使用 Leaflet 與 OpenStreetMap。畫面沒有預設假貼文，沒有資料時會顯示空清單。

## 本機一起啟動

先完成根目錄的本機資料庫與 Redis 設定及 migration。後端仍需要正確的 Cognito 設定。照片、通知和排程需要可用的 AWS 資源與權限。

第一個 PowerShell 視窗，在專案根目錄執行：

~~~powershell
docker compose up -d postgres redis
Set-Location .\backend
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = "..\db"
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
~~~

第二個 PowerShell 視窗，在專案根目錄執行：

~~~powershell
Set-Location .\frontend
npm.cmd ci
npm.cmd run dev
~~~

開啟終端機顯示的網址，通常是 http://127.0.0.1:5173。Vite 會把 /api 請求與 WebSocket 轉送到本機 8000。若後端使用其他位址，可先設定 `$env:SAVEBITE_API_TARGET` 再啟動 Vite。正式打包由 FastAPI 提供同來源網頁。

## 可以操作的功能

- 帳號視窗可註冊、確認 Email、登入和登出。登入憑證到期前會透過後端更新。
- 探索地圖可點選位置、定位、設定半徑和食物類型，查看貼文並預約。
- 我的預約可查看取貨碼和保留期限，取消自己的有效預約。
- 店家工作台可建立店家、上傳照片、發布與編輯貼文、調整份數、延後截止、下架及核銷。
- 通知設定可讀取及儲存區域與食物偏好。首次訂閱請到信箱確認 SNS 連結。
- 登入後地圖會訂閱 WebSocket 區域事件。即時服務中斷時會定期查詢並重試。

## 檢查與限制

~~~powershell
npm.cmd run build
npm.cmd run test:ui
~~~

UI 自動測試需要 Node.js 22 以上及 Chrome 或 Edge，使用獨立暫存瀏覽器和假 API，不會建立 AWS 資源。可用 `BROWSER_PATH` 指定瀏覽器執行檔。

- 登入使用的更新憑證暫存在目前分頁的 sessionStorage，登出會清除。正式對外部署應使用 HTTPS，並防範跨站指令碼；高安全需求可改採伺服器端安全 Cookie 設計。
- S3 Bucket 必須允許網站來源的 CORS POST，並允許讀取需要的 GET。EC2 角色需要 SNS 訂閱屬性查詢權限。
- Cognito 若啟用裝置記憶功能，更新憑證還需要裝置資訊；目前以未啟用裝置記憶的設定為前提。
- 真實 AWS 的登入更新、S3、SNS、排程和 Lambda 仍需在目標環境驗證。
