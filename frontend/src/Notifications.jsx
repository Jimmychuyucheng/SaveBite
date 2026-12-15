import React, { useEffect, useState } from "react";
import { api } from "./api";
import { ErrorText, Field, useAction } from "./ui";

export default function Notifications({ center }) {
  const [form, setForm] = useState({ lat: center[0], lng: center[1], radius_km: 2, types: "" });
  const [notice, setNotice] = useState("");
  const [needsConfirmation, setNeedsConfirmation] = useState(false);
  const action = useAction();
  useEffect(() => {
    let live = true;
    api("/subscriptions", { auth: true }).then(data => {
      if (live && data) setForm({ lat: data.lat, lng: data.lng, radius_km: data.radius_km, types: (data.food_types || []).join(", ") });
    }).catch(e => { if (live) setNotice(e.message); });
    return () => { live = false; };
  }, []);
  const change = key => e => { setForm({ ...form, [key]: e.target.value }); setNotice(""); };
  function checkConfirmation() {
    action.run(async () => {
      const result = await api("/subscriptions/status", { auth: true });
      setNeedsConfirmation(result.confirmation_required === true);
      setNotice(result.confirmation_required === true ? "SNS 仍等待 Email 確認。"
        : result.confirmation_required === false ? "Email 訂閱已確認。" : "找不到 Email 訂閱，請重新儲存偏好。");
    });
  }
  function submit(e) {
    e.preventDefault(); setNotice("");
    action.run(async () => {
      const types = form.types.split(/[,，]/).map(x => x.trim()).filter(Boolean);
      const result = await api("/subscriptions", { method: "POST", auth: true, data: {
        lat: Number(form.lat), lng: Number(form.lng), radius_km: Number(form.radius_km), food_types: types.length ? types : null,
      } });
      setNeedsConfirmation(result.confirmation_required);
      setNotice(result.confirmation_required ? "請到 Email 點選 SNS 確認訂閱連結。" : "通知偏好已更新。");
    });
  }
  return <main className="page-wrap"><h1>通知設定</h1><p className="muted">選擇通知中心、半徑與食物類型。首次訂閱需到信箱確認。</p>
    <form className="panel form-grid" onSubmit={submit}>
      <Field label="緯度"><input type="number" step="any" min="-90" max="90" required value={form.lat} onChange={change("lat")} /></Field>
      <Field label="經度"><input type="number" step="any" min="-180" max="180" required value={form.lng} onChange={change("lng")} /></Field>
      <Field label="半徑（公里）" wide><input type="number" min="0.1" max="5" step="0.1" required value={form.radius_km} onChange={change("radius_km")} /></Field>
      <Field label="食物類型（用逗號分隔，留空代表全部）" wide><input value={form.types} onChange={change("types")} /></Field>
      <div className="full-field"><ErrorText error={action.error} />{notice && <p className="notice">{notice}</p>}
        {needsConfirmation && <button type="button" disabled={action.busy} onClick={checkConfirmation}>重新檢查 Email 訂閱狀態</button>}
      </div>
      <button className="primary full-field" disabled={action.busy}>儲存通知偏好</button>
    </form>
  </main>;
}
