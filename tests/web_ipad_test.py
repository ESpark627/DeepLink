"""iPad 身份/角色/电量提示的浏览器端回归测试。

前提：已用 pwsh 启动带远程调试端口的 headless Edge（9333），并已启动测试服务（8780）::

    msedge.exe --headless=new --remote-debugging-port=9333 --user-data-dir=... about:blank
    .venv\\Scripts\\python.exe tests\\web_ipad_test.py --url http://127.0.0.1:8780 --code 7439 --debug 9333

用 CDP 把 User-Agent 改成 iPadOS 桌面模式（Macintosh UA），并设置 5 个触点和
navigator.maxTouchPoints=5；再带上 ?view=pc&role=master 与 localStorage role=master，
验证：
1. 浏览器仍把本机识别为 iPadOS（服务端 device.os == ipados，名称默认 iPad-*）；
2. 始终是“被控端”，不会进入主控页/显示“控制对象”，URL 中的 view/role 被清掉；
3. 模拟 iPadOS 不提供 navigator.getBattery() 时，界面显示“电量不可读”并说明原因；
4. 页面没有 JS 异常。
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
IPAD_DESKTOP_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15")
NO_TOUCH_POINTS = r"""
(() => {
  try {
    Object.defineProperty(Navigator.prototype, 'maxTouchPoints', {
      configurable: true, get: function () { return 5; }
    });
  } catch (e) { /* 交给 Emulation 设置 */ }
})();
"""


def default_code():
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return cfg.get("pair_code")
    except Exception:
        return None


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


async def wait_until(fn, timeout, label, interval=0.25):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            value = await fn()
            if value:
                return value
        except Exception as e:
            last = e
        await asyncio.sleep(interval)
    raise AssertionError(f"等待超时: {label}; 最后异常: {last!r}")


async def create_page(session, debug_port):
    async with session.get(f"http://127.0.0.1:{debug_port}/json/version") as r:
        version = await r.json()
    browser = await session.ws_connect(version["webSocketDebuggerUrl"], max_msg_size=0)
    try:
        await browser.send_json({"id": 1, "method": "Target.createTarget",
                                 "params": {"url": "about:blank"}})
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
    ws = await session.ws_connect(ws_url, max_msg_size=0)
    page = CdpPage("ipad", ws)
    await page.call("Page.enable")
    await page.call("Runtime.enable")
    await page.call("Log.enable")
    await page.call("Emulation.setUserAgentOverride", {
        "userAgent": IPAD_DESKTOP_UA, "platform": "MacIntel", "acceptLanguage": "zh-CN"})
    await page.call("Emulation.setTouchEmulationEnabled", {
        "enabled": True, "maxTouchPoints": 5})
    await page.call("Emulation.setDeviceMetricsOverride", {
        "width": 820, "height": 1180, "deviceScaleFactor": 2, "mobile": True})
    await page.call("Page.addScriptToEvaluateOnNewDocument", {"source": NO_TOUCH_POINTS})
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
                    and ready == "complete" and isinstance(href, str)
                    and href.startswith("http")):
                await asyncio.sleep(0.5)
                return href
        except Exception:
            pass
        await asyncio.sleep(0.15)
    raise AssertionError(f"页面加载超时: {url}")


async def get_state(session, base_url):
    async with session.get(base_url + "/api/state") as r:
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}")
        return await r.json()


def device_list_text(page):
    return page.eval("(document.getElementById('dev-list') || {}).innerText || ''")


async def run(args):
    base = args.url.rstrip("/")
    async with aiohttp.ClientSession() as session:
        st = await get_state(session, base)
        if st.get("devices"):
            raise AssertionError("测试服务已有设备接入，请先重启干净的测试服务")
        page = await create_page(session, args.debug)
        try:
            await goto(page, base + "/")
            touch = await page.eval("navigator.maxTouchPoints")
            ua = await page.eval("navigator.userAgent")
            log(f"模拟环境: UA={str(ua)[:72]}… maxTouchPoints={touch}")
            if not isinstance(touch, (int, float)) or touch < 2:
                raise AssertionError(f"CDP 触点模拟未生效: navigator.maxTouchPoints={touch!r}")
            if "Macintosh" not in str(ua):
                raise AssertionError(f"UA 覆盖未生效: {ua!r}")

            # 历史缓存故意写成主控端，URL 也带 view=pc&role=master
            await page.eval(
                "(localStorage.setItem('deeplink.code', " + json.dumps(str(args.code)) + "),"
                " localStorage.setItem('deeplink.role', 'master'),"
                " localStorage.setItem('deeplink.name', '手机-533D'), 'ok')")
            await goto(page, base + "/?view=pc&role=master")

            async def ipad_ui_ready():
                chip = await page.eval(
                    "(document.getElementById('role-chip') || {}).textContent.trim()")
                href = await page.eval("location.href")
                return chip == "被控端" and "view=" not in href and "role=" not in href

            await wait_until(ipad_ui_ready, 8, "iPadOS 角色强制为被控端")
            chip = await page.eval(
                "(document.getElementById('role-chip') || {}).textContent.trim()")
            href = await page.eval("location.href")
            role_field_display = await page.eval(
                "(document.getElementById('role-field') && getComputedStyle("
                "document.getElementById('role-field')).display) || 'missing'")
            role_sel = await page.eval(
                "(document.getElementById('role-sel') || {}).value")
            saved_role = await page.eval("localStorage.getItem('deeplink.role')")
            os_guess = await page.eval(
                "(() => { const u = navigator.userAgent;"
                " if (/ipad/i.test(u)) return 'ipad-ua';"
                " return (/macintosh/i.test(u) && navigator.maxTouchPoints > 1) ? 'ipados-mac-ua' : 'other'; })()")
            log(f"角色 chip={chip} url={href} role-sel={role_sel} 存入={saved_role} "
                f"role-field={role_field_display} 判定={os_guess}")
            assert chip == "被控端", chip
            assert "view=" not in href and "role=" not in href, href
            assert role_sel == "slave", role_sel
            assert saved_role == "slave", saved_role
            assert role_field_display == "none", role_field_display
            assert os_guess == "ipados-mac-ua", os_guess

            async def ipad_online():
                s = await get_state(session, base)
                dev = next((d for d in s.get("devices", [])
                            if d.get("os") == "ipados" and str(d.get("name", "")).startswith("iPad-")), None)
                return dev

            dev = await wait_until(ipad_online, 12, "服务端收到 iPadOS 设备")
            log(f"服务端设备: name={dev.get('name')} os={dev.get('os')} "
                f"master={dev.get('master')} facing={dev.get('camFacing')}")
            if dev.get("name") != "iPad-533D":
                raise AssertionError(f"旧自动名未迁移为 iPad-533D: {dev.get('name')!r}")

            async def device_card_ready():
                text = await device_list_text(page)
                return text if ("iPadOS" in text and "电脑控制中" in text) else None

            dev_text = await wait_until(device_card_ready, 8, "设备卡显示 iPadOS / 电脑控制中")
            log("设备卡: " + " ".join(dev_text.split())[:180])
            assert "主控" not in dev_text, dev_text
            assert "本机" in dev_text, dev_text

            async def no_battery_api():
                await page.eval(
                    "Object.defineProperty(navigator, 'getBattery',"
                    " { value: undefined, configurable: true })")
                return await page.eval("navigator.getBattery === undefined")

            await wait_until(no_battery_api, 4, "屏蔽 navigator.getBattery")

            async def battery_note_seen():
                s = await get_state(session, base)
                d = next((x for x in s.get("devices", []) if x.get("id") == dev["id"]), {})
                return d if d.get("batteryNote") == "iPadOS 不向网页提供电量" else None

            dev2 = await wait_until(battery_note_seen, 12, "服务端收到 iPadOS 电量不可读说明")
            log(f"服务端遥测: battery={dev2.get('battery')} batteryNote={dev2.get('batteryNote')}")

            async def battery_card_seen():
                text = await device_list_text(page)
                return text if "电量不可读" in text else None

            batt_text = await wait_until(battery_card_seen, 8, "设备卡显示电量不可读")
            log("电量文案: " + " ".join(batt_text.split())[:180])

            exceptions = [c for c in page.console if c[0] == "exception"]
            if exceptions:
                raise AssertionError(f"页面 JS 异常: {exceptions[:3]}")
            log("PASS")
        finally:
            try:
                # 离开页面，关掉页面自己的 WebSocket，避免测试设备继续挂在服务端
                await page.call("Page.navigate", {"url": "about:blank"})
                await asyncio.sleep(0.4)
            except Exception:
                pass
            try:
                await page.ws.close()
            except Exception:
                pass
    return 0


def main():
    p = argparse.ArgumentParser(description="DeepLink iPad 识别/角色/电量浏览器回归测试")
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
