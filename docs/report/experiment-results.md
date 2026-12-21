# 實驗結果（2026-12-21，AWS Learner Lab）

部署規格：`savebite-runtime`（`NatGatewayCount=2`、`RdsMultiAz=true`、EC2 t3.small × 2、RDS db.t3.micro、ElastiCache cache.t3.micro），後端版本 `5914919`。
壓測工具：k6 v2.4.0，從台灣本機打 us-east-1 的 ALB（單趟網路約 250 ms）。原始輸出在 `load-tests/results/`（不進 git）。
時間皆為 UTC（台灣時間 +8）。

## 總覽

| 目標 | 標準 | 結果 | 判定 |
|---|---|---|---|
| 不超賣 | 1,000 人搶 10 份，超賣 0 次 | 條件 UPDATE 3 輪皆 10 人成功、超賣 0；天真寫法超賣 12／39／39 次 | ✅ |
| 即時同步 | p95 < 1 秒 | 10 條 WebSocket × 100 次更新，p95 291 ms，漏收 0 | ✅ |
| 高可用 | 關掉一個 AZ，服務不中斷 | 服務持續，但故障當下約 16～21 秒內約一半請求失敗（10 分鐘錯誤率 1.05～1.39%） | ⚠️ 部分達成 |
| 資料庫容錯 | RDS 故障自動切換 | 使用者受影響約 12 秒，之後自動恢復 | ✅ |
| Redis 降級 | Redis 失敗不讓 API 失敗 | API 全數 200；WebSocket 改輪詢後 7 秒重連 | ✅ |

## 0. 部署時發現的問題

- **EC2 開機 migration 失敗**：macOS 的 `tar` 把檔案屬性存成 `._*` 檔一起打包（92 個），migration runner 把 `._001_initial_schema.sql` 當成 SQL 讀取 → `UnicodeDecodeError` → 資料表沒建立、`/listings` 回 500
  - 從 CloudWatch Logs（`/savebite/app`）找到 `relation "listings" does not exist`，再用 SSM 讀 `/var/log/savebite-userdata.log` 找到根因
  - 當場：SSM 刪除 `._*` 檔、重跑 migration 與範例資料匯入
  - 永久修正：`package-backend.sh` 加 `COPYFILE_DISABLE=1` 並在上傳前檢查（PR #14）
- **Cognito 測試帳號缺 `name` 屬性**：API 回 401「登入資料不完整」，因為 `users.display_name` 是 NOT NULL；補上屬性後正常

## 1. 功能測試（API）

| 項目 | 結果 |
|---|---|
| 未登入預約 | 401 ✅ |
| 店家建立店家、貼文 | 201 ✅ |
| 預約 2 份 | 201，`remaining` 5→3，排程 `scheduled`，Redis `published` ✅ |
| 重複預約、超過剩餘份數 | 409 ✅ |
| 店家核銷 | 200，排程 `cancelled` ✅ |
| 預約後取消 | 200，份數回補、排程取消 ✅ |
| **到期下架**（Scheduler → Lambda） | 貼文 `pickup_end` 06:07:16 → 狀態變 `expired` ✅ |
| **逾時釋出**（Scheduler → Lambda） | 預約 `hold_until` 06:33:17 → 06:34:39 Lambda 釋出 2 份、`remaining` 2→4、`redis_published: 1` ✅ |

## 2. 即時同步延遲（`load-tests/realtime-latency.mjs`）

店家呼叫 100 次份數調整，10 條 WebSocket（ALB 分到兩台 EC2）訂閱同一區域，量「API 送出 → 每條連線收到」：

| 收到／預期 | p50 | p95 | p99 | 最大 |
|---|---|---|---|---|
| 1,000／1,000 | 269 ms | **291 ms** | 525 ms | 735 ms |

延遲包含台灣到 us-east-1 的網路往返。

## 3. 實驗一：運算層故障（每秒 20 個 `/listings`，持續 10 分鐘）

