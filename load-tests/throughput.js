/**
 * SaveBite 吞吐量基準壓測腳本（ARCHITECTURE.md §9 實驗三：1 台 vs. 2 台 EC2 吞吐量比較）
 *
 * 用法：
 *   k6 run -e BASE_URL=http://<ALB_DNS> -e MAX_VUS=100 load-tests/throughput.js
 *   # 若同時想測貼文詳情端點，可加上 -e LISTING_ID=<id>
 */

import http from "k6/http";
import { check, sleep } from "k6";
import { BASE_URL, envFloat, envInt, jsonHeaders } from "./lib/config.js";

const MAX_VUS = envInt("MAX_VUS", 100);
const LISTING_ID = __ENV.LISTING_ID || "";
const LAT = envFloat("LAT", 24.1508);
const LNG = envFloat("LNG", 120.6512);
const RADIUS_KM = envFloat("RADIUS_KM", 5.0);

export const options = {
  stages: [
    { duration: "30s", target: Math.max(1, Math.floor(MAX_VUS * 0.25)) },
    { duration: "1m", target: Math.max(1, Math.floor(MAX_VUS * 0.5)) },
    { duration: "1m", target: MAX_VUS },
    { duration: "30s", target: 0 },
  ],
  thresholds: {
    http_req_failed: ["rate<0.01"],
    http_req_duration: ["p(95)<1000"],
  },
};

export default function () {
  const listRes = http.get(
    `${BASE_URL}/listings?lat=${LAT}&lng=${LNG}&radius_km=${RADIUS_KM}`,
    {
      headers: jsonHeaders(),
      tags: { endpoint: "list_nearby_listings" },
    },
  );
  check(listRes, { "GET /listings status 200": (r) => r.status === 200 });

  if (LISTING_ID) {
    const detailRes = http.get(`${BASE_URL}/listings/${LISTING_ID}`, {
      headers: jsonHeaders(),
      tags: { endpoint: "get_listing_detail" },
    });
    check(detailRes, { "GET /listings/{id} status 200": (r) => r.status === 200 });
  }

  sleep(0.2);
}

export function handleSummary(data) {
  const report = {
    scenario: "throughput",
    base_url: BASE_URL,
    max_vus: MAX_VUS,
    total_requests: data.metrics.http_reqs?.values?.count ?? 0,
    rps: data.metrics.http_reqs?.values?.rate ?? 0,
    error_rate_pct: Number(((data.metrics.http_req_failed?.values?.rate ?? 0) * 100).toFixed(3)),
    p50_ms: data.metrics.http_req_duration?.values?.["p(50)"] ?? null,
    p95_ms: data.metrics.http_req_duration?.values?.["p(95)"] ?? null,
    p99_ms: data.metrics.http_req_duration?.values?.["p(99)"] ?? null,
  };

  const lines = [
    "",
    "================ SaveBite 吞吐量壓測報告 ================",
    `目標網址         : ${BASE_URL}`,
    `最高併發 VUs     : ${MAX_VUS}`,
    `總請求數 / RPS   : ${report.total_requests} / ${report.rps.toFixed(1)} req/s`,
    `錯誤率           : ${report.error_rate_pct}%`,
    `p50 / p95 / p99  : ${report.p50_ms?.toFixed(1) ?? "N/A"} / ${report.p95_ms?.toFixed(1) ?? "N/A"} / ${report.p99_ms?.toFixed(1) ?? "N/A"} ms`,
    "=========================================================",
    "",
  ];

  return {
    stdout: lines.join("\n"),
    "results/throughput-summary.json": JSON.stringify(report, null, 2),
  };
}
