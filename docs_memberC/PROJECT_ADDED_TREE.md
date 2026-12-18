# SaveBite｜專案檔案功能樹

> 這份清單依目前 Git 追蹤檔、未追蹤的專案文件與本機 mydocs 整理。每個項目後面的文字是功能說明，不是編輯紀錄。
>
> `mydocs/` 已由根目錄 `.gitignore` 忽略。`docs_memberC/` 目前尚未被 Git 追蹤。暫存檔、真實 `.env` 和套件建置產物不列入。

```text
SaveBite_myfork/                                      # SaveBite 專案最上層資料夾
├── .env.example                                    # 提供環境變數名稱與設定範例，供建立本機設定使用
├── .gitignore                                      # 設定 Git 要忽略的本機文件、套件和建置檔
├── AGENTS.md                                       # 記錄本專案長期協作、程式碼說明和文件維護規則
├── README.md                                       # 專案總覽與基本使用說明
├── docker-compose.yml                              # 啟動本機 PostgreSQL 與 Redis 容器
├── backend/                                        # FastAPI 後端、AWS 整合和後端測試
│   ├── pyproject.toml                              # 設定後端測試匯入 db 模組及 lint／格式規則
│   ├── requirements-dev.txt                        # 列出後端開發與測試所需套件
│   ├── requirements.txt                            # 列出後端所需的 Python 套件和版本
│   ├── app/                                        # FastAPI 應用程式及功能模組
│   │   ├── __init__.py                             # 標示 app 為 Python 模組
│   │   ├── config.py                               # 讀取資料庫、AWS 服務和排程所需環境設定
│   │   ├── db.py                                   # 建立 PostgreSQL 連線池並提供 API 取得資料庫連線
│   │   ├── frontend.py                             # 把建置完成的 React 首頁與靜態資源掛到 FastAPI
│   │   ├── main.py                                 # 建立 FastAPI app 並管理資料庫、Redis、Scheduler 等共用服務
│   │   ├── dependencies/                           # 提供多個 API 共用的驗證和資料依賴
│   │   │   ├── __init__.py                         # 標示此資料夾為 Python 模組
│   │   │   └── auth.py                             # 讀取 Bearer Token 並提供已驗證的登入者身分
│   │   ├── routers/                                # 定義 API 網址和接收資料的方式
│   │   │   ├── __init__.py                         # 標示 routers 為 Python 模組
│   │   │   ├── auth.py                             # 讀取 Bearer Token 並提供已驗證的登入者身分
│   │   │   ├── health.py                           # 提供健康檢查 API，確認服務可回應
│   │   │   ├── listings.py                         # 提供貼文查詢、建立、修改、份數調整、延後與下架 API
│   │   │   ├── reservations.py                     # 提供本人預約查詢、建立／取消和店家取貨核銷 API
│   │   │   ├── stores.py                           # 驗證登入者並建立其擁有的店家
│   │   │   ├── subscriptions.py                    # 驗證登入者並建立或更新 SNS 區域通知偏好
│   │   │   ├── uploads.py                          # 驗證登入者並提供 S3 照片上傳授權 API
│   │   │   └── websocket.py                        # 驗證 WebSocket 使用者並轉送 Redis 區域事件
│   │   └── services/                               # 封裝外部服務的呼叫方式
│   │       ├── __init__.py                         # 標示此資料夾為 Python 模組
│   │       ├── cognito_jwt.py                      # 驗證 Cognito ID Token 並取出登入者身分
│   │       ├── cognito.py                          # 呼叫 Cognito 執行註冊、確認和登入
│   │       ├── listings.py                         # 提供貼文查詢、建立、修改、份數調整、延後與下架 API
│   │       ├── redis.py                            # 發布貼文更新事件並管理 Redis Pub/Sub 訂閱與讀取
│   │       ├── reservations.py                     # 查詢本人預約與核銷事件所需的公開貼文資料
│   │       ├── s3.py                               # 產生 S3 上傳／讀取連結並檢查照片路徑格式
│   │       ├── scheduler.py                        # 建立、更新與取消 EventBridge Scheduler 一次性排程
│   │       ├── sns.py                              # 管理 SNS Email 訂閱並發布新貼文通知
│   │       ├── stores.py                           # 驗證登入者並建立其擁有的店家
│   │       ├── subscriptions.py                    # 驗證登入者並建立或更新 SNS 區域通知偏好
│   │       └── users.py                            # 將已驗證的 Cognito 使用者同步到 PostgreSQL
│   ├── scripts/                                    # 保存建置與部署自動化腳本
│   │   ├── seed_learner_lab.py                     # 在開發環境安排 A 的店家匯入與貼文產生
│   │   └── smoke_test_runtime.py                   # 檢查 Learner Lab EC2、RDS、Redis 與 AWS 服務連線
│   └── tests/                                      # 放置後端自動化測試
│       ├── __init__.py                             # 標示後端測試為 Python 模組
│       ├── conftest.py                             # 提供後端測試共用設定與測試工具
│       ├── test_auth_jwt.py                        # 用假 RSA 金鑰測試 JWT 驗證和同步接線
│       ├── test_auth_user_sync.py                  # 用假連線池測試使用者 upsert 與快取
│       ├── test_auth.py                            # 用假 Cognito 回應測試註冊和登入 API
│       ├── test_db.py                              # 測試資料庫連線與查詢行為
│       ├── test_frontend.py                        # 用暫存網頁檔確認首頁與靜態資源可被 FastAPI 提供
│       ├── test_health.py                          # 測試健康檢查 API
│       ├── test_learner_lab_seed.py                # 檢查開發環境何時呼叫 A 的 seed 工具
│       ├── test_listings.py                        # 用假資料庫、SNS、Redis 和 Scheduler 測貼文、份數、截止時間和下架 API
│       ├── test_map_stores.py                      # 測試地圖範圍查詢與分批回傳
│       ├── test_redis.py                           # 用假 Redis 測試事件發布、Pub/Sub 頻道和故障冷卻
│       ├── test_reservations.py                    # 用假交易、Scheduler 和 Redis 測預約查詢／建立／取消／核銷 API
│       ├── test_s3.py                              # 用假 S3 client 測試照片授權與大小／格式限制
│       ├── test_scheduler.py                       # 用假 AWS client 測 Scheduler 時間、事件和錯誤處理
│       ├── test_sns.py                             # 用假 SNS client 測試訂閱、篩選和新貼文發布
│       ├── test_stores.py                          # 用假登入者和假資料庫測試店家建立與 geohash
│       ├── test_subscriptions.py                   # 用假登入者、資料庫和 SNS 測試偏好 API
│       ├── test_websocket.py                       # 用假 Cognito 和 Redis 測試登入、訂閱及事件轉送
│       └── test_workspace_reads.py                 # 測試本人店家、貼文和通知偏好的查詢權限
├── frontend/                                       # 網站前端程式與畫面
│   ├── index.html                                  # Vite 網頁入口
│   ├── package-lock.json                           # 固定前端套件版本，確保安裝結果一致
│   ├── package.json                                # 前端套件清單和 npm 指令
│   ├── README.md                                   # 說明前端安裝、啟動和設定
│   ├── vite.config.js                              # 設定開發時 API 和 WebSocket 轉送
│   ├── src/                                        # React 畫面、啟動程式和網站樣式
│   │   ├── api.js                                  # 呼叫後端、更新登入憑證和上傳照片
│   │   ├── App.jsx                                 # 管理主畫面、登入狀態及各頁自動更新
│   │   ├── AuthForm.jsx                            # 提供註冊、確認 Email 和登入表單
│   │   ├── Explore.jsx                             # 顯示附近貼文、地圖和即時更新
│   │   ├── main.jsx                                # 啟動 React 並載入全域樣式
│   │   ├── Notifications.jsx                       # 讀取和儲存 Email 通知偏好
│   │   ├── styles.css                              # 定義網站外觀、版面和不同螢幕尺寸樣式
│   │   ├── ui.jsx                                  # 共用表單、彈窗和錯誤提示
│   │   └── Workspace.jsx                           # 顯示預約及店家管理操作
│   └── tests/                                      # 放置後端自動化測試
│       └── ui-smoke.mjs                            # 使用假 API 和瀏覽器測試主要操作
├── db/                                             # 提供資料庫結構、遷移、交易和測試資料工具
│   ├── .python-version                             # 指定 Lambda 開發使用的 Python 版本
│   ├── pyproject.toml                              # 設定後端測試匯入 db 模組及 lint／格式規則
│   ├── README.md                                   # 說明資料庫模組操作方式和交易函式用途
│   ├── uv.lock                                     # 固定 Lambda 的 Python 套件版本
│   ├── migrations/                                 # 管理 PostgreSQL 結構版本與遷移
│   │   ├── __init__.py                             # 標示此資料夾為 Python 模組
│   │   ├── 001_initial_schema.sql                  # 建立 SaveBite 正式資料表和索引
│   │   ├── 002_experiment_naive_tables.sql         # 建立超賣實驗專用資料表
│   │   └── runner.py                               # 依序安全執行尚未套用的 SQL 遷移
│   ├── seed/                                       # 管理範例店家與模擬資料匯入
│   │   ├── __init__.py                             # 標示此資料夾為 Python 模組
│   │   ├── generate_mock_data.py                   # 產生測試貼文、使用者及壓測資料
│   │   ├── import_open_data.py                     # 將餐廳開放資料匯入 PostgreSQL
│   │   └── sample_restaurants.json                 # 提供匯入工具使用的餐廳範例
│   ├── tests/                                      # 放置後端自動化測試
│   │   ├── __init__.py                             # 標示此資料夾為 Python 模組
│   │   ├── test_migrations.py                      # 檢查資料庫遷移流程
│   │   ├── test_naive_baseline.py                  # 檢查超賣實驗的天真基準版本
│   │   ├── test_seed.py                            # 檢查開放資料與模擬資料匯入
│   │   └── test_transactions.py                    # 檢查預約交易與併發庫存正確性
│   └── transactions/                               # 提供 FastAPI 和逾時處理可共用的資料庫操作
│       ├── __init__.py                             # 標示此資料夾為 Python 模組
│       ├── benchmark_oversell.py                   # 比較併發預約下的交易安全性
│       ├── core.py                                 # 原子處理預約、取消、取貨、釋出和份數調整
│       ├── geohash.py                              # 將座標編碼成 geohash 區域字串
│       └── naive.py                                # 提供超賣實驗用的非原子預約方式
├── lambda/                                         # 存放 AWS Lambda 背景程式
│   └── release/                                    # 處理預約逾時釋出、貼文到期和定期掃描
│       ├── .python-version                         # 指定 Lambda 開發使用的 Python 版本
│       ├── index.py                                # 接收事件、更新資料庫並發布 Redis 更新
│       ├── pyproject.toml                          # 設定後端測試匯入 db 模組及 lint／格式規則
│       ├── README.md                               # 說明 Lambda 事件格式、測試和部署
│       ├── uv.lock                                 # 固定 Lambda 的 Python 套件版本
│       └── tests/                                  # 放置後端自動化測試
│           └── test_handler.py                     # 測試事件、逾時釋出、到期和掃描的行為
├── infra/                                          # 保存 AWS CloudFormation 部署範本
│   └── cloudformation/                             # 管理 VPC、基礎服務和執行環境資源
│       ├── base.yaml                               # 建立基礎資源，含照片 Bucket CORS 和權限設定
│       ├── network.yaml                            # 建立 VPC、子網路、路由和安全群組
│       └── runtime.yaml                            # 建立應用程式執行資源並設定 EC2 服務環境
├── scripts/                                        # 保存建置與部署自動化腳本
│   ├── package-backend.sh                          # 打包後端、db 共用模組與 React 網頁並上傳部署檔
│   ├── package-lambda.sh                           # 打包正式 Lambda 和執行套件，並可上傳 S3
│   └── README.md                                   # 說明部署與資料工具腳本的用途
├── docs/                                           # 保存系統架構和 AWS 操作文件
│   ├── ARCHITECTURE.md                             # 說明服務架構、API、資料表和跨服務流程
│   ├── CONSOLE_SETUP.md                            # 記錄 AWS 資源設定和 Console 操作步驟
│   └── WORKLOG.md                                  # 記錄組員的工作進度和驗證結果
├── load-tests/                                     # 執行系統效能與防超賣實驗
│   ├── availability.js                             # 測試服務可用性
│   ├── oversell.js                                 # 測試併發預約是否超賣
│   ├── README.md                                   # 說明壓測操作與實驗方式
│   ├── throughput.js                               # 測量服務吞吐量
│   └── lib/                                        # 存放壓測共用設定
│       └── config.js                               # 提供壓測共用參數
├── docs_memberC/                                   # 保存組員 C 的本機測試與部署文件
│   ├── 功能測試清單.md                                   # 提供網站功能的操作步驟和預期結果
│   ├── LearnerLab快速部署.md                           # 引導更新已建立的 Learner Lab 網站
│   └── LearnerLab前後端整合測試.md                        # 引導部署並開啟 Learner Lab 網站
└── mydocs/                                         # 存放本機協作文件，不納入 Git
    ├── 功能測試清單.md                                   # 提供網站各功能的操作步驟、預期結果與測試紀錄格式
    ├── 本機_前後端整合測試.md                               # 引導在本機啟動並測試前後端互動
    ├── 本機_後端_測試步驟(用自己的lambda模擬程式).md               # 說明使用本機模擬 Lambda 測試後端的步驟
    ├── 待修正.md                                      # 記錄已發現且尚未修正的問題與修正方向
    ├── aws_後端_真實使用者測試.md                           # 引導在 AWS 使用測試帳號驗證完整操作流程
    ├── aws_後端_測試.md                                # 說明在 AWS 檢查後端服務的步驟
    ├── AWS_INTEGRATION_INFO.md                     # 集中記錄 Cognito、S3、Redis、SNS 串接資訊
    ├── BACKEND_IMPLEMENTATION_GUIDE.md             # 用流程和中文偽程式碼說明後端功能及分工
    ├── DEPLOYMENT_PENDING_INFO.md                  # 列出部署前各檔案仍待確認的設定、資源和規格
    ├── LearnerLab快速部署.md                           # 引導程式改版後更新或建立 Learner Lab 網站
    ├── LearnerLab前後端整合測試.md                        # 引導組員部署並開啟 Learner Lab 網站
    ├── log.md                                      # 記錄操作時間、變更檔案和修改摘要
    ├── PROJECT_ADDED_TREE.md                       # 說明專案檔案和資料夾用途（本檔）
    ├── SaveBite 系統進度_files.zip                     # 保存系統進度文件附帶的網頁資源檔
    ├── SaveBite_B_三天工作進度清單.docx                    # 說明 B 組員三天工作目標和逐步執行方式
    └── 小白導讀/                                       # 存放初學者閱讀的程式更動說明
        ├── 1212_1835_ChangeGuide_實作 Cognito 註冊、確認與登入.md  # 解說註冊、Email 確認和登入流程
        ├── 1213_0923_ChangeGuide_後端 Cognito ID Token 驗證 (JWT 驗證).md  # 解說 Cognito Token 驗證流程
        ├── 1213_1255_ChangeGuide_JWT 登入後同步使用者到 RDS.md  # 解說登入者資料同步到資料庫
        ├── 1213_1456_ChangeGuide_S3 照片上傳授權.md      # 解說 S3 照片上傳授權
        ├── 1213_1541_ChangeGuide_公開附近貼文查詢 API.md   # 解說附近貼文查詢 API
        ├── 1213_1702_ChangeGuide_單筆貼文詳情 API.md     # 解說單筆貼文查詢 API
        ├── 1213_1724_ChangeGuide_登入後建立店家 API.md    # 解說建立店家和計算 geohash
        ├── 1213_1741_ChangeGuide_店家發布貼文並寫入資料庫.md   # 解說建立貼文資料流程
        ├── 1213_1907_ChangeGuide_SNS 區域 Email 通知偏好.md  # 解說建立通知偏好及 SNS 訂閱
        ├── 1213_2019_ChangeGuide_新貼文發布 SNS Email 通知.md  # 解說貼文建立後寄發通知
        ├── 1213_2300_ChangeGuide_WebSocket 接收 Redis 區域事件.md  # 解說 WebSocket 接收即時事件
        ├── 1214_0005_ChangeGuide_RDS 寫入成功後發布 Redis 貼文事件.md  # 解說資料庫成功後發布事件
        ├── 1214_0035_ChangeGuide_FastAPI 提供打包後的 React 網頁.md  # 解說 React 網頁由 FastAPI 提供
        ├── 1214_1854_ChangeGuide_把 A 提供的資料庫模組納入本機與部署包.md  # 解說 A 的 db 模組與部署接線
        ├── 1214_2050_ChangeGuide_完成「查看我的預約」API.md  # 解說我的預約查詢 API 如何驗證並篩選資料
        ├── 1214_2243_ChangeGuide_貼文建立後呼叫 EventBridge Scheduler.md  # 解說建立貼文後如何接上到期排程及逾時 Lambda
        ├── 1214_2318_ChangeGuide_建立預約 API 串接 A 的交易、Scheduler 和 Redis.md  # 解說建立預約後如何接交易、排程與 Redis 庫存事件
        ├── 1215_0009_ChangeGuide_新增取消預約 API.md     # 解說取消預約後如何接交易、取消排程與 Redis 庫存事件
        ├── 1215_0017_ChangeGuide_新增店家取貨核銷 API.md   # 解說店家取貨核銷、身分／取貨碼檢查和排程取消
        ├── 1215_0037_ChangeGuide_新增店家調整貼文份數 API.md  # 解說店家用原子交易調整份數並發布庫存事件
        ├── 1215_0302_ChangeGuide_新增延後貼文取貨截止時間 API.md  # 解說延後取貨截止時間如何更新資料庫、排程與 Redis
        ├── 1215_0343_ChangeGuide_新增店家提前下架貼文 API.md  # 解說提前下架如何保留預約、取消排程並發布 Redis 狀態
        ├── 1215_0417_ChangeGuide.md                # 說明最後整合檢查、路由確認和格式整理結果
        ├── 1215_1317_ChangeGuide.md                # 說明 Learner Lab 服務連線檢查程式與限制
        ├── 1215_1707_ChangeGuide.md                # 說明正式 Lambda 與 CloudFormation 的部署接線
        ├── 1215_1831_ChangeGuide.md                # 說明後端打包暫存資料夾的建立方式
        ├── 1215_2055_ChangeGuide_修正 SNS 訂閱確認狀態.md  # 說明 SNS 訂閱確認狀態的查詢與測試
        ├── 1215_2112_ChangeGuide_React 與 FastAPI 整合.md  # 說明 React 與 FastAPI 串接及測試方式
        ├── 1216_0221_ChangeGuide.md                # 解說通知訂閱、照片 PUT、註冊驗證與示範資料
        ├── 1216_0227_ChangeGuide.md                # 說明如何沿用 A 的 seed 準備開發資料
        ├── 1216_0342_ChangeGuide.md                # 解說如何在已有使用者店家時匯入 A 的範例貼文
        ├── 1216_0402_ChangeGuide.md                # 解說地圖依可見範圍載入店家標記
        ├── 1216_0423_ChangeGuide.md                # 解說探索搜尋與登入錯誤提示
        ├── 1217_2348_ChangeGuide.md                # 解說地圖查詢的經度型別與 PostgreSQL 檢查
        ├── 1218_0056_ChangeGuide.md                # 解說各頁如何接收即時事件、定期補查與核銷通知
        └── 1218_2221_ChangeGuide.md                # 解說合併組員版本與部署設定的取捨
```

補充：`node_modules/` 和 `frontend/dist/` 是安裝或打包產生的資料夾；Git 已忽略這些產物，因此不列在主要原始檔案樹中。
