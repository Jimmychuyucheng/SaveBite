// 前端啟動入口：準備 React、地圖樣式和本專案 CSS，再載入最上層 App。
import React from "react";
import { createRoot } from "react-dom/client";
import "leaflet/dist/leaflet.css";
import "./styles.css";
import App from "./App.jsx";

// 找到 index.html 預留的 #root 容器，建立 React 根節點。
// StrictMode 在開發時協助發現不安全的元件寫法；App 是整個前端畫面的組合入口。
createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
