// 開發版經 Vite 轉送；正式打包後直接呼叫同一個 FastAPI 網址。
export const apiBase = import.meta.env.DEV || import.meta.env.MODE === "development" ? "/api" : "";
const sessionKey = "savebite.refresh";
let idToken = null;
let expiresAt = 0;
let refreshing = null;
let sessionVersion = 0;

function announce() {
  window.dispatchEvent(new Event("savebite-session"));
}

// 只用未驗證的內容顯示登入者與安排更新，真正的身分由後端驗證。
function claims(token) {
  try {
    const part = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(part));
  } catch { return {}; }
}

export function sessionInfo() {
  if (!idToken) return null;
  const data = claims(idToken);
  return { email: data.email || "已登入使用者", sub: data.sub };
}

export function saveSession(result) {
  sessionVersion++;
  idToken = result.id_token;
  expiresAt = (claims(idToken).exp || 0) * 1000;
  if (result.refresh_token) sessionStorage.setItem(sessionKey, result.refresh_token);
  else sessionStorage.removeItem(sessionKey);
  announce();
}

export function logout() {
  sessionVersion++;
  idToken = null;
  expiresAt = 0;
  sessionStorage.removeItem(sessionKey);
  announce();
}

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function request(path, options = {}, token = null) {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  let response;
  try { response = await fetch(`${apiBase}${path}`, { ...options, headers }); }
  catch { throw new ApiError(0, "無法連線到後端，請確認 FastAPI 已啟動"); }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    // 負載平衡器可能回傳 HTML 錯誤頁，這時請使用者稍後重試。
    const gatewayError = [502, 503, 504].includes(response.status);
    const fallback = gatewayError
      ? `後端服務暫時無法回應（${response.status}），請稍後再試或通知管理員。`
      : `資料格式或服務錯誤（${response.status}）`;
    const detail = typeof body?.detail === "string" ? body.detail : fallback;
    throw new ApiError(response.status, detail);
  }
  return body;
}

// 同時間只更新一次，避免輪替憑證被多個請求重複使用。
export async function getToken(force = false) {
  if (!force && idToken && expiresAt > Date.now() + 30000) return idToken;
  if (refreshing) return refreshing;
  const refresh = sessionStorage.getItem(sessionKey);
  if (!refresh) throw new ApiError(401, "請先登入");
  const version = sessionVersion;
  refreshing = (async () => {
    try {
      const result = await request("/auth/refresh", { method: "POST", body: JSON.stringify({ refresh_token: refresh }) });
      // 登出或切換帳號後，較晚回來的更新結果不可覆蓋目前帳號。
      if (version !== sessionVersion) throw new ApiError(401, "登入狀態已變更");
      saveSession(result);
      return idToken;
    } catch (error) {
      if (version === sessionVersion && (error.status === 401 || error.status === 403)) logout();
      throw error;
    } finally { refreshing = null; }
  })();
  return refreshing;
}

// 只有明確收到 401 才更新後重試一次；網路中斷的寫入不自動重送。
export async function api(path, { method = "GET", data, auth = false } = {}) {
  const options = { method, ...(data === undefined ? {} : { body: JSON.stringify(data) }) };
  const token = auth ? await getToken() : null;
  try { return await request(path, options, token); }
  catch (error) {
    if (!auth || error.status !== 401) throw error;
    return request(path, options, await getToken(true));
  }
}

// S3 表單直接送到 AWS；簽名欄位只留在記憶體，不寫入日誌。
export async function uploadPhoto(file) {
  const form = await api("/uploads/presign", {
    method: "POST", auth: true, data: { content_type: file.type, file_size: file.size },
  });
  let response;
  // 瀏覽器會依 File 自動送出 Content-Length，符合後端簽名的長度。
  try { response = await fetch(form.upload_url, {
    method: "PUT", headers: { "Content-Type": form.content_type }, body: file,
  }); }
  catch { throw new Error("無法連線到 S3，請確認網路及 Bucket 的 CORS PUT 設定"); }
  if (!response.ok) throw new Error(`照片上傳失敗（S3 ${response.status}）`);
  return form.photo_key;
}

export function socketUrl() {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${location.host}${apiBase}/ws`;
}
