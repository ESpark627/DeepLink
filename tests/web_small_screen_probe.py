"""小屏配对码布局探测（iPhone 5c 320x568 / 4s 320x480）。
用法:
  .venv\\Scripts\\python.exe tests\\web_small_screen_probe.py --url http://127.0.0.1:8780 --debug 9333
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
from cdp_repro import CdpPage  # noqa: E402
from web_mac_probe import create_page, goto, wait_until  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
IPHONE_5C_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 10_3_3 like Mac OS X) "
    "AppleWebKit/603.3.8 (KHTML, like Gecko) Version/10.0 Mobile/14G60 Safari/602.1"
)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


async def eval_layout(page):
    return await page.eval(r"""
(() => {
  const info = (id) => {
    const e = document.getElementById(id);
    if (!e) return null;
    const r = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    return {
      rect: [r.left, r.top, r.width, r.height].map(v => Math.round(v * 10) / 10),
      display: cs.display, visibility: cs.visibility, opacity: cs.opacity,
      overflow: cs.overflow, hiddenClass: e.classList.contains('hidden'),
      fontSize: cs.fontSize, flexWrap: cs.flexWrap, position: cs.position,
      text: (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60)
    };
  };
  const hit = (id) => {
    const e = document.getElementById(id);
    if (!e) return null;
    const r = e.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return {outside: true};
    const top = document.elementFromPoint(x, y);
    return {
      topTag: top ? top.tagName : null, topId: top ? top.id : null,
      topType: top ? (top.type || null) : null
    };
  };
  const overflowing = Array.from(document.querySelectorAll('body *')).filter(e => {
    const r = e.getBoundingClientRect();
    return r.width > 0 && (r.right > innerWidth + 0.5 || r.left < -0.5);
  }).slice(0, 12).map(e => ({
    tag: e.tagName, id: e.id, cls: String(e.className || '').slice(0, 70),
    left: Math.round(e.getBoundingClientRect().left),
    right: Math.round(e.getBoundingClientRect().right)
  }));
  return {
    innerWidth, innerHeight, dpr: devicePixelRatio,
    scrollWidth: document.documentElement.scrollWidth,
    scrollHeight: document.documentElement.scrollHeight,
    bodyClass: document.body.className,
    topbar: info('topbar'), conn: info('conn-seg'), role: info('role-chip'),
    name: info('device-name'), pair: info('pair-box'), code: info('pair-code'),
    send: info('pair-send'), main: info('main'),
    pairCodeHit: hit('pair-code'), pairSendHit: hit('pair-send'),
    overflowing
  };
})()
""")


async def clear_origin(page, base):
    await goto(page, base + "/")
    await page.eval("localStorage.clear(); 'cleared'")


async def run_viewport(session, args, label, width, height):
    page = await create_page(session, args.debug, mac=True)
    try:
        # create_page 默认按 Mac 1440×900 配置；改为 iPhone 5c/4s 竖屏与 Safari 10 UA
        await page.call("Emulation.setUserAgentOverride", {
            "userAgent": IPHONE_5C_UA, "platform": "iPhone", "acceptLanguage": "zh-CN"})
        await page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": "Object.defineProperty(Navigator.prototype, 'maxTouchPoints', "
                      "{get: () => 5, configurable: true});"
        })
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 2, "mobile": True,
            "screenWidth": width, "screenHeight": height,
            "screenOrientation": {"angle": 0, "type": "portraitPrimary"}
        })
        await page.call("Emulation.setTouchEmulationEnabled", {
            "enabled": True, "maxTouchPoints": 5})
        await goto(page, args.url.rstrip("/") + "/?ts=" + str(time.time_ns()))
        try:
            await wait_until(
                lambda: page.eval("!document.getElementById('pair-box').classList.contains('hidden')"),
                8, "配对码输入框显示")
            shown = True
        except Exception as e:
            shown = False
            log(f"{label}: pair box did not become visible: {e}")
        await asyncio.sleep(0.5)
        layout = await eval_layout(page)
        log(f"{label} shown={shown} layout=" + json.dumps(layout, ensure_ascii=False))
        ua = await page.eval("navigator.userAgent")
        touch = await page.eval("navigator.maxTouchPoints")
        body = await page.eval("document.body.className")
        log(f"{label} ua={ua} touch={touch} body={body}")

        shot = await page.call("Page.captureScreenshot", {
            "format": "png", "fromSurface": True, "captureBeyondViewport": False})
        data = base64.b64decode(shot["data"])
        out = Path(args.out) / f"small-{label}.png"
        out.write_bytes(data)
        log(f"{label} screenshot={out} bytes={len(data)}")
        log(f"{label} console=" + json.dumps(page.console[-10:], ensure_ascii=False))
        return layout
    finally:
        try:
            await page.call("Page.navigate", {"url": "about:blank"})
            await asyncio.sleep(0.2)
            await page.ws.close()
        except Exception:
            pass


async def main(args):
    base = args.url.rstrip("/")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    async with aiohttp.ClientSession() as session:
        for label, w, h in (("5c", 320, 568), ("4s", 320, 480)):
            await run_viewport(session, args, label, w, h)
    return 0


def main_sync():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8780")
    parser.add_argument("--debug", type=int, default=9333)
    parser.add_argument("--out", default=str(ROOT / "logs" / "small-screen-probe"))
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args)))


if __name__ == "__main__":
    main_sync()
