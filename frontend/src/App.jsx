import React, { useMemo, useState } from "react";
import { MapContainer, TileLayer, Marker, Popup, useMap } from "react-leaflet";
import L from "leaflet";
import {
  Bell,
  Check,
  ChevronDown,
  ChevronRight,
  Clock3,
  Compass,
  Filter,
  Heart,
  Leaf,
  LocateFixed,
  LogIn,
  MapPin,
  Menu,
  Minus,
  Plus,
  Search,
  Settings2,
  ShoppingBag,
  SlidersHorizontal,
  Sparkles,
  Store,
  X,
} from "lucide-react";

// 前端原型的起始貼文清單：探索地圖、清單和詳情共用這些資料。
// App 會把它複製成 React state 供收藏、預約等示範操作修改；重新整理會恢復原值。
const startListings = [
  {
    id: 1,
    title: "今日手作可頌組",
    store: "小日子烘焙室",
    category: "麵包甜點",
    emoji: "🥐",
    color: "peach",
    price: 65,
    original: 130,
    remaining: 4,
    total: 6,
    distance: "350 公尺",
    pickup: "今天 18:00–20:00",
    address: "台北市大安區和平東路一段",
    lat: 25.0261,
    lng: 121.5321,
    description: "當日現烤可頌，外酥內軟，口味隨機搭配。",
    tags: ["當日現做", "自備餐盒"],
    saved: false,
  },
  {
    id: 2,
    title: "暖心蔬食便當",
    store: "禾日食堂",
    category: "便當主食",
    emoji: "🍱",
    color: "sage",
    price: 55,
    original: 110,
    remaining: 3,
    total: 5,
    distance: "620 公尺",
    pickup: "今天 17:30–19:00",
    address: "台北市大安區新生南路二段",
    lat: 25.0314,
    lng: 121.5352,
    description: "每日新鮮蔬菜與香煎豆腐，少油少鹽、吃得剛剛好。",
    tags: ["蛋奶素", "可自備餐盒"],
    saved: false,
  },
  {
    id: 3,
    title: "季節水果分享盒",
    store: "果然好日",
    category: "水果生鮮",
    emoji: "🍊",
    color: "yellow",
    price: 80,
    original: 160,
    remaining: 2,
    total: 3,
    distance: "850 公尺",
    pickup: "今天 16:30–19:30",
    address: "台北市中正區羅斯福路二段",
    lat: 25.0238,
    lng: 121.5236,
    description: "熟度正好的當季水果，適合今天享用。品項依當日供應為準。",
    tags: ["當季水果"],
    saved: false,
  },
  {
    id: 4,
    title: "手作飯糰雙入",
    store: "晨光飯糰",
    category: "便當主食",
    emoji: "🍙",
    color: "cream",
    price: 45,
    original: 90,
    remaining: 5,
    total: 8,
    distance: "1.1 公里",
    pickup: "今天 18:30–20:00",
    address: "台北市大安區師大路",
    lat: 25.0247,
    lng: 121.5278,
    description: "紫米與糙米混合，內餡為香菇豆皮與季節蔬菜。",
    tags: ["全素", "今日製作"],
    saved: false,
  },
  {
    id: 5,
    title: "手作磅蛋糕切片",
    store: "慢慢甜點",
    category: "麵包甜點",
    emoji: "🍰",
    color: "lavender",
    price: 50,
    original: 100,
    remaining: 2,
    total: 4,
    distance: "1.3 公里",
    pickup: "今天 19:00–20:30",
    address: "台北市中正區金山南路二段",
    lat: 25.028,
    lng: 121.526,
    description: "檸檬糖霜磅蛋糕，使用友善飼養雞蛋與在地檸檬。",
    tags: ["蛋奶素"],
    saved: false,
  },
];

// 分類供探索頁篩選使用；導覽項目供 App 切換四個主要頁面使用。
const categories = ["全部", "便當主食", "麵包甜點", "水果生鮮"];
const navItems = [
  { id: "explore", label: "探索地圖", icon: Compass },
  { id: "reservations", label: "我的預約", icon: ShoppingBag },
  { id: "provider", label: "店家工作台", icon: Store },
  { id: "alerts", label: "通知設定", icon: Bell },
];

/**
 * 建立 Leaflet 地圖標記使用的餐點圖示。
 * emoji 決定圖示內容；active 決定是否套用被選取時的醒目樣式。
 * 回傳 Leaflet DivIcon，交給地圖上的 Marker 顯示。
 */
const pinIcon = (emoji, active = false) =>
  L.divIcon({
    className: "map-pin-wrap",
    html: `<div class="map-pin ${active ? "map-pin-active" : ""}"><span>${emoji}</span></div>`,
    iconSize: [42, 48],
    iconAnchor: [21, 44],
    popupAnchor: [0, -40],
  });

/**
 * 地圖副元件：地圖上選取餐點變更時，將地圖移到該餐點座標。
 * listing 由 App 傳入；本元件使用 react-leaflet 提供的地圖控制器，不畫出額外畫面。
 */
function RecenterMap({ listing }) {
  const map = useMap();
  if (listing) map.flyTo([listing.lat, listing.lng], 16, { duration: 0.65 });
  return null;
}

/**
 * 共用彈窗外框，讓預約、登入和店家表單使用一致的遮罩與關閉方式。
 * children 是各彈窗自己的內容；onClose 由 App 提供；wide 用於較寬的表單。
 * 點背景會關閉，點彈窗內容則停止事件往外傳，避免誤關。
 */
function Modal({ children, onClose, wide = false }) {
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div
        className={`modal ${wide ? "modal-wide" : ""}`}
        onMouseDown={(e) => e.stopPropagation()}
      >
        {children}
      </div>
    </div>
  );
}

/**
 * SaveBite 前端原型的主控元件。
 * 它保存跨頁共用的示範資料和目前選中的頁面／彈窗，
 * 再把資料與操作函式傳給地圖、預約、店家和通知子元件。
 * 目前 state 只在瀏覽器記憶體中；這些操作還沒有呼叫後端 API。
 */
