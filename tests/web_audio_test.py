"""浏览器音频设置与 WebRTC 音质/延迟回归（需要独立测试服务和无头 Edge CDP）。

前置：
  - 测试服务 http://127.0.0.1:8780，且当前没有设备接入
  - headless Edge 已开 CDP 9333，并带 fake media / fake UI 启动参数
  - tests\\web_mac_probe.py 里的依赖可导入

用法：
  .venv\\Scripts\\python.exe tests\\web_audio_test.py --url http://127.0.0.1:8780 --code 7439 --debug 9333

覆盖：
  - 四个音频设置控件的选项/默认值与 PC/设备页同步
  - PC 主控页修改设置后服务端保存、设备页即时更新
  - 设备页通过麦克风+扬声器建立 WebRTC：麦克风 sender maxBitrate、接收端播放延迟提示
  - 修改扬声器缓冲会重协商；修改麦克风码率会即时 setParameters 且不重协商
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

PC_INFO_JS = r"""(() => {
  const list = (window.__audioProbe && window.__audioProbe.pcs) || [];
  const pc = list[list.length - 1] || null;
  const safe = (fn, fallback) => { try { return fn(); } catch (e) { return fallback; } };
  return {
    count: list.length,
    remote: !!(pc && pc.remoteDescription),
    signaling: pc ? pc.signalingState : null,
    connection: pc ? pc.connectionState : null,
    senders: pc ? pc.getSenders().map(s => {
      const params = safe(() => s.getParameters(), {}) || {};
      const enc = (params.encodings || [])[0] || {};
      return {
        kind: s.track ? s.track.kind : null,
        maxBitrate: enc.maxBitrate == null ? null : enc.maxBitrate
      };
    }) : [],
    receivers: pc ? pc.getReceivers().map(r => ({
      kind: r.track ? r.track.kind : null,
      playout: typeof r.playoutDelayHint === 'number' ? r.playoutDelayHint : null,
      jitter: typeof r.jitterBufferTarget === 'number' ? r.jitterBufferTarget : null
    })) : []
  };
})()"""

INSTALL_PROBE_JS = r"""(() => {
  if (window.__audioProbe) return 'already';
  const Orig = window.RTCPeerConnection;
  if (!Orig) return 'missing';
  const pcs = [];
  class ProbePC extends Orig {
    constructor(config) {
      super(config);
      pcs.push(this);
    }
  }
  window.RTCPeerConnection = ProbePC;
  window.__audioProbe = { pcs };
  return 'installed';
})()"""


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


async def pc_info(page):
    v = await page.eval(PC_INFO_JS)
    return v if isinstance(v, dict) else {}


async def wait_pc(page, count, timeout=25, label="WebRTC 已连接"):
    async def ok():
        info = await pc_info(page)
        if (info.get("count", 0) >= count and info.get("remote")
                and info.get("connection") == "connected"):
            return info
        return None
    return await wait_until(ok, timeout, label)


async def wait_sender_bitrate(page, want, timeout=10):
    async def ok():
        info = await pc_info(page)
        for s in info.get("senders") or []:
            if s.get("kind") == "audio" and s.get("maxBitrate") == want:
                return info
        return None
    return await wait_until(ok, timeout, f"麦克风 sender maxBitrate={want}")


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


def has_receiver_latency(info, seconds, milliseconds):
    for r in info.get("receivers") or []:
        if r.get("kind") != "audio":
            continue
        playout_ok = r.get("playout") is not None and abs(r["playout"] - seconds) < 0.002
        jitter_ok = r.get("jitter") == milliseconds
        if playout_ok or jitter_ok:
            return True
    return False


async def check_console(page, label):
    bad = []
    for entry in page.console:
        if str(entry[0]) == "exception":
            bad.append(entry)
        text = str(entry[1]) if len(entry) > 1 else ""
        if "麦克风码率设置失败" in text or "浏览器未接受麦克风码率设置" in text \
                or "当前浏览器不支持调节麦克风码率" in text or "协商失败" in text \
                or "WebRTC 连接失败" in text:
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

            # 先在主控页把扬声器码率改成 384 kbps；扬声器功能尚未开启，不需要重协商
            await change_select(pc_page, "speaker-kbps", 384)
            await wait_audio(session, base, {"speakerKbps": 384})
            await wait_selects(mac, {"speaker-kbps": 384})
            check("主控改扬声器码率后服务端和设备页同步", True)

            pos = await mac.eval(INSTALL_PROBE_JS)
            check("设备页已安装 RTCPeerConnection 探针", pos == "installed", str(pos))
            await wait_until(
                lambda: mac.eval(
                    "!!document.getElementById('feature-speaker') && !!document.getElementById('feature-mic')"
                ), 10, "设备页功能卡片已渲染")

            # 开启扬声器 → 浏览器接收 PC 声音，检查 receiver 播放延迟提示
            clicked = await click_switch(mac, "speaker")
            log("点击扬声器开关: " + json.dumps(clicked, ensure_ascii=False))
            check("点击设备页扬声器开关成功", bool(clicked.get("checked")), json.dumps(clicked, ensure_ascii=False))
            await wait_feature(session, base, name, "speaker", True)
            count1 = 1
            info = await wait_pc(mac, count1, timeout=25, label="扬声器 WebRTC 已连接")
            check("扬声器接收端设置 80ms 播放缓冲提示", has_receiver_latency(info, 0.080, 80),
                  json.dumps(info.get("receivers"), ensure_ascii=False))
            log("扬声器 PC 信息: " + json.dumps(info, ensure_ascii=False))

            # 再开启麦克风 → 新的 PC 同时有麦克风 sender 与扬声器 receiver
            clicked = await click_switch(mac, "mic")
            log("点击麦克风开关: " + json.dumps(clicked, ensure_ascii=False))
            check("点击设备页麦克风开关成功", bool(clicked.get("checked")), json.dumps(clicked, ensure_ascii=False))
            await wait_feature(session, base, name, "mic", True)
            info = await wait_pc(mac, 2, timeout=30, label="麦克风+扬声器 WebRTC 已连接")
            await wait_sender_bitrate(mac, TEST_AUDIO["opusKbps"] * 1000)
            count2 = info.get("count", 2)
            check("麦克风 sender maxBitrate 默认 192000", True)

            # 主控改扬声器缓冲 80→120ms：应触发设备重协商，新 PC 使用 120ms 提示
            await change_select(pc_page, "speaker-latency-ms", 120)
            await wait_audio(session, base, {"speakerLatencyMs": 120})
            await wait_selects(mac, {"speaker-latency-ms": 120})
            info = await wait_pc(mac, count2 + 1, timeout=30, label="扬声器缓冲改动后的 WebRTC")
            check("扬声器缓冲改动触发重协商并应用 120ms", has_receiver_latency(info, 0.120, 120),
                  json.dumps(info.get("receivers"), ensure_ascii=False))
            count3 = info.get("count", count2 + 1)

            # 主控改麦克风码率 192→320kbps：应即时 setParameters，不重建 PC
            await change_select(pc_page, "opus-kbps", 320)
            await wait_audio(session, base, {"opusKbps": 320})
            await wait_selects(mac, {"opus-kbps": 320})
            await wait_sender_bitrate(mac, 320000)
            await asyncio.sleep(1.0)
            later = await pc_info(mac)
            check("麦克风码率改动即时生效且不重协商",
                  later.get("count") == count3, f"count={later.get('count')} expected={count3}")

            # 第四个控件：麦克风缓冲在主控页修改后服务端/设备页同步
            await change_select(pc_page, "latency-ms", 120)
            await wait_audio(session, base, {"latencyMs": 120})
            await wait_selects(mac, {"latency-ms": 120})
            check("主控改麦克风缓冲后服务端和设备页同步", True)

            await check_console(mac, "设备页")
            await check_console(pc_page, "主控页")

            log("设备页当前状态: " + json.dumps(await pc_info(mac), ensure_ascii=False))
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
