"""浏览器音频设置与 PCM 音频链路回归（需要独立测试服务和无头 Edge CDP）。

前置：
  - 测试服务 http://127.0.0.1:8780，且当前没有设备接入
  - headless Edge 已开 CDP 9333，并带 fake media / fake UI 启动参数
  - tests\\web_mac_probe.py 里的依赖可导入

用法：
  .venv\\Scripts\\python.exe tests\\web_audio_test.py --url http://127.0.0.1:8780 --code 7439 --debug 9333

覆盖：
  - 四个音频设置控件的选项/默认值与 PC/设备页同步
  - PC 主控页修改设置后服务端保存、设备页即时更新
  - 纯音频（无摄像头）走 WebSocket PCM：麦克风电平、电脑声音二进制帧、不创建 RTCPeerConnection
  - 修改扬声器缓冲/麦克风码率/麦克风缓冲后设置即时生效，PCM 继续传输
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_mac_probe import (  # noqa: E402
    click_switch, create_page, default_code, dev_of, get_state, goto, log, wait_until,
)

AUDIO_KEYS = ("latencyMs", "opusKbps", "speakerLatencyMs", "speakerKbps")
TEST_AUDIO = {"latencyMs": 60, "opusKbps": 192, "speakerLatencyMs": 80, "speakerKbps": 256}
BITRATE_OPTIONS = ["96", "128", "160", "192", "256", "320", "384", "510"]
LATENCY_OPTIONS = ["40", "60", "80", "120", "200"]
SWITCH_IDS = ["opus-kbps", "latency-ms", "speaker-kbps", "speaker-latency-ms"]
PASS = []

SELECT_JS = r"""(() => {
  const ids = ['opus-kbps', 'latency-ms', 'speaker-kbps', 'speaker-latency-ms'];
  const out = {};
  for (const id of ids) {
    const el = document.getElementById(id);
    out[id] = el ? {
      value: el.value,
      options: Array.from(el.options).map(o => o.value)
    } : null;
  }
  return out;
})()"""

PROBE_JS = r"""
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


def check(name, ok, detail=""):
    PASS.append(bool(ok))
    log(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)) if detail else ""))
    if not ok:
        raise AssertionError(name + ((": " + str(detail)) if detail else ""))


async def audio_settings(session, base):
    st = await get_state(session, base)
    s = st.get("settings") or {}
    return {k: s.get(k) for k in AUDIO_KEYS}


async def wait_audio(session, base, expected, timeout=8):
    async def ok():
        got = await audio_settings(session, base)
        for k, v in expected.items():
            if got.get(k) != v:
                return None
        return got
    return await wait_until(ok, timeout, "服务端音频设置 " + json.dumps(expected, ensure_ascii=False))


async def post_settings(session, base, values):
    async with session.post(base + "/api/settings", json=values) as r:
        body = await r.text()
        if r.status != 200:
            raise AssertionError(f"POST /api/settings 失败: HTTP {r.status} {body[:200]}")


async def wait_selects(page, expected, timeout=10):
    async def ok():
        info = await page.eval(SELECT_JS)
        if not isinstance(info, dict):
            return None
        for key, want in expected.items():
            item = info.get(key)
            if not item or str(item.get("value")) != str(want):
                return None
        return info
    return await wait_until(ok, timeout, "页面音频下拉 " + json.dumps(expected, ensure_ascii=False))


async def wait_page_connected(page, timeout=20, pc=False):
    async def ok():
        text = await page.eval("(document.getElementById('conn-text')||{}).textContent")
        if not isinstance(text, str):
            return None
        return text if (text.startswith("已连接") if pc else text == "已连接") else None
    return await wait_until(ok, timeout, "主控页已连接" if pc else "设备页已连接")


async def wait_feature(session, base, name, key, want, timeout=10):
    async def ok():
        d = await dev_of(session, base, name)
        if d and (d.get("features") or {}).get(key) is want:
            return d
        return None
    return await wait_until(ok, timeout, f"设备 {key}={want}")


async def change_select(page, select_id, value):
    script = (
        "(() => { const el = document.getElementById(" + json.dumps(select_id) + "); "
        "if (!el) return 'missing'; "
        "el.value = " + json.dumps(str(value)) + "; "
        "el.dispatchEvent(new Event('change', {bubbles: true})); "
        "return el.value; })()"
    )
    got = await page.eval(script)
    check(f"设置 {select_id}={value}", str(got) == str(value), str(got))


async def eval_num(page, expr):
    v = await page.eval(expr)
    return v if isinstance(v, (int, float)) else 0


async def mic_level(session, base, name):
    async def ok():
        d = await dev_of(session, base, name)
        if not d or not (d.get("features") or {}).get("mic"):
            return None
        st = await get_state(session, base)
        ml = (st.get("audio") or {}).get("micLevel")
        return ml if isinstance(ml, (int, float)) and ml > 0.2 else None
    return await wait_until(ok, 10, "浏览器 PCM 麦克风电平")


