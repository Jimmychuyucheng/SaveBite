import React, { useEffect, useMemo, useRef, useState } from "react";
import { MapContainer, Marker, Popup, TileLayer, useMap, useMapEvents } from "react-leaflet";
import L from "leaflet";
import { LocateFixed, MapPin, Search } from "lucide-react";
import { api, getToken, socketUrl } from "./api";
import { ErrorText, Field, formatDate, Modal, useAction } from "./ui";

const alphabet = "0123456789bcdefghjkmnpqrstuvwxyz";
// 畫面顯示中文，查詢時使用資料庫中的分類代碼。
const foodTypes = [
  ["bento", "便當"], ["bread", "麵包"], ["dessert", "甜點"],
  ["produce", "蔬果"], ["beverage", "飲品"],
];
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

// Leaflet 拖曳後的經度可能超過 180 度，轉回後端接受的範圍。
function visibleBounds(map) {
  const bounds = map.getBounds();
  const normalize = lng => ((lng + 180) % 360 + 360) % 360 - 180;
  const west = bounds.getWest(), east = bounds.getEast();
  return {
    south: Math.max(-90, bounds.getSouth()),
    north: Math.min(90, bounds.getNorth()),
    west: east - west >= 360 ? -180 : normalize(west),
    east: east - west >= 360 ? 180 : normalize(east),
  };
}

function MapCenter({ center, onPick, onBounds, onMove }) {
  const map = useMap();
  function updateVisibleArea() {
    onBounds(visibleBounds(map));
    // 拖曳或縮放結束後，以畫面中心重新搜尋附近貼文。
    const point = map.getCenter().wrap();
    onMove([point.lat, point.lng]);
  }
  useMapEvents({
    click: e => {
      const point = e.latlng.wrap();
      onPick([point.lat, point.lng]);
    },
    moveend: updateVisibleArea,
    resize: () => onBounds(visibleBounds(map)),
  });
  // 搜尋中心改變時移動地圖，並取得目前畫面四邊的座標。
  useEffect(() => {
    const current = map.getCenter().wrap();
    if (Math.abs(current.lat - center[0]) > 0.000001 || Math.abs(current.lng - center[1]) > 0.000001) {
      map.setView(center, map.getZoom());
    }
    onBounds(visibleBounds(map));
  }, [map, center, onBounds]);
  return null;
}

// 登入後連上即時服務；斷線時定期重試並以查詢補足畫面更新。
export function useRealtime(user, center, radius, onUpdate, extraAreas) {
  const [mode, setMode] = useState("未登入");
  const update = useRef(onUpdate);
  useEffect(() => { update.current = onUpdate; }, [onUpdate]);
  useEffect(() => {
    if (!user) { setMode("未登入"); return; }
    let socket, stopped = false, retry, renew;
    // 自己的店家與預約即使在地圖中心以外，也優先訂閱其區域。
    const allAreas = [...new Set([...extraAreas, ...areaCells(center[0], center[1], radius)])];
    const areas = allAreas.slice(0, 25);
    function fallback() {
      if (stopped) return;
      setMode("輪詢更新");
      // App 會定期補查所有頁面，這裡只更新連線狀態。
    }
    async function connect() {
      try {
        const token = await getToken();
        if (stopped) return;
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
            setMode(allAreas.length > 25 ? "部分即時更新" : "即時更新");
            // 重新連線時補查，避免斷線期間的事件遺失。
            update.current();
          } else if (message.type === "mode") fallback();
          else if (message.type === "listing_update") update.current();
        };
        socket.onclose = () => {
          if (stopped) return;
          clearTimeout(renew);
          fallback(); retry = setTimeout(connect, 10000);
        };
        socket.onerror = () => socket.close();
        // 連線使用的 Token 到期前重新連線，讓新憑證套用到 WebSocket。
        renew = setTimeout(() => { if (!stopped) socket.close(); }, 50 * 60 * 1000);
      } catch { fallback(); retry = setTimeout(connect, 15000); }
    }
    connect();
    return () => { stopped = true; clearTimeout(retry); clearTimeout(renew); socket?.close(); };
  }, [user?.sub, center, radius, extraAreas]);
  return mode;
}

