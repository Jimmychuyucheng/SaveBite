/**
 * SaveBite 防超賣高併發壓測腳本（ARCHITECTURE.md §2、§7.1、§9 實驗三）
 *
 * 目標：1,000 位不重複使用者同時搶 10 份剩食，
 * 驗證剛好 10 人成功（HTTP 201）、990 人衝突（HTTP 409）、超賣 0 次、5xx 錯誤 0 次。
 *
 * 事前準備：
 *   1. 啟動後端並設定 APP_ENV=loadtest（啟用 X-Loadtest-User-Id，見 §7.1）
 *   2. 在 db/ 產生 1,000 位壓測使用者與目標貼文：
 *        uv run python -m seed.generate_mock_data \
 *          --listings 20 --loadtest-users 1000 --hot-listing-qty 10 \
 *          --export-users-json ../load-tests/results/users.json
 *   3. 執行壓測：
 *        k6 run -e BASE_URL=http://localhost:8000 -e LISTING_ID=<id> \
 *          -e EXPECTED_QTY=10 -e VUS=1000 \
 *          -e USERS_FILE=./results/users.json load-tests/oversell.js
 */

import http from "k6/http";
import { check } from "k6";
import { SharedArray } from "k6/data";
import { Counter } from "k6/metrics";
import { BASE_URL, buildSummaryOutput, envInt, jsonHeaders } from "./lib/config.js";

const VUS = envInt("VUS", 1000);
const EXPECTED_QTY = envInt("EXPECTED_QTY", 10);
const LISTING_ID = __ENV.LISTING_ID || "";
const USERS_FILE = __ENV.USERS_FILE || "./results/users.json";
const QTY_PER_REQUEST = envInt("QTY_PER_REQUEST", 1);
// STRATEGY: "atomic"（預設，正式防超賣端點）| "naive"（實驗三對照端點）
const STRATEGY = (__ENV.STRATEGY || "atomic").toLowerCase();
const ENDPOINT_PREFIX = STRATEGY === "naive" ? "/loadtest/naive" : "";

if (!LISTING_ID) {
  throw new Error("缺少環境變數 LISTING_ID（請指定要搶購的目標貼文 ID）");
}

const users = new SharedArray("loadtest_users", () => {
  const parsed = JSON.parse(open(USERS_FILE));
  if (!Array.isArray(parsed) || parsed.length === 0) {
    throw new Error(`USERS_FILE (${USERS_FILE}) 內容必須是非空 UUID 陣列`);
  }
  return parsed;
});

if (users.length < VUS) {
  throw new Error(
    `USERS_FILE 只有 ${users.length} 位使用者，小於 VUS=${VUS}，請先增加 --loadtest-users`,
  );
}

const reserveSuccess201 = new Counter("reserve_success_201");
const reserveConflict409 = new Counter("reserve_conflict_409");
const reserveErrorOther = new Counter("reserve_error_other");

export const options = {
  scenarios: {
    flash_sale: {
      executor: "per-vu-iterations",
      vus: VUS,
      iterations: 1,
      maxDuration: __ENV.MAX_DURATION || "2m",
    },
  },
  thresholds:
    STRATEGY === "atomic"
      ? {
          // 正式防超賣模式：剛好等於預期可成功份數，且不允許任何異常錯誤
          reserve_success_201: [`count==${EXPECTED_QTY}`],
          reserve_error_other: ["count==0"],
        }
      : {
          // Naive 對照模式：只檢查無 5xx 異常錯誤，保留實際超賣次數供報告記錄
          reserve_error_other: ["count==0"],
        },
};

export default function () {
  // 每個 VU（1-based）對應唯一一位壓測使用者，避免同一人重複預約干擾統計
  const userId = users[__VU - 1];
  const url = `${BASE_URL}${ENDPOINT_PREFIX}/listings/${LISTING_ID}/reservations`;
  const payload = JSON.stringify({ qty: QTY_PER_REQUEST });

  const res = http.post(url, payload, {
    headers: jsonHeaders({ "X-Loadtest-User-Id": userId }),
    tags: { endpoint: "create_reservation" },
  });

  if (res.status === 201) {
    reserveSuccess201.add(1);
  } else if (res.status === 409) {
    reserveConflict409.add(1);
  } else {
    reserveErrorOther.add(1);
  }

  check(res, {
    "status is 201 or 409": (r) => r.status === 201 || r.status === 409,
  });
}

export function teardown() {
  // 壓測結束後查詢目標貼文的最終剩餘份數與狀態
  const res = http.get(`${BASE_URL}${ENDPOINT_PREFIX}/listings/${LISTING_ID}`, {
    headers: jsonHeaders(),
    tags: { endpoint: "get_listing_after_test" },
  });
  if (res.status === 200) {
    try {
      const body = res.json();
      console.log(
        `[teardown] listing=${LISTING_ID} final remaining=${body.remaining} status=${body.status}`,
      );
    } catch {
      console.log(`[teardown] listing=${LISTING_ID} 回應非 JSON：${res.body}`);
    }
  } else {
    console.log(`[teardown] 查詢 listing=${LISTING_ID} 失敗，HTTP ${res.status}`);
  }
}

export function handleSummary(data) {
  const success = data.metrics.reserve_success_201?.values?.count ?? 0;
  const conflict = data.metrics.reserve_conflict_409?.values?.count ?? 0;
  const errors = data.metrics.reserve_error_other?.values?.count ?? 0;
  const oversold = Math.max(0, success - EXPECTED_QTY);
  const passed = success === EXPECTED_QTY && errors === 0;

  const report = {
    scenario: "oversell",
    strategy: STRATEGY,
    listing_id: LISTING_ID,
    vus: VUS,
    expected_qty: EXPECTED_QTY,
    success_201: success,
    conflict_409: conflict,
    other_errors: errors,
    oversold_count: oversold,
    passed,
    http_req_duration_p95_ms: data.metrics.http_req_duration?.values?.["p(95)"] ?? null,
  };

  const lines = [
    "",
    "================ SaveBite 防超賣壓測報告 ================",
    `壓測策略         : ${STRATEGY}`,
    `目標貼文 ID      : ${LISTING_ID}`,
    `併發使用者數     : ${VUS}`,
    `預期可搶份數     : ${EXPECTED_QTY}`,
    `成功預約 (201)   : ${success}`,
    `庫存不足 (409)   : ${conflict}`,
    `其他異常錯誤     : ${errors}`,
    `超賣次數         : ${oversold}`,
    `p95 回應時間     : ${report.http_req_duration_p95_ms?.toFixed(1) ?? "N/A"} ms`,
    `驗收結果         : ${passed ? "PASS（超賣 0 次）" : "FAIL"}`,
    "=========================================================",
    "",
  ];

  return buildSummaryOutput(lines.join("\n"), report);
}
