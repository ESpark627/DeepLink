"""手机端电脑状态与“更新频率”回归（需要全新测试服务和无头 Edge CDP）。

前置：
  - 测试服务 http://127.0.0.1:8780，尚未加载过完整状态（全新启动，无媒体/状态租约）
  - headless Edge 已开 CDP 9333

用法：
  .venv\\Scripts\\python.exe tests\\web_mobile_status_test.py --url http://127.0.0.1:8780 --debug 9333

覆盖：
  - 手机页面启动只请求一次 full=1（拿音频设备与完整配置），之后常规轮询只用 light=1
  - 电脑状态走专用 /api/status?live=1（续租约）；默认 1 秒刷新，时间戳持续更新
  - 页面隐藏时停止 light/status/full 请求；回到前台立即恢复
  - 高级设置默认页签可见“更新频率（秒）”，范围 1–60；非法值不生效
  - 改为 6 秒后服务端与前端轮询都生效，3 秒观察窗内不再请求 state/status
  - 手机页面无 JS 异常
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import create_page, goto, log, wait_until  # noqa: E402

PASS = []

IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
    "Mobile/15E148 Safari/604.1"
)

# 模拟页面隐藏/恢复：用可配置的 document.hidden 覆盖（handler 读取 document.hidden）
HIDE_JS = (
    "(() => { try { Object.defineProperty(document, 'hidden', "
    "{configurable: true, get: () => true}); } catch (e) {} "
    "document.dispatchEvent(new Event('visibilitychange')); })()"
)
SHOW_JS = (
    "(() => { try { delete document.hidden; } catch (e) {} "
    "document.dispatchEvent(new Event('visibilitychange')); })()"
)

COUNT_JS = r"""(() => {
  const res = performance.getEntriesByType('resource').map((e) => e.name);
  const cnt = (k) => res.filter((u) => u.indexOf(k) >= 0).length;
  return {
    fullCalls: cnt('/api/state?full=1'),
    lightCalls: cnt('/api/state?light=1'),
    statusCalls: cnt('/api/status?live=1')
  };
})()"""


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
      const iv = document.getElementById('status-interval');
      const apply = document.getElementById('status-interval-apply');
      const visible = (el) => !!el && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const advText = (document.getElementById('adv-body') || {}).innerText || '';
      const stateEl = document.getElementById('status-state');
      return {
        fullCalls: cnt('/api/state?full=1'),
        lightCalls: cnt('/api/state?light=1'),
        statusCalls: cnt('/api/status?live=1'),
        advExpanded: adv ? adv.getAttribute('aria-expanded') : null,
        advOpen: advPanel ? advPanel.classList.contains('open') : null,
        intervalValue: iv ? iv.value : null,
        intervalMin: iv ? iv.getAttribute('min') : null,
        intervalMax: iv ? iv.getAttribute('max') : null,
        intervalVisible: visible(iv),
        applyVisible: visible(apply),
        hasFrequencyLabel: advText.indexOf('更新频率（秒）') >= 0,
        ts: (document.getElementById('status-ts') || {}).textContent,
        cpu: (document.getElementById('cpu-name') || {}).textContent,
        gpu: (document.getElementById('gpu-name') || {}).textContent,
        stateHidden: stateEl ? !!stateEl.hidden : true,
        stateText: stateEl ? stateEl.textContent : '',
        apiCalls: res.filter((u) => u.indexOf('/api/') >= 0),
        bodyClass: document.body.className,
        isPc: document.body.classList.contains('pc')
      };
    })()""")


async def server_settings(session, base):
    async with session.get(base + "/api/settings") as r:
        if r.status != 200:
            return {}
        return (await r.json()).get("settings") or {}


async def setting_equals(session, base, key, value):
    return (await server_settings(session, base)).get(key) == value


async def make_mobile_page(session, args):
    page = await create_page(session, args.debug, mac=False)
    try:
        await page.call("Emulation.setUserAgentOverride", {
            "userAgent": IPHONE_UA, "platform": "iPhone", "acceptLanguage": "zh-CN"})
        await page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": "Object.defineProperty(Navigator.prototype, 'maxTouchPoints', "
                      "{get: () => 5, configurable: true});"
        })
        await page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": "(() => { try { localStorage.clear(); "
                      "localStorage.setItem('deeplink.name', 'Mobile-Test'); } catch (e) {} })();"
        })
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True,
            "screenWidth": 390, "screenHeight": 844,
            "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
        })
        await page.call("Emulation.setTouchEmulationEnabled", {
            "enabled": True, "maxTouchPoints": 5})
        await goto(page, args.url.rstrip("/") + "/?ts=" + str(time.time_ns()))
        return page
    except Exception:
        await close_page(page)
        raise