function App() {
  // listings 是地圖和探索清單共用的貼文資料；其他 state 控制頁面、搜尋及彈窗。
  // reservations、providerListings、通知偏好也是前端示範資料，重新整理後會重置。
  const [listings, setListings] = useState(startListings);
  const [activeNav, setActiveNav] = useState("explore");
  const [category, setCategory] = useState("全部");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(null);
  const [modal, setModal] = useState("");
  const [toast, setToast] = useState("");
  const [mobileMenu, setMobileMenu] = useState(false);
  const [reservations, setReservations] = useState([
    {
      id: "SB-24018",
      listingId: 2,
      qty: 1,
      code: "482 916",
      status: "confirmed",
    },
  ]);
  const [providerListings, setProviderListings] = useState([
    {
      id: "L-019",
      title: "今日手作可頌組",
      category: "麵包甜點",
      remaining: 4,
      total: 6,
      price: 65,
      pickup: "今天 18:00–20:00",
      status: "active",
      emoji: "🥐",
    },
    {
      id: "L-018",
      title: "肉桂捲分享盒",
      category: "麵包甜點",
      remaining: 0,
      total: 4,
      price: 70,
      pickup: "今天 15:00–17:00",
      status: "sold_out",
      emoji: "🥮",
    },
  ]);
  const [notifyTypes, setNotifyTypes] = useState(["便當主食", "麵包甜點"]);
  const [radius, setRadius] = useState(2);

  // 同一份 filtered 結果同時餵給地圖標記和左側貼文清單，避免兩邊顯示不一致。
  // useMemo 只在貼文、分類或搜尋字改變時重新計算。
  const filtered = useMemo(
    () =>
      listings.filter((item) => {
        const matchesCategory =
          category === "全部" || item.category === category;
        const words =
          `${item.title} ${item.store} ${item.category}`.toLowerCase();
        return matchesCategory && words.includes(query.trim().toLowerCase());
      }),
    [listings, category, query],
  );

  // 共用操作提示：更新 toast state 後顯示訊息，2.6 秒後清除。
  const notify = (message) => {
    setToast(message);
    window.setTimeout(() => setToast(""), 2600);
  };
  // 收藏操作：只更新 id 相同的貼文，其餘項目維持原值。
  const toggleSaved = (id) =>
    setListings((old) =>
      old.map((x) => (x.id === id ? { ...x, saved: !x.saved } : x)),
    );
  // 預約示範流程：產生預約編號和取餐碼、加入預約清單、扣減貼文庫存，
  // 最後關閉詳情並切到「我的預約」頁；這裡尚未呼叫後端或真正保留庫存。
  const reserve = (item, qty) => {
    const reservation = {
      id: `SB-${Math.floor(24019 + Math.random() * 800)}`,
      listingId: item.id,
      qty,
      code: String(Math.floor(100000 + Math.random() * 899999)),
      status: "confirmed",
    };
    setReservations((old) => [reservation, ...old]);
    setListings((old) =>
      old.map((x) =>
        x.id === item.id ? { ...x, remaining: x.remaining - qty } : x,
      ),
    );
    setSelected(null);
    setModal("");
    setActiveNav("reservations");
    notify("預約成功！取餐碼已為你保留");
  };

  // 主畫面依 activeNav 選擇顯示哪個頁面；依 modal 顯示相應彈窗。
  // 子元件收到資料用於畫面呈現，使用者操作再透過 callback 回報給 App 更新 state。
  return (
    <div className="app-shell">
      {/* 全站頂部導覽：切換主要頁面或開啟登入表單。 */}
      <header className="topbar">
        <a className="brand" href="#top" onClick={(e) => e.preventDefault()}>
          <span className="brand-mark">
            <Leaf size={20} strokeWidth={2.6} />
          </span>
          <span>
            savebite<span className="brand-dot">.</span>
          </span>
        </a>
        <div className="top-location">
          <MapPin size={16} />
          <span>台北市大安區</span>
          <ChevronDown size={14} />
        </div>
        <nav className={`main-nav ${mobileMenu ? "nav-open" : ""}`}>
          {navItems.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              className={`nav-link ${activeNav === id ? "nav-active" : ""}`}
              onClick={() => {
                setActiveNav(id);
                setMobileMenu(false);
              }}
            >
              <Icon size={17} />
              <span>{label}</span>
              {id === "reservations" && reservations.length > 0 && (
                <i className="nav-count">{reservations.length}</i>
              )}
            </button>
          ))}
        </nav>
        <div className="header-actions">
          <span className="demo-badge">
            <Sparkles size={13} />
            示範資料
          </span>
          <button className="login-button" onClick={() => setModal("login")}>
            <span className="avatar">林</span>
            <span>登入 / 註冊</span>
          </button>
          <button
            className="icon-button mobile-menu"
            aria-label="開啟選單"
            onClick={() => setMobileMenu(!mobileMenu)}
          >
            <Menu size={20} />
          </button>
        </div>
      </header>

      {/* 探索頁：左側清單與右側地圖共用 filtered；卡片／標記選取同步到 selected。 */}
      {activeNav === "explore" && (
        <main className="explore-layout">
          <section className="discovery-panel">
            <div className="panel-heading">
              <div>
                <div className="eyebrow">
                  <span className="live-dot" />
                  附近的新鮮好食
                </div>
                <h1>
                  今天，別讓好食物
                  <br />
                  <em>被浪費。</em>
                </h1>
                <p className="intro-copy">
                  發現附近即將打烊的美味，
                  <br />
                  用剛剛好的價格，把惜食變日常。
                </p>
              </div>
              <div className="heading-illustration">
                <span>🥑</span>
                <i>✳</i>
              </div>
            </div>
            <div className="searchbox">
              <Search size={18} />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜尋店家、餐點..."
              />
              <button
                aria-label="搜尋"
                onClick={() => notify("已更新搜尋結果")}
              >
                <ChevronRight size={17} />
              </button>
            </div>
            <div className="category-row">
              {categories.map((item, i) => (
                <button
                  key={item}
                  className={`category-chip ${category === item ? "chip-active" : ""}`}
                  onClick={() => setCategory(item)}
                >
                  {i === 0 ? (
                    <SlidersHorizontal size={14} />
                  ) : (
                    <span className="chip-emoji">
                      {["", "🍱", "🥐", "🍊"][i]}
                    </span>
                  )}
                  {item}
                </button>
              ))}
            </div>
            <div className="results-head">
              <div>
                <span className="results-title">附近的惜食好物</span>
                <span className="results-count">{filtered.length} 個品項</span>
              </div>
              <button
                className="sort-button"
                onClick={() => notify("目前依距離排序")}
              >
                <Filter size={14} />
                距離最近
                <ChevronDown size={13} />
              </button>
            </div>
            <div className="listing-scroll">
              {filtered.map((item) => (
                <article
                  key={item.id}
                  className={`listing-card ${selected?.id === item.id ? "listing-selected" : ""}`}
                  onClick={() => setSelected(item)}
                >
                  <div className={`food-art ${item.color}`}>
                    <span>{item.emoji}</span>
                    <button
                      className={`save-button ${item.saved ? "saved" : ""}`}
                      aria-label="收藏"
                      onClick={(e) => {
                        e.stopPropagation();
                        toggleSaved(item.id);
                      }}
                    >
                      <Heart
                        size={16}
                        fill={item.saved ? "currentColor" : "none"}
                      />
                    </button>
                    <span className="discount-tag">5 折</span>
                  </div>
                  <div className="card-info">
                    <div className="store-line">
                      <span>{item.store}</span>
                      <span className="distance">
                        <MapPin size={12} />
                        {item.distance}
                      </span>
                    </div>
                    <h3>{item.title}</h3>
                    <div className="card-meta">
                      <span className="price">
                        ${item.price}
                        <del>${item.original}</del>
                      </span>
                      <span
                        className={`stock ${item.remaining <= 2 ? "stock-low" : ""}`}
                      >
                        剩 {item.remaining} 份
                      </span>
                    </div>
                    <div className="pickup-line">
                      <Clock3 size={13} />
                      {item.pickup}
                    </div>
                  </div>
                  <button className="card-arrow" aria-label="查看詳情">
                    <ChevronRight size={17} />
                  </button>
                </article>
              ))}
              {filtered.length === 0 && (
                <div className="empty-state">
                  <span>🔎</span>
                  <strong>找不到符合的惜食好物</strong>
                  <p>試試其他關鍵字或分類吧</p>
                  <button
                    onClick={() => {
                      setQuery("");
                      setCategory("全部");
                    }}
                  >
                    清除篩選
                  </button>
                </div>
              )}
              <div className="list-footnote">
                <Leaf size={14} /> 每一份惜食，都讓地球少一點負擔
              </div>
            </div>
          </section>
          <section className="map-panel" aria-label="附近惜食地圖">
            <MapContainer
              center={[25.027, 121.53]}
              zoom={15}
              zoomControl={false}
              scrollWheelZoom
              className="map-canvas"
            >
              <TileLayer
                attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
                url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
              />
              {filtered.map((item) => (
                <Marker
                  key={item.id}
                  position={[item.lat, item.lng]}
                  icon={pinIcon(item.emoji, selected?.id === item.id)}
                  eventHandlers={{ click: () => setSelected(item) }}
                >
                  <Popup>
                    <strong>{item.title}</strong>
                    <br />${item.price}・剩 {item.remaining} 份
                  </Popup>
                </Marker>
              ))}
              <RecenterMap listing={selected} />
            </MapContainer>
            <div className="map-top-controls">
              <div className="map-label">
                <span className="map-label-icon">
                  <MapPin size={16} />
                </span>
                <div>
                  <strong>大安區・師大商圈</strong>
                  <small>目前搜尋範圍 2 公里</small>
                </div>
              </div>
              <button
                className="map-control"
                onClick={() => notify("已定位到大安區")}
              >
                <LocateFixed size={17} />
                <span>定位</span>
              </button>
            </div>
            <div className="map-zoom-controls">
              <button
                aria-label="放大地圖"
                onClick={() =>
                  document.querySelector(".leaflet-control-zoom-in")?.click()
                }
              >
                <Plus size={18} />
              </button>
              <button
                aria-label="縮小地圖"
                onClick={() =>
                  document.querySelector(".leaflet-control-zoom-out")?.click()
                }
              >
                <Minus size={18} />
              </button>
            </div>
            <div className="map-legend">
              <span>
                <i className="legend-green" />
                惜食店家
              </span>
              <span>
                <i className="legend-orange" />
                即將售完
              </span>
            </div>
            {selected && (
              <div className="map-preview">
                <button
                  className="preview-close"
                  aria-label="關閉"
                  onClick={() => setSelected(null)}
                >
                  <X size={16} />
                </button>
                <div className={`preview-art ${selected.color}`}>
                  {selected.emoji}
                </div>
                <div className="preview-info">
                  <small>
                    {selected.store}・{selected.distance}
                  </small>
                  <strong>{selected.title}</strong>
                  <div>
                    <b>${selected.price}</b>
                    <del>${selected.original}</del>
                    <span>剩 {selected.remaining} 份</span>
                  </div>
                  <button onClick={() => setModal("reserve")}>
                    查看與預約
                    <ChevronRight size={15} />
                  </button>
                </div>
              </div>
            )}
            <div className="map-attribution-note">
              地圖資料 © OpenStreetMap contributors
            </div>
          </section>
        </main>
      )}

      {/* 以下區塊依 activeNav 切換頁面；操作透過 callback 回到 App 更新示範 state。 */}
      {activeNav === "reservations" && (
        <ReservationsPage
          reservations={reservations}
          listings={listings}
          onCancel={(id) => {
            // 取消有效預約時先把份數加回貼文，再將預約標記為 cancelled。
            const reservation = reservations.find((r) => r.id === id);
            if (reservation)
              setListings((old) =>
                old.map((x) =>
                  x.id === reservation.listingId
                    ? { ...x, remaining: x.remaining + reservation.qty }
                    : x,
                ),
              );
            setReservations((old) =>
              old.map((r) => (r.id === id ? { ...r, status: "cancelled" } : r)),
            );
            notify("已取消這筆預約");
          }}
          onExplore={() => setActiveNav("explore")}
        />
      )}
      {activeNav === "provider" && (
        <ProviderPage
          items={providerListings}
          onAdd={() => setModal("publish")}
          onStore={() => setModal("store")}
          onPickup={() => setModal("pickup")}
          onEdit={(item) => {
            setSelected(item);
            setModal("edit");
          }}
          onWithdraw={(id) => {
            // 下架只改店家貼文的狀態，保留原資料供工作台查看。
            setProviderListings((old) =>
              old.map((x) => (x.id === id ? { ...x, status: "withdrawn" } : x)),
            );
            notify("貼文已下架");
          }}
        />
      )}
      {activeNav === "alerts" && (
        <AlertsPage
          radius={radius}
          setRadius={setRadius}
          notifyTypes={notifyTypes}
          setNotifyTypes={setNotifyTypes}
          onSave={() => notify("通知偏好已儲存")}
        />
      )}

      <footer className="site-footer">
        <span>© 2026 SaveBite 惜食地圖</span>
        <span>
          讓好食物找到下一個家 <Leaf size={13} />
        </span>
        <span className="footer-demo">介面原型・使用示範資料</span>
      </footer>

      {/* 依目前開啟的彈窗種類顯示對應表單。 */}
      {modal === "reserve" && selected && (
        <ReserveModal
          item={selected}
          onClose={() => setModal("")}
          onReserve={reserve}
        />
      )}
      {modal === "publish" && (
        <PublishModal
          onClose={() => setModal("")}
          onSubmit={(form) => {
            // 把表單值整理成探索頁與店家工作台共用的貼文格式。
            const newItem = {
              id: Date.now(),
              title: form.title,
              store: "我的小店",
              category: form.category,
              emoji:
                form.category === "便當主食"
                  ? "🍱"
                  : form.category === "水果生鮮"
                    ? "🍊"
                    : "🥐",
              color: "sage",
              price: Number(form.price),
              original: Number(form.price) * 2,
              remaining: Number(form.qty),
              total: Number(form.qty),
              distance: "350 公尺",
              pickup: `今天 ${form.start}–${form.end}`,
              address: form.address,
              lat: 25.025,
              lng: 121.53,
              description: form.description || "店家新鮮準備的惜食好物。",
              tags: ["今日製作"],
              saved: false,
            };
            setListings((old) => [newItem, ...old]);
            setProviderListings((old) => [
              {
                id: `L-${Date.now()}`,
                title: form.title,
                category: form.category,
                remaining: Number(form.qty),
                total: Number(form.qty),
                price: Number(form.price),
                pickup: `今天 ${form.start}–${form.end}`,
                status: "active",
                emoji: newItem.emoji,
              },
              ...old,
            ]);
            setModal("");
            setActiveNav("explore");
            notify("惜食貼文已發布（示範）");
          }}
        />
      )}
      {modal === "login" && (
        <LoginModal
          onClose={() => setModal("")}
          onSubmit={() => {
            // 登入表單目前只示範互動；正式串接後這裡才會呼叫 Cognito API。
            setModal("");
            notify("此為介面示範，登入功能尚未串接");
          }}
        />
      )}
      {modal === "edit" && (
        <EditModal
          item={selected}
          onClose={() => setModal("")}
          onSave={(form) => {
            // 依目前選取的店家貼文合併表單修改，然後關閉彈窗並顯示提示。
            setProviderListings((old) =>
              old.map((x) => (x.id === selected?.id ? { ...x, ...form } : x)),
            );
            setModal("");
            notify("貼文已更新（示範）");
          }}
        />
      )}
      {modal === "store" && (
        <StoreModal
          onClose={() => setModal("")}
          onSave={() => {
            // 店家資料目前不會持久化，只示範完成後關閉表單。
            setModal("");
            notify("店家資料已儲存（示範）");
          }}
        />
      )}
      {modal === "pickup" && (
        <PickupModal
          onClose={() => setModal("")}
          onRedeem={() => {
            // 核銷目前只示範成功提示，沒有呼叫後端驗證取餐碼。
            setModal("");
            notify("取餐碼核銷成功（示範）");
          }}
        />
      )}
      {toast && (
        <div className="toast">
          <span>
            <Check size={16} />
          </span>
          {toast}
        </div>
      )}
    </div>
  );
}

