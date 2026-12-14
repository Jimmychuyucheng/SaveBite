// k6 共用設定與工具函式

export const BASE_URL = (__ENV.BASE_URL || "http://localhost:8000").replace(/\/+$/, "");

export function envInt(name, defaultValue) {
  const raw = __ENV[name];
  if (raw === undefined || raw === "") {
    return defaultValue;
  }
  const parsed = Number.parseInt(raw, 10);
  if (Number.isNaN(parsed)) {
    throw new Error(`環境變數 ${name} 必須為整數，收到：${raw}`);
  }
  return parsed;
}

export function envFloat(name, defaultValue) {
  const raw = __ENV[name];
  if (raw === undefined || raw === "") {
    return defaultValue;
  }
  const parsed = Number.parseFloat(raw);
  if (Number.isNaN(parsed)) {
    throw new Error(`環境變數 ${name} 必須為數值，收到：${raw}`);
  }
  return parsed;
}

export function jsonHeaders(extra = {}) {
  return Object.assign(
    {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    extra,
  );
}

/**
 * 組合 k6 handleSummary 回傳物件：
 * 預設只輸出至 stdout，避免在未建立 results/ 目錄或不同工作目錄下執行時寫檔失敗；
 * 有提供環境變數 SUMMARY_FILE 時才額外寫出 JSON 報告檔。
 */
export function buildSummaryOutput(stdoutText, reportObj) {
  const output = { stdout: stdoutText };
  const summaryFile = __ENV.SUMMARY_FILE;
  if (summaryFile) {
    output[summaryFile] = JSON.stringify(reportObj, null, 2);
  }
  return output;
}
