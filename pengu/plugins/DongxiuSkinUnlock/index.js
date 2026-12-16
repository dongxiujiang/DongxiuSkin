/**
 * @name DongxiuSkinUnlock
 * @version 2.0.0
 * @description 轻量桥接就绪上报插件（皮肤解锁、轮播监控与防弹回均交由原生 ROSE-UI + ROSE-SkinMonitor 统一处理，避免多插件 DOM/WS 冲突）。
 */
(function enableDongxiuSkinHeartbeat() {
  "use strict";

  const BRIDGE_PORT_KEY = "dongxiuskinBridgePort";

  function getPort() {
    try { return Number(localStorage.getItem(BRIDGE_PORT_KEY)) || 50000; }
    catch (e) { return 50000; }
  }

  function sendReady() {
    try {
      fetch(`http://127.0.0.1:${getPort()}/bridge/publish`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "dongxiuskin-plugin-ready",
          payload: { mode: "rose-native", version: "2.0.0" },
        }),
      }).catch(() => {});
    } catch (e) {}
  }

  if (typeof document === "undefined") return;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", sendReady, { once: true });
  } else {
    sendReady();
  }
})();
