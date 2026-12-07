/**
 * SaveBite 高可用與故障恢復持續探測腳本（ARCHITECTURE.md §2、§9 實驗一／實驗二）
 *
 * 用途：在終止 EC2、停掉整個 AZ-a、進行 RDS Multi-AZ 容錯移轉或停掉 Redis 時，
 * 以固定速率持續發送請求，量測錯誤率與回應時間（彌補 CloudWatch ALB 指標約 3 分鐘延遲）。
 *
 * 用法：
 *   # 實驗一（運算層／AZ 故障）：只探測 /health 或同時測 /listings
 *   k6 run -e BASE_URL=http://<ALB_DNS> -e MODE=health -e RATE=10 -e DURATION=5m \
 *     --out json=results/availability-raw.json load-tests/availability.js
 *
 *   # 實驗二（資料層／RDS 容錯移轉）：探測會查 RDS 的 /listings
 *   k6 run -e BASE_URL=http://<ALB_DNS> -e MODE=listings -e RATE=10 -e DURATION=6m \
 *     --out json=results/rds-failover-raw.json load-tests/availability.js
 */

import http from "k6/http";
import { check } from "k6";
import { Counter, Rate } from "k6/metrics";
import { BASE_URL, envFloat, envInt, jsonHeaders } from "./lib/config.js";

const MODE = (__ENV.MODE || "health").toLowerCase(); // "health" | "listings"
const RATE = envInt("RATE", 10); // 每秒請求數
const DURATION = __ENV.DURATION || "5m";
const PRE_ALLOCATED_VUS = envInt("PRE_ALLOCATED_VUS", 20);
const MAX_VUS = envInt("MAX_VUS", 100);
const TIMEOUT = __ENV.TIMEOUT || "3s";

const LAT = envFloat("LAT", 24.1508);
const LNG = envFloat("LNG", 120.6512);
const RADIUS_KM = envFloat("RADIUS_KM", 5.0);

const probeSuccess = new Counter("probe_success");
const probeFailed = new Counter("probe_failed");
const probeErrorRate = new Rate("probe_error_rate");

export const options = {
  scenarios: {
    steady_probe: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: PRE_ALLOCATED_VUS,
      maxVUs: MAX_VUS,
    },
  },
};

function targetUrl() {
  if (MODE === "listings") {
    return `${BASE_URL}/listings?lat=${LAT}&lng=${LNG}&radius_km=${RADIUS_KM}`;
  }
  return `${BASE_URL}/health`;
}

export default function () {
  const res = http.get(targetUrl(), {
    headers: jsonHeaders(),
    timeout: TIMEOUT,
    tags: { mode: MODE },
  });

  const ok = check(res, {
    "status is 200": (r) => r.status === 200,
  });

  if (ok) {
    probeSuccess.add(1);
    probeErrorRate.add(false);
  } else {
    probeFailed.add(1);
    probeErrorRate.add(true);
    console.log(
      `[FAIL] ${new Date().toISOString()} mode=${MODE} status=${res.status} error=${res.error || "none"}`,
    );
  }
}

export function handleSummary(data) {
  const ok = data.metrics.probe_success?.values?.count ?? 0;
  const fail = data.metrics.probe_failed?.values?.count ?? 0;
  const total = ok + fail;
  const errRatePct = total > 0 ? (fail / total) * 100 : 0;

  const report = {
    scenario: "availability",
    mode: MODE,
    base_url: BASE_URL,
    rate_rps: RATE,
    duration: DURATION,
    total_requests: total,
    success_count: ok,
    failed_count: fail,
    error_rate_pct: Number(errRatePct.toFixed(3)),
    p50_ms: data.metrics.http_req_duration?.values?.["p(50)"] ?? null,
    p95_ms: data.metrics.http_req_duration?.values?.["p(95)"] ?? null,
    p99_ms: data.metrics.http_req_duration?.values?.["p(99)"] ?? null,
  };

  const lines = [
    "",
    "================ SaveBite 高可用探測報告 ================",
    `探測模式         : ${MODE}`,
    `目標網址         : ${BASE_URL}`,
    `總請求數         : ${total}（${RATE} req/s × ${DURATION}）`,
    `成功 / 失敗      : ${ok} / ${fail}`,
    `錯誤率           : ${report.error_rate_pct}%`,
    `p50 / p95 / p99  : ${report.p50_ms?.toFixed(1) ?? "N/A"} / ${report.p95_ms?.toFixed(1) ?? "N/A"} / ${report.p99_ms?.toFixed(1) ?? "N/A"} ms`,
    "=========================================================",
    "",
  ];

  return {
    stdout: lines.join("\n"),
    "results/availability-summary.json": JSON.stringify(report, null, 2),
  };
}
