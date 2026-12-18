# -*- coding: utf-8 -*-
"""手机端电量显示与“电量来源（手机/电脑）”回归。

前置：全新测试服务（配对关闭）+ 无头 Edge CDP 9333。
用法：.venv\\Scripts\\python.exe tests\\web_battery_test.py --url http://127.0.0.1:8790 --debug 9333
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import (  # noqa: E402
    create_page, goto, wait_conn, click_switch, dev_of, wait_until,
)

PASS = []
FAIL = []

IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
    "Mobile/15E148 Safari/604.1"
)

FAKE_BATTERY_JS = r"""
(() => {
  try {
    Object.defineProperty(Navigator.prototype, 'getBattery', {
      configurable: true,
      value: async function () {
        return {level: 0.77, charging: true, addEventListener() {}, removeEventListener() {}};
      }
    });
  } catch (e) {}
})();
"""


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""), flush=True)


async def text_of(page, sel):
    return await page.eval("(document.querySelector(%s) || {}).textContent || ''" % json.dumps(sel))


async def settings_of(session, base):
    async with session.get(base + "/api/settings") as r:
        return (await r.json()).get("settings") or {}


async def main_async(args):
    base = args.url.rstrip("/")
    name = "Battery-Phone-Test"
    async with aiohttp.ClientSession() as session:
        st = await dev_of(session, base, name)
        if st:
            raise AssertionError("测试服务已有同名设备，请使用干净测试服务")

        # 确保监控面板包含电量项
        async with session.post(base + "/api/settings", json={
                "monitorFields": "cpu,battery", "monitorBatterySource": "phone"}) as r:
            await r.json()

        page = await create_page(session, args.debug, mac=False)
        await page.call("Page.addScriptToEvaluateOnNewDocument", {"source": FAKE_BATTERY_JS})
        await page.call("Emulation.setUserAgentOverride", {
            "userAgent": IPHONE_UA, "platform": "iPhone", "acceptLanguage": "zh-CN"})
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        await page.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})

        await goto(page, base + "/")
        await page.eval(
            "(localStorage.setItem('deeplink.role', 'slave'),"
            " localStorage.setItem('deeplink.name', " + json.dumps(name) + "),"
            " localStorage.removeItem('deeplink.features'),"
            " localStorage.removeItem('deeplink.code'), 'ok')")
        await goto(page, base + "/?role=slave")
        await wait_conn(page)
        dev = await wait_until(lambda: dev_of(session, base, name), 12, "设备接入")
        check("手机页接入测试服务", dev is not None, dev and dev.get("id"))
        check("页面按手机端渲染", await page.eval("!document.body.classList.contains('pc')"))

        # 设备把假电量通过遥测上报
        async def dev_battery():
            d = await dev_of(session, base, name)
            b = d and d.get("battery")
            return b if b and b.get("level") == 77 and b.get("charging") else None
        bat = await wait_until(dev_battery, 12, "服务端收到手机电量 77%")
        check("服务端收到手机电量", bat is not None, bat)

        # 打开监控面板
        r = await click_switch(page, "monitor")
        check("手机端监控开关可点", r.get("checked") is True, r)
        async def mon_batt():
            t = await text_of(page, "#mon-batt")
            note = await text_of(page, "#mon-batt-note")
            return (t, note) if t.strip() == "77% ⚡" and note.strip() == "手机" else None
        pair = await wait_until(mon_batt, 15, "监控面板显示手机电量 77% + 手机")
        check("监控面板显示手机电量", pair is not None, pair)

        # 电量来源下拉存在且可选
        opts = await page.eval(
            "Array.from(document.querySelectorAll('#mon-batt-source option')).map(o => [o.value, o.textContent])")
        vals = [o[0] for o in opts]
        check("电量来源可选手机/电脑", vals == ["phone", "pc"], opts)
        check("默认来源为手机", await page.eval(
            "(document.getElementById('mon-batt-source') || {}).value") == "phone")

        # 顶部电量面板也应显示手机电池（手机端视图）
        async def strip_batt():
            t = await text_of(page, "#batt-strip")
            return t if "77%" in t and "Battery-Phone-Test" in t else None
        strip = await wait_until(strip_batt, 12, "电量面板显示手机电池")
        check("顶部电量面板显示手机电池", strip is not None, (strip or "")[:120])

        # 切换到电脑电量（测试机为台式机 → 未检测到电池）
        await page.eval(
            "(() => { const el = document.getElementById('mon-batt-source');"
            " el.value = 'pc'; el.dispatchEvent(new Event('change', {bubbles: true})); })()")
        async def pc_batt():
            t = await text_of(page, "#mon-batt")
            note = await text_of(page, "#mon-batt-note")
            return (t, note) if t.strip() == "—" and note.strip() == "未检测到电池" else None
        pair2 = await wait_until(pc_batt, 12, "切到电脑电量显示未检测到电池")
        check("切到电脑电量显示未检测到电池", pair2 is not None, pair2)
        s = await settings_of(session, base)
        check("电量来源设置已保存", s.get("monitorBatterySource") == "pc", s.get("monitorBatterySource"))

        # 切回手机电量
        await page.eval(
            "(() => { const el = document.getElementById('mon-batt-source');"
            " el.value = 'phone'; el.dispatchEvent(new Event('change', {bubbles: true})); })()")
        pair3 = await wait_until(mon_batt, 12, "切回手机电量")
        check("切回手机电量恢复显示", pair3 is not None, pair3)
        s = await settings_of(session, base)
        check("手机来源设置已保存", s.get("monitorBatterySource") == "phone", s.get("monitorBatterySource"))

        exc = [c for c in page.console if c and c[0] == "exception"]
        check("页面无 JS 异常", not exc, exc[-3:])
        try:
            await page.call("Page.navigate", {"url": "about:blank"})
            await asyncio.sleep(0.3)
            await page.ws.close()
        except Exception:
            pass

    print("\n===== SUMMARY =====")
    print("total=%d passed=%d failed=%d" % (len(PASS) + len(FAIL), len(PASS), len(FAIL)))
    if FAIL:
        raise SystemExit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8790")
    ap.add_argument("--debug", type=int, default=9333)
    args = ap.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
