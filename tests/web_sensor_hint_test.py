"""虚拟机/硬件传感器不可用提示的浏览器回归测试。

前置：
  - 测试服务 http://127.0.0.1:8780 使用 ``DEEPLINK_DISABLE_LHM=1`` 启动
    （模拟虚拟机没有可读硬件传感器的环境；不要使用已安装的正式服务）
  - headless Edge 已开 CDP 9333

用法：
  .venv\\Scripts\\python.exe tests\\web_sensor_hint_test.py --url http://127.0.0.1:8780 --debug 9333

覆盖：
  - 服务端返回 ``hardwareSensors=false`` 时，PC 控制台显示传感器不可用提示
  - 提示在状态数据到达后延迟显示，不需要展开「高级设置」
  - 英文界面下提示文案同步翻译
  - 控制台无 JS 异常
"""
import argparse
import asyncio
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import create_page, goto, log, wait_until  # noqa: E402

SOURCE_TEXT = "当前为虚拟机或硬件传感器不可用"
EN_TEXT = "A virtual machine or hardware sensors are unavailable"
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


async def snap(page):
    return await page.eval(r"""(() => {
      const el = document.getElementById('sensor-hint');
      const cs = el ? getComputedStyle(el) : null;
      const adv = document.getElementById('adv-btn');
      const advPanel = document.getElementById('adv-panel');
      return {
        exists: !!el,
        hiddenClass: el ? el.classList.contains('hidden') : null,
        display: cs ? cs.display : null,
        text: el ? (el.innerText || el.textContent || '').trim() : '',
        advExpanded: adv ? adv.getAttribute('aria-expanded') : null,
        advOpen: advPanel ? advPanel.classList.contains('open') : null,
        bodyClass: document.body.className
      };
    })()""")


async def run(args):
    base = args.url.rstrip("/")
    async with aiohttp.ClientSession() as session:
        page = await create_page(session, args.debug, mac=False)
        try:
            await goto(page, base + "/?view=pc&ts=" + str(time.time_ns()))
            await wait_until(
                lambda: page.eval("document.body.classList.contains('pc')"),
                10, "PC 控制台页面")
            await wait_until(
                lambda: page.eval(
                    "(() => { const el = document.getElementById('sensor-hint');"
                    " return !!el && !!window.DeepLinkI18n; })()"),
                8, "传感器提示元素和 i18n 已初始化")

            await page.eval("window.DeepLinkI18n.setPreference('zh-CN'); 'ok'")
            await wait_until(
                lambda: page.eval(
                    "(() => { const el = document.getElementById('sensor-hint');"
                    " return !!el && (el.textContent || '').indexOf('" + SOURCE_TEXT + "') >= 0; })()"),
                8, "提示使用中文文案")
            await wait_until(
                lambda: page.eval(
                    "(() => { const el = document.getElementById('sensor-hint');"
                    " return !!el && !el.classList.contains('hidden'); })()"),
                15, "状态数据到达后显示不可用提示")
            s = await snap(page)
            check("提示元素存在且可见",
                  s.get("exists") is True and s.get("hiddenClass") is False
                  and s.get("display") not in (None, "none"), s)
            check("提示文案正确", SOURCE_TEXT in (s.get("text") or ""), s.get("text"))
            check("未展开高级设置", s.get("advExpanded") == "false"
                  and s.get("advOpen") is False, s)

            async with session.get(base + "/api/state?full=1") as r:
                check("状态接口可访问", r.status == 200, r.status)
                payload = await r.json()
            status = payload.get("status") or {}
            check("服务端标记 hardwareSensors=false",
                  status.get("hardwareSensors") is False, status.get("hardwareSensors"))

            await page.eval("window.DeepLinkI18n.setPreference('en'); 'ok'")
            await wait_until(
                lambda: page.eval(
                    "(() => { const el = document.getElementById('sensor-hint');"
                    " return !!el && (el.textContent || '').indexOf('" + EN_TEXT + "') >= 0; })()"),
                8, "英文界面提示翻译")
            s = await snap(page)
            check("提示已翻译成英文", EN_TEXT in (s.get("text") or ""), s.get("text"))
            check("PC 页面无 JS 异常", not page_exceptions(page), page_exceptions(page))
            await page.eval("window.DeepLinkI18n.setPreference('zh-CN'); 'ok'")
        finally:
            await close_page(page)
    return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8780")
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