/**
 * 子頁面共用的標題列。
 * eyebrow、title、subtitle 控制標題文案；action 可選擇傳入右側按鈕。
 */
function SectionHeader({ eyebrow, title, subtitle, action }) {
  return (
    <div className="section-header">
      <div>
        <div className="eyebrow">
          <span className="live-dot" />
          {eyebrow}
        </div>
        <h1>{title}</h1>
        <p>{subtitle}</p>
      </div>
      {action}
    </div>
  );
}

/**
 * 顯示使用者預約清單，可切換即將取餐和過往紀錄。
 * reservations 是預約資料，listings 用來補上餐點資訊；
 * onCancel 和 onExplore 由 App 提供，分別處理取消和返回探索頁。
 */
function ReservationsPage({ reservations, listings, onCancel, onExplore }) {
  const [tab, setTab] = useState("upcoming");
  // 依頁籤把 confirmed 預約和已取消等歷史紀錄分開呈現。
  const visible = reservations.filter((r) =>
    tab === "upcoming" ? r.status === "confirmed" : r.status !== "confirmed",
  );
  return (
    <main className="page-wrap">
      <SectionHeader
        eyebrow="我的惜食旅程"
        title="我的預約"
        subtitle="管理取餐資訊，把好食物準時帶回家。"
      />
      <div className="page-tabs">
        <button
          className={tab === "upcoming" ? "selected" : ""}
          onClick={() => setTab("upcoming")}
        >
          即將取餐{" "}
          <b>{reservations.filter((r) => r.status === "confirmed").length}</b>
        </button>
        <button
          className={tab === "past" ? "selected" : ""}
          onClick={() => setTab("past")}
        >
          過往紀錄
        </button>
      </div>
      {visible.length ? (
        <div className="reservation-grid">
          {visible.map((r) => {
            const item = listings.find((x) => x.id === r.listingId) || {
              title: "暖心蔬食便當",
              store: "禾日食堂",
              emoji: "🍱",
              color: "sage",
              pickup: "今天 17:30–19:00",
              address: "台北市大安區新生南路二段",
              price: 55,
            };
            return (
              <article className="reservation-card" key={r.id}>
                <div className="reservation-card-top">
                  <span className="status-pill">
                    <i />
                    {r.status === "confirmed" ? "預約成功" : "已取消"}
                  </span>
                  <span className="order-no">預約編號 {r.id}</span>
                </div>
                <div className="reservation-item">
                  <div className={`food-art ${item.color}`}>
                    <span>{item.emoji}</span>
                  </div>
                  <div>
                    <small>{item.store}</small>
                    <h3>{item.title}</h3>
                    <p>{item.pickup}</p>
                  </div>
                  <b>${item.price * r.qty}</b>
                </div>
                <div className="pickup-code">
                  <div>
                    <small>到店出示取餐碼</small>
                    <strong>{r.code}</strong>
                  </div>
                  <span>共 {r.qty} 份</span>
                </div>
                <div className="reservation-address">
                  <MapPin size={15} />
                  <span>{item.address}</span>
                  <button
                    onClick={() => navigator.clipboard?.writeText(item.address)}
                  >
                    複製
                  </button>
                </div>
                {r.status === "confirmed" && (
                  <div className="reservation-actions">
                    <button
                      className="text-button"
                      onClick={() => onCancel(r.id)}
                    >
                      取消預約
                    </button>
                    <button
                      className="outline-button"
                      onClick={() =>
                        window.alert("取餐碼已準備好，請到店出示。")
                      }
                    >
                      查看取餐資訊
                      <ChevronRight size={15} />
                    </button>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      ) : (
        <div className="empty-large">
          <div className="empty-icon">
            <ShoppingBag size={26} />
          </div>
          <h3>
            {tab === "upcoming" ? "還沒有即將取餐的預約" : "尚無過往紀錄"}
          </h3>
          <p>附近有許多惜食好物，等你來發現。</p>
          <button className="primary-button" onClick={onExplore}>
            <Compass size={16} />
            探索附近好食
          </button>
        </div>
      )}
    </main>
  );
}

/**
 * 店家工作台，切換貼文管理和店家資料兩個分頁。
 * items 是店家貼文；新增、店家資料、核銷、編輯、下架操作都回報給 App callback。
 */
function ProviderPage({ items, onAdd, onStore, onPickup, onEdit, onWithdraw }) {
  const [tab, setTab] = useState("listings");
  return (
    <main className="page-wrap">
      <SectionHeader
        eyebrow="提供者專區"
        title="店家工作台"
        subtitle="讓每日好食被看見，讓惜食更簡單。"
        action={
          <div className="provider-header-actions">
            <button className="outline-button" onClick={onPickup}>
              核銷取餐碼
            </button>
            <button className="primary-button" onClick={onAdd}>
              <Plus size={17} />
              發布惜食
            </button>
          </div>
        }
      />
      <div className="dashboard-stats">
        <div>
          <span>今日瀏覽</span>
          <strong>128</strong>
          <small>
            比昨天 <b>+18%</b>
          </small>
        </div>
        <div>
          <span>成功媒合</span>
          <strong>
            12 <i>份</i>
          </strong>
          <small>本週累積</small>
        </div>
        <div>
          <span>惜食成果</span>
          <strong>
            4.8 <i>kg</i>
          </strong>
          <small>減少食物浪費</small>
        </div>
      </div>
      <div className="page-tabs">
        <button
          className={tab === "listings" ? "selected" : ""}
          onClick={() => setTab("listings")}
        >
          惜食貼文 <b>{items.length}</b>
        </button>
        <button
          className={tab === "store" ? "selected" : ""}
          onClick={() => setTab("store")}
        >
          店家資料
        </button>
      </div>
      {tab === "listings" ? (
        <div className="provider-list">
          {items.map((item) => (
            <article className="provider-row" key={item.id}>
              <div className={`provider-emoji ${item.status}`}>
                {item.emoji}
              </div>
              <div className="provider-main">
                <div>
                  <span className={`listing-status status-${item.status}`}>
                    {item.status === "active"
                      ? "刊登中"
                      : item.status === "sold_out"
                        ? "已售完"
                        : "已下架"}
                  </span>
                  <small>{item.category}</small>
                </div>
                <h3>{item.title}</h3>
                <p>
                  <Clock3 size={14} />
                  {item.pickup}
                </p>
              </div>
              <div className="provider-stock">
                <small>剩餘 / 總數</small>
                <strong>
                  {item.remaining}
                  <span> / {item.total} 份</span>
                </strong>
              </div>
              <div className="provider-price">
                <small>惜食價格</small>
                <strong>${item.price}</strong>
              </div>
              <div className="provider-actions">
                <button
                  className="outline-button"
                  onClick={() => onEdit(item)}
                  disabled={item.status === "withdrawn"}
                >
                  編輯
                </button>
                <button
                  className="text-button danger"
                  onClick={() => onWithdraw(item.id)}
                  disabled={item.status !== "active"}
                >
                  下架
                </button>
              </div>
            </article>
          ))}
          <button className="add-listing-row" onClick={onAdd}>
            <Plus size={17} />
            發布另一則惜食貼文
          </button>
        </div>
      ) : (
        <div className="store-profile">
          <div className="store-cover">
            <span>🥐</span>
            <button className="outline-button" onClick={onStore}>
              編輯店家資料
            </button>
          </div>
          <div className="store-profile-body">
            <div className="store-avatar">小</div>
            <div>
              <h2>小日子烘焙室</h2>
              <p>
                <MapPin size={15} />
                台北市大安區和平東路一段
              </p>
              <p>
                <Clock3 size={15} />
                營業時間 08:00–20:00
              </p>
            </div>
            <span className="verified">✓ 已認證店家</span>
          </div>
          <p className="store-about">
            每日以天然食材手作麵包與甜點，希望每一份用心都能被好好珍惜。
          </p>
        </div>
      )}
    </main>
  );
}

/**
 * 通知設定頁：調整搜尋半徑、喜歡的分類並送出儲存操作。
 * radius/setRadius 和 notifyTypes/setNotifyTypes 由 App 傳入以共用狀態；
 * onSave 通知 App 顯示儲存結果。畫面目前不會連 SNS 或後端。
 */
function AlertsPage({
  radius,
  setRadius,
  notifyTypes,
  setNotifyTypes,
  onSave,
}) {
  // 在目前偏好清單中加入或移除一個分類，再回報給 App 更新共用 state。
  const toggle = (v) =>
    setNotifyTypes((old) =>
      old.includes(v) ? old.filter((x) => x !== v) : [...old, v],
    );
  return (
    <main className="page-wrap">
      <SectionHeader
        eyebrow="剛剛好的通知"
        title="通知設定"
        subtitle="選擇你想收到的惜食消息，不錯過附近的新鮮好物。"
      />
      <div className="settings-grid">
        <section className="settings-card">
          <div className="settings-title">
            <span className="settings-icon">
              <Navigation size={18} />
            </span>
            <div>
              <h3>搜尋附近範圍</h3>
              <p>以大安區為中心，探索周圍的惜食店家</p>
            </div>
          </div>
          <div className="range-row">
            <input
              type="range"
              min="1"
              max="5"
              value={radius}
              onChange={(e) => setRadius(Number(e.target.value))}
            />
            <strong>
              {radius}
              <small> 公里</small>
            </strong>
          </div>
          <div className="range-labels">
            <span>1 公里</span>
            <span>5 公里</span>
          </div>
          <div className="location-summary">
            <MapPin size={16} />
            <span>台北市大安區</span>
            <button
              onClick={() => window.alert("位置選擇將於地圖互動中設定。")}
            >
              更改位置
            </button>
          </div>
        </section>
        <section className="settings-card">
          <div className="settings-title">
            <span className="settings-icon warm">
              <Utensils size={18} />
            </span>
            <div>
              <h3>喜愛的食物類型</h3>
              <p>挑選感興趣的分類，推薦更合你胃口</p>
            </div>
          </div>
          <div className="preference-options">
            {categories.slice(1).map((item, i) => (
              <button
                key={item}
                className={`preference ${notifyTypes.includes(item) ? "preference-on" : ""}`}
                onClick={() => toggle(item)}
              >
                <span>{["🍱", "🥐", "🍊"][i]}</span>
                {item}
                <i>{notifyTypes.includes(item) && <Check size={12} />}</i>
              </button>
            ))}
          </div>
        </section>
        <section className="settings-card settings-wide">
          <div className="settings-title">
            <span className="settings-icon mint">
              <Bell size={18} />
            </span>
            <div>
              <h3>通知方式</h3>
              <p>貼文符合你的地區與喜好時，寄送新鮮好食提醒</p>
            </div>
          </div>
          <div className="notification-toggle">
            <div>
              <strong>電子郵件通知</strong>
              <small>有符合條件的新惜食貼文時通知我</small>
            </div>
            <Toggle defaultOn />
          </div>
          <div className="notification-toggle">
            <div>
              <strong>即時庫存更新</strong>
              <small>同步附近貼文的剩餘份數和上架狀態</small>
            </div>
            <Toggle defaultOn />
          </div>
        </section>
      </div>
      <button className="primary-button save-settings" onClick={onSave}>
        <Check size={16} />
        儲存通知偏好
      </button>
      <p className="settings-note">
        <Leaf size={14} />
        通知訂閱和 Email 確認會在後續接上服務。
      </p>
    </main>
  );
}
/**
 * 可重用的單一開關。defaultOn 是初始狀態，點擊後只改本元件的 React state。
 * 此開關目前是介面示範，沒有把通知設定存回後端。
 */
function Toggle({ defaultOn }) {
  const [on, setOn] = useState(defaultOn);
  return (
    <button
      className={`toggle ${on ? "toggle-on" : ""}`}
      role="switch"
      aria-checked={on}
      onClick={() => setOn(!on)}
    >
      <i />
    </button>
  );
}

/**
 * 顯示所選餐點詳情並讓使用者挑選份數。
 * item 提供餐點資料；onClose 關閉彈窗；按下預約後以 item 和 qty 呼叫 onReserve。
 */
function ReserveModal({ item, onClose, onReserve }) {
  const [qty, setQty] = useState(1);
  return (
    <Modal onClose={onClose}>
      <button className="modal-close" onClick={onClose}>
        <X size={19} />
      </button>
      <div className={`detail-hero ${item.color}`}>
        <span>{item.emoji}</span>
        <span className="discount-tag">惜食 5 折</span>
      </div>
      <div className="detail-body">
        <div className="detail-store">
          <Store size={14} />
          {item.store}
          <span>・{item.distance}</span>
        </div>
        <h2>{item.title}</h2>
        <p className="detail-copy">{item.description}</p>
        <div className="detail-price">
          <strong>${item.price}</strong>
          <del>${item.original}</del>
          <span>現省 ${item.original - item.price}</span>
        </div>
        <div className="detail-facts">
          <div>
            <Clock3 size={16} />
            <span>
              <small>領取時間</small>
              {item.pickup}
            </span>
          </div>
          <div>
            <MapPin size={16} />
            <span>
              <small>領取地點</small>
              {item.address}
            </span>
          </div>
        </div>
        <div className="detail-tags">
          {item.tags.map((tag) => (
            <span key={tag}>
              <Leaf size={12} />
              {tag}
            </span>
          ))}
        </div>
        <div className="reserve-bottom">
          <div>
            <small>選擇份數</small>
            <div className="qty-stepper">
              <button disabled={qty <= 1} onClick={() => setQty(qty - 1)}>
                <Minus size={14} />
              </button>
              <strong>{qty}</strong>
              <button
                disabled={qty >= item.remaining}
                onClick={() => setQty(qty + 1)}
              >
                <Plus size={14} />
              </button>
            </div>
          </div>
          <button
            className="primary-button"
            onClick={() => onReserve(item, qty)}
          >
            立即預約・${item.price * qty}
          </button>
        </div>
        <p className="modal-disclaimer">
          此為示範預約，尚未連接正式帳號與交易服務。
        </p>
      </div>
    </Modal>
  );
}

/**
 * 店家發布惜食貼文表單。
 * 表單內容先存在本元件 state；送出時交給 onSubmit，由 App 整理並加入示範清單。
 * onClose 由共用 Modal 使用，負責取消或關閉表單。
 */
function PublishModal({ onClose, onSubmit }) {
  const [form, setForm] = useState({
    title: "",
    category: "麵包甜點",
    qty: 5,
    price: "",
    address: "台北市大安區和平東路一段",
    start: "18:00",
    end: "20:00",
    description: "",
  });
  // 統一更新單一表單欄位，保留其他欄位原值。
  const update = (key, value) => setForm((old) => ({ ...old, [key]: value }));
  return (
    <Modal onClose={onClose} wide>
      <button className="modal-close" onClick={onClose}>
        <X size={19} />
      </button>
      <div className="form-heading">
        <span className="settings-icon mint">
          <Store size={18} />
        </span>
        <div>
          <div className="eyebrow">讓好食物找到下一個家</div>
          <h2>發布惜食貼文</h2>
          <p>填寫餐點資訊，附近的人就能發現你的惜食好物。</p>
        </div>
      </div>
      <form
        className="publish-form"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit(form);
        }}
      >
        <label className="field full-field">
          品項名稱
          <input
            required
            value={form.title}
            onChange={(e) => update("title", e.target.value)}
            placeholder="例如：今日手作可頌組"
          />
        </label>
        <label className="field">
          食物類型
          <select
            value={form.category}
            onChange={(e) => update("category", e.target.value)}
          >
            {categories.slice(1).map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
        </label>
        <label className="field">
          惜食價格
          <input
            required
            type="number"
            min="0"
            value={form.price}
            onChange={(e) => update("price", e.target.value)}
            placeholder="輸入優惠價格（元）"
          />
        </label>
        <label className="field">
          可領取份數
          <input
            required
            type="number"
            min="1"
            value={form.qty}
            onChange={(e) => update("qty", e.target.value)}
          />
        </label>
        <div className="field">
          <span>原價（選填）</span>
          <input type="number" min="0" placeholder="例如：130" />
        </div>
        <label className="field full-field">
          領取地點
          <input
            required
            value={form.address}
            onChange={(e) => update("address", e.target.value)}
          />
          <small>地圖選點功能將在後續接上。</small>
        </label>
        <div className="field">
          <span>領取開始時間</span>
          <input
            type="time"
            value={form.start}
            onChange={(e) => update("start", e.target.value)}
          />
        </div>
        <div className="field">
          <span>領取截止時間</span>
          <input
            type="time"
            value={form.end}
            onChange={(e) => update("end", e.target.value)}
          />
        </div>
        <label className="field full-field">
          內容與領取條件
          <textarea
            rows="3"
            value={form.description}
            onChange={(e) => update("description", e.target.value)}
            placeholder="描述餐點內容、過敏原或領取注意事項..."
          />
        </label>
        <div className="form-note full-field">
          <Leaf size={15} />
          發布後附近的人就能找到你的惜食貼文。資料目前只保存在本頁示範狀態。
        </div>
        <div className="form-actions full-field">
          <button type="button" className="outline-button" onClick={onClose}>
            取消
          </button>
          <button className="primary-button">
            <Sparkles size={15} />
            發布惜食貼文
          </button>
        </div>
      </form>
    </Modal>
  );
}

/**
 * 登入、註冊和 Email 確認的介面原型。
 * tab 控制目前表單步驟；onClose 關閉彈窗，onSubmit 通知 App 登入表單已送出。
 * 目前欄位僅示範畫面互動，尚未呼叫 Cognito 或後端 API。
 */
function LoginModal({ onClose, onSubmit }) {
  const [tab, setTab] = useState("login");
  return (
    <Modal onClose={onClose}>
      <button className="modal-close" onClick={onClose}>
        <X size={19} />
      </button>
      <div className="login-brand">
        <span className="brand-mark">
          <Leaf size={20} />
        </span>
        <span>
          savebite<span className="brand-dot">.</span>
        </span>
      </div>
      <h2>
        {tab === "login"
          ? "歡迎回來"
          : tab === "signup"
            ? "加入惜食日常"
            : "驗證你的 Email"}
      </h2>
      <p className="login-desc">
        {tab === "confirm"
          ? "請輸入寄到信箱的 6 位數驗證碼，完成註冊。"
          : "登入後預約附近的好食物，或分享店裡的惜食好物。"}
      </p>
      {tab !== "confirm" && (
        <div className="login-tabs">
          <button
            className={tab === "login" ? "selected" : ""}
            onClick={() => setTab("login")}
          >
            登入
          </button>
          <button
            className={tab === "signup" ? "selected" : ""}
            onClick={() => setTab("signup")}
          >
            註冊
          </button>
        </div>
      )}
      <form
        className="login-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (tab === "signup") setTab("confirm");
          else onSubmit();
        }}
      >
        <label className="field">
          電子郵件
          <input required type="email" placeholder="you@example.com" />
        </label>
        {tab === "signup" && (
          <label className="field">
            稱呼
            <input required placeholder="你的名字" />
          </label>
        )}
        {tab === "confirm" ? (
          <label className="field">
            Email 驗證碼
            <input
              required
              inputMode="numeric"
              maxLength="6"
              pattern="[0-9]{6}"
              placeholder="輸入 6 位數驗證碼"
            />
          </label>
        ) : (
          <label className="field">
            密碼
            <input
              required
              type="password"
              minLength="8"
              placeholder="至少 8 個字元"
            />
          </label>
        )}
        {tab === "login" && (
          <button
            type="button"
            className="forgot-button"
            onClick={() => window.alert("請使用註冊 Email 重設密碼。")}
          >
            忘記密碼？
          </button>
        )}
        {tab === "confirm" && (
          <button
            type="button"
            className="forgot-button"
            onClick={() =>
              window.alert("驗證碼重寄功能將在 Cognito 串接後提供。")
            }
          >
            重新寄送驗證碼
          </button>
        )}
        <button className="primary-button login-submit">
          {tab === "login" ? (
            <>
              <LogIn size={16} />
              登入 SaveBite
            </>
          ) : tab === "signup" ? (
            "建立帳號並寄送驗證碼"
          ) : (
            <>
              <Check size={16} />
              確認驗證
            </>
          )}
        </button>
      </form>
      <p className="modal-disclaimer">
        登入與註冊畫面為介面示範，尚未連接 Cognito。
      </p>
    </Modal>
  );
}

/**
 * 編輯一則店家貼文的示範表單。
 * item 提供原始資料；使用者修改名稱、價格和庫存後由 onSave 回傳給 App。
 */
function EditModal({ item, onClose, onSave }) {
  const [title, setTitle] = useState(item?.title || "");
  const [price, setPrice] = useState(item?.price || "");
  const [remaining, setRemaining] = useState(item?.remaining || 0);
  return (
    <Modal onClose={onClose}>
      <button className="modal-close" onClick={onClose}>
        <X size={19} />
      </button>
      <div className="form-heading">
        <span className="settings-icon warm">
          <Settings2 size={18} />
        </span>
        <div>
          <div className="eyebrow">更新貼文內容</div>
          <h2>編輯惜食貼文</h2>
        </div>
      </div>
      <form
        className="publish-form one-col"
        onSubmit={(e) => {
          e.preventDefault();
          onSave({ title, price: Number(price), remaining });
        }}
      >
        <label className="field">
          品項名稱
          <input value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>
        <label className="field">
          惜食價格
          <input
            type="number"
            value={price}
            onChange={(e) => setPrice(e.target.value)}
          />
        </label>
        <label className="field">
          剩餘份數
          <input
            type="number"
            min="0"
            value={remaining}
            onChange={(e) => setRemaining(Number(e.target.value))}
          />
        </label>
        <label className="field">
          領取截止時間
          <input type="time" defaultValue="20:00" />
        </label>
        <div className="form-note">
          <Leaf size={15} />
          份數、價格與截止時間會在正式 API 接上後儲存。
        </div>
        <div className="form-actions">
          <button type="button" className="outline-button" onClick={onClose}>
            取消
          </button>
          <button className="primary-button">
            <Check size={15} />
            儲存變更
          </button>
        </div>
      </form>
    </Modal>
  );
}

/**
 * 店家基本資料表單原型。
 * 使用者送出時呼叫 onSave；關閉或取消時呼叫 onClose。
 * 欄位目前是示範值，尚未傳送到後端儲存。
 */
function StoreModal({ onClose, onSave }) {
  return (
    <Modal onClose={onClose} wide>
      <button className="modal-close" onClick={onClose}>
        <X size={19} />
      </button>
      <div className="form-heading">
        <span className="settings-icon mint">
          <Store size={18} />
        </span>
        <div>
          <div className="eyebrow">完善你的店家頁面</div>
          <h2>店家資料</h2>
          <p>留下正確的店家資訊，讓附近的人找到你。</p>
        </div>
      </div>
      <form
        className="publish-form"
        onSubmit={(e) => {
          e.preventDefault();
          onSave();
        }}
      >
        <label className="field">
          店家名稱
          <input required defaultValue="小日子烘焙室" />
        </label>
        <label className="field">
          聯絡電話
          <input type="tel" placeholder="02-1234-5678" />
        </label>
        <label className="field full-field">
          店家地址
          <input required defaultValue="台北市大安區和平東路一段" />
          <small>地圖選點定位功能將在後續接上。</small>
        </label>
        <label className="field">
          營業開始時間
          <input type="time" defaultValue="08:00" />
        </label>
        <label className="field">
          營業結束時間
          <input type="time" defaultValue="20:00" />
        </label>
        <label className="field full-field">
          店家介紹
          <textarea
            rows="3"
            defaultValue="每日以天然食材手作麵包與甜點，希望每一份用心都能被好好珍惜。"
          />
        </label>
        <div className="form-note full-field">
          <Leaf size={15} />
          店家資料目前在本機示範；正式儲存需等待後端介面。
        </div>
        <div className="form-actions full-field">
          <button type="button" className="outline-button" onClick={onClose}>
            取消
          </button>
          <button className="primary-button">
            <Check size={15} />
            儲存店家資料
          </button>
        </div>
      </form>
    </Modal>
  );
}

/**
 * 店家輸入六位數取餐碼的核銷介面原型。
 * code 保存在本元件 state；送出後通知 onRedeem，實際核銷驗證尚未接後端。
 */
function PickupModal({ onClose, onRedeem }) {
  const [code, setCode] = useState("");
  return (
    <Modal onClose={onClose}>
      <button className="modal-close" onClick={onClose}>
        <X size={19} />
      </button>
      <div className="form-heading">
        <span className="settings-icon warm">
          <ShoppingBag size={18} />
        </span>
        <div>
          <div className="eyebrow">店家取餐核銷</div>
          <h2>核銷取餐碼</h2>
          <p>請確認客人的預約取餐碼與品項。</p>
        </div>
      </div>
      <form
        className="publish-form one-col"
        onSubmit={(e) => {
          e.preventDefault();
          onRedeem();
        }}
      >
        <label className="field">
          6 位數取餐碼
          <input
            required
            inputMode="numeric"
            maxLength="6"
            pattern="[0-9]{6}"
            value={code}
            onChange={(e) =>
              setCode(e.target.value.replace(/\D/g, "").slice(0, 6))
            }
            placeholder="輸入客人出示的取餐碼"
          />
        </label>
        <div className="form-note">
          <Clock3 size={15} />
          僅能核銷有效且屬於此店家的預約。此畫面目前為示範。
        </div>
        <div className="form-actions">
          <button type="button" className="outline-button" onClick={onClose}>
            取消
          </button>
          <button className="primary-button">
            <Check size={15} />
            確認核銷
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default App;
