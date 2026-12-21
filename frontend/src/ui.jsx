import React, { useState } from "react";
import { X } from "lucide-react";

// 表單共用的輸入欄與彈窗，讓每個頁面的操作方式一致。
export function Field({ label, children, wide = false }) {
  return <label className={"field" + (wide ? " full-field" : "")}><span>{label}</span>{children}</label>;
}

export function Modal({ title, onClose, children }) {
  return <div className="modal-backdrop" onMouseDown={onClose}>
    <section className="modal" role="dialog" aria-modal="true" aria-label={title}
      onMouseDown={(event) => event.stopPropagation()}>
      <div className="modal-heading"><h2>{title}</h2>
        <button className="icon-button" onClick={onClose} aria-label="關閉"><X size={19} /></button>
      </div>
      {children}
    </section>
  </div>;
}

// 防止重複點擊送出，並將 API 錯誤清楚顯示在目前表單。
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(action) {
    if (busy) return;
    setBusy(true);
    setError("");
    try { return await action(); }
    catch (err) { setError(err.message || "操作失敗，請稍後再試"); }
    finally { setBusy(false); }
  }
  return { busy, error, run, clearError: () => setError("") };
}

export function ErrorText({ error }) {
  return error ? <p className="error-message" role="alert">{error}</p> : null;
}

export function formatDate(value) {
  if (!value) return "—";
  return new Date(value).toLocaleString("zh-TW", { dateStyle: "short", timeStyle: "short" });
}

// datetime-local 使用本地時間；送 API 前轉成包含時區的 ISO 字串。
export function localDateInput(value) {
  if (!value) return "";
  const date = new Date(value);
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}
