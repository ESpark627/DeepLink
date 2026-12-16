"""移动端“全黑模式”子开关回归（需要独立测试服务和无头 Edge CDP）。

前置：
  - 测试服务 http://127.0.0.1:8780，且已开启配对（pairing=true）
  - headless Edge 已开 CDP 9333

用法：
  .venv\\Scripts\\python.exe tests\\web_blackout_test.py --url http://127.0.0.1:8780 --debug 9333

覆盖：
  - 监控面板卡片下显示“全黑模式”子开关，初始黑屏层隐藏
  - 点开关进入纯黑全覆盖，点屏幕只唤醒黑屏、不改变监控/防睡眠开关
  - 不进入服务端 features 计数，页面重载后保持黑屏状态
  - PC 主控页隐藏子开关，即使本地保存黑屏偏好也不显示
  - 手机小屏无横向溢出、控制台无 JS 异常、i18n 数据完整
"""
import argparse
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import create_page, goto, log, wait_until  # noqa: E402

IPHONE_MODERN_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

PASS = []


def check(name, ok, detail=""):
    PASS.append(bool(ok))
    log(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))
    if not ok:
        raise AssertionError(name + ((": " + str(detail)) if detail else ""))


def page_exceptions(page):
    return [c for c in page.console if c and c[0] == "exception"]


async def close_page(page):
    try:
        await page.call("Page.navigate", {"url": "about:blank"})
        await asyncio.sleep(0.3)
        await page.ws.close()
    except Exception:
        pass


async def light_state(session, base):
    async with session.get(base + "/api/state?light=1") as r:
        check("轻量状态 API 正常", r.status == 200, r.status)
        return await r.json()


async def dev_of(session, base, name):
    st = await light_state(session, base)
    return next((d for d in st.get("devices", []) if d.get("name") == name), None)


async def configure_mobile(page, width=390, height=844):
    # macOS 版本 create_page 会先把 maxTouchPoints 设为 0；这里再覆盖成触屏值。
    await page.call("Emulation.setUserAgentOverride", {
        "userAgent": IPHONE_MODERN_UA, "platform": "iPhone", "acceptLanguage": "zh-CN"})
    await page.call("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(Navigator.prototype, 'maxTouchPoints', "
                  "{get: () => 5, configurable: true});"
    })
    await page.call("Emulation.setDeviceMetricsOverride", {
        "width": width, "height": height, "deviceScaleFactor": 2, "mobile": True,
        "screenWidth": width, "screenHeight": height,
        "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
    })
    await page.call("Emulation.setTouchEmulationEnabled", {
        "enabled": True, "maxTouchPoints": 5})


async def wait_connected(page, timeout=20):
    await wait_until(
        lambda: page.eval(
            "(() => { const t = document.getElementById('conn-text');"
            " return t && t.textContent === '已连接' ? t.textContent : ''; })()"),
        timeout, "移动页已连接")


async def make_mobile(session, args, base, name, code, width=390, height=844):
    page = await create_page(session, args.debug, mac=True)
    try:
        await configure_mobile(page, width, height)
        await goto(page, base + "/")
        await page.eval(r"""(() => {
          try {
            localStorage.clear();
            localStorage.setItem('deeplink.name', %s);
            localStorage.setItem('deeplink.code', %s);
            localStorage.setItem('deeplink.role', 'slave');
          } catch (e) {}
          return 'ok';
        })()""" % (json.dumps(name), json.dumps(str(code))))
        await goto(page, base + "/?role=slave&ts=" + str(time.time_ns()))
        await wait_connected(page)
        await wait_until(lambda: page.eval("!!document.getElementById('blackout-switch')"),
                         10, "全黑模式子开关出现")
        await wait_until(lambda: dev_of(session, base, name), 10, "测试设备注册")
        return page
    except Exception:
        await close_page(page)
        raise


