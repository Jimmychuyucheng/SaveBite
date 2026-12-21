#!/usr/bin/env node
/**
 * 即時同步延遲量測（ARCHITECTURE.md §2「即時同步 p95 < 1 秒」）
 *
 * 流程：
 *   1. 店家帳號登入，建立測試店家與貼文
 *   2. 觀看者帳號開 CONNECTIONS 條 WebSocket，訂閱該店家的 geohash5 區域
 *      （ALB 會把連線分到不同 EC2，所以也驗證跨機器的 Redis Pub/Sub）
 *   3. 店家呼叫 ROUNDS 次 POST /listings/{id}/quantity-adjustments（+1／-1 交替）
 *   4. 每次記錄「API 送出 → 每條連線收到該版本事件」的端到端延遲
 *
 * 用法（帳密用環境變數，不寫進程式碼）：
 *   BASE_URL=http://<ALB_DNS> PROVIDER_EMAIL=... CONSUMER_EMAIL=... PASSWORD=... \
 *   ROUNDS=100 CONNECTIONS=10 node load-tests/realtime-latency.mjs
 *
 * 需要 Node 22 以上（內建 WebSocket）。
 */

const BASE_URL = (process.env.BASE_URL || "http://localhost:8000").replace(/\/+$/, "");
const PROVIDER_EMAIL = process.env.PROVIDER_EMAIL;
const CONSUMER_EMAIL = process.env.CONSUMER_EMAIL;
const PASSWORD = process.env.PASSWORD;
const ROUNDS = Number(process.env.ROUNDS || 100);
const CONNECTIONS = Number(process.env.CONNECTIONS || 10);
const INTERVAL_MS = Number(process.env.INTERVAL_MS || 300);
const EVENT_TIMEOUT_MS = Number(process.env.EVENT_TIMEOUT_MS || 5000);
const LAT = Number(process.env.LAT || 24.1508);
const LNG = Number(process.env.LNG || 120.6512);

