// 使用假 API 與本機 Chrome／Edge 操作畫面，不連 AWS、不需要真實帳號。
import http from "node:http";
import { spawn } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const browser = process.env.BROWSER_PATH || [
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/chromium", "/usr/bin/google-chrome",
].find(existsSync);
if (!browser) throw new Error("請用 BROWSER_PATH 指定 Chrome 或 Edge 執行檔");

const store = { id: 7, name: "測試店家", address: "測試地址", lat: 25.033, lng: 121.5654 };
const listing = { id: 9, store_id: 7, store, title: "測試便當", food_type: "bento",
  price: 50, original_price: 100, quantity_total: 5, remaining: 5, status: "active",
  pickup_start: new Date(Date.now() + 600000).toISOString(),
  pickup_end: new Date(Date.now() + 7200000).toISOString(), distance_km: 0.2, version: 1 };
let stores = [], reservations = [], preferences = null;
const calls = [];
const listingQueries = [];
const token = [Buffer.from('{"alg":"none"}').toString("base64url"),
  Buffer.from(JSON.stringify({ sub: "test-user", email: "test@example.test", exp: Math.floor(Date.now()/1000)+3600 })).toString("base64url"), "test"].join(".");
const session = { id_token: token, access_token: "fake", refresh_token: "fake", expires_in: 3600 };
const server = http.createServer(async (req, res) => {
  res.setHeader("Access-Control-Allow-Origin", "*");
  // 模擬 S3 的跨來源設定，允許瀏覽器先檢查 PUT 和 Content-Type。
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS");
  res.setHeader("Access-Control-Allow-Headers", "*");
  if (req.method === "OPTIONS") { res.writeHead(204); res.end(); return; }
  const url = new URL(req.url, "http://localhost");
  calls.push(req.method + " " + url.pathname);
  if (req.method === "GET" && url.pathname === "/listings") listingQueries.push(url.searchParams);
  let raw = ""; for await (const chunk of req) raw += chunk;
  let data = {}; try { data = JSON.parse(raw || "{}"); } catch { /* S3 照片不是 JSON。 */ }
  let body = {};
  const key = req.method + " " + url.pathname;
  // 模擬負載平衡器回傳 HTML 502，確認登入畫面會顯示清楚的提示。
  if (key === "POST /auth/login" && data.email === "gateway@example.test") {
    res.writeHead(502, { "Content-Type": "text/html" }); res.end("<html>Bad Gateway</html>"); return;
  }
  if (key === "POST /auth/login" || key === "POST /auth/refresh") body = session;
  else if (key === "POST /auth/signup") body = { status: "confirmation_required" };
  else if (key === "POST /auth/confirm") body = { status: "confirmed" };
  else if (key === "GET /listings") body = { items: [listing], count: 1 };
  else if (key === "GET /listings/map") body = { items: [{ store, listing_count: 1 }], next_after_id: null };
  else if (key === "GET /listings/9") body = listing;
  else if (key === "GET /stores") body = stores;
  else if (key === "POST /stores") { stores = [store]; body = store; }
  else if (key === "GET /listings/mine") body = stores.length ? [listing] : [];
  else if (key === "POST /listings") body = { ...listing, notification_status: "sent", scheduler_status: "scheduled" };
  else if (key === "POST /uploads/presign") body = { upload_url: "http://127.0.0.1:" + server.address().port + "/mock-upload", content_type: data.content_type, photo_key: "photos/test.png" };
  else if (key === "PUT /mock-upload") body = {};
  else if (key === "POST /listings/9/reservations") {
    reservations = [{ reservation_id: 12, listing_id: 9, listing_title: listing.title,
      store_name: store.name, store_address: store.address, qty: data.qty,
      reservation_status: "held", pickup_code: "123456", hold_until: listing.pickup_end }];
    body = { reservation_id: 12, scheduler_status: "scheduled", realtime_status: "published" };
  } else if (key === "GET /me/reservations") body = { items: reservations };
  else if (key === "DELETE /reservations/12") { reservations[0].reservation_status = "cancelled"; body = {}; }
  else if (key === "GET /subscriptions") body = preferences;
  else if (key === "POST /subscriptions") { preferences = data; body = { confirmation_required: true }; }
  else if (key.startsWith("PATCH /listings/9") || key === "POST /listings/9/quantity-adjustments"
    || key === "POST /listings/9/withdraw" || key === "POST /reservations/12/pickup") body = {};
  else { res.writeHead(404); res.end("{}"); return; }
  res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(body));
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
async function freePort() {
  const s = http.createServer(); await new Promise(r => s.listen(0, "127.0.0.1", r));
  const port = s.address().port; await new Promise(r => s.close(r)); return port;
}
const vitePort = await freePort(), debugPort = await freePort();
const profile = await mkdtemp(path.join(tmpdir(), "savebite-ui-"));
const children = [];
let ws;
const delay = ms => new Promise(r => setTimeout(r, ms));
async function waitFor(fn, label) {
  for (let i = 0; i < 100; i++) {
    try { const value = await fn(); if (value) return value; } catch { /* 等服務啟動。 */ }
    await delay(200);
  }
  throw new Error("等待逾時：" + label);
}
try {
  children.push(spawn(process.execPath, [path.join(root, "node_modules/vite/bin/vite.js"),
    "--host", "127.0.0.1", "--port", String(vitePort), "--strictPort"], {
    cwd: root, windowsHide: true, stdio: "ignore",
    env: { ...process.env, SAVEBITE_API_TARGET: "http://127.0.0.1:" + server.address().port },
  }));
  children.push(spawn(browser, ["--headless=new", "--disable-gpu", "--no-first-run",
    "--disable-background-networking", "--remote-debugging-port=" + debugPort,
    "--user-data-dir=" + profile, "about:blank"], { windowsHide: true, stdio: "ignore" }));
  await waitFor(() => fetch("http://127.0.0.1:" + vitePort).then(r => r.ok), "Vite");
  const tabs = await waitFor(() => fetch("http://127.0.0.1:" + debugPort + "/json/list").then(r => r.json()), "瀏覽器");
  ws = new WebSocket(tabs.find(t => t.type === "page").webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  let seq = 0; const pending = new Map();
  ws.onmessage = event => {
    const msg = JSON.parse(event.data); const pair = pending.get(msg.id);
    if (pair) { pending.delete(msg.id); msg.error ? pair.reject(msg.error) : pair.resolve(msg.result); }
    if (msg.method === "Page.javascriptDialogOpening") cdp("Page.handleJavaScriptDialog", { accept: true });
  };
  function cdp(method, params = {}) {
    const id = ++seq;
    return new Promise((resolve, reject) => { pending.set(id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params })); });
  }
  async function evaluate(expression) {
    const result = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text);
    return result.result.value;
  }
  await cdp("Page.enable"); await cdp("Network.enable");
  await cdp("Network.setBlockedURLs", { urls: ["*tile.openstreetmap.org*"] });
  await cdp("Page.addScriptToEvaluateOnNewDocument", { source: `
    const NativeSocket = window.WebSocket;
    window.WebSocket = class extends NativeSocket {
      constructor(url, ...args) {
        if (String(url).endsWith("/ws")) {
          const fake = { send() {}, close() { this.onclose?.(); } };
          // 測試可從瀏覽器注入一則區域更新，模擬 Redis 經 WebSocket 轉送。
          window.pushListingUpdate = () => fake.onmessage?.({ data: '{"type":"listing_update"}' });
          setTimeout(() => { fake.onopen?.(); fake.onmessage?.({data:'{"type":"mode","mode":"push"}'}); }, 20);
          return fake;
        }
        super(url, ...args);
      }
    };
  ` });
  await cdp("Page.navigate", { url: "http://127.0.0.1:" + vitePort });
  // 地圖應直接向可視範圍 API 載入店家，並建立中心點以外的店家標記。
  await waitFor(() => evaluate(`document.querySelectorAll(".leaflet-marker-icon").length >= 2`), "地圖店家標記");
  assert(calls.includes("GET /listings/map"));
  async function click(label) {
    await waitFor(() => evaluate(`(() => { const b = [...document.querySelectorAll("button")].findLast(x => x.textContent.trim() === ${JSON.stringify(label)}); if (!b || b.disabled) return false; b.click(); return true; })()`), label);
  }
  async function fill(label, value) {
    await waitFor(() => evaluate(`(() => {
      const l = [...document.querySelectorAll("label")].find(x => x.firstElementChild?.textContent === ${JSON.stringify(label)});
      const el = l?.querySelector("input,textarea,select"); if (!el) return false;
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, ${JSON.stringify(value)});
      el.dispatchEvent(new Event("input", { bubbles: true })); el.dispatchEvent(new Event("change", { bubbles: true })); return true;
    })()`), label);
  }
  async function modalClosed() {
    await waitFor(() => evaluate('!document.querySelector("[role=dialog]")'), "視窗關閉");
  }
  async function control(selector, value) {
    await waitFor(() => evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false;
      const proto = el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, ${JSON.stringify(value)});
      el.dispatchEvent(new Event(el.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
      return true;
    })()`), selector);
  }
  // 搜尋只篩目前清單，清除後應恢復。
  await control(".searchbox input", "不存在的餐點");
  await waitFor(() => evaluate('document.querySelectorAll(".listing-card").length === 0'), "搜尋結果");
  await waitFor(() => evaluate('document.body.textContent.includes("請清除或更換搜尋文字")'), "空結果提示");
  await control(".searchbox input", "");
  await waitFor(() => evaluate('document.querySelectorAll(".listing-card").length === 1'), "清除搜尋");
  await control(".filter-row .field:nth-child(2) select", "5");
  await waitFor(() => listingQueries.some(q => q.get("radius_km") === "5"), "範圍查詢");
  await control(".filter-row .field:first-child select", "bento");
  await waitFor(() => listingQueries.some(q => q.get("food_type") === "bento"), "分類查詢");
  await control(".filter-row .field:first-child select", "");
  // 聚焦地圖後用方向鍵移動，確認搜尋中心跟著改變。
  const beforeMove = listingQueries.length;
  await evaluate('document.querySelector(".leaflet-container").focus()');
  await cdp("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowRight", code: "ArrowRight", windowsVirtualKeyCode: 39 });
  await cdp("Input.dispatchKeyEvent", { type: "keyUp", key: "ArrowRight", code: "ArrowRight", windowsVirtualKeyCode: 39 });
  await waitFor(() => listingQueries.slice(beforeMove).some(q => Math.abs(Number(q.get("lng")) - 121.5654) > 0.0001), "移動地圖更新中心");
  await click("登入 / 註冊"); await fill("Email", "gateway@example.test");
  await fill("密碼（至少 8 碼）", "testpass1"); await click("登入");
  await waitFor(() => evaluate('document.body.textContent.includes("後端服務暫時無法回應（502）")'), "登入 502 提示");
  await evaluate('document.querySelector("[role=dialog] button[aria-label]")?.click()');
  await modalClosed();
  // 驗證註冊成功後，確認 Email 欄位會在同一個視窗內出現。
  await click("登入 / 註冊"); await click("註冊");
  await fill("姓名", "測試使用者"); await fill("Email", "test@example.test");
  await fill("密碼（至少 8 碼）", "testpass1"); await click("建立帳號");
  await fill("Email 驗證碼", "123456"); await click("確認 Email");
  await waitFor(() => calls.includes("POST /auth/confirm"), "Email 確認");
  await fill("密碼（至少 8 碼）", "testpass1");
  await click("登入"); await modalClosed();
  await click("店家工作台"); await click("建立店家");
  await fill("店名", "測試店家"); await fill("地址", "測試地址"); await click("建立店家"); await modalClosed();
  await click("發布貼文"); await fill("貼文標題", "測試便當"); await fill("食物類型", "bento");
  await fill("售價", "50");
  // 將小型測試 PNG 放入檔案欄，確認瀏覽器確實走 S3 PUT 上傳流程。
  const image = path.join(profile, "test.png");
  await writeFile(image, Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=", "base64"));
  const doc = await cdp("DOM.getDocument");
  const input = await cdp("DOM.querySelector", { nodeId: doc.root.nodeId, selector: 'input[type="file"]' });
  await cdp("DOM.setFileInputFiles", { nodeId: input.nodeId, files: [image] });
  await click("儲存貼文"); await modalClosed();
  await waitFor(() => calls.includes("PUT /mock-upload") && calls.includes("POST /listings"), "照片與貼文");
  await click("編輯"); await click("儲存貼文"); await modalClosed();
  await waitFor(() => calls.includes("PATCH /listings/9"), "編輯貼文");
  await click("調整份數"); await fill("差額（增加填正數，減少填負數）", "2"); await click("確認調整份數"); await modalClosed();
  await waitFor(() => calls.includes("POST /listings/9/quantity-adjustments"), "調整份數");
  await click("核銷預約"); await fill("顧客的預約 ID", "12"); await fill("顧客的取貨碼", "123456"); await click("確認核銷預約"); await modalClosed();
  await waitFor(() => calls.includes("POST /reservations/12/pickup"), "核銷");
  await click("延後截止"); await fill("新的截止時間", "2030-01-01T12:00"); await click("確認延後領取截止"); await modalClosed();
  await waitFor(() => calls.includes("PATCH /listings/9/pickup-end"), "延後截止");
  await click("下架"); await click("確認下架貼文"); await modalClosed();
  await waitFor(() => calls.includes("POST /listings/9/withdraw"), "下架");
  await click("探索地圖");
  await waitFor(() => evaluate('document.body.textContent.includes("即時更新")'), "WebSocket");
  await waitFor(() => evaluate('[...document.querySelectorAll(".listing-card")].length > 0'), "貼文清單");
  await evaluate('document.querySelector(".listing-card").click()');
  // 詳情開啟時收到事件，也應重新讀取剩餘份數。
  await waitFor(() => evaluate('document.querySelector("[role=dialog]") !== null'), "貼文詳情");
  listing.remaining = 4;
  await evaluate('window.pushListingUpdate()');
  await waitFor(() => evaluate('document.body.textContent.includes("預約份數（剩 4 份）")'), "即時更新詳情");
  const beforeFocus = listingQueries.length;
  await evaluate('window.dispatchEvent(new Event("focus"))');
  await waitFor(() => listingQueries.length > beforeFocus, "回到分頁補查");
  await click("確認預約"); await click("取消預約");
  // 瀏覽器確認視窗由 CDP 自動接受。
  assert(calls.includes("POST /listings/9/reservations"));
  await waitFor(() => calls.includes("DELETE /reservations/12"), "取消預約");
  await click("通知設定"); await click("儲存通知偏好");
  await waitFor(() => calls.includes("POST /subscriptions"), "通知偏好");
  assert(calls.includes("POST /stores")); assert(calls.includes("POST /listings"));
  console.log("UI 測試通過：登入、店家、貼文、探索、預約與通知偏好（假 API）。");
} finally {
  ws?.close(); children.forEach(child => child.kill()); server.close();
  // 僅移除本測試剛建立的獨立暫存目錄。
  if (path.dirname(profile) === tmpdir() && path.basename(profile).startsWith("savebite-ui-")) {
    await delay(1000); await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
  }
}