async def click_id(page, elem_id, scroll=True):
    expr = r"""(() => {
      const el = document.getElementById(%s);
      if (!el) return null;
      %s
      el.scrollIntoView({block: 'center'});
      const r = el.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2,
              w: r.width, h: r.height, top: (document.elementFromPoint(
                r.left + r.width / 2, r.top + r.height / 2) || {}).id || null};
    })()""" % (json.dumps(elem_id), "" if scroll else "void 0;")
    pos = await page.eval(expr)
    if not isinstance(pos, dict):
        return pos
    x, y = pos["x"], pos["y"]
    await page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    await asyncio.sleep(0.3)
    return pos


async def tap_center(page):
    w = await page.eval("innerWidth")
    h = await page.eval("innerHeight")
    if not isinstance(w, (int, float)) or not isinstance(h, (int, float)):
        raise AssertionError("无法读取视口大小")
    x, y = w / 2, h / 2
    await page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    await asyncio.sleep(0.35)


SNAPSHOT_JS = r"""(() => {
  const b = document.getElementById('blackout');
  const sw = document.getElementById('blackout-switch');
  const mon = document.getElementById('monitor');
  const row = sw ? sw.closest('.sub-row') : null;
  const br = b ? b.getBoundingClientRect() : null;
  const bs = b ? getComputedStyle(b) : null;
  const rs = row ? getComputedStyle(row) : null;
  let features = null;
  try { features = JSON.parse(localStorage.getItem('deeplink.features') || 'null'); } catch (e) {}
  const point = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  return {
    vw: innerWidth, vh: innerHeight,
    shown: b ? !b.hidden : null,
    rect: br ? [br.left, br.top, br.width, br.height] : null,
    position: bs ? bs.position : null,
    bg: bs ? bs.backgroundColor : null,
    z: bs ? bs.zIndex : null,
    topId: point ? point.id : null,
    switchChecked: sw ? sw.checked : null,
    switchDisabled: sw ? sw.disabled : null,
    stored: localStorage.getItem('deeplink.blackout'),
    rowDisplay: rs ? rs.display : null,
    rowText: row ? (row.innerText || '').replace(/\s+/g, ' ').trim() : null,
    monitorHidden: mon ? mon.hidden : null,
    featureSum: (document.getElementById('feature-sum') || {}).textContent,
    features: features,
    wakelockChecked: (document.getElementById('feature-wakelock') || {}).checked,
    monitorChecked: (document.getElementById('feature-monitor') || {}).checked,
    bodyClass: document.body.className,
    clientWidth: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
    fullscreen: document.fullscreenElement === document.documentElement
      || document.webkitFullscreenElement === document.documentElement,
    fullscreenEnabled: document.fullscreenEnabled !== false
      || typeof document.documentElement.webkitRequestFullscreen === 'function'
  };
})()"""


async def snap(page):
    v = await page.eval(SNAPSHOT_JS)
    check("页面快照可读", isinstance(v, dict), v)
    return v