async def check_console(page, label):
    bad = []
    for entry in page.console:
        if str(entry[0]) == "exception":
            bad.append(entry)
        text = str(entry[1]) if len(entry) > 1 else ""
        if any(k in text for k in ("Uncaught", "AudioContext", "PCM", "麦克风码率设置失败",
                                   "浏览器未接受麦克风码率设置", "协商失败", "WebRTC 连接失败")):
            bad.append(entry)
    check(label + "无音频链路错误日志", not bad, json.dumps(bad[-3:], ensure_ascii=False))
    log(label + " console: " + json.dumps(page.console[-8:], ensure_ascii=False))


async def run(args):
    base = args.url.rstrip("/")
    name = "Audio-Mac-Test"
    mac = None
    pc_page = None
    original = None
    async with aiohttp.ClientSession() as session:
        st = await get_state(session, base)
        if st.get("devices"):
            raise AssertionError("测试服务已有设备接入，请重启干净的测试服务")
        original = await audio_settings(session, base)
        if any(original.get(k) is None for k in AUDIO_KEYS):
            raise AssertionError("服务端缺少音频设置字段: " + json.dumps(original, ensure_ascii=False))
        log("原始音频设置: " + json.dumps(original, ensure_ascii=False))
        try:
            await post_settings(session, base, TEST_AUDIO)
            await wait_audio(session, base, TEST_AUDIO)
            check("测试初始音频设置已生效", True)

            mac = await create_page(session, args.debug, mac=True)
            await mac.call("Page.addScriptToEvaluateOnNewDocument", {"source": PROBE_JS})
            await goto(mac, base + "/?view=pc")
            await mac.eval(
                "localStorage.setItem('deeplink.code', " + json.dumps(str(args.code)) + ");"
                " localStorage.setItem('deeplink.role', 'slave');"
                " localStorage.setItem('deeplink.name', " + json.dumps(name) + ");"
                " localStorage.removeItem('deeplink.features'); 'ok'"
            )
            await goto(mac, base + "/?role=slave")
            await wait_page_connected(mac)
            dev = await wait_until(lambda: dev_of(session, base, name), 12, "设备接入")
            check("Mac 设备已接入并识别为 macOS", dev.get("os") == "macos", str(dev.get("os")))

            pc_page = await create_page(session, args.debug, mac=False)
            await goto(pc_page, base + "/?view=pc")
            await wait_page_connected(pc_page, pc=True)
            await wait_until(
                lambda: pc_page.eval(
                    "(document.getElementById('dev-list')||{}).innerText.includes(" + json.dumps(name) + ")"
                ), 15, "主控页载入设备列表")
            log("主控页已连接并显示设备")
            await wait_selects(pc_page, {
                "opus-kbps": TEST_AUDIO["opusKbps"], "latency-ms": TEST_AUDIO["latencyMs"],
                "speaker-kbps": TEST_AUDIO["speakerKbps"],
                "speaker-latency-ms": TEST_AUDIO["speakerLatencyMs"]})
            await wait_selects(mac, {
                "opus-kbps": TEST_AUDIO["opusKbps"], "latency-ms": TEST_AUDIO["latencyMs"],
                "speaker-kbps": TEST_AUDIO["speakerKbps"],
                "speaker-latency-ms": TEST_AUDIO["speakerLatencyMs"]})

            for label, page in (("设备页", mac), ("主控页", pc_page)):
                opts = await page.eval(SELECT_JS)
                check(label + "四个音频控件存在", all(opts.get(i) for i in SWITCH_IDS), json.dumps(opts, ensure_ascii=False))
                for sid in ("opus-kbps", "speaker-kbps"):
                    check(label + " " + sid + " 码率选项", opts[sid]["options"] == BITRATE_OPTIONS,
                          str(opts[sid]["options"]))
                for sid in ("latency-ms", "speaker-latency-ms"):
                    check(label + " " + sid + " 延迟选项", opts[sid]["options"] == LATENCY_OPTIONS,
                          str(opts[sid]["options"]))

            # 主控改扬声器码率
            await change_select(pc_page, "speaker-kbps", 384)
            await wait_audio(session, base, {"speakerKbps": 384})
            await wait_selects(mac, {"speaker-kbps": 384})
            check("主控改扬声器码率后服务端和设备页同步", True)

            # 开启扬声器（PCM 下行）
            clicked = await click_switch(mac, "speaker")
            log("点击扬声器开关: " + json.dumps(clicked, ensure_ascii=False))
            check("点击设备页扬声器开关成功", bool(clicked.get("checked")), json.dumps(clicked, ensure_ascii=False))
            await wait_feature(session, base, name, "speaker", True)
            try:
                import winsound
                winsound.PlaySound(r"C:\Windows\Media\chimes.wav",
                                   winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
            except Exception as e:
                log("无法播放系统测试音: " + repr(e))
            try:
                rx = await wait_until(
                    lambda: _pcm_rx(page=mac), 8, "收到下行 PCM 二进制帧")
                check("扬声器经 WebSocket 收到二进制 PCM", rx > 0, "帧数=" + str(rx))
            finally:
                try:
                    import winsound
                    winsound.PlaySound(None, 0)
                except Exception:
                    pass

            # 开启麦克风（PCM 上行）
            clicked = await click_switch(mac, "mic")
            log("点击麦克风开关: " + json.dumps(clicked, ensure_ascii=False))
            check("点击设备页麦克风开关成功", bool(clicked.get("checked")), json.dumps(clicked, ensure_ascii=False))
            await wait_feature(session, base, name, "mic", True)
            lvl = await mic_level(session, base, name)
            check("麦克风 PCM 上行到达服务端并产生电平", lvl > 0.2, "micLevel=" + str(lvl))
            # 主控页电平条必须随 /api/audio 独立轮询刷新，不能停留在首屏 full 快照
            ui_lvl = await wait_until(
                lambda: pc_page.eval(
                    "(() => { const el = document.getElementById('lvl-mic-v');"
                    " const txt = el ? el.textContent.trim() : '';"
                    " return (txt && txt !== '0%') ? txt : ''; })()"),
                8, "主控页手机麦克风电平条刷新")
            check("主控页手机麦克风电平条实时刷新", ui_lvl not in ("", "0%"), str(ui_lvl))
            audio_calls = await eval_num(
                pc_page,
                "performance.getEntriesByType('resource')"
                ".filter((e) => e.name.indexOf('/api/audio') >= 0).length")
            check("主控页用 /api/audio 独立轮询电平", audio_calls >= 1, "calls=" + str(audio_calls))
            check("纯音频链路未创建 RTCPeerConnection",
                  (await eval_num(mac, "window.__rtcCount")) == 0,
                  "rtcCount=" + str(await eval_num(mac, "window.__rtcCount")))

            # 修改扬声器缓冲 80→120ms：设置保存并同步，PCM 不中断
            # 播放测试音，确认设置变化后仍有下行帧
            try:
                import winsound
                winsound.PlaySound(r"C:\Windows\Media\chimes.wav",
                                   winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
            except Exception:
                pass
            try:
                before = await eval_num(mac, "window.__pcmRx")
                await change_select(pc_page, "speaker-latency-ms", 120)
                await wait_audio(session, base, {"speakerLatencyMs": 120})
                await wait_selects(mac, {"speaker-latency-ms": 120})
                rx2 = await wait_until(
                    lambda: _pcm_grew(mac, before), 8, "PCM 继续传输")
                check("修改扬声器缓冲后 PCM 继续传输", rx2 > before, f"{before}->{rx2}")
            finally:
                try:
                    import winsound
                    winsound.PlaySound(None, 0)
                except Exception:
                    pass

            # 修改麦克风码率与缓冲：不重建 RTC，设置同步
            await change_select(pc_page, "opus-kbps", 320)
            await wait_audio(session, base, {"opusKbps": 320})
            await wait_selects(mac, {"opus-kbps": 320})
            await change_select(pc_page, "latency-ms", 120)
            await wait_audio(session, base, {"latencyMs": 120})
            await wait_selects(mac, {"latency-ms": 120})
            check("麦克风码率/缓冲设置改动同步且未建立 RTC",
                  (await eval_num(mac, "window.__rtcCount")) == 0,
                  "rtcCount=" + str(await eval_num(mac, "window.__rtcCount")))
            check("修改麦克风码率后 PCM 电平仍正常",
                  (await mic_level(session, base, name)) > 0.2, True)

            await check_console(mac, "设备页")
            await check_console(pc_page, "主控页")
        finally:
            for label, page in (("设备页", mac), ("主控页", pc_page)):
                if page is not None:
                    try:
                        log(label + "最终 console: " + json.dumps(page.console[-15:], ensure_ascii=False))
                    except Exception:
                        pass
            for page in (mac, pc_page):
                if page is not None:
                    try:
                        await page.call("Page.navigate", {"url": "about:blank"})
                        await asyncio.sleep(0.5)
                        await page.ws.close()
                    except Exception:
                        pass
            if original:
                try:
                    await post_settings(session, base, original)
                    await wait_audio(session, base, original, timeout=8)
                    log("已恢复原始音频设置: " + json.dumps(original, ensure_ascii=False))
                except Exception as e:
                    log("恢复设置失败: " + repr(e))
            try:
                await wait_until(lambda: _no_devices(session, base), 8, "设备已断开")
            except Exception as e:
                log("清理设备状态失败: " + repr(e))
    return 0


async def _pcm_rx(page):
    return (await eval_num(page, "window.__pcmRx")) or None


async def _pcm_grew(page, before):
    now = await eval_num(page, "window.__pcmRx")
    return now if now > before else None


async def eval_num(page, expr):
    v = await page.eval(expr)
    return v if isinstance(v, (int, float)) else 0


async def _no_devices(session, base):
    st = await get_state(session, base)
    return not st.get("devices")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--code", default=default_code())
    p.add_argument("--debug", type=int, default=9333)
    args = p.parse_args()
    try:
        asyncio.run(run(args))
        log(f"PASS {len(PASS)} checks")
        return 0
    except AssertionError as e:
        print("FAIL:", e, file=sys.stderr, flush=True)
        return 1
    except Exception as e:
        import traceback
        traceback.print_exc()
        print("FAIL:", repr(e), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
