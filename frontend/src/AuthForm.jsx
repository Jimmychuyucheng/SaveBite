import React, { useState } from "react";
import { api, saveSession } from "./api";
import { ErrorText, Field, Modal, useAction } from "./ui";

export default function AuthForm({ onClose, onLogin }) {
  // 畫面同時保存帳號欄位與目前步驟，註冊成功後保留 Email 供驗證使用。
  const [mode, setMode] = useState("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [awaitingCode, setAwaitingCode] = useState(false);
  const [notice, setNotice] = useState("");
  const action = useAction();

  function changeMode(next) {
    // 切換登入或註冊時清除上一個步驟的提示。
    setMode(next); setAwaitingCode(false); setNotice(""); action.clearError();
  }
  function submit(event) {
    // 註冊成功後直接顯示下方的驗證欄；登入成功則保存工作階段。
    event.preventDefault();
    action.run(async () => {
      if (mode === "signup") {
        const result = await api("/auth/signup", { method: "POST", data: { email, name, password } });
        setPassword("");
        if (result.status === "confirmed") {
          setMode("login"); setNotice("帳號已確認，請登入。");
        } else {
          setAwaitingCode(true); setNotice("請查看 Email，並在下方輸入驗證碼。");
        }
      } else {
        const result = await api("/auth/login", { method: "POST", data: { email, password } });
        saveSession(result); setPassword(""); onLogin(); onClose();
      }
    });
  }
  function confirmEmail(event) {
    // 將 Email 和驗證碼送到後端，確認成功後回到登入畫面。
    event.preventDefault();
    action.run(async () => {
      await api("/auth/confirm", { method: "POST", data: { email, code } });
      setMode("login"); setAwaitingCode(false); setNotice("Email 已確認，請登入。"); setCode("");
    });
  }
  return <Modal title="SaveBite 帳號" onClose={onClose}>
    <div className="tabs">
      {[["login", "登入"], ["signup", "註冊"]].map(([key, label]) =>
        <button key={key} className={mode === key ? "active" : ""} onClick={() => changeMode(key)}>{label}</button>)}
    </div>
    <form className="form-grid" onSubmit={submit}>
      {mode === "signup" && <Field label="姓名" wide><input required disabled={awaitingCode} value={name} onChange={e => setName(e.target.value)} /></Field>}
      <Field label="Email" wide><input type="email" autoComplete="email" required disabled={awaitingCode} value={email} onChange={e => setEmail(e.target.value)} /></Field>
      {!awaitingCode && <Field label="密碼（至少 8 碼）" wide>
        <input type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} minLength={8}
          required value={password} onChange={e => setPassword(e.target.value)} /></Field>}
      {notice && <p className="notice full-field">{notice}</p>}
      <div className="full-field"><ErrorText error={action.error} /></div>
      {!awaitingCode && <button className="primary full-field" disabled={action.busy}>{action.busy ? "處理中…" : mode === "login" ? "登入" : "建立帳號"}</button>}
      {/* 已註冊但關閉過視窗的使用者，也可以輸入原 Email 繼續驗證。 */}
      {mode === "signup" && !awaitingCode && <button type="button" className="full-field" onClick={() => {
        if (!email || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) { setNotice("請先填入註冊使用的 Email。"); return; }
        setPassword(""); setAwaitingCode(true); setNotice("請在下方輸入收到的驗證碼。"); action.clearError();
      }}>
        已收到驗證碼，繼續確認 Email
      </button>}
    </form>
    {/* 驗證表單直接接在註冊表單下方，不再設獨立分頁。 */}
    {mode === "signup" && awaitingCode && <form className="form-grid" onSubmit={confirmEmail}>
      <h3 className="full-field">接著確認 Email</h3>
      <Field label="Email 驗證碼" wide><input required value={code} onChange={e => setCode(e.target.value)} autoComplete="one-time-code" /></Field>
      <button className="primary full-field" disabled={action.busy}>確認 Email</button>
      <button type="button" className="full-field" onClick={() => { setAwaitingCode(false); setNotice(""); action.clearError(); }}>返回修改 Email</button>
    </form>}
  </Modal>;
}