async def test_mobile(session, args, base, code, name):
    page = await make_mobile(session, args, base, name, code)
    try:
        s = await snap(page)
        check("移动端显示全黑模式子开关",
              s.get("rowDisplay") not in (None, "none")
              and "全黑模式" in (s.get("rowText") or ""), s)
        check("黑屏层初始隐藏且开关未选", s.get("shown") is False and s.get("switchChecked") is False, s)
        check("初始不在 PC 主控样式", "pc" not in (s.get("bodyClass") or "").split(), s.get("bodyClass"))
        check("初始功能计数为 0/5", s.get("featureSum") == "0/5 开启", s.get("featureSum"))
        check("i18n 数据包含新文案且数组等长",
              await page.eval(
                  "(() => { const d = window.DEEPLINK_I18N; if (!d || !d.data) return false;"
                  " const n = d.source.length; const ok = Object.keys(d.data).every(k => d.data[k].length === n);"
                  " return ok && d.source.indexOf('全黑模式') >= 0 && d.source.indexOf('点按屏幕唤醒') >= 0; })()"))

        # 打开防睡眠，再开全黑；检查黑屏层不进入 features 计数。
        await click_id(page, "feature-wakelock")
        await wait_until(
            lambda: page.eval("document.getElementById('feature-wakelock').checked"),
            4, "防睡眠开关可打开")
        await wait_until(lambda: dev_of(session, base, name), 8, "设备已注册")
        await wait_until(
            lambda: page.eval("(() => { try { const f = JSON.parse(localStorage.getItem('deeplink.features'));"
                              " return f && f.wakelock === true; } catch (e) { return false; } })()"),
            4, "localStorage 已保存防睡眠")
        s = await snap(page)
        check("防睡眠开启后计数为 1/5", s.get("featureSum") == "1/5 开启", s.get("featureSum"))

        clicked = await click_id(page, "blackout-switch")
        check("全黑开关可点击", isinstance(clicked, dict) and clicked.get("w", 0) > 0, clicked)
        await wait_until(lambda: page.eval("!document.getElementById('blackout').hidden"), 4, "黑屏层显示")
        await wait_until(
            lambda: page.eval(
                "document.fullscreenElement === document.documentElement"
                " || document.webkitFullscreenElement === document.documentElement"),
            4, "全黑进入浏览器全屏")
        s = await snap(page)
        check("黑屏层覆盖整个视口", s.get("rect") == [0, 0, s.get("vw"), s.get("vh")], s.get("rect"))
        check("黑屏层为纯黑 fixed 且位于最上层",
              s.get("position") == "fixed" and s.get("bg") == "rgb(0, 0, 0)"
              and s.get("z") == "3000" and s.get("topId") == "blackout", s)
        check("全黑开启后进入浏览器全屏",
              s.get("fullscreen") is True and s.get("fullscreenEnabled") is True, s)
        check("黑屏层为当前触摸目标且保存偏好",
              s.get("topId") == "blackout" and s.get("switchChecked") is True
              and s.get("stored") == "1", s)
        check("全黑不改变防睡眠和监控计数",
              s.get("featureSum") == "1/5 开启", {k: s.get(k) for k in ("features", "featureSum", "monitorChecked")})
        if args.shot:
            shot = await page.call("Page.captureScreenshot", {"format": "png"})
            Path(args.shot).write_bytes(base64.b64decode(shot["data"]))
            log("screenshot: " + args.shot)

        await tap_center(page)
        s = await wait_until(lambda: snap(page), 3, "点按后快照")
        await wait_until(lambda: page.eval("document.getElementById('blackout').hidden"), 3, "点按唤醒")
        await wait_until(
            lambda: page.eval("!document.fullscreenElement && !document.webkitFullscreenElement"),
            4, "唤醒退出全屏")
        s = await snap(page)
        check("点按唤醒后黑屏隐藏、开关取消",
              s.get("shown") is False and s.get("switchChecked") is False and s.get("stored") == "0", s)
        check("点按唤醒后退出浏览器全屏", s.get("fullscreen") is False, s)
        check("点按唤醒不关闭防睡眠、不打开监控",
              (s.get("features") or {}).get("wakelock") is True
              and s.get("wakelockChecked") is True and s.get("monitorChecked") is False, s)
        await click_id(page, "feature-wakelock")
        await wait_until(
            lambda: page.eval("document.getElementById('feature-wakelock').checked === false"),
            4, "防睡眠关闭")

        # 页面重载后仍保持黑屏；再点一下屏幕退出。
        await click_id(page, "blackout-switch")
        await wait_until(lambda: page.eval("!document.getElementById('blackout').hidden"), 4, "黑屏再次显示")
        await goto(page, base + "/?role=slave&ts=" + str(time.time_ns()))
        await wait_connected(page)
        await wait_until(lambda: page.eval("!!document.getElementById('blackout-switch')"), 8, "重载后子开关")
        s = await snap(page)
        check("重载后黑屏偏好保留", s.get("shown") is True and s.get("switchChecked") is True
              and s.get("stored") == "1", s)
        await tap_center(page)
        await wait_until(lambda: page.eval("document.getElementById('blackout').hidden"), 3, "重载后点按唤醒")
        await goto(page, base + "/?role=slave&ts=" + str(time.time_ns()))
        await wait_connected(page)
        await wait_until(lambda: page.eval("!!document.getElementById('blackout-switch')"), 8, "再次重载后子开关")
        s = await snap(page)
        check("唤醒后重载保持关闭", s.get("shown") is False and s.get("stored") == "0", s)

        # 语言切换后新开关仍需翻译。
        await page.eval("window.DeepLinkI18n && window.DeepLinkI18n.setPreference('en')")
        await wait_until(
            lambda: page.eval(
                "(() => { const t = (document.querySelector('#card-monitor .sub-row') || {}).innerText || '';"
                " return t.indexOf('Full black mode') >= 0 ? t : ''; })()"),
            4, "全黑模式英文翻译")
        check("英文下显示 Full black mode",
              "Full black mode" in
              str(await page.eval("(document.querySelector('#card-monitor .sub-row') || {}).innerText || ''")))
        await wait_until(
            lambda: page.eval(
                "document.getElementById('blackout').getAttribute('aria-label') === 'Tap screen to wake'"),
            4, "唤醒提示英文翻译")
        check("英文下唤醒提示已翻译",
              await page.eval("document.getElementById('blackout').getAttribute('aria-label') === 'Tap screen to wake'"))
        await page.eval("window.DeepLinkI18n && window.DeepLinkI18n.setPreference('zh-CN')")

        # 320x568 小屏无横向溢出。
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": 320, "height": 568, "deviceScaleFactor": 2, "mobile": True,
            "screenWidth": 320, "screenHeight": 568,
            "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
        })
        await asyncio.sleep(0.4)
        s = await snap(page)
        check("320px 小屏无横向溢出",
              s.get("clientWidth") == 320 and s.get("scrollWidth") <= s.get("clientWidth") + 1, s)
        check("320px 小屏子开关仍可见", s.get("rowDisplay") not in (None, "none"), s)
        check("移动页无 JS 异常", not page_exceptions(page), page_exceptions(page))
    finally:
        await close_page(page)