async def fill_and_apply(page, value):
    await page.eval(
        "(() => { const el = document.getElementById('status-interval');"
        " el.focus(); el.value = %s;"
        " el.dispatchEvent(new Event('input', {bubbles: true}));"
        " document.getElementById('status-interval-apply').click(); })()"
        % json.dumps(str(value))
    )


async def run(args):
    base = args.url.rstrip("/")
    async with aiohttp.ClientSession() as session:
        async with session.get(base + "/api/state?light=1") as r:
            check("测试服务可访问", r.status == 200, r.status)
            st = await r.json()
        check("测试服务尚未加载状态（需全新启动）",
              st.get("status") is None and st.get("audio") is None,
              {"status": st.get("status"), "audio": st.get("audio")})
        check("默认更新频率为 1 秒",
              (st.get("settings") or {}).get("statusInterval") == 1,
              (st.get("settings") or {}).get("statusInterval"))

        async with session.post(base + "/api/pairing", json={"enabled": False}) as r:
            pairing = await r.json()
        check("测试服务关闭配对", pairing.get("ok") and pairing.get("pairing") is False, pairing)

        page = await make_mobile_page(session, args)
        try:
            await wait_until(
                lambda: page.eval("document.body.classList.contains('pc') === false"),
                10, "手机页面不处于 PC 控制台")
            await wait_until(
                lambda: page.eval(
                    "performance.getEntriesByType('resource')"
                    ".some((e) => e.name.indexOf('/api/state?full=1') >= 0)"),
                8, "手机页面启动即请求一次完整状态")
            await wait_until(
                lambda: page.eval(
                    "performance.getEntriesByType('resource')"
                    ".some((e) => e.name.indexOf('/api/status?live=1') >= 0)"),
                8, "手机页面启动即请求专用状态")
            await wait_until(
                lambda: page.eval(
                    "(() => { const ts = document.getElementById('status-ts');"
                    " const cpu = document.getElementById('cpu-name');"
                    " return !!ts && !!cpu && ts.textContent !== '—'"
                    " && cpu.textContent !== '—'; })()"),
                20, "无需展开高级设置的电脑状态显示")
            s1 = await snap(page)
            check("手机启动阶段已请求 full=1", s1.get("fullCalls", 0) >= 1,
                  {"fullCalls": s1.get("fullCalls"), "apiCalls": s1.get("apiCalls")})
            check("状态走专用 /api/status?live=1", s1.get("statusCalls", 0) >= 1, s1.get("statusCalls"))
            check("常规轮询走轻量 /api/state?light=1", s1.get("lightCalls", 0) >= 1, s1.get("lightCalls"))
            check("未展开高级设置", s1.get("advExpanded") == "false"
                  and s1.get("advOpen") is False,
                  {"advExpanded": s1.get("advExpanded"), "advOpen": s1.get("advOpen")})
            check("手机页面不是 PC 控制台", s1.get("isPc") is False, s1.get("bodyClass"))
            check("CPU 状态已显示", s1.get("cpu") not in (None, "", "—"), s1.get("cpu"))
            check("GPU 状态已显示", s1.get("gpu") not in (None, "", "—"), s1.get("gpu"))
            check("状态时间戳已显示", s1.get("ts") not in (None, "", "—"), s1.get("ts"))
            check("数据正常时状态提示不显示加载/不可用",
                  s1.get("stateHidden") is True or s1.get("stateText") == "无传感器数据",
                  {"hidden": s1.get("stateHidden"), "text": s1.get("stateText")})

            ts1 = s1.get("ts")
            full1 = s1.get("fullCalls", 0)
            status1 = s1.get("statusCalls", 0)
            light1 = s1.get("lightCalls", 0)
            await wait_until(
                lambda: page.eval(
                    "performance.getEntriesByType('resource')"
                    ".filter((e) => e.name.indexOf('/api/status?live=1') >= 0).length >= %d"
                    % (status1 + 2)),
                8, "默认 1 秒频率持续请求 /api/status?live=1")
            await wait_until(
                lambda: page.eval(
                    "performance.getEntriesByType('resource')"
                    ".filter((e) => e.name.indexOf('/api/state?light=1') >= 0).length >= %d"
                    % (light1 + 2)),
                8, "默认 1 秒频率持续请求 /api/state?light=1")
            await wait_until(
                lambda: page.eval(
                    "(() => { const t = (document.getElementById('status-ts') || {}).textContent;"
                    " return !!t && t !== '—' && t !== %s; })()"
                    % json.dumps(ts1)),
                8, "状态时间戳持续刷新")
            s2 = await snap(page)
            check("默认频率下状态轮询持续增加",
                  s2.get("statusCalls", 0) >= status1 + 2, s2.get("statusCalls"))
            check("默认频率下轻量轮询持续增加",
                  s2.get("lightCalls", 0) >= light1 + 2, s2.get("lightCalls"))
            check("手机端 full=1 不随轮询增长",
                  s2.get("fullCalls", 0) == full1,
                  {"before": full1, "after": s2.get("fullCalls")})
            check("未展开高级设置时状态持续更新", s2.get("advOpen") is False, s2.get("advOpen"))

            # 页面隐藏：light/status/full 都应停止；回到前台立即恢复
            await page.eval(HIDE_JS)
            await asyncio.sleep(0.7)
            h1 = await page.eval(COUNT_JS)
            await asyncio.sleep(2.6)
            h2 = await page.eval(COUNT_JS)
            check("页面隐藏时停止 state/status 轮询",
                  h2.get("statusCalls") == h1.get("statusCalls")
                  and h2.get("lightCalls") == h1.get("lightCalls")
                  and h2.get("fullCalls") == h1.get("fullCalls"),
                  {"before": h1, "after": h2})
            await page.eval(SHOW_JS)
            await wait_until(
                lambda: page.eval(
                    "performance.getEntriesByType('resource')"
                    ".filter((e) => e.name.indexOf('/api/status?live=1') >= 0).length >= %d"
                    % (h2.get("statusCalls", 0) + 1)),
                6, "回到前台立即恢复状态轮询")
            await wait_until(
                lambda: page.eval(
                    "performance.getEntriesByType('resource')"
                    ".filter((e) => e.name.indexOf('/api/state?light=1') >= 0).length >= %d"
                    % (h2.get("lightCalls", 0) + 1)),
                6, "回到前台立即恢复轻量轮询")

            await page.eval("document.getElementById('adv-btn').click()")
            await wait_until(
                lambda: page.eval("document.getElementById('adv-panel').classList.contains('open')"),
                5, "高级设置打开")
            await wait_until(
                lambda: page.eval("(document.getElementById('status-interval') || {}).value === '1'"),
                5, "更新频率输入框回填当前值")
            sa = await snap(page)
            check("高级设置默认页签可见更新频率字段", sa.get("hasFrequencyLabel") is True,
                  sa.get("hasFrequencyLabel"))
            check("更新频率输入框可见",
                  sa.get("intervalVisible") is True and sa.get("applyVisible") is True,
                  {"input": sa.get("intervalVisible"), "apply": sa.get("applyVisible")})
            check("更新频率范围为 1–60 秒",
                  sa.get("intervalMin") == "1" and sa.get("intervalMax") == "60",
                  {"min": sa.get("intervalMin"), "max": sa.get("intervalMax")})

            await fill_and_apply(page, 99)
            await asyncio.sleep(0.5)
            settings = await server_settings(session, base)
            s_bad = await snap(page)
            check("非法频率被前端拒绝且服务端不变",
                  settings.get("statusInterval") == 1
                  and s_bad.get("intervalValue") == "1", settings.get("statusInterval"))

            await fill_and_apply(page, 6)
            await wait_until(
                lambda: setting_equals(session, base, "statusInterval", 6),
                5, "等待更新频率保存")
            await asyncio.sleep(2.0)
            settings = await server_settings(session, base)
            check("更新频率已保存为 6 秒",
                  settings.get("statusInterval") == 6, settings.get("statusInterval"))
            s3 = await snap(page)
            check("更新频率输入框保持 6", s3.get("intervalValue") == "6", s3.get("intervalValue"))
            slow_base = {
                "fullCalls": s3.get("fullCalls", 0),
                "lightCalls": s3.get("lightCalls", 0),
                "statusCalls": s3.get("statusCalls", 0),
            }
            await asyncio.sleep(3.0)
            s4 = await snap(page)
            check("6 秒频率下 3 秒内不再按 1 秒请求 state/status",
                  s4.get("fullCalls", 0) == slow_base["fullCalls"]
                  and s4.get("lightCalls", 0) == slow_base["lightCalls"]
                  and s4.get("statusCalls", 0) == slow_base["statusCalls"],
                  {"before": slow_base, "after": {
                      "fullCalls": s4.get("fullCalls", 0),
                      "lightCalls": s4.get("lightCalls", 0),
                      "statusCalls": s4.get("statusCalls", 0)}})
            check("手机控制台无 JS 异常", not page_exceptions(page), page_exceptions(page))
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
