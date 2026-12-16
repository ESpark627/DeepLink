"""探查 macOS 被控页功能开关：真实鼠标点击 vs 事件绑定、PC 远程开关。
用法:
  .venv\\Scripts\\python.exe tests\\web_mac_probe.py --url http://127.0.0.1:8780 --code 7439 --debug 9333
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp_repro import CdpPage  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MAC_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
          "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15")


def default_code():
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return str(cfg.get("pair_code") or "")
    except Exception:
        return "7439"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


async def wait_until(fn, timeout, label, interval=0.25):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            v = await fn()
            if v:
                return v
        except Exception as e:
            last = e
        await asyncio.sleep(interval)
    raise AssertionError(f"等待超时: {label}; 最后异常: {last!r}")


async def create_page(session, debug_port, mac=True):
    async with session.get(f"http://127.0.0.1:{debug_port}/json/version") as r:
        version = await r.json()
    browser = await session.ws_connect(version["webSocketDebuggerUrl"], max_msg_size=0)
    try:
        await browser.send_json({"id": 1, "method": "Target.createTarget", "params": {"url": "about:blank"}})
        tid = None
        end = time.monotonic() + 10
        while time.monotonic() < end:
            msg = await browser.receive(timeout=end - time.monotonic())
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            if data.get("id") == 1:
                tid = (data.get("result") or {}).get("targetId")
                break
        if not tid:
            raise AssertionError("创建 Edge 标签页失败")
    finally:
        await browser.close()
    ws_url = None
    end = time.monotonic() + 10
    while time.monotonic() < end:
        async with session.get(f"http://127.0.0.1:{debug_port}/json/list") as r:
            targets = await r.json()
        target = next((t for t in targets if t.get("id") == tid), None)
        if target and target.get("webSocketDebuggerUrl"):
            ws_url = target["webSocketDebuggerUrl"]
            break
        await asyncio.sleep(0.1)
    if not ws_url:
        raise AssertionError("找不到新标签页的 CDP WebSocket")
    page = CdpPage("mac", await session.ws_connect(ws_url, max_msg_size=0))
    await page.call("Page.enable")
    await page.call("Runtime.enable")
    await page.call("Log.enable")
    if mac:
        # 无头 Edge 在带触屏的 Windows 主机上仍会报告 maxTouchPoints=10，
        # 这会让 app.js 把页面误判成 iPadOS。真实 Mac 的触控点数是 0。
        await page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": "Object.defineProperty(Navigator.prototype, 'maxTouchPoints', "
                      "{get: () => 0, configurable: true});"
        })
        await page.call("Emulation.setUserAgentOverride", {
            "userAgent": MAC_UA, "platform": "MacIntel", "acceptLanguage": "zh-CN"})
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 2, "mobile": False})
        await page.call("Emulation.setTouchEmulationEnabled", {"enabled": False})
    return page


async def goto(page, url, timeout=20):
    old = await page.eval("performance.timeOrigin")
    await page.call("Page.navigate", {"url": url})
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            t = await page.eval("performance.timeOrigin")
            ready = await page.eval("document.readyState")
            href = await page.eval("location.href")
            if (isinstance(t, (int, float)) and t != old
                    and ready == "complete" and isinstance(href, str) and href.startswith("http")):
                await asyncio.sleep(0.5)
                return href
        except Exception:
            pass
        await asyncio.sleep(0.15)
    raise AssertionError(f"页面加载超时: {url}")


async def get_state(session, base_url):
    async with session.get(base_url + "/api/state") as r:
        return await r.json()


async def dev_of(session, base_url, name):
    st = await get_state(session, base_url)
    return next((d for d in st.get("devices", []) if d.get("name") == name), None)


async def wait_conn(page, timeout=20):
    return await wait_until(
        lambda: page.eval("(document.getElementById('conn-text')||{}).textContent"),
        20, "页面已连接")


async def switch_info(page, key):
    expr = r"""
(() => {
  const el = document.getElementById('feature-' + %s);
  if (!el) return {missing: true};
  el.scrollIntoView({block: 'center'});
  const card = document.getElementById('card-' + %s);
  const sw = el.parentElement;
  const r = el.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  const cs = getComputedStyle(el);
  const ccs = card ? getComputedStyle(card) : null;
  return {
    key: %s, checked: el.checked, disabled: el.disabled,
    pointerEvents: cs.pointerEvents, display: cs.display, visibility: cs.visibility,
    rect: [r.left, r.top, r.width, r.height],
    topTag: top ? top.tagName : null, topId: top ? top.id : null,
    topType: top ? (top.type || null) : null, topClass: top ? String(top.className) : null,
    cardClass: card ? card.className : null,
    cardOpacity: ccs ? ccs.opacity : null, cardPointer: ccs ? ccs.pointerEvents : null,
    swTag: sw ? sw.tagName : null, swClass: sw ? String(sw.className) : null
  };
})()
""" % (json.dumps(key), json.dumps(key), json.dumps(key))
    return await page.eval(expr)


async def click_switch(page, key):
    info = await switch_info(page, key)
    if info.get("missing") or info.get("topType") != "checkbox":
        return info
    r = info.get("rect") or [0, 0, 0, 0]
    x = r[0] + r[2] / 2
    y = r[1] + r[3] / 2
    await page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    await page.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    await page.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    await asyncio.sleep(0.3)
    return await switch_info(page, key)


async def click_pc_dev_switch(page, dev_id, key):
    sel = f'#dev-list input[type="checkbox"][data-dev="{dev_id}"][data-feature="{key}"]'
    expr = r"""
