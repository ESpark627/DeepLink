"""PC 控制台启动即加载电脑状态回归（需要全新测试服务和无头 Edge CDP）。

前置：
  - 测试服务 http://127.0.0.1:8780，尚未加载过完整状态（全新启动，无媒体/状态租约）
  - headless Edge 已开 CDP 9333

用法：
  .venv\\Scripts\\python.exe tests\\web_pc_status_test.py --url http://127.0.0.1:8780 --debug 9333

覆盖：
  - PC 控制台首次打开、未展开“高级设置”时即请求 /api/state?full=1
  - 不点击高级设置也能显示 CPU/GPU 状态与时间戳
  - 高级设置保持收起，控制台无 JS 异常
"""
import argparse
import asyncio
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import create_page, goto, log, wait_until  # noqa: E402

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
      const calls = performance.getEntriesByType('resource')
        .map((e) => e.name)
        .filter((u) => u.indexOf('/api/state') >= 0);
      const adv = document.getElementById('adv-btn');
      const advPanel = document.getElementById('adv-panel');
      return {
        calls: calls,
        fullCalls: calls.filter((u) => u.indexOf('/api/state?full=1') >= 0).length,
        advExpanded: adv ? adv.getAttribute('aria-expanded') : null,
        advOpen: advPanel ? advPanel.classList.contains('open') : null,
        ts: (document.getElementById('status-ts') || {}).textContent,
        cpu: (document.getElementById('cpu-name') || {}).textContent,
        gpu: (document.getElementById('gpu-name') || {}).textContent,
        bodyClass: document.body.className
      };
    })()""")


async def run(args):
    base = args.url.rstrip("/")
    async with aiohttp.ClientSession() as session:
        async with session.get(base + "/api/state?light=1") as r:
            check("测试服务可访问", r.status == 200, r.status)
            st = await r.json()
        check("测试服务尚未加载状态（需全新启动）",
              st.get("status") is None and st.get("audio") is None,
              {"status": st.get("status"), "audio": st.get("audio")})

        page = await create_page(session, args.debug, mac=False)
        try:
            await goto(page, base + "/?view=pc&ts=" + str(time.time_ns()))
            await wait_until(
                lambda: page.eval("document.body.classList.contains('pc')"),
                10, "PC 控制台页面")
            await wait_until(
                lambda: page.eval(
                    "performance.getEntriesByType('resource')"
                    ".some((e) => e.name.indexOf('/api/state?full=1') >= 0)"),
                8, "PC 控制台启动即请求完整状态")
            await wait_until(
                lambda: page.eval(
                    "(() => { const ts = document.getElementById('status-ts');"
                    " const cpu = document.getElementById('cpu-name');"
                    " return !!ts && !!cpu && ts.textContent !== '—'"
                    " && cpu.textContent !== '—'; })()"),
                20, "无需展开高级设置的状态信息显示")
            s = await snap(page)
            check("启动阶段已请求 full=1", s.get("fullCalls", 0) >= 1, s)
            check("未展开高级设置", s.get("advExpanded") == "false"
                  and s.get("advOpen") is False, s)
            check("CPU 状态已显示", s.get("cpu") not in (None, "", "—"), s.get("cpu"))
            check("GPU 状态已显示", s.get("gpu") not in (None, "", "—"), s.get("gpu"))
            check("状态时间戳已显示", s.get("ts") not in (None, "", "—"), s.get("ts"))
            check("PC 页面无 JS 异常", not page_exceptions(page), page_exceptions(page))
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
