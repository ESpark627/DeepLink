# -*- coding: utf-8 -*-
"""远程局域网首次配对回归：未配对 401 -> HTTPS POST /api/pair -> Cookie -> 旧浏览器轮询接入。

前置：测试服务 0.0.0.0:8780/8781（启用配对），无头 Edge CDP 9333 已启动且忽略自签证书。

流程：
  1. 模拟 5c（无 RTCPeerConnection/WebSocket/EventSource），从 LAN IP 的 HTTPS 地址打开；
  2. 未配对时 /api/state 必须 401，页面显示配对框、body 带 auth-required；
  3. 输入配对码点击验证，POST /api/pair 成功后：
     - 浏览器自身 fetch('/api/state') 为 200；
     - 设备通过纯 HTTPS 轮询 /api/device/register + /api/device/poll 上线；
     - 设备为 legacy、caps.rtc=false、只监控/状态可用；
  4. 关闭页面（pagehide）后设备立即从服务端设备列表消失。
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
    create_page, default_code, dev_of, get_state, goto, log, wait_until,
)
from web_small_screen_probe import IPHONE_5C_UA  # noqa: E402

NO_LATENCY_API_JS = r"""
(() => {
  try { Object.defineProperty(window, 'AbortController',
    { value: undefined, writable: true, configurable: true }); } catch (e) {}
  try { Object.defineProperty(Promise.prototype, 'finally',
    { value: undefined, writable: true, configurable: true }); } catch (e) {}
})();
"""
NO_WS_JS = r"""
(() => {
  const WS = function () { throw new Error('WebSocket disabled by remote test'); };
  WS.CONNECTING = 0; WS.OPEN = 1; WS.CLOSING = 2; WS.CLOSED = 3;
  window.WebSocket = WS;
})();
"""
NO_EVENTSOURCE_JS = r"""
(() => {
  try { Object.defineProperty(window, 'EventSource',
    { value: undefined, writable: true, configurable: true }); } catch (e) {}
})();
"""
NO_RTC_JS = r"""
(() => {
  try { Object.defineProperty(window, 'RTCPeerConnection',
    { value: undefined, writable: true, configurable: true }); } catch (e) {}
})();
"""


def page_exceptions(page):
    return [c for c in page.console if c and c[0] == "exception"]


async def close_page(page):
    try:
        await page.call("Page.navigate", {"url": "about:blank"})
        await asyncio.sleep(0.4)
        await page.call("Network.clearBrowserCookies")
        await page.ws.close()
    except Exception:
        pass


async def wait_pair_visible(page, timeout=12):
    return await wait_until(
        lambda: page.eval(
            "(() => { const b = document.getElementById('pair-box');"
            " return !!b && !b.classList.contains('hidden'); })()"),
        timeout, "远程未配对页面显示配对框")


async def run(args):
    code = str(args.code)
    base = args.url.rstrip("/")
    async with aiohttp.ClientSession() as session:
        st = await get_state(session, base)
        server = st.get("server") or {}
        if not server.get("pairing"):
            raise AssertionError("测试服务必须启用配对码")
        lan_ips = server.get("allIps") or server.get("ips") or []
        if not lan_ips:
            raise AssertionError("测试服务没有局域网 IP")
        ip = lan_ips[0]
        https_port = server.get("httpsPort")
        if not https_port:
            raise AssertionError("测试服务没有 HTTPS 端口")
        remote = f"https://{ip}:{https_port}"
        log(f"远程地址 {remote}")

        # 未配对远程 API 必须 401（不依赖页面 JS）
        async with session.get(remote + "/api/state", ssl=False) as r:
            if r.status != 401:
                raise AssertionError(f"未配对远程 /api/state 应为 401，实际 {r.status}")
            data = await r.json()
            if not data.get("pairRequired"):
                raise AssertionError(f"401 响应缺少 pairRequired: {data}")
        log("未配对远程 /api/state = 401")

        page = await create_page(session, args.debug, mac=True)
        name = "T5cRemote-" + str(int(time.time() * 1000))[-6:]
        try:
            await page.call("Network.enable")
            await page.call("Network.clearBrowserCookies")
            try:
                await page.call("Security.enable")
                await page.call("Security.setIgnoreCertificateErrors", {"ignore": True})
            except Exception:
                pass
            await page.call("Emulation.setUserAgentOverride", {
                "userAgent": IPHONE_5C_UA, "platform": "iPhone", "acceptLanguage": "zh-CN"})
            await page.call("Page.addScriptToEvaluateOnNewDocument", {
                "source": "Object.defineProperty(Navigator.prototype, 'maxTouchPoints', "
                          "{get: () => 5, configurable: true});"
            })
            for script in (NO_LATENCY_API_JS, NO_RTC_JS, NO_WS_JS, NO_EVENTSOURCE_JS):
                await page.call("Page.addScriptToEvaluateOnNewDocument", {"source": script})
            await page.call("Page.addScriptToEvaluateOnNewDocument", {
                "source": "(() => { try { localStorage.clear();"
                          " localStorage.setItem('deeplink.name', " + json.dumps(name) + ");"
                          " } catch (e) {} })();"
            })
            await page.call("Emulation.setDeviceMetricsOverride", {
                "width": 320, "height": 568, "deviceScaleFactor": 2, "mobile": True,
                "screenWidth": 320, "screenHeight": 568,
                "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
            })
            await page.call("Emulation.setTouchEmulationEnabled", {
                "enabled": True, "maxTouchPoints": 5})
            await goto(page, remote + "/?remote_test=" + str(time.time_ns()))
            await wait_pair_visible(page)
            local_flag = await page.eval("window.__DEEPLINK_LOCAL__")
            if local_flag is not False:
                raise AssertionError(f"LAN 访问不应被标记为本机: {local_flag!r}")
            await wait_until(
                lambda: page.eval("document.body.classList.contains('auth-required')"),
                6, "页面标记 auth-required")
            remote_status = await page.eval(
                "fetch('/api/state', {cache: 'no-store'}).then(r => r.status)")
            if remote_status != 401:
                raise AssertionError(f"未配对浏览器 fetch('/api/state') 应为 401，实际 {remote_status}")
            if await dev_of(session, base, name):
                raise AssertionError("未配对时设备不应出现在服务端列表")
            log("未配对页面：配对框可见、auth-required、设备未注册")

            await page.eval("document.getElementById('pair-code').focus(); true")
            await page.call("Input.insertText", {"text": code})
            got = await page.eval("document.getElementById('pair-code').value")
            if got != code:
                raise AssertionError(f"配对码输入失败: {got!r}")
            await page.eval("document.getElementById('pair-send').click(); true")
            await wait_until(
                lambda: page.eval(
                    "(() => { const t = document.getElementById('conn-text');"
                    " return t && t.textContent.indexOf('已连接') === 0; })()"),
                20, "远程旧浏览器完成配对")
            dev = await wait_until(lambda: dev_of(session, base, name), 10, "远程设备注册")
            if not (dev.get("legacy") is True and (dev.get("caps") or {}).get("rtc") is False):
                raise AssertionError(f"远程设备应为 legacy/无RTC: {dev}")
            feats = dev.get("features") or {}
            if feats.get("mic") or feats.get("speaker") or feats.get("cam"):
                raise AssertionError(f"legacy 设备不应启用音视频: {feats}")
            if await page.eval("localStorage.getItem('deeplink.code')") != code:
                raise AssertionError("配对码未写入本地缓存")
            if not await page.eval(
                    "(() => { const n = document.getElementById('legacy-note');"
                    " return !!n && !n.hidden; })()"):
                raise AssertionError("旧浏览器能力提示尚未显示")
            state = await page.eval(
                "fetch('/api/state', {cache: 'no-store'}).then(r => r.json())"
                ".then(d => ({ok: true, n: (d.devices || []).length}))")
            if not state or state.get("n", 0) < 1:
                raise AssertionError(f"配对后浏览器读取 /api/state 失败: {state}")
            log(f"远程配对成功：设备 {dev['id']} legacy={dev['legacy']} caps={dev.get('caps')}")
            exceptions = page_exceptions(page)
            if exceptions:
                raise AssertionError(f"页面 JS 异常: {exceptions[:3]}")
            log("PASS")
        finally:
            await close_page(page)
        async def gone():
            return not await dev_of(session, base, name)
        await wait_until(gone, 8, "远程测试设备已断开")
        log("页面关闭后远程设备已移除")
    return 0


def main():
    p = argparse.ArgumentParser(description="DeepLink 远程局域网首次配对 + 5c 轮询接入测试")
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--code", default=default_code())
    p.add_argument("--debug", type=int, default=9333)
    args = p.parse_args()
    try:
        return asyncio.run(run(args))
    except AssertionError as e:
        print("FAIL:", e, file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
