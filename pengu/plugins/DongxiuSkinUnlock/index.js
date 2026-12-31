/**
 * @name DongxiuSkinUnlock
 * @version 2.1.0
 * @description 轻量桥接就绪上报 + 可用皮肤过滤与大体积皮肤提示同步插件（与 ROSE-UI / ROSE-SkinMonitor 协同，避免多插件 DOM/WS 冲突）。
 */
(function enableDongxiuSkinHeartbeat() {
  "use strict";

  const BRIDGE_PORT_KEY = "dongxiuskinBridgePort";
  const STATE_POLL_MS = 15000;

  let availableSet = null;
  let largeSet = new Set();
  let lastWarning = "";

  function getPort() {
    try { return Number(localStorage.getItem(BRIDGE_PORT_KEY)) || 50000; }
    catch (e) { return 50000; }
  }

  function applyDomFilter() {
    try {
      if (!availableSet || availableSet.size === 0) return;
      const nodes = document.querySelectorAll("[data-skin-id], [data-skinid]");
      for (const el of nodes) {
        const raw = el.getAttribute("data-skin-id") || el.getAttribute("data-skinid") || "";
        const sid = Number(raw);
        if (!Number.isFinite(sid) || sid <= 0) continue;
        // 基础皮肤 (champId * 1000) 始终保留可见
        const isBase = sid % 1000 === 0;
        const ok = isBase || availableSet.has(sid);
        if (!ok) {
          if (el.getAttribute("data-dx-hidden") !== "1") {
            el.setAttribute("data-dx-prev-display", el.style.display || "");
            el.setAttribute("data-dx-hidden", "1");
            el.style.display = "none";
          }
        } else if (el.getAttribute("data-dx-hidden") === "1") {
          el.style.display = el.getAttribute("data-dx-prev-display") || "";
          el.removeAttribute("data-dx-hidden");
        }
        if (ok && largeSet.has(sid)) {
          el.setAttribute("data-dx-large-skin", "1");
          if (!el.getAttribute("title")) {
            el.setAttribute("title", "大体积皮肤（载入时间可能较长）");
          }
        }
      }
    } catch (e) {}
  }

  function syncAvailability() {
    try {
      fetch(`http://127.0.0.1:${getPort()}/bridge/state`, { method: "GET" })
        .then((r) => (r && r.ok ? r.json() : null))
        .then((st) => {
          if (!st || typeof st !== "object") return;
          if (Array.isArray(st.available_skin_ids)) {
            availableSet = new Set(st.available_skin_ids.map(Number).filter((x) => x > 0));
            window.__DONGXIUSKIN_AVAILABLE_IDS = availableSet;
          }
          if (Array.isArray(st.large_skin_ids)) {
            largeSet = new Set(st.large_skin_ids.map(Number).filter((x) => x > 0));
            window.__DONGXIUSKIN_LARGE_IDS = largeSet;
          }
          lastWarning = String(st.large_skin_warning || "");
          window.__DONGXIUSKIN_LARGE_WARNING = lastWarning;
          applyDomFilter();
        })
        .catch(() => {});
    } catch (e) {}
  }

  window.isDongxiuSkinAvailable = function (skinId) {
    const sid = Number(skinId);
    if (!availableSet || availableSet.size === 0) return true;
    if (!Number.isFinite(sid) || sid <= 0) return false;
    return sid % 1000 === 0 || availableSet.has(sid);
  };

  window.isDongxiuSkinLarge = function (skinId) {
    const sid = Number(skinId);
    return Number.isFinite(sid) && largeSet.has(sid);
  };

  function sendReady() {
    try {
      fetch(`http://127.0.0.1:${getPort()}/bridge/publish`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "dongxiuskin-plugin-ready",
          payload: { mode: "rose-native", version: "2.1.0" },
        }),
      }).catch(() => {});
    } catch (e) {}
    syncAvailability();
  }

  if (typeof document === "undefined") return;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", sendReady, { once: true });
  } else {
    sendReady();
  }
  setInterval(syncAvailability, STATE_POLL_MS);
})();
