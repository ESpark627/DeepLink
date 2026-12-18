# -*- coding: utf-8 -*-
"""Focused regression for old-iOS legacy page fixes:
  * WebSocket failure (throw or 9s welcome timeout) falls back to HTTPS poll
  * monitor fullscreen overlay and Escape exit
  * speaker works in both WS (binary PCM) and poll (XHR /api/audio/pcm) via
    Web Audio ScriptProcessor

Reuses the isolated harness in tests/legacy_page_test.py (port 8895, Edge CDP 9345).
"""
import asyncio
import sys
import time
import traceback
import types
from pathlib import Path

import aiohttp

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import legacy_page_test as LP  # noqa: E402

BLOCK_WS = r"""
(function () {
  window.WebSocket = function () { throw new Error('blocked-ws'); };
})();
"""

HANG_WS = r"""
(function () {
  window.WebSocket = function () {
    this.readyState = 0;
    this.close = function () {};
  };
})();
"""


async def run():
    args = types.SimpleNamespace(keep_data=False, shot_dir="")
    env = LP.Env(args)
    env.prepare()
    session = aiohttp.ClientSession()
    try:
        env.start_server()
        env.start_edge()
        await env.wait_ready(session)
        await env.wait_edge(session)

        # --- 1. WebSocket constructor throws -> poll fallback + fullscreen ---
        page = await LP.new_page(session, preload=BLOCK_WS, mobile=True)
        await LP.goto(page, LP.BASE + "/legacy.html?code=" + LP.PAIR_CODE + "&lang=zh-CN")
        await LP.wait_until(lambda: page.eval(
            "(function(){var s=window.__legacy&&window.__legacy.snapshot();"
            "return !!(s&&s.welcomed);})()"), 25, "poll welcome")
        s = await LP.snap(page)
        LP.check("WS 抛出时自动走 HTTPS 轮询并收到 welcome",
                 s.get("transport") == "poll" and s.get("welcomed") is True
                 and s.get("connected") is True and s.get("polling") is True,
                 {"transport": s.get("transport"), "polling": s.get("polling"),
                  "view": s.get("view"), "conn": s.get("conn")})
        LP.check("轮询模式连接状态文案=已连接",
                 (await LP.text_of(page, "conn-text")) == LP.T("zh-CN", "conn_connected"),
                 await LP.text_of(page, "conn-text"))
        st = await LP.light_state(session, LP.BASE)
        dev = None
        for d in st.get("devices", []):
            if d.get("legacy") and (d.get("features") or {}).get("monitor"):
                dev = d
        LP.check("服务端记录轮询设备且初始仅 monitor 开启（未开启外放）",
                 bool(dev) and (dev.get("features") or {}).get("monitor") is True
                 and not (dev.get("features") or {}).get("speaker"),
                 dev)

        # monitor fullscreen
        await LP.click_id(page, "btn-mon-full")
        await LP.wait_until(lambda: page.eval(
            "(window.__legacy.snapshot().monitor||{}).full === true"), 6, "monitor fullscreen on")
        fs = await page.eval("""(function () {
          var s = window.__legacy.snapshot();
          var c = document.getElementById('mon-card');
          var r = c.getBoundingClientRect();
          var b = document.getElementById('btn-mon-full');
          return {full: s.monitor.full, shown: s.monitor.fullShown,
                  w: Math.round(r.width), h: Math.round(r.height),
                  vw: window.innerWidth, vh: window.innerHeight,
                  pos: getComputedStyle(c).position,
                  overflow: document.body.style.overflow,
                  btn: String(b.textContent || ''), key: b.getAttribute('data-i18n')};
        })()""")
        LP.check("监控全屏覆盖整个视口且按钮切换为退出全屏",
                 fs.get("full") is True and fs.get("shown") is True
                 and fs.get("pos") == "fixed"
                 and abs(fs.get("w", 0) - fs.get("vw", 0)) <= 1
                 and abs(fs.get("h", 0) - fs.get("vh", 0)) <= 1
                 and fs.get("overflow") == "hidden"
                 and fs.get("btn") == LP.T("zh-CN", "mon_exit_full")
                 and fs.get("key") == "mon_exit_full", fs)
        # Escape exits fullscreen
        for typ in ("keyDown", "keyUp"):
            await page.call("Input.dispatchKeyEvent", {
                "type": typ, "key": "Escape", "code": "Escape",
                "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27})
        await LP.wait_until(lambda: page.eval(
            "(window.__legacy.snapshot().monitor||{}).full === false"), 6, "Escape exits fullscreen")
        after = await page.eval("""(function () {
          var c = document.getElementById('mon-card');
          var b = document.getElementById('btn-mon-full');
          var r = c.getBoundingClientRect();
          return {cls: c.className, overflow: document.body.style.overflow,
                  btn: String(b.textContent || ''), key: b.getAttribute('data-i18n'),
                  w: Math.round(r.width), vw: window.innerWidth,
                  h: Math.round(r.height)};
        })()""")
        LP.check("Esc 退出全屏后恢复普通卡片与按钮文案",
                 "full" not in str(after.get("cls")) and after.get("overflow") != "hidden"
                 and after.get("btn") == LP.T("zh-CN", "mon_full")
                 and after.get("key") == "mon_full", after)

        # poll mode speaker uses Web Audio + XHR PCM pull
        await LP.click_id(page, "btn-speaker")
        await LP.wait_until(lambda: page.eval("window.__legacy.state.speakerOn === true"),
                            6, "poll speaker on")
        src_info = await page.eval("""(function () {
          var s = window.__legacy.state, a = s.audio;
          return {hasCtx: !!(a && a.ctx), hasEl: !!(a && a.el),
                  sentRate: s.audioSentRate, unlocked: !!(a && a.unlocked),
                  playing: !!(a && a.playing)};
        })()""")
        LP.check("轮询模式外放使用 Web Audio，不发 WS audio-mode，不创建 <audio>",
                 src_info.get("hasCtx") is True and src_info.get("hasEl") is False
                 and src_info.get("sentRate") == 0,
                 src_info)
        await LP.wait_until(lambda: page.eval(
            "(function(){var a=window.__legacy.state.audio;return !!(a&&a.ctx&&a.playing&&a.frames>0&&!a.error);})()"),
            12, "poll audio playing")
        s_poll = await LP.snap(page)
        LP.check("轮询模式 Web Audio 播放 XHR 拉到的 PCM（frames>0）",
                 bool((s_poll.get("audio") or {}).get("playing"))
                 and int((s_poll.get("audio") or {}).get("frames") or 0) > 0,
                 s_poll.get("audio"))
        await LP.click_id(page, "btn-speaker")
        await LP.wait_until(lambda: page.eval("window.__legacy.state.speakerOn === false"),
                            6, "poll speaker off")
        await LP.close_page(page)

        # --- 2. normal WS path: click speaker starts Web Audio PCM ---
        page2 = await LP.new_page(session, mobile=True)
        await LP.goto(page2, LP.BASE + "/legacy.html?code=" + LP.PAIR_CODE + "&lang=zh-CN")
        await LP.wait_until(lambda: page2.eval(
            "(function(){var s=window.__legacy&&window.__legacy.snapshot();"
            "return !!(s&&s.welcomed);})()"), 25, "ws welcome")
        s2 = await LP.snap(page2)
        LP.check("WebSocket 正常时保持 WS 传输",
                 s2.get("transport") == "ws" and s2.get("welcomed") is True,
                 {"transport": s2.get("transport"), "conn": s2.get("conn")})
        await LP.click_id(page2, "btn-speaker")
        await LP.wait_until(lambda: page2.eval(
            "(function(){var a=window.__legacy.snapshot().audio;return !!(a&&a.playing);})()"),
            12, "ws audio playing")
        s3 = await LP.snap(page2)
        ws_src = await page2.eval("""(function () {
          var s = window.__legacy.state, a = s.audio;
          return {hasCtx: !!(a && a.ctx), hasEl: !!(a && a.el),
                  sentRate: s.audioSentRate, unlocked: !!(a && a.unlocked),
                  playing: !!(a && a.playing)};
        })()""")
        LP.check("WS 模式外放使用 Web Audio PCM：发送 audio-mode=48000，不创建 <audio>",
                 bool((s3.get("audio") or {}).get("playing"))
                 and ws_src.get("hasCtx") is True and ws_src.get("hasEl") is False
                 and ws_src.get("sentRate") == 48000,
                 {"audio": s3.get("audio"), "src": ws_src})
        await LP.close_page(page2)

        # --- 3. WS opens but no welcome -> 9s timeout must still fall back ---
        page3 = await LP.new_page(session, preload=HANG_WS, mobile=True)
        await LP.goto(page3, LP.BASE + "/legacy.html?code=" + LP.PAIR_CODE + "&lang=zh-CN")
        await LP.wait_until(lambda: page3.eval(
            "(function(){var s=window.__legacy&&window.__legacy.snapshot();"
            "return !!(s&&s.welcomed&&s.transport==='poll');})()"), 30,
            "welcome timeout falls back to poll")
        s4 = await LP.snap(page3)
        evs = " ".join(str(e.get("m")) for e in (s4.get("events") or []))
        LP.check("WebSocket 9 秒无 welcome 超时后回退轮询",
                 s4.get("transport") == "poll" and s4.get("welcomed") is True
                 and "ws:welcome-timeout" in evs, {"transport": s4.get("transport"),
                                                    "events": evs[-300:]})
        await LP.close_page(page3)

        # --- 4. HTTPS page: Web Audio uses the same-origin secure page ---
        page4 = await LP.new_page(session, mobile=True)
        https_base = "https://127.0.0.1:%d" % (LP.PORT + 1)
        await LP.goto(page4, https_base + "/legacy.html?code=" + LP.PAIR_CODE + "&lang=zh-CN")
        await LP.wait_until(lambda: page4.eval(
            "(function(){var s=window.__legacy&&window.__legacy.snapshot();"
            "return !!(s&&s.welcomed);})()"), 25, "https welcome")
        await LP.click_id(page4, "btn-speaker")
        await LP.wait_until(lambda: page4.eval(
            "(function(){var a=window.__legacy.state.audio;"
            "return !!(a&&a.ctx);})()"),
            8, "https audio ctx")
        hs = await page4.eval("""(function () {
          var s = window.__legacy.state, a = s.audio;
          return {hasCtx: !!(a && a.ctx), hasEl: !!(a && a.el),
                  token: !!s.audioToken, sentRate: s.audioSentRate,
                  protocol: location.protocol, playing: !!(a && a.playing),
                  unlocked: !!(a && a.unlocked)};
        })()""")
        LP.check("HTTPS 页面使用 Web Audio PCM（token 可用，无 <audio>/混合内容）",
                 hs.get("hasCtx") is True and hs.get("hasEl") is False
                 and hs.get("token") is True and hs.get("protocol") == "https:"
                 and hs.get("sentRate") == 48000, hs)
        await LP.close_page(page4)

        probs = (LP.console_problems(page2) + LP.console_problems(page3)
                 + LP.console_problems(page4))
        LP.check("测试页面无未捕获异常/控制台错误", not probs, probs[:5])
    finally:
        try:
            await session.close()
        except Exception:
            pass
        env.cleanup()


def main():
    t0 = time.time()
    rc = 0
    try:
        asyncio.run(run())
    except Exception:
        traceback.print_exc()
        print("FAIL:", flush=True)
        rc = 1
    finally:
        LP.log("elapsed %.1fs  PASS=%d FAIL=%d" % (time.time() - t0, len(LP.PASS), len(LP.FAIL)))
    return rc if not LP.FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
