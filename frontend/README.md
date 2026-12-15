# SaveBite 前端

React + Vite 前端原型，地圖使用 Leaflet + OpenStreetMap。現階段各畫面透過本機示範資料操作，尚未連接正式 API、Cognito、SNS 或預約交易。

`package.json` 和 `package-lock.json` 是 npm 必須讀取的嚴格 JSON 格式，不能加入註解。前者的 `dev` 是開發預覽、`build` 是正式打包、`preview` 是預覽打包結果；相依套件名稱與版本也列在其中。後者由 npm 自動記錄套件安裝結果。

正式部署時，`scripts/package-backend.sh` 會執行 `npm ci` 和 `npm run build`，再把 `dist/` 放進後端套件的 `backend/app/static/`。部署後由 FastAPI 的根網址提供首頁，並由 `/assets/` 提供打包資源；本機開發仍使用 Vite。

## 本機開發

```bash
npm install
npm run dev
```

## 畫面

- 探索地圖：附近惜食貼文、分類與關鍵字篩選、地圖標記、詳情與示範預約
- 我的預約：取餐資訊、取餐碼與取消操作
- 店家工作台：貼文管理、編輯／下架、發布貼文、店家資料
- 通知設定：搜尋半徑、食物類型與通知偏好
- 登入／註冊介面：僅呈現表單與互動，未串接 Cognito

介面規格依據 [系統架構](../docs/ARCHITECTURE.md) 與本機工作清單；示範資料不會送到後端。
