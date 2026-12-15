import React, { useState } from "react";
import { api, saveSession } from "./api";
import { ErrorText, Field, Modal, useAction } from "./ui";

export default function AuthForm({ onClose, onLogin }) {
  const [mode, setMode] = useState("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [notice, setNotice] = useState("");
  const action = useAction();

  function changeMode(next) {
    setMode(next); setNotice(""); action.clearError();
  }
  function submit(event) {
    event.preventDefault();
    action.run(async () => {
      if (mode === "signup") {
        const result = await api("/auth/signup", { method: "POST", data: { email, name, password } });
        setPassword("");
        if (result.status === "confirmed") {
          setMode("login"); setNotice("帳號已確認，請登入。");
        } else {
          setMode("confirm"); setNotice("請查看 Email，輸入 Cognito 寄來的驗證碼。");
        }
      } else if (mode === "confirm") {
        await api("/auth/confirm", { method: "POST", data: { email, code } });
        setMode("login"); setNotice("Email 已確認，請登入。"); setCode("");
      } else {
        const result = await api("/auth/login", { method: "POST", data: { email, password } });
        saveSession(result); setPassword(""); onLogin(); onClose();
      }
    });
  }
  return <Modal title="SaveBite 帳號" onClose={onClose}>
    <div className="tabs">
      {[["login", "登入"], ["signup", "註冊"], ["confirm", "確認 Email"]].map(([key, label]) =>
        <button key={key} className={mode === key ? "active" : ""} onClick={() => changeMode(key)}>{label}</button>)}
    </div>
    <form className="form-grid" onSubmit={submit}>
      {mode === "signup" && <Field label="姓名" wide><input required value={name} onChange={e => setName(e.target.value)} /></Field>}
      <Field label="Email" wide><input type="email" autoComplete="email" required value={email} onChange={e => setEmail(e.target.value)} /></Field>
      {mode !== "confirm" && <Field label="密碼（至少 8 碼）" wide>
        <input type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} minLength={8}
          required value={password} onChange={e => setPassword(e.target.value)} /></Field>}
      {mode === "confirm" && <Field label="Email 驗證碼" wide>
        <input required value={code} onChange={e => setCode(e.target.value)} autoComplete="one-time-code" /></Field>}
      {notice && <p className="notice full-field">{notice}</p>}
      <div className="full-field"><ErrorText error={action.error} /></div>
      <button className="primary full-field" disabled={action.busy}>{action.busy ? "處理中…" : { login: "登入", signup: "建立帳號", confirm: "確認 Email" }[mode]}</button>
    </form>
  </Modal>;
}