async def test_pc_page(session, args, base):
    page = await create_page(session, args.debug, mac=False)
    try:
        await goto(page, base + "/")
        await page.eval("localStorage.setItem('deeplink.blackout', '1'); 'ok'")
        await goto(page, base + "/?view=pc&ts=" + str(time.time_ns()))
        await wait_until(
            lambda: page.eval("document.body.classList.contains('pc')"), 10, "PC 主控页样式")
        s = await snap(page)
        check("PC 主控页隐藏全黑子开关",
              s.get("rowDisplay") == "none", s)
        check("PC 主控页不显示黑屏层", s.get("shown") is False, s)
        check("PC 主控页无 JS 异常", not page_exceptions(page), page_exceptions(page))
    finally:
        await close_page(page)


async def run(args):
    base = args.url.rstrip("/")
    async with aiohttp.ClientSession() as session:
        st = await light_state(session, base)
        server = st.get("server") or {}
        check("测试服务已开启配对", bool(server.get("pairing")), server)
        code = str(server.get("pairCode") or "")
        check("测试服务有配对码", bool(code), code)
        check("测试服务尚无设备", not st.get("devices"), st.get("devices"))
        name = "Blackout-" + str(int(time.time() * 1000))[-6:]
        await test_mobile(session, args, base, code, name)
        await test_pc_page(session, args, base)
    return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--debug", type=int, default=9333)
    p.add_argument("--shot", default="")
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
