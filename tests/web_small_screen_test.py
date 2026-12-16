"""iPhone 5c/4s 超小屏配对与旧 Safari 兼容回归（需要独立测试服务和无头 Edge CDP）。

前置：
  - 测试服务 http://127.0.0.1:8780，且已开启配对（pairing=true）
  - headless Edge 已开 CDP 9333

用法：
  .venv\\Scripts\\python.exe tests\\web_small_screen_test.py --url http://127.0.0.1:8780 --debug 9333

覆盖：
  - 320x568（5c）/ 320x480（4s）下配对框整行显示、16px 输入文字、可命中可点击、无横向溢出
  - 模拟旧 Safari 缺 AbortController / Promise.finally 且 WebSocket 不可用时，靠 /api/state 轮询显示配对框
  - 模拟旧 Safari 缺 AbortController / Promise.finally / RTCPeerConnection：配对成功，但打开媒体功能会提示并回退
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import (  # noqa: E402
    click_switch, create_page, dev_of, get_state, goto, log, wait_until,
)
from web_small_screen_probe import IPHONE_5C_UA, eval_layout  # noqa: E402

PASS = []

NO_LATENCY_API_JS = r"""
(() => {
  try {
    Object.defineProperty(window, 'AbortController',
      { value: undefined, writable: true, configurable: true });
  } catch (e) {}
  try {
    Object.defineProperty(Promise.prototype, 'finally',
      { value: undefined, writable: true, configurable: true });
  } catch (e) {}
})();
"""

NO_WS_JS = r"""
(() => {
  const WS = function () { throw new Error('WebSocket disabled by small-screen test'); };
  WS.CONNECTING = 0; WS.OPEN = 1; WS.CLOSING = 2; WS.CLOSED = 3;
  window.WebSocket = WS;
})();
"""

NO_RTC_JS = r"""
(() => {
  try {
    Object.defineProperty(window, 'RTCPeerConnection',
      { value: undefined, writable: true, configurable: true });
  } catch (e) {}
})();
"""

TOAST_GUARD_JS = r"""(() => {
  const t = document.getElementById('toast');
  return t && t.textContent && t.textContent.indexOf('当前系统不支持实时音视频') >= 0
    ? t.textContent : '';
})()"""


def check(name, ok, detail=""):
    PASS.append(bool(ok))
    log(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))
    if not ok:
        raise AssertionError(name + ((": " + str(detail)) if detail else ""))


def page_exceptions(page):
    return [c for c in page.console if c and c[0] == "exception"]


async def pair_box_visible(page):
    return bool(await page.eval(
        "(() => { const b = document.getElementById('pair-box');"
        " return !!b && !b.classList.contains('hidden'); })()"))


async def close_page(page):
    try:
        await page.call("Page.navigate", {"url": "about:blank"})
        await asyncio.sleep(0.3)
        await page.ws.close()
    except Exception:
        pass


async def wait_device_gone(session, base, name, timeout=8):
    async def gone():
        async with session.get(base + "/api/state") as r:
            if r.status != 200:
                return False
            st = await r.json()
        return not any(d.get("name") == name for d in (st.get("devices") or []))
    await wait_until(gone, timeout, "测试设备已断开")


async def click_id(page, elem_id, scroll=False):
    expr = r"""(() => {
      const el = document.getElementById(%s);
      if (!el) return null;
      %s
      const r = el.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2,
              w: r.width, h: r.height};
    })()""" % (
        json.dumps(elem_id),
        "el.scrollIntoView({block: 'center'});" if scroll else "",
    )
    pos = await page.eval(expr)
    if not isinstance(pos, dict):
        return pos
    x, y = pos["x"], pos["y"]
    await page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    await asyncio.sleep(0.25)
    return pos


async def make_page(session, args, width, height, name, scripts=(), code=""):
    page = await create_page(session, args.debug, mac=True)
    try:
        await page.call("Emulation.setUserAgentOverride", {
            "userAgent": IPHONE_5C_UA, "platform": "iPhone", "acceptLanguage": "zh-CN"})
        await page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": "Object.defineProperty(Navigator.prototype, 'maxTouchPoints', "
                      "{get: () => 5, configurable: true});"
        })
        for script in scripts:
            await page.call("Page.addScriptToEvaluateOnNewDocument", {"source": script})
        lines = [
            "(() => { try {",
            "localStorage.clear();",
            "localStorage.setItem('deeplink.name', " + json.dumps(name) + ");",
        ]
        if code:
            lines.append("localStorage.setItem('deeplink.code', " + json.dumps(str(code)) + ");")
        lines.append("} catch (e) {} })();")
        await page.call("Page.addScriptToEvaluateOnNewDocument", {"source": "\n".join(lines)})
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 2, "mobile": True,
            "screenWidth": width, "screenHeight": height,
            "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
        })
        await page.call("Emulation.setTouchEmulationEnabled", {
            "enabled": True, "maxTouchPoints": 5})
        await goto(page, args.url.rstrip("/") + "/?ts=" + str(time.time_ns()))
        return page
    except Exception:
        await close_page(page)
        raise


async def test_layout(session, args, suffix):
    for label, width, height in (("5c", 320, 568), ("4s", 320, 480)):
        name = "T" + label + "-" + suffix
        page = await make_page(session, args, width, height, name)
        try:
            await wait_until(lambda: pair_box_visible(page), 8, label + " 配对框显示")
            layout = await eval_layout(page)
            check(label + " 布局结果可读", isinstance(layout, dict), layout)
            pair = layout.get("pair") or {}
            code = layout.get("code") or {}
            send = layout.get("send") or {}
            topbar = layout.get("topbar") or {}
            check(label + " 配对框可见",
                  pair.get("display") != "none" and pair.get("visibility") == "visible"
                  and pair.get("opacity") == "1" and not pair.get("hiddenClass"), pair)
            check(label + " 配对框整行宽度",
                  (pair.get("rect") or [0, 0, 0, 0])[2] >= (topbar.get("rect") or [0, 0, 0, 0])[2] * 0.8,
                  {"pair": pair.get("rect"), "topbar": topbar.get("rect")})
            check(label + " 配对码输入字号 16px", code.get("fontSize") == "16px", code.get("fontSize"))
            check(label + " 配对码输入与按钮可命中",
                  (layout.get("pairCodeHit") or {}).get("topId") == "pair-code"
                  and (layout.get("pairSendHit") or {}).get("topId") == "pair-send",
                  {"code": layout.get("pairCodeHit"), "send": layout.get("pairSendHit"),
                   "rects": [code.get("rect"), send.get("rect")]})
            check(label + " 无横向溢出", not layout.get("overflowing"), layout.get("overflowing"))
            check(label + " 无 JS 异常", not page_exceptions(page), page_exceptions(page))
        finally:
            await close_page(page)


async def test_legacy_polling_fallback(session, args, suffix):
    name = "TNoWS-" + suffix
    page = await make_page(session, args, 320, 568, name,
                           scripts=(NO_LATENCY_API_JS, NO_WS_JS))
    try:
        await wait_until(lambda: pair_box_visible(page), 8, "缺 AbortController/WebSocket 时配对框显示")
        check("旧 API 探测：AbortController 不存在",
              await page.eval("typeof AbortController") == "undefined")
        conn = await wait_until(
            lambda: page.eval(
                "(() => { const t = document.getElementById('conn-text');"
                " return t && t.textContent === '配对中' ? t.textContent : ''; })()"),
            5, "旧 API 页面从 /api/state 取到配对状态")
        check("旧 API 页面状态为配对中", conn == "配对中", conn)
        layout = await eval_layout(page)
        check("旧 API 配对框可读",
              isinstance(layout, dict) and not (layout.get("pair") or {}).get("hiddenClass"),
              layout.get("pair") if isinstance(layout, dict) else layout)
        check("旧 API 无 JS 异常", not page_exceptions(page), page_exceptions(page))
    finally:
        await close_page(page)


async def test_legacy_end_to_end(session, args, suffix, code):
    name = "T5cOld-" + suffix
    page = await make_page(session, args, 320, 568, name,
                           scripts=(NO_LATENCY_API_JS, NO_RTC_JS))
    try:
        await wait_until(lambda: pair_box_visible(page), 8, "5c 旧 API 配对框显示")
        await page.eval("document.getElementById('pair-code').focus(); true")
        await page.call("Input.insertText", {"text": code})
        got = await page.eval("document.getElementById('pair-code').value")
        check("5c 输入配对码", got == code, got)
        pos = await click_id(page, "pair-send")
        check("5c 点击验证按钮命中", isinstance(pos, dict) and pos.get("w", 0) > 0, pos)
        await wait_until(
            lambda: page.eval(
                "(() => { const t = document.getElementById('conn-text');"
                " return t && t.textContent === '已连接' ? t.textContent : ''; })()"),
            20, "5c 旧 API 完成配对")
        dev = await wait_until(lambda: dev_of(session, args.url.rstrip("/"), name), 10,
                               "5c 旧 API 设备注册")
        check("5c 旧 API 设备已注册", bool(dev) and dev.get("name") == name, dev)
        check("5c 旧 API 配对框已隐藏",
              await page.eval("document.getElementById('pair-box').classList.contains('hidden')"))
        check("5c 旧 API 配对码已缓存",
              await page.eval("localStorage.getItem('deeplink.code')") == code)
        check("5c 模拟无 RTCPeerConnection",
              await page.eval("typeof RTCPeerConnection") == "undefined")

        check("5c 旧浏览器能力提示可见",
              await page.eval(
                  "(() => { const n = document.getElementById('legacy-note');"
                  " return !!n && !n.hidden"
                  " && n.textContent.indexOf('当前浏览器不支持实时音视频') >= 0; })()"))
        check("5c 扬声器开关已禁用",
              await page.eval(
                  "(() => { const e = document.getElementById('feature-speaker');"
                  " return !!e && e.disabled; })()"))
        dev = await wait_until(lambda: dev_of(session, args.url.rstrip("/"), name), 5,
                               "设备状态可读")
        check("5c 旧 API 扬声器未开启",
              ((dev or {}).get("features") or {}).get("speaker") is False, dev)
        check("5c 旧 API 无 JS 异常", not page_exceptions(page), page_exceptions(page))
    finally:
        await close_page(page)
    await wait_device_gone(session, args.url.rstrip("/"), name)


async def run(args):
    base = args.url.rstrip("/")
    async with aiohttp.ClientSession() as session:
        st = await get_state(session, base)
        server = st.get("server") or {}
        check("测试服务已开启配对", bool(server.get("pairing")), server)
        code = str(server.get("pairCode") or "")
        check("测试服务有配对码", bool(code), code)
        suffix = str(int(time.time() * 1000))[-6:]
        log("本次测试设备后缀: " + suffix)
        await test_layout(session, args, suffix)
        await test_legacy_polling_fallback(session, args, suffix)
        await test_legacy_end_to_end(session, args, suffix, code)
    return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--code", default="")
    p.add_argument("--debug", type=int, default=9333)
    args = p.parse_args()
    try:
        asyncio.run(run(args))
        log(f"PASS {len(PASS)} checks")
        return 0
    except Exception as e:
        import traceback
        traceback.print_exc()
        print("FAIL:", repr(e), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
