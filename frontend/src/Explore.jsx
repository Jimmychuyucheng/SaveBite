import React, { useEffect, useMemo, useRef, useState } from "react";
import { MapContainer, Marker, Popup, TileLayer, useMap, useMapEvents } from "react-leaflet";
import L from "leaflet";
import { LocateFixed, MapPin, Search } from "lucide-react";
import { api, getToken, socketUrl } from "./api";
import { ErrorText, Field, formatDate, Modal, useAction } from "./ui";

const alphabet = "0123456789bcdefghjkmnpqrstuvwxyz";
// 將座標轉成後端使用的五碼地理格子，供 WebSocket 訂閱。
function geohash5(lat, lng) {
  const ranges = [[-180, 180], [-90, 90]];
  const coords = [lng, lat];
  let result = "", bits = 0, value = 0;
  for (let i = 0; i < 25; i++) {
    const axis = i % 2, range = ranges[axis], mid = (range[0] + range[1]) / 2;
    value <<= 1;
    if (coords[axis] >= mid) { value |= 1; range[0] = mid; } else range[1] = mid;
    if (++bits === 5) { result += alphabet[value]; bits = 0; value = 0; }
  }
  return result;
}

// 與後端相同方式在圓內取樣，訂閱搜尋範圍涵蓋的格子。
function areaCells(lat, lng, radius) {
  const rad = Math.PI / 180, phi = lat * rad, lambda = lng * rad;
  const cells = new Set([geohash5(lat, lng)]);
  for (const fraction of [0.25, 0.5, 0.75, 1]) {
    const d = radius * fraction / 6371.0088;
    for (let bearing = 0; bearing < 360; bearing += 15) {
      const b = bearing * rad;
      const p = Math.asin(Math.sin(phi) * Math.cos(d) + Math.cos(phi) * Math.sin(d) * Math.cos(b));
      const l = lambda + Math.atan2(Math.sin(b) * Math.sin(d) * Math.cos(phi), Math.cos(d) - Math.sin(phi) * Math.sin(p));
      cells.add(geohash5(p / rad, ((l / rad + 540) % 360) - 180));
    }
  }
  return [...cells].sort();
}

function MapCenter({ center, onPick }) {
  const map = useMap();
  useMapEvents({ click: e => {
    const point = e.latlng.wrap();
    onPick([point.lat, point.lng]);
  } });
  useEffect(() => { map.setView(center, map.getZoom()); }, [map, center]);
  return null;
}

// 登入後連上即時服務；斷線時定期重試並以查詢補足畫面更新。
function useRealtime(user, center, radius, onUpdate) {
  const [mode, setMode] = useState("未登入");
  const update = useRef(onUpdate);
  useEffect(() => { update.current = onUpdate; }, [onUpdate]);
  useEffect(() => {
    if (!user) { setMode("未登入"); return; }
    let socket, stopped = false, retry, polling, renew;
    const areas = areaCells(center[0], center[1], radius);
    function fallback() {
      if (stopped) return;
      setMode("輪詢更新");
      if (!polling) polling = setInterval(() => update.current(), 15000);
    }
    async function connect() {
      try {
        const token = await getToken();
        if (stopped) return;
        if (areas.length > 25) { fallback(); return; }
        socket = new WebSocket(socketUrl());
        socket.onopen = () => {
          socket.send(JSON.stringify({ type: "auth", token }));
          socket.send(JSON.stringify({ type: "subscribe", areas }));
        };
        socket.onmessage = event => {
          let message;
          try { message = JSON.parse(event.data); } catch { return; }
          if (message.type === "ping") socket.send(JSON.stringify({ type: "pong" }));
          else if (message.type === "mode" && message.mode === "push") {
            setMode("即時更新"); clearInterval(polling); polling = null;
          } else if (message.type === "mode") fallback();
          else if (message.type === "listing_update") update.current();
        };
        socket.onclose = () => {
          if (stopped) return;
          fallback(); retry = setTimeout(connect, 10000);
        };
        socket.onerror = () => socket.close();
        // 連線使用的 Token 到期前重新連線，讓新憑證套用到 WebSocket。
        renew = setTimeout(() => { if (!stopped) socket.close(); }, 50 * 60 * 1000);
      } catch { fallback(); retry = setTimeout(connect, 15000); }
    }
    connect();
    return () => { stopped = true; clearTimeout(retry); clearTimeout(renew); clearInterval(polling); socket?.close(); };
  }, [user?.sub, center, radius]);
  return mode;
}