export default function Explore({ user, requireLogin, revision, onReserved, center, setCenter, radius, setRadius, mode, changed }) {
  const [draft, setDraft] = useState(center);
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [items, setItems] = useState([]);
  const [bounds, setBounds] = useState(null);
  const [mapStores, setMapStores] = useState([]);
  const [mapError, setMapError] = useState("");
  const [selected, setSelected] = useState(null);
  const [qty, setQty] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const action = useAction();
  // 詳情開著時也重新讀取，讓份數、價格與照片跟隨最新資料。
  const selectedId = selected?.id;
  useEffect(() => {
    if (!selectedId) return;
    let live = true;
    api("/listings/" + selectedId).then(detail => {
      if (live) setSelected(detail);
    }).catch(err => {
      if (live && err.status === 404) {
        setSelected(null); setError("這篇貼文已無法查看，請重新選擇。");
      }
    });
    return () => { live = false; };
  }, [selectedId, revision]);
  // 畫面停止移動後分批載入範圍內的店家，避免拖曳時連續送出請求。
  useEffect(() => {
    if (!bounds) return;
    let live = true;
    const timer = setTimeout(async () => {
      try {
        const params = new URLSearchParams(bounds);
        if (category) params.set("food_type", category);
        const stores = [];
        let after = null;
        do {
          if (after !== null) params.set("after_id", after);
          const result = await api("/listings/map?" + params);
          if (!live) return;
          stores.push(...result.items);
          after = result.next_after_id;
        } while (after !== null);
        setMapStores(stores); setMapError("");
      } catch (err) {
        if (live) setMapError(err.message);
      }
    }, 250);
    return () => { live = false; clearTimeout(timer); };
  }, [bounds, category, refresh, revision]);
  useEffect(() => {
    let live = true;
    setLoading(true); setError("");
    const params = new URLSearchParams({ lat: center[0], lng: center[1], radius_km: radius });
    if (category) params.set("food_type", category);
    api("/listings?" + params).then(result => { if (live) setItems(result.items); })
      .catch(err => { if (live) setError(err.message); }).finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [center, radius, category, refresh, revision]);
  const filtered = useMemo(() => items.filter(item =>
    (item.title + " " + item.store.name).toLowerCase().includes(search.trim().toLowerCase())
  ), [items, search]);
  function moveSearchCenter(point) {
    setDraft(point);
    setCenter(previous => Math.abs(previous[0] - point[0]) < 0.000001
      && Math.abs(previous[1] - point[1]) < 0.000001 ? previous : point);
  }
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
      <div className="searchbox"><Search size={18} /><input aria-label="搜尋店家或餐點" placeholder="搜尋目前範圍的店家、餐點" value={search} onChange={e => setSearch(e.target.value)} /></div>
      <div className="filter-row">
        <Field label="食物類型"><select value={category} onChange={e => setCategory(e.target.value)}>
          <option value="">全部類型</option>
          {foodTypes.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></Field>
        <Field label="範圍（公里）"><select value={radius} onChange={e => setRadius(Number(e.target.value))}>
          {[0.5, 1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n}</option>)}
        </select></Field>
      </div>
      <div className="results-head"><strong>附近貼文 · {filtered.length} 筆</strong>
        <small>{mode}</small><button onClick={() => setRefresh(x => x + 1)}>重新整理</button></div>
      <ErrorText error={error || (!selected && action.error)} />
      {loading && <p>載入中…</p>}
      {!loading && !error && !filtered.length && <p className="muted" role="status">
        目前沒有符合的貼文。搜尋中心 {center[0].toFixed(4)}, {center[1].toFixed(4)}，範圍 {radius} 公里。
        {search.trim() ? "請清除或更換搜尋文字。" : category ? "請改選其他食物類型或擴大範圍。" : "請擴大範圍或移動地圖；已截止的貼文不會顯示。"}
      </p>}
      <div className="listing-scroll">{filtered.map(item => <button className="listing-card" key={item.id} onClick={() => open(item)}>
        {item.photo_url ? <img className="listing-photo" src={item.photo_url} alt="" /> : <span className="food-art">🍱</span>}
        <span><small>{item.store.name} · {item.distance_km} 公里</small><strong>{item.title}</strong>
          <span>${item.price} · 剩 {item.remaining} 份</span><small>{formatDate(item.pickup_end)} 截止</small></span>
      </button>)}</div>
    </section>
    <section className="map-panel">
      <MapContainer center={center} zoom={14} className="map-canvas">
        <TileLayer attribution="© OpenStreetMap contributors" url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
        <MapCenter center={center} onPick={setDraft} onBounds={setBounds} onMove={moveSearchCenter} />
        <Marker position={draft} icon={centerPin} />
        {mapStores.map(({ store, listing_count }) => <Marker key={store.id} position={[store.lat, store.lng]} icon={pin}>
          <Popup autoPan={false}><strong>{store.name}</strong><br />{store.address}<br />有效貼文 {listing_count} 筆<br />
            <button onClick={() => {
              const point = [store.lat, store.lng]; setDraft(point); setCenter(point);
            }}>查看附近貼文</button>
          </Popup>
        </Marker>)}
      </MapContainer>
      {mapError && <div className="map-actions"><ErrorText error={"地圖標記載入失敗：" + mapError} /></div>}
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
