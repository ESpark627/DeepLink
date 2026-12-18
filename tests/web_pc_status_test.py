"""PC 控制台启动与状态轮询回归（需要全新测试服务和无头 Edge CDP）。

前置：
  - 测试服务 http://127.0.0.1:8780，尚未加载过完整状态（全新启动，无媒体/状态租约）
  - headless Edge 已开 CDP 9333

用法：
  .venv\\Scripts\\python.exe tests\\web_pc_status_test.py --url http://127.0.0.1:8780 --debug 9333

覆盖：
  - 启动阶段一次性请求 /api/state?full=1（仅首屏拿音频设备列表与完整配置），之后不再周期 full
  - 常规轮询只用轻量 /api/state?light=1；电脑状态走专用 /api/status?live=1（续租约）
  - 不展开“高级设置”也能显示 CPU/GPU 状态与时间戳
  - 2.5 秒观察窗内 full 不增长、状态/轻量轮询持续且时间戳刷新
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
      const res = performance.getEntriesByType('resource').map((e) => e.name);
      const cnt = (k) => res.filter((u) => u.indexOf(k) >= 0).length;
      const adv = document.getElementById('adv-btn');
      const advPanel = document.getElementById('adv-panel');
      const stateEl = document.getElementById('status-state');
      return {
        fullCalls: cnt('/api/state?full=1'),
        lightCalls: cnt('/api/state?light=1'),
        statusCalls: cnt('/api/status?live=1'),
        advExpanded: adv ? adv.getAttribute('aria-expanded') : null,
        advOpen: advPanel ? advPanel.classList.contains('open') : null,
        ts: (document.getElementById('status-ts') || {}).textContent,
        cpu: (document.getElementById('cpu-name') || {}).textContent,
        gpu: (document.getElementById('gpu-name') || {}).textContent,
        stateHidden: stateEl ? !!stateEl.hidden : true,
        stateText: stateEl ? stateEl.textContent : '',
        apiCalls: res.filter((u) => u.indexOf('/api/') >= 0),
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
                    "performance.getEntriesByType('resource')"
                    ".some((e) => e.name.indexOf('/api/status?live=1') >= 0)"),
                8, "PC 控制台启动即请求专用状态")
            await wait_until(
                lambda: page.eval(
                    "(() => { const ts = document.getElementById('status-ts');"
                    " const cpu = document.getElementById('cpu-name');"
                    " return !!ts && !!cpu && ts.textContent !== '—'"
                    " && cpu.textContent !== '—'; })()"),
                20, "无需展开高级设置的状态信息显示")
            s1 = await snap(page)
            check("启动阶段已请求 full=1", s1.get("fullCalls", 0) >= 1, s1)
            check("状态走专用 /api/status?live=1", s1.get("statusCalls", 0) >= 1, s1)
            check("常规轮询走轻量 /api/state?light=1", s1.get("lightCalls", 0) >= 1, s1)
            check("未展开高级设置", s1.get("advExpanded") == "false"
                  and s1.get("advOpen") is False, s1)
            check("CPU 状态已显示", s1.get("cpu") not in (None, "", "—"), s1.get("cpu"))
            check("GPU 状态已显示", s1.get("gpu") not in (None, "", "—"), s1.get("gpu"))
            check("状态时间戳已显示", s1.get("ts") not in (None, "", "—"), s1.get("ts"))
            check("数据正常时状态提示不显示加载/不可用",
                  s1.get("stateHidden") is True or s1.get("stateText") == "无传感器数据",
                  {"hidden": s1.get("stateHidden"), "text": s1.get("stateText")})
            ts1 = s1.get("ts")

            await asyncio.sleep(2.6)
            s2 = await snap(page)
            check("full=1 不再按秒周期轮询",
                  s2.get("fullCalls", 0) == s1.get("fullCalls", 0),
                  {"before": s1.get("fullCalls"), "after": s2.get("fullCalls")})
            check("状态轮询按 1 秒持续",
                  s2.get("statusCalls", 0) >= s1.get("statusCalls", 0) + 2,
                  {"before": s1.get("statusCalls"), "after": s2.get("statusCalls")})
            check("轻量轮询按 1 秒持续",
                  s2.get("lightCalls", 0) >= s1.get("lightCalls", 0) + 2,
                  {"before": s1.get("lightCalls"), "after": s2.get("lightCalls")})
            # 状态采集子进程在低配/虚拟机环境首次初始化可能偏慢（约 1–3 秒才出下一次快照），
            # 因此时间戳刷新在 2.6 秒窗口后最多再等 6 秒；轮询节奏与 full 不增长已在上面断言。
            waited = 2.6
            while s2.get("ts") == ts1 and waited < 8.6:
                await asyncio.sleep(0.7)
                waited += 0.7
                s2 = await snap(page)
            check("状态时间戳持续刷新",
                  s2.get("ts") not in (None, "", "—", ts1),
                  {"before": ts1, "after": s2.get("ts"), "waited": round(waited, 1)})
            check("轮询期间高级设置仍收起",
                  s2.get("advExpanded") == "false" and s2.get("advOpen") is False, s2)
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