export default function Explore({ user, requireLogin, revision, onReserved, center, setCenter }) {
  const [draft, setDraft] = useState(center);
  const [radius, setRadius] = useState(2);
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [appliedCategory, setAppliedCategory] = useState("");
  const [items, setItems] = useState([]);
  const [selected, setSelected] = useState(null);
  const [qty, setQty] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const action = useAction();
  const mode = useRealtime(user, center, radius, () => setRefresh(x => x + 1));
  // 等使用者暫停輸入後才查分類，減少不必要的 API 請求。
  useEffect(() => {
    const timer = setTimeout(() => setAppliedCategory(category.trim()), 350);
    return () => clearTimeout(timer);
  }, [category]);
  useEffect(() => {
    let live = true;
    setLoading(true); setError("");
    const params = new URLSearchParams({ lat: center[0], lng: center[1], radius_km: radius });
    if (appliedCategory) params.set("food_type", appliedCategory);
    api("/listings?" + params).then(result => { if (live) setItems(result.items); })
      .catch(err => { if (live) setError(err.message); }).finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [center, radius, appliedCategory, refresh, revision]);
  const filtered = useMemo(() => items.filter(item =>
    (item.title + " " + item.store.name + " " + item.food_type).toLowerCase().includes(search.toLowerCase())
  ), [items, search]);
  function open(item) {
    action.run(async () => {
      const detail = await api("/listings/" + item.id);
      setSelected(detail); setQty(1);
    });
  }
  function reserve() {
    if (!user) { requireLogin(); return; }
    action.run(async () => {
      const result = await api("/listings/" + selected.id + "/reservations", {
        method: "POST", auth: true, data: { qty },
      });
      setSelected(null); setRefresh(x => x + 1); onReserved(result);
    });
  }
  function locate() {
    if (!navigator.geolocation) { setError("瀏覽器不支援定位"); return; }
    navigator.geolocation.getCurrentPosition(p => {
      const point = [p.coords.latitude, p.coords.longitude]; setDraft(point); setCenter(point);
    }, () => setError("無法取得位置，請允許定位或點選地圖"), { timeout: 10000 });
  }
  const pin = L.divIcon({ className: "map-pin-wrap", html: '<div class="map-pin">🍱</div>', iconSize: [40, 40] });
  const centerPin = L.divIcon({ className: "map-pin-wrap", html: '<div class="map-pin">◎</div>', iconSize: [36, 36] });
  return <main className="explore-layout">
    <section className="discovery-panel">
      <div className="eyebrow">附近的惜食好物</div>
      <h1>今天，別讓好食物<br /><em>被浪費。</em></h1>
      <p className="muted">選擇地圖上的位置，探索附近可預約的餐點。</p>
      <div className="searchbox"><Search size={18} /><input placeholder="搜尋已載入的店家、餐點" value={search} onChange={e => setSearch(e.target.value)} /></div>
      <div className="filter-row">
        <Field label="食物類型"><input placeholder="全部類型" value={category} onChange={e => setCategory(e.target.value)} /></Field>
        <Field label="範圍（公里）"><select value={radius} onChange={e => setRadius(Number(e.target.value))}>
          {[0.5, 1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n}</option>)}
        </select></Field>
      </div>
      <div className="results-head"><strong>附近貼文 · {filtered.length} 筆</strong>
        <small>{mode}</small><button onClick={() => setRefresh(x => x + 1)}>重新整理</button></div>
      <ErrorText error={error || (!selected && action.error)} />
      {loading && <p>載入中…</p>}
      {!loading && !filtered.length && <p className="muted">目前沒有符合的貼文。請點選地圖位置或調整篩選。</p>}
      <div className="listing-scroll">{filtered.map(item => <button className="listing-card" key={item.id} onClick={() => open(item)}>
        {item.photo_url ? <img className="listing-photo" src={item.photo_url} alt="" /> : <span className="food-art">🍱</span>}
        <span><small>{item.store.name} · {item.distance_km} 公里</small><strong>{item.title}</strong>
          <span>${item.price} · 剩 {item.remaining} 份</span><small>{formatDate(item.pickup_end)} 截止</small></span>
      </button>)}</div>
    </section>
    <section className="map-panel">
      <MapContainer center={center} zoom={14} className="map-canvas">
        <TileLayer attribution="© OpenStreetMap contributors" url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
        <MapCenter center={center} onPick={setDraft} />
        <Marker position={draft} icon={centerPin} />
        {filtered.map(item => <Marker key={item.id} position={[item.store.lat, item.store.lng]} icon={pin}
          eventHandlers={{ click: () => open(item) }}><Popup>{item.title}</Popup></Marker>)}
      </MapContainer>
      <div className="map-actions"><span><MapPin size={16} /> {draft[0].toFixed(4)}, {draft[1].toFixed(4)}</span>
        <button onClick={() => setCenter([...draft])}>搜尋此位置</button>
        <button onClick={locate} aria-label="使用目前位置"><LocateFixed size={17} /></button></div>
    </section>
    {selected && <Modal title={selected.title} onClose={() => setSelected(null)}>
      <div className="form-grid">
        {selected.photo_url && <img className="detail-photo full-field" src={selected.photo_url} alt={selected.title} />}
        <p className="full-field">{selected.store.name} · {selected.store.address}</p>
        <p className="full-field">{selected.description || "店家未提供說明"}<br />{selected.conditions}</p>
        <p className="full-field">領取時間 {formatDate(selected.pickup_start)} 至 {formatDate(selected.pickup_end)}</p>
        <Field label={"預約份數（剩 " + selected.remaining + " 份）"}><input type="number" min="1" max={selected.remaining}
          value={qty} onChange={e => setQty(Number(e.target.value))} /></Field>
        <div className="full-field"><ErrorText error={action.error} /></div>
        <button className="primary full-field" disabled={action.busy || selected.remaining < 1 || !Number.isInteger(qty) || qty < 1 || qty > selected.remaining}
          onClick={reserve}>{user ? "確認預約" : "登入後預約"}</button>
      </div>
    </Modal>}
  </main>;
}
