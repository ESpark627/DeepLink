/* DeepLink browser capability gate (ES5, runs before modern page assets).
 * - 现代浏览器加载现代界面；能力不足或 ?legacy=1 时整页跳到 legacy.html。
 * - 不看硬件（麦克风/摄像头/触屏等），只看页面实际依赖的浏览器能力。
 * - ?legacy=0 可强制现代页面（排障用）。
 */
(function () {
  var q = "";
  var s = "";
  var h = "";
  try {
    s = location.search || "";
    h = location.hash || "";
    q = s + h;
  } catch (e) { q = ""; }
  if (/[?&]legacy=0(?:&|$)/.test(s)) return;
  var forceLegacy = /[?&]legacy=1(?:&|$)/.test(s);
  var ok = !forceLegacy;
  if (ok) {
    try {
      ok = !!(window.fetch && window.Promise && window.URLSearchParams &&
        window.WebSocket && window.RTCPeerConnection &&
        window.Object && Object.assign && window.JSON &&
        window.Element && Element.prototype.closest &&
        window.NodeList && NodeList.prototype.forEach &&
        window.String && String.prototype.padStart &&
        window.CSS && CSS.supports && CSS.supports("display", "grid"));
      if (ok) {
        /* 现代页面解析 async/await 语法；旧引擎会在 new Function 时抛错 */
        var af = new Function("return async function () { return 1; }")();
        ok = typeof af === "function";
      }
    } catch (err) {
      ok = false;
    }
  }
  if (!ok) {
    try {
      location.replace("legacy.html" + q);
    } catch (e2) {
      try { location.href = "legacy.html" + q; } catch (e3) {}
    }
  }
})();
