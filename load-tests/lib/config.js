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
