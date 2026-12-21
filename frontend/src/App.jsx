import React, { useCallback, useEffect, useState } from "react";
import { Bell, Compass, Leaf, ShoppingBag, Store } from "lucide-react";
import { getToken, logout, sessionInfo } from "./api";
import AuthForm from "./AuthForm";
import Explore, { useRealtime } from "./Explore";
import Notifications from "./Notifications";
import { Provider, Reservations } from "./Workspace";

const pages = [
  ["explore", "探索地圖", Compass], ["reservations", "我的預約", ShoppingBag],
  ["provider", "店家工作台", Store], ["alerts", "通知設定", Bell],
];

// 主畫面負責登入狀態與換頁；各頁面透過 api.js 和 FastAPI 溝通。
export default function App() {
  const [user, setUser] = useState(sessionInfo);
  const [page, setPage] = useState("explore");
  const [authOpen, setAuthOpen] = useState(false);
  const [destination, setDestination] = useState(null);
  const [center, setCenter] = useState([25.033, 121.5654]);
  const [radius, setRadius] = useState(2);
  const [extraAreas, setExtraAreas] = useState([]);
  const [revision, setRevision] = useState(0);
  const [notice, setNotice] = useState("");
  const changed = useCallback(() => setRevision(x => x + 1), []);
  // 所有頁面共用一條區域連線，收到事件後通知目前頁面重新查詢。
  const mode = useRealtime(user, center, radius, changed, extraAreas);
  const updateAreas = useCallback(areas => {
    const next = [...new Set(areas.filter(Boolean))].sort();
    setExtraAreas(previous => previous.join(",") === next.join(",") ? previous : next);
  }, []);

  useEffect(() => {
    // Redis 訊息可能遺失，畫面可見時每 30 秒補查，回到分頁也補查。
    function refreshVisible() { if (!document.hidden) changed(); }
    const timer = setInterval(refreshVisible, 30000);
    document.addEventListener("visibilitychange", refreshVisible);
    window.addEventListener("focus", refreshVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
      window.removeEventListener("focus", refreshVisible);
    };
  }, [changed]);

  useEffect(() => {
    const sync = () => setUser(sessionInfo());
    window.addEventListener("savebite-session", sync);
    // 同一分頁重新整理時，用更新憑證恢復登入。
    getToken().then(sync).catch(() => {});
    return () => window.removeEventListener("savebite-session", sync);
  }, []);
  useEffect(() => {
    if (!user && page !== "explore") setPage("explore");
  }, [user, page]);
  function navigate(next) {
    if (next !== "explore" && !user) { setDestination(next); setAuthOpen(true); return; }
    setPage(next); setNotice("");
  }
  function requireLogin() { setDestination(null); setAuthOpen(true); }
  function reserved(result) {
    changed(); setPage("reservations");
    setNotice(result.scheduler_status === "failed" || result.realtime_status === "failed"
      ? "預約已建立，但部分排程或即時通知失敗，請聯絡管理員。" : "預約成功，請查看取貨碼。");
  }
  return <div className="app-shell">
    <header className="topbar">
      <button className="brand" onClick={() => navigate("explore")}><span className="brand-mark"><Leaf size={20} /></span>savebite<span className="brand-dot">.</span></button>
      <nav className="main-nav">{pages.map(([key, label, Icon]) =>
        <button key={key} className={page === key ? "nav-active" : ""} onClick={() => navigate(key)}>
          <Icon size={17} /> {label}</button>)}</nav>
      <div className="header-actions">{user ? <>
        <span className="user-email">{user.email}</span>
        <button onClick={() => { logout(); setPage("explore"); setNotice(""); }}>登出</button>
      </> : <button className="primary" onClick={requireLogin}>登入 / 註冊</button>}</div>
    </header>
    {notice && <div className="global-notice" role="status">{notice}<button onClick={() => setNotice("")}>關閉</button></div>}
    {page === "explore" && <Explore user={user} requireLogin={requireLogin} revision={revision}
      onReserved={reserved} center={center} setCenter={setCenter} radius={radius} setRadius={setRadius} mode={mode} />}
    {page === "reservations" && user && <Reservations revision={revision} changed={changed} updateAreas={updateAreas} />}
    {page === "provider" && user && <Provider revision={revision} changed={changed} center={center} updateAreas={updateAreas} />}
    {page === "alerts" && user && <Notifications center={center} revision={revision} />}
    <footer className="site-footer">SaveBite · 讓好食物找到下一個家</footer>
    {authOpen && <AuthForm onClose={() => { setAuthOpen(false); setDestination(null); }} onLogin={() => {
      setUser(sessionInfo()); if (destination) setPage(destination); setDestination(null);
    }} />}
  </div>;
}