if (!PROVIDER_EMAIL || !CONSUMER_EMAIL || !PASSWORD) {
  console.error("請設定 PROVIDER_EMAIL、CONSUMER_EMAIL、PASSWORD");
  process.exit(1);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function geohash(lat, lng, precision = 5) {
  const base32 = "0123456789bcdefghjkmnpqrstuvwxyz";
  let [latMin, latMax, lngMin, lngMax] = [-90, 90, -180, 180];
  let hash = "";
  let bit = 0;
  let ch = 0;
  let even = true;
  while (hash.length < precision) {
    if (even) {
      const mid = (lngMin + lngMax) / 2;
      if (lng >= mid) { ch |= 1 << (4 - bit); lngMin = mid; } else { lngMax = mid; }
    } else {
      const mid = (latMin + latMax) / 2;
      if (lat >= mid) { ch |= 1 << (4 - bit); latMin = mid; } else { latMax = mid; }
    }
    even = !even;
    if (bit < 4) { bit += 1; } else { hash += base32[ch]; bit = 0; ch = 0; }
  }
  return hash;
}

async function api(method, path, { token, body } = {}) {
  const res = await fetch(`${BASE_URL}${path}`, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path} → ${res.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
}

async function login(email) {
  const data = await api("POST", "/auth/login", { body: { email, password: PASSWORD } });
  return data.id_token;
}

function percentile(sorted, p) {
  if (sorted.length === 0) return NaN;
  const idx = Math.min(sorted.length - 1, Math.ceil((p / 100) * sorted.length) - 1);
  return sorted[Math.max(0, idx)];
}

async function main() {
  const providerToken = await login(PROVIDER_EMAIL);
  const consumerToken = await login(CONSUMER_EMAIL);

  const store = await api("POST", "/stores", {
    token: providerToken,
    body: { name: "Realtime Latency Test Store", category: "測試", address: "實驗用", lat: LAT, lng: LNG },
  });
  const now = Date.now();
  const listing = await api("POST", "/listings", {
    token: providerToken,
    body: {
      store_id: store.id,
      title: "即時延遲測試貼文",
      food_type: "便當",
      quantity_total: 500,
      price: 0,
      pickup_start: new Date(now - 60_000).toISOString(),
      pickup_end: new Date(now + 2 * 3600_000).toISOString(),
    },
  });
  const area = geohash(LAT, LNG, 5);
  console.log(`店家 ${store.id}、貼文 ${listing.id}、區域 ${area}`);

  // 事件可能比 API 回應更早到，所以先依版本號記下每條連線收到的絕對時間。
  // version → Map<connIndex, performance.now()>
  const arrivals = new Map();
  const sockets = [];
  const wsUrl = `${BASE_URL.replace(/^http/, "ws")}/ws`;

  for (let i = 0; i < CONNECTIONS; i += 1) {
    const ws = new WebSocket(wsUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", reject, { once: true });
    });
    let ready;
    const readyPromise = new Promise((r) => { ready = r; });
    ws.addEventListener("message", (ev) => {
      const now = performance.now();
      const msg = JSON.parse(ev.data);
      if (msg.type === "mode") { ready(msg.mode); return; }
      if (msg.type === "ping") { ws.send(JSON.stringify({ type: "pong" })); return; }
      if (msg.type === "listing_update" && msg.listing_id === listing.id) {
        if (!arrivals.has(msg.version)) arrivals.set(msg.version, new Map());
        const seen = arrivals.get(msg.version);
        if (!seen.has(i)) seen.set(i, now);
      }
    });
    ws.send(JSON.stringify({ type: "auth", token: consumerToken }));
    ws.send(JSON.stringify({ type: "subscribe", areas: [area] }));
    const mode = await readyPromise;
    if (mode !== "push") throw new Error(`連線 ${i} 進入 ${mode} 模式，Redis 可能不可用`);
    sockets.push(ws);
  }
  console.log(`${CONNECTIONS} 條 WebSocket 已訂閱，開始 ${ROUNDS} 輪份數調整`);

  const latencies = [];
  const apiLatencies = [];
  let missed = 0;
  for (let round = 0; round < ROUNDS; round += 1) {
    const delta = round % 2 === 0 ? -1 : 1;
    const sentAt = performance.now();
    const res = await api("POST", `/listings/${listing.id}/quantity-adjustments`, {
      token: providerToken,
      body: { delta },
    });
    apiLatencies.push(performance.now() - sentAt);
    const version = res.version;
    if (!arrivals.has(version)) arrivals.set(version, new Map());
    const seen = arrivals.get(version);
    const deadline = performance.now() + EVENT_TIMEOUT_MS;
    while (seen.size < CONNECTIONS && performance.now() < deadline) await sleep(5);
    missed += CONNECTIONS - seen.size;
    for (const t of seen.values()) latencies.push(t - sentAt);
    await sleep(INTERVAL_MS);
  }

  sockets.forEach((ws) => ws.close());
  latencies.sort((a, b) => a - b);
  apiLatencies.sort((a, b) => a - b);
  const fmt = (v) => `${v.toFixed(1)} ms`;
  const result = {
    rounds: ROUNDS,
    connections: CONNECTIONS,
    events_expected: ROUNDS * CONNECTIONS,
    events_received: latencies.length,
    events_missed: missed,
    e2e_p50: fmt(percentile(latencies, 50)),
    e2e_p95: fmt(percentile(latencies, 95)),
    e2e_p99: fmt(percentile(latencies, 99)),
    e2e_max: fmt(latencies[latencies.length - 1] ?? NaN),
    api_p50: fmt(percentile(apiLatencies, 50)),
    api_p95: fmt(percentile(apiLatencies, 95)),
    listing_id: listing.id,
  };
  console.log(JSON.stringify(result, null, 2));
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