(() => {
  const el = document.querySelector(%s);
  if (!el) return {missing: true};
  el.scrollIntoView({block: 'center'});
  const r = el.getBoundingClientRect();
  return {checked: el.checked, disabled: el.disabled, rect: [r.left, r.top, r.width, r.height]};
})()
""" % json.dumps(sel)
    info = await page.eval(expr)
    if info.get("missing"):
        return info
    r = info.get("rect") or [0, 0, 0, 0]
    x = r[0] + r[2] / 2
    y = r[1] + r[3] / 2
    await page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    await page.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    await page.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    await asyncio.sleep(0.8)
    return info


async def run(args):
    base = args.url.rstrip("/")
    name = "Mac-Test"
    async with aiohttp.ClientSession() as session:
        st = await get_state(session, base)
        if st.get("devices"):
            raise AssertionError("测试服务已有设备接入，请先重启干净的测试服务")
        mac = await create_page(session, args.debug, mac=True)
        pc = None
        try:
            await goto(mac, base + "/")
            await mac.eval(
                "(localStorage.setItem('deeplink.code', " + json.dumps(str(args.code)) + "),"
                " localStorage.setItem('deeplink.role', 'slave'),"
                " localStorage.setItem('deeplink.name', " + json.dumps(name) + "),"
                " localStorage.removeItem('deeplink.features'), 'ok')")
            await goto(mac, base + "/?role=slave")
            await wait_conn(mac)
            log("mac env: ua=" + str(await mac.eval("navigator.userAgent"))[:90]
                + " touch=" + str(await mac.eval("navigator.maxTouchPoints"))
                + " body=" + str(await mac.eval("document.body.className"))
                + " chip=" + str(await mac.eval("(document.getElementById('role-chip')||{}).textContent")))
            dev = await wait_until(lambda: dev_of(session, base, name), 12, "设备接入")
            log("device: " + json.dumps({k: dev.get(k) for k in ("id", "name", "os", "features", "master")}, ensure_ascii=False))
            for key in ("speaker", "mic", "cam", "monitor", "wakelock"):
                log(f"switch-{key}: " + json.dumps(await switch_info(mac, key), ensure_ascii=False))
            # 真实鼠标点击 speaker（不需要采集权限），核对服务端 features
            before = (await dev_of(session, base, name)).get("features")
            r = await click_switch(mac, "speaker")
            log("click speaker: " + json.dumps(r, ensure_ascii=False) + " before=" + json.dumps(before))
            try:
                await wait_until(
                    lambda: (dev_of(session, base, name)), 2, "等待设备状态变更",
                    interval=0.2)
                await asyncio.sleep(2)
            except Exception:
                pass
            after = (await dev_of(session, base, name)).get("features")
            log("after speaker: " + json.dumps(after) + " checked=" + str(await mac.eval("document.getElementById('feature-speaker').checked")))
            # mic 用假媒体设备
            r = await click_switch(mac, "mic")
            log("click mic: " + json.dumps(r, ensure_ascii=False))
            await asyncio.sleep(2)
            after = (await dev_of(session, base, name)).get("features")
            log("after mic: " + json.dumps(after) + " checked=" + str(await mac.eval("document.getElementById('feature-mic').checked")))
            log("mac console: " + json.dumps(mac.console[-8:], ensure_ascii=False))

            # PC 页面（主控页）操作同一台 Mac
            pc = await create_page(session, args.debug, mac=False)
            await goto(pc, base + "/?view=pc")
            await wait_conn(pc)
            await asyncio.sleep(2)
            log("pc target: " + str(await pc.eval("(document.getElementById('pc-target-label')||{}).textContent")))
            log("pc cards: " + str(await pc.eval("Array.from(document.querySelectorAll('[id^=card-]')).map(e=>e.id+':'+e.className).join(' | ')")))
            for key in ("speaker", "mic", "cam"):
                log(f"pc card {key}: " + json.dumps(await switch_info(pc, key), ensure_ascii=False))
            before = (await dev_of(session, base, name)).get("features")
            r = await click_switch(pc, "speaker")
            log("pc click speaker: " + json.dumps(r, ensure_ascii=False) + " before=" + json.dumps(before))
            await asyncio.sleep(1.5)
            after = (await dev_of(session, base, name)).get("features")
            log("pc after speaker: " + json.dumps(after))
            did = dev["id"]
            r = await click_pc_dev_switch(pc, did, "speaker")
            log("pc dev-card speaker: " + json.dumps(r, ensure_ascii=False))
            await asyncio.sleep(1.5)
            log("pc device list: " + " ".join(str(await pc.eval("(document.getElementById('dev-list')||{}).innerText||''")).split())[:220])
            log("pc console: " + json.dumps(pc.console[-8:], ensure_ascii=False))
        finally:
            for pg in (mac, pc):
                if pg is not None:
                    try:
                        await pg.call("Page.navigate", {"url": "about:blank"})
                        await asyncio.sleep(0.3)
                        await pg.ws.close()
                    except Exception:
                        pass
    return 0


def main():
    p = argparse.ArgumentParser()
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
