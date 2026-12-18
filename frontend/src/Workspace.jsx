import React, { useEffect, useState } from "react";
import { api, uploadPhoto } from "./api";
import { ErrorText, Field, formatDate, localDateInput, Modal, useAction } from "./ui";

// 只有登入者能查看自己的預約；取消使用預約 ID，核銷由店家工作台處理。
export function Reservations({ revision, changed, updateAreas }) {
  const [items, setItems] = useState([]);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const action = useAction();
  // 訂閱自己的預約所在區域；離開頁面後釋放額外訂閱。
  useEffect(() => {
    updateAreas(items.filter(item => item.reservation_status === "held").map(item => item.store_geohash5));
  }, [items, updateAreas]);
  useEffect(() => () => updateAreas([]), [updateAreas]);
  useEffect(() => {
    let live = true;
    api("/me/reservations", { auth: true }).then(r => { if (live) setItems(r.items); })
      .catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [revision, reload]);
  function cancel(id) {
    if (!window.confirm("確定取消這筆預約？")) return;
    action.run(async () => {
      await api("/reservations/" + id, { method: "DELETE", auth: true });
      setReload(x => x + 1); changed();
    });
  }
  return <main className="page-wrap"><h1>我的預約</h1><p className="muted">查看取貨碼、保留期限和預約紀錄。</p>
    <ErrorText error={error || action.error} />
    {!items.length && !error && <p>目前沒有預約。</p>}
    <div className="panel-list">{items.map(item => <article className="panel" key={item.reservation_id}>
      <div className="panel-title"><strong>{item.listing_title}</strong><span className="badge">{{
        held: "預約中", picked_up: "已核銷", released: "已釋出", cancelled: "已取消",
      }[item.reservation_status]}</span></div>
      <p>{item.store_name} · {item.store_address}</p>
      <p>預約 ID {item.reservation_id} · {item.qty} 份 · 保留至 {formatDate(item.hold_until)}</p>
      {item.reservation_status === "held" && <>
        <p>取貨碼 <strong>{item.pickup_code}</strong>（出示給店家）</p>
        <button disabled={action.busy} onClick={() => cancel(item.reservation_id)}>取消預約</button>
      </>}
    </article>)}</div>
  </main>;
}

function StoreForm({ close, saved, center }) {
  const [form, setForm] = useState({ name: "", category: "", address: "", lat: center[0], lng: center[1], phone: "", opening_hours: "" });
  const action = useAction();
  const change = key => e => setForm({ ...form, [key]: e.target.value });
  return <Modal title="建立店家" onClose={close}><form className="form-grid" onSubmit={e => {
    e.preventDefault(); action.run(async () => {
      const store = await api("/stores", { method: "POST", auth: true, data: {
        ...form, lat: Number(form.lat), lng: Number(form.lng), category: form.category || null,
        phone: form.phone || null, opening_hours: form.opening_hours || null,
      } }); saved(store); close();
    });
  }}>
    {[["name", "店名"], ["category", "店家類別（選填）"], ["address", "地址"], ["phone", "電話（選填）"], ["opening_hours", "營業時間（選填）"]].map(([key, label]) =>
      <Field key={key} label={label} wide><input required={["name", "address"].includes(key)} value={form[key]} onChange={change(key)} /></Field>)}
    <Field label="緯度"><input type="number" step="any" min="-90" max="90" required value={form.lat} onChange={change("lat")} /></Field>
    <Field label="經度"><input type="number" step="any" min="-180" max="180" required value={form.lng} onChange={change("lng")} /></Field>
    <div className="full-field"><ErrorText error={action.error} /></div>
    <button className="primary full-field" disabled={action.busy}>建立店家</button>
  </form></Modal>;
}

function ListingForm({ listing, stores, close, saved }) {
  const [form, setForm] = useState(() => ({
    store_id: listing?.store_id || stores[0]?.id || "", title: listing?.title || "",
    food_type: listing?.food_type || "", description: listing?.description || "",
    price: listing?.price ?? "", original_price: listing?.original_price ?? "",
    quantity_total: listing?.quantity_total || 1, conditions: listing?.conditions || "",
    pickup_start: localDateInput(listing?.pickup_start || Date.now() + 10 * 60000),
    pickup_end: localDateInput(listing?.pickup_end || Date.now() + 120 * 60000),
  }));
  const [file, setFile] = useState(null);
  const [removePhoto, setRemovePhoto] = useState(false);
  const action = useAction();
  const change = key => e => setForm({ ...form, [key]: e.target.value });
  function submit(e) {
    e.preventDefault();
    action.run(async () => {
      const photoKey = file ? await uploadPhoto(file) : null;
      const common = { title: form.title, food_type: form.food_type, description: form.description || null,
        price: Number(form.price), original_price: form.original_price === "" ? null : Number(form.original_price),
        conditions: form.conditions || null };
      // 編輯時只送允許修改的欄位，庫存與截止時間使用工作台的獨立操作。
      const data = listing ? { ...common, ...(photoKey ? { photo_key: photoKey } : removePhoto ? { photo_key: null } : {}) } : {
        ...common, store_id: Number(form.store_id), quantity_total: Number(form.quantity_total),
        pickup_start: new Date(form.pickup_start).toISOString(), pickup_end: new Date(form.pickup_end).toISOString(),
        photo_key: photoKey,
      };
      const result = await api(listing ? "/listings/" + listing.id : "/listings", {
        method: listing ? "PATCH" : "POST", auth: true, data,
      });
      saved(result); close();
    });
  }
  return <Modal title={listing ? "編輯貼文" : "發布貼文"} onClose={close}><form className="form-grid" onSubmit={submit}>
    {!listing && <Field label="店家" wide><select required value={form.store_id} onChange={change("store_id")}>
      {stores.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></Field>}
    {[["title", "貼文標題"], ["food_type", "食物類型"]].map(([key, label]) =>
      <Field key={key} label={label}><input required value={form[key]} onChange={change(key)} /></Field>)}
    <Field label="餐點說明" wide><textarea value={form.description} onChange={change("description")} /></Field>
    <Field label="售價"><input type="number" min="0" required value={form.price} onChange={change("price")} /></Field>
    <Field label="原價（選填）"><input type="number" min="0" value={form.original_price} onChange={change("original_price")} /></Field>
    {!listing && <>
      <Field label="總份數"><input type="number" min="1" required value={form.quantity_total} onChange={change("quantity_total")} /></Field>
      <Field label="領取開始"><input type="datetime-local" required value={form.pickup_start} onChange={change("pickup_start")} /></Field>
      <Field label="領取截止"><input type="datetime-local" required value={form.pickup_end} onChange={change("pickup_end")} /></Field>
    </>}
    <Field label="領取條件（選填）" wide><input value={form.conditions} onChange={change("conditions")} /></Field>
    <Field label="照片（JPEG、PNG、WebP，最多 5 MiB）" wide><input type="file" accept="image/jpeg,image/png,image/webp" onChange={e => setFile(e.target.files[0] || null)} /></Field>
    {listing?.photo_url && <label className="full-field"><input type="checkbox" checked={removePhoto} onChange={e => setRemovePhoto(e.target.checked)} /> 移除原照片</label>}
    <div className="full-field"><ErrorText error={action.error} /></div>
    <button className="primary full-field" disabled={action.busy}>{action.busy ? "處理中…" : "儲存貼文"}</button>
  </form></Modal>;
}

function ListingOperation({ operation, close, saved }) {
  const [value, setValue] = useState(operation.kind === "extend" ? localDateInput(operation.item.pickup_end) : "");
  const action = useAction();
  const { kind, item } = operation;
  const labels = { quantity: "調整份數", extend: "延後領取截止", pickup: "核銷預約", withdraw: "下架貼文" };
  const [reservationId, setReservationId] = useState("");
  function submit(e) {
    e.preventDefault();
    action.run(async () => {
      let result;
      if (kind === "quantity") result = await api("/listings/" + item.id + "/quantity-adjustments", { method: "POST", auth: true, data: { delta: Number(value) } });
      if (kind === "extend") result = await api("/listings/" + item.id + "/pickup-end", { method: "PATCH", auth: true, data: { pickup_end: new Date(value).toISOString() } });
      if (kind === "withdraw") result = await api("/listings/" + item.id + "/withdraw", { method: "POST", auth: true });
      if (kind === "pickup") result = await api("/reservations/" + Number(reservationId) + "/pickup", { method: "POST", auth: true, data: { pickup_code: value } });
      saved(result); close();
    });
  }
  return <Modal title={labels[kind]} onClose={close}><form className="form-grid" onSubmit={submit}>
    {item && <p className="full-field">{item.title} · 剩 {item.remaining} 份</p>}
    {kind === "quantity" && <Field label="差額（增加填正數，減少填負數）" wide><input type="number" required value={value} onChange={e => setValue(e.target.value)} /></Field>}
    {kind === "extend" && <Field label="新的截止時間" wide><input type="datetime-local" required value={value} onChange={e => setValue(e.target.value)} /></Field>}
    {kind === "pickup" && <>
      <Field label="顧客的預約 ID" wide><input type="number" min="1" required value={reservationId} onChange={e => setReservationId(e.target.value)} /></Field>
      <Field label="顧客的取貨碼" wide><input required value={value} onChange={e => setValue(e.target.value)} /></Field>
    </>}
    {kind === "withdraw" && <p className="full-field">下架後不能再接受新預約，既有預約仍可取貨。</p>}
    <div className="full-field"><ErrorText error={action.error} /></div>
    <button className="primary full-field" disabled={action.busy}>確認{labels[kind]}</button>
  </form></Modal>;
}

export function Provider({ revision, changed, center, updateAreas }) {
  const [stores, setStores] = useState([]);
  const [listings, setListings] = useState([]);
  const [error, setError] = useState("");
  const [modal, setModal] = useState(null);
  const [reload, setReload] = useState(0);
  const [notice, setNotice] = useState("");
  // 店家可能不在目前地圖中心，加入自己的店家區域。
  useEffect(() => {
    updateAreas(stores.map(store => store.geohash5));
  }, [stores, updateAreas]);
  useEffect(() => () => updateAreas([]), [updateAreas]);
  useEffect(() => {
    let live = true;
    Promise.all([api("/stores", { auth: true }), api("/listings/mine", { auth: true })])
      .then(([s, l]) => { if (live) { setStores(s); setListings(l); setError(""); } })
      .catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [reload, revision]);
  function saved(result) {
    setReload(x => x + 1); changed();
    const failed = Object.entries(result || {}).filter(([key, value]) => key.endsWith("_status") && value === "failed");
    setNotice(failed.length ? "資料已更新，但部分通知或排程失敗：" + failed.map(([key]) => key).join("、") : "操作完成");
  }
  const close = () => setModal(null);
  return <main className="page-wrap"><h1>店家工作台</h1><p className="muted">建立店家、管理貼文與核銷取貨。</p>
    <div className="toolbar">
      <button onClick={() => setModal({ kind: "store" })}>建立店家</button>
      <button className="primary" disabled={!stores.length} onClick={() => setModal({ kind: "create" })}>發布貼文</button>
      <button onClick={() => setModal({ kind: "pickup" })}>核銷預約</button>
    </div>
    <ErrorText error={error} />{notice && <p className="notice">{notice}</p>}
    <h2>我的店家</h2><div className="panel-list">{stores.map(s => <article className="panel" key={s.id}>
      <strong>{s.name}</strong><p>{s.address} · 店家 ID {s.id}</p></article>)}</div>
    {!stores.length && <p>先建立店家，才能發布貼文。</p>}
    <h2>店家貼文</h2><div className="panel-list">{listings.map(item => <article className="panel" key={item.id}>
      <div className="panel-title"><strong>{item.title}</strong><span className="badge">{item.status}</span></div>
      <p>{item.store.name} · 貼文 ID {item.id} · 剩 {item.remaining}/{item.quantity_total} 份</p>
      <p>截止 {formatDate(item.pickup_end)}</p>
      <div className="toolbar"><button onClick={() => setModal({ kind: "edit", item })}>編輯</button>
        {["active", "sold_out"].includes(item.status) && [["quantity", "調整份數"], ["extend", "延後截止"], ["withdraw", "下架"]].map(([kind, label]) =>
          <button key={kind} onClick={() => setModal({ kind, item })}>{label}</button>)}
      </div>
    </article>)}</div>
    {modal?.kind === "store" && <StoreForm close={close} saved={saved} center={center} />}
    {["create", "edit"].includes(modal?.kind) && <ListingForm listing={modal.item} stores={stores} close={close} saved={saved} />}
    {["quantity", "extend", "withdraw", "pickup"].includes(modal?.kind) && <ListingOperation operation={modal} close={close} saved={saved} />}
  </main>;
}
