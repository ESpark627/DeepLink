# -*- coding: utf-8 -*-
"""配对码确认行为的浏览器回归测试。

前提：测试服务已启动（8780，启用配对码），并已用 pwsh 启动带远程调试端口的
headless Edge（9333），见 tests/web_ipad_test.py 的说明。

流程：
1. 打开手机/平板页面，等待服务端返回 pairRequired，收起输入框后测试；
2. 只把正确配对码填进 #pair-code（不点“验证”/不按回车），等待超过 3 秒自动重连周期；
   —— 必须不发送 hello、服务端不得出现新设备；输入框里的未确认码绝不能被自动提交；
3. 点击“验证”后才发送带码的 hello，服务端设备上线、配对框隐藏；
4. 成功后配对码被保存到 localStorage，供后续已确认的重连使用。
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_ipad_test import (  # noqa: E402
    create_page, default_code, get_state, goto, log, wait_until,
)


async def page_pair_state(page):
    return {
        "pair_text": await page.eval(
            "(document.getElementById('conn-text') || {}).textContent.trim() || ''"),
        "pair_hidden": await page.eval(
            "!!(document.getElementById('pair-box') && "
            "document.getElementById('pair-box').classList.contains('hidden'))"),
        "code_cache": await page.eval("localStorage.getItem('deeplink.code')"),
        "log": await page.eval("window.__pairLog || []"),
    }


async def run(args):
    base = args.url.rstrip("/")
    code = str(args.code)
    if not code:
        raise AssertionError("测试服务需要启用配对码")

    async with aiohttp.ClientSession() as session:
        st = await get_state(session, base)
        if st.get("devices"):
            raise AssertionError("测试服务已有设备接入，请先重启干净的测试服务")
        page = await create_page(session, args.debug)
        try:
            # 前一个测试可能已通过 HTTP 配对留下会话 Cookie；本测试要验证第一次配对
            await page.call("Network.enable")
            await page.call("Network.clearBrowserCookies")
            await goto(page, base + "/")
            await page.eval("(localStorage.clear(), 'ok')")
            await goto(page, base + "/")

            async def waiting_for_pair():
                pair = await page.eval("document.getElementById('pair-box')")
                visible = await page.eval(
                    "!!(document.getElementById('pair-box') && "
                    "!document.getElementById('pair-box').classList.contains('hidden'))")
                label = await page.eval(
                    "(document.getElementById('conn-text') || {}).textContent.trim()")
                return label == "等待验证" and visible

            await wait_until(waiting_for_pair, 12, "服务端返回 pairRequired 后等待验证")
            log("初始配对状态: 等待验证")

            # 记录后续 WebSocket 的 send；输入框里的码绝不能触发自动发送。
            await page.eval("""
                (() => {
                  window.__pairLog = [];
                  const origSend = WebSocket.prototype.send;
                  WebSocket.prototype.send = function (d) {
                    try {
                      const m = JSON.parse(d);
                      if (m && m.type === 'hello') {
                        window.__pairLog.push({type: 'hello', code: m.code || ''});
                      }
                    } catch (e) { /* ignore */ }
                    return origSend.apply(this, arguments);
                  };
                  return 'ok';
                })()
            """)
            await page.eval("""
                (() => {
                  const el = document.getElementById('pair-code');
                  el.value = %s;
                  el.dispatchEvent(new Event('input', {bubbles: true}));
                  return el.value;
                })()
            """ % json.dumps(code))
            await asyncio.sleep(5.0)
            state = await page_pair_state(page)
            hello = [x.get("code") for x in state["log"] if isinstance(x, dict) and x.get("type") == "hello"]
            log(f"仅输入未确认 5 秒后: helloSent={hello} pair_text={state['pair_text']!r} "
                f"cache={state['code_cache']!r}")
            assert not hello, f"未点击验证就自动发送了 hello: {hello}"
            s = await get_state(session, base)
            assert not s.get("devices"), f"未点击验证就自动接入了设备: {s.get('devices')}"
            assert state["code_cache"] is None, f"未确认的码不应写入缓存: {state['code_cache']!r}"

            await page.eval("(document.getElementById('pair-send').click(), 'ok')")
            await wait_until(
                lambda: page.eval("(window.__pairLog || []).some(x => x.code === %s)" % json.dumps(code)),
                6, "点击验证后发送带码 hello")
            log("点击验证后 hello 已发送")

            async def paired():
                label = await page.eval(
                    "(document.getElementById('conn-text') || {}).textContent.trim()")
                hidden = await page.eval(
                    "!!(document.getElementById('pair-box') && "
                    "document.getElementById('pair-box').classList.contains('hidden'))")
                cached = await page.eval("localStorage.getItem('deeplink.code')")
                return label.startswith("已连接") and hidden and cached == code

            await wait_until(paired, 10, "点击验证后成功配对")

            async def device_online():
                st = await get_state(session, base)
                return st.get("devices") or None
            devs = await wait_until(device_online, 10, "配对成功后设备上线")
            log(f"配对成功: devices={len(devs)} label={'已连接'}")
            check = await page.eval("""
                (() => {
                  const el = document.getElementById('pair-code');
                  return el ? el.value : '';
                })()
            """)
            log(f"输入框保留值={check!r}")

            exceptions = [c for c in page.console if c[0] == "exception"]
            if exceptions:
                raise AssertionError(f"页面 JS 异常: {exceptions[:3]}")
            log("PASS")
        finally:
            try:
                await page.call("Page.navigate", {"url": "about:blank"})
                await asyncio.sleep(0.6)
            except Exception:
                pass
            try:
                await page.ws.close()
            except Exception:
                pass
    return 0


def main():
    p = argparse.ArgumentParser(description="DeepLink 配对码必须手动确认的浏览器回归测试")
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
