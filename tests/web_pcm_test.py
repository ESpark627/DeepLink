# -*- coding: utf-8 -*-
"""浏览器端 PCM 音频回归测试（需干净测试服务 + 无头 Edge CDP 9333 + fake media）。

用法：
  .venv\\Scripts\\python.exe tests\\web_pcm_test.py --url http://127.0.0.1:8780 --debug 9333
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import (  # noqa: E402
    create_page, goto, wait_conn, click_switch, dev_of, get_state, wait_until,
)

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""), flush=True)


async def main_async(args):
    base = args.url.rstrip("/")
    name = "PCM-Browser-Test"
    async with aiohttp.ClientSession() as session:
        st = await get_state(session, base)
        if st.get("devices"):
            raise AssertionError("测试服务已有设备，请使用干净测试服务")
        page = await create_page(session, args.debug, mac=True)
        # 在页面脚本加载前挂钩 WebSocket 与 WebRTC 构造函数，统计二进制帧和 RTC 创建次数
        await page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": r"""
window.__rtcCount = 0;
window.__pcmRx = 0;
(function () {
  const OrigWS = window.WebSocket;
  window.WebSocket = function (...a) {
    const ws = new OrigWS(...a);
    ws.addEventListener('message', function (e) {
      if (typeof e.data !== 'string') window.__pcmRx++;
    });
    return ws;
  };
  window.WebSocket.prototype = OrigWS.prototype;
  window.WebSocket.CONNECTING = OrigWS.CONNECTING;
  window.WebSocket.OPEN = OrigWS.OPEN;
  window.WebSocket.CLOSING = OrigWS.CLOSING;
  window.WebSocket.CLOSED = OrigWS.CLOSED;
  if (window.RTCPeerConnection) {
    const OrigRTC = window.RTCPeerConnection;
    window.RTCPeerConnection = function (...a) {
      window.__rtcCount++;
      return new OrigRTC(...a);
    };
    window.RTCPeerConnection.prototype = OrigRTC.prototype;
  }
})();
"""
        })
        await goto(page, base + "/")
        await page.eval(
            "(localStorage.setItem('deeplink.role', 'slave'),"
            " localStorage.setItem('deeplink.name', " + json.dumps(name) + "),"
            " localStorage.removeItem('deeplink.features'), 'ok')")
        await goto(page, base + "/?role=slave")
        await wait_conn(page)
        dev = await wait_until(lambda: dev_of(session, base, name), 12, "设备接入")
        check("设备页接入测试服务", dev is not None, dev and dev.get("id"))

        # 扬声器（电脑声音 -> 手机）
        await click_switch(page, "speaker")
        await wait_until(lambda: _feat(session, base, name, "speaker"), 8, "speaker 打开")
        await wait_until(lambda: _capture_running(session, base), 8, "环回采集启动")
        check("开启扬声器后服务端环回采集运行", True)

        # 麦克风（手机 -> 电脑）
        await click_switch(page, "mic")
        await wait_until(lambda: _feat(session, base, name, "mic"), 8, "mic 打开")
        try:
            lvl = await wait_until(lambda: _mic_level(session, base), 10, "micLevel > 0.2")
            check("浏览器 PCM 麦克风数据到达服务端并产生电平", True, lvl)
        except AssertionError:
            check("浏览器 PCM 麦克风数据到达服务端并产生电平", False, "无电平")

        # 播放本机声音，验证浏览器收到二进制 PCM（不经 WebRTC）
        try:
            import winsound
            winsound.PlaySound(r"C:\Windows\Media\chimes.wav",
                               winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
        except Exception as e:
            print("  [INFO] 无法播放系统测试音:", e)
        try:
            rx = await wait_until(
                lambda: _eval_num(page, "window.__pcmRx"), 8, "浏览器收到二进制 PCM")
            check("浏览器收到 WebSocket 二进制 PCM", rx > 0, "帧数=" + str(rx))
        except AssertionError:
            rx = await _eval_num(page, "window.__pcmRx")
            check("浏览器收到 WebSocket 二进制 PCM", False, "帧数=" + str(rx))
        finally:
            try:
                import winsound
                winsound.PlaySound(None, 0)
            except Exception:
                pass

        rtc = await _eval_num(page, "window.__rtcCount")
        check("纯音频模式未创建 RTCPeerConnection", rtc == 0, "rtcCount=" + str(rtc))
        check("页面无音频相关控制台错误",
              not any("Uncaught" in c or "playPcmFrame" in c for c in page.console),
              json.dumps(page.console[-5:], ensure_ascii=False))

        # 关闭麦克风后服务端功能关闭
        await click_switch(page, "mic")
        await wait_until(lambda: _feat_off(session, base, name, "mic"),
                         8, "mic 关闭")
        check("关闭麦克风后服务端 features.mic=false", True)
        await click_switch(page, "speaker")
        await wait_until(lambda: _feat_off(session, base, name, "speaker"),
                         8, "speaker 关闭")
        check("关闭扬声器后服务端 features.speaker=false", True)


async def _feat_off(session, base, name, key):
    return not _feat_sync(await get_state(session, base), name, key)


def _feat_sync(state, name, key):
    for d in state.get("devices", []):
        if d.get("name") == name:
            return bool((d.get("features") or {}).get(key))
    return False


async def _feat(session, base, name, key):
    return _feat_sync(await get_state(session, base), name, key)


async def _capture_running(session, base):
    st = await get_state(session, base)
    return bool((st.get("audio") or {}).get("captureDevice"))


async def _mic_level(session, base):
    st = await get_state(session, base)
    ml = (st.get("audio") or {}).get("micLevel")
    return ml if isinstance(ml, (int, float)) and ml > 0.2 else None


async def _eval_num(page, expr):
    v = await page.eval(expr)
    return v if isinstance(v, (int, float)) else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8780")
    ap.add_argument("--debug", type=int, default=9333)
    args = ap.parse_args()
    try:
        asyncio.run(main_async(args))
    except Exception as e:
        import traceback
        traceback.print_exc()
        print("FAIL:", repr(e))
        return 1
    print("\nPASS=%d FAIL=%d" % (len(PASS), len(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