| 情境 | 故障時間 | 失敗請求 | 受影響期間 | 錯誤率（整段） | 恢復 |
|---|---|---|---|---|---|
| 1a 終止 AZ-a 的 EC2 | 06:06:02 | 126（502 69、逾時 57） | 06:06:06～06:06:22（約 16 秒） | 1.05% | Auto Scaling 補機，06:11:08 通過健康檢查（約 5 分鐘） |
| 1b 模擬 AZ-a 整個故障（ASG 移除 AZ-a 子網路＋終止 AZ-a 機器） | 06:16:37 | 167（502 71、逾時 96） | 06:16:40～06:17:01（約 21 秒） | 1.39% | 約 20 秒內在 AZ-b 開出替代機器，之後只靠 AZ-b 穩定服務 |
| 1c 健康檢查間隔改 5 秒後重做 1a | 06:28:49 | 127（502 70、逾時 57） | 06:28:51～06:29:07（約 16 秒） | 2.12%（5 分鐘） | — |

- 失敗原因：機器直接終止後，ALB 要等健康檢查判定（間隔 10 秒 × 2 次）才停止轉送；期間約一半請求落在已終止的機器，另一半由另一台正常回應，所以服務沒有完全中斷
- **縮短健康檢查無效**（1c 和 1a 一樣約 16 秒），瓶頸不在檢查頻率；已改回 10 秒。改進方向：前端對 502／逾時自動重試一次、或正常關機時先 deregister
- CloudWatch 告警 `savebite-unhealthy-hosts`、`savebite-http-5xx` 每次都觸發並在恢復後回到 OK（`load-tests/results/alarm-history.txt`）

## 4. 實驗二：資料層故障

### RDS Multi-AZ 容錯移轉（`reboot-db-instance --force-failover`）

- RDS 事件：06:36:19 開始 → 06:36:48 完成（AWS 端 29 秒）
- 使用者端：06:36:21～06:36:33 **約 12 秒**失敗，後端回 **503**「資料庫暫時無法使用」（設計中的友善錯誤），之後自動重新連線，不需人工處理
- 這段失敗 260 筆，扣除後述網路斷線後錯誤率約 2.7%（8 分鐘）
- 06:42:27～06:43:11 另有約 45 秒全部逾時：同一時間本機連 AWS API 也失敗，判定是**測試端網路斷線**，與系統無關，不列入

### Redis 重開（`reboot-cache-cluster`）

- 07:06:50 Redis 實際中斷（07:04:41 下重開指令） → WebSocket 收到 `mode: polling` 並以 1013 關閉 → **7 秒後**重連恢復 `push`
- 整段期間份數調整、貼文查詢 API **全部 200**（驗證「Redis 失敗不能讓 API 失敗」）
- 重連期間漏 1 則更新，由前端輪詢補上（設計中的退路）

## 5. 實驗三：效能與正確性

### 防超賣（EC2 上執行 `transactions.benchmark_oversell --users 1000 --qty 10 --pool-size 40`）

| 輪次 | 天真寫法 成功／超賣 | 條件 UPDATE 成功／超賣 | 天真 耗時 | 條件 UPDATE 耗時 |
|---|---|---|---|---|
| 1 | 22／12 | 10／0 | 624 ms | 424 ms |
| 2 | 49／39 | 10／0 | 645 ms | 426 ms |
| 3 | 49／39 | 10／0 | 602 ms | 408 ms |

改在資料庫層測：後端沒有實作 `X-Loadtest-User-Id` 壓測登入與天真寫法 API，`oversell.js` 無法經 API 執行。

### 吞吐量（`throughput.js`，階梯加壓 3 分鐘）

| 最高 VUs | 吞吐量 | 錯誤率 | 用戶端 p95 | 伺服器端（ALB TargetResponseTime） | EC2 CPU 最高 | RDS CPU 最高 |
|---|---|---|---|---|---|---|
| 50 | 17 req/s | 0% | 2.8 秒 | — | — | — |
| 100 | 31 req/s | 0% | 2.7 秒 | — | — | — |
| 300 | 15 req/s | 4.1% | 30 秒 | **約 5 ms** | 3.6% | 8.8% |

- **瓶頸在測試端網路**，伺服器幾乎沒有負載；無法從本機量到伺服器上限，也無法比較 1 台 vs 2 台
- 改在 AWS 內部壓測（EC2 下載 k6）的做法未執行；之後可改用 VPC 內獨立的壓測機

## 6. 其他觀察

- DLQ 有 2 則 12-15 的舊訊息（`reservation_id: 2`），非本次實驗產生
- 14:01～14:07（台灣時間）Lambda 錯誤告警：migration 補跑前，每 5 分鐘的安全網掃描找不到資料表；修正後恢復，未產生新的 DLQ 訊息
