# -*- coding: utf-8 -*-
"""WebSocket PCM 音频端到端测试（需要独立测试服务，不要对生产实例运行）。

用法：
    python tests\\pcm_ws_test.py --url http://127.0.0.1:8780

覆盖：
  - 设备 hello/features/audio-mode 走 PCM，不需要 WebRTC offer
  - 手机->电脑：设备发送 int16 单声道二进制，服务端 micLevel 上升、无异常
  - 电脑->手机：开启 speaker 后服务端通过 WebSocket 下发二进制 PCM
  - 离开后设备从列表移除
"""
import argparse
import array
import asyncio
import inspect
import json
import math
import sys

import aiohttp

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


async def http(url, method="GET", body=None):
    async with aiohttp.ClientSession() as s:
        async with s.request(method, url, json=body) as r:
            try:
                data = await r.json()
            except Exception:
                data = None
            return r.status, data


async def wait_until(fn, timeout=8.0, label=""):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    last = None
    while loop.time() < end:
        last = fn()
        if inspect.isawaitable(last):
            last = await last
        if last:
            return last
        await asyncio.sleep(0.1)
    raise AssertionError("等待超时: " + label + " last=" + repr(last))


async def main_async(args):
    base = args.url.rstrip("/")
    ws_url = base.replace("http", "ws", 1) + "/ws"
    async with aiohttp.ClientSession() as session:
        ws = await session.ws_connect(ws_url)
        texts = []
        binary_frames = []

        async def reader():
            async for m in ws:
                if m.type == aiohttp.WSMsgType.TEXT:
                    try:
                        texts.append(json.loads(m.data))
                    except Exception:
                        pass
                elif m.type == aiohttp.WSMsgType.BINARY:
                    binary_frames.append(bytes(m.data))

        task = asyncio.ensure_future(reader())
        try:
            await ws.send_str(json.dumps({"type": "hello", "name": "PCM-WS-Test",
                                          "os": "Windows 11", "code": ""}))

            async def got_welcome():
                return next((m for m in texts if m.get("type") == "welcome"), None)

            w = await wait_until(got_welcome, 6, "welcome")
            check("设备通过 WS welcome 接入（无需配对码）", w.get("ok") is True, w)
            did = w.get("deviceId")

            await ws.send_str(json.dumps({"type": "audio-mode", "mode": "pcm", "rate": 48000}))
            await ws.send_str(json.dumps({"type": "features", "features": {
                "mic": True, "speaker": False, "cam": False, "monitor": False, "wakelock": False}}))

            async def device_has(feature):
                s, st = await http(base + "/api/state")
                if s != 200:
                    return None
                for d in st.get("devices", []):
                    if d.get("id") == did and (d.get("features") or {}).get(feature):
                        return d
                return None

            await wait_until(lambda: device_has("mic"), 8, "设备 mic=true")

            # 手机麦克风 -> 电脑：发送 1 秒 440Hz 正弦波（单声道 int16，48k）
            frame = 480  # 10ms
            for i in range(30):
                samples = array.array("h")
                for n in range(frame):
                    t = (i * frame + n) / 48000.0
                    samples.append(int(12000 * math.sin(2 * math.pi * 440 * t)))
                await ws.send_bytes(samples.tobytes())
                await asyncio.sleep(0.005)

            async def mic_level():
                s, st = await http(base + "/api/state")
                if s != 200:
                    return None
                ml = (st.get("audio") or {}).get("micLevel")
                return ml if isinstance(ml, (int, float)) and ml > 0.2 else None

            try:
                lvl = await wait_until(mic_level, 6, "micLevel > 0.2")
                check("手机 PCM 麦克风数据写入播放器并产生电平", True, lvl)
            except AssertionError:
                s, st = await http(base + "/api/state")
                check("手机 PCM 麦克风数据写入播放器并产生电平", False,
                      "micLevel=" + str((st.get("audio") or {}).get("micLevel") if st else None))
            check("PCM 音频过程没有向设备发送 WebRTC answer/ice 报错",
                  not any(m.get("type") in ("error",) for m in texts),
                  [m for m in texts if m.get("type") == "error"])

            # 电脑声音 -> 手机：开启扬声器，应收到二进制 PCM。
            # WASAPI 环回在没有活动播放流时可能不出帧，因此播放系统自带 bing.wav。
            try:
                import winsound
                winsound.PlaySound(r"C:\Windows\Media\chimes.wav",
                                   winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
                print("  [INFO] 已开始播放 chimes.wav 作为环回源")
            except Exception as e:
                print("  [INFO] 无法播放测试音频:", e)
            await ws.send_str(json.dumps({"type": "features", "features": {
                "mic": True, "speaker": True, "cam": False, "monitor": False, "wakelock": False}}))
            await wait_until(lambda: device_has("speaker"), 8, "设备 speaker=true")
            try:
                await wait_until(lambda: _has_frames(binary_frames), 6, "服务端下发 PCM 二进制帧")
                check("电脑声音经 WebSocket 下发二进制 PCM", True,
                      "frames=%d first=%dB" % (len(binary_frames), len(binary_frames[0])))
                check("下发的 PCM 帧长度为偶数", all(len(b) % 2 == 0 for b in binary_frames),
                      [len(b) for b in binary_frames[:5]])
            except AssertionError as e:
                check("电脑声音经 WebSocket 下发二进制 PCM", False, str(e))

            try:
                import winsound
                winsound.PlaySound(None, 0)
            except Exception:
                pass
            await ws.close()
            await asyncio.sleep(0.3)
            s, st = await http(base + "/api/state")
            gone = all(d.get("id") != did for d in (st or {}).get("devices", []))
            check("断开后设备从列表移除", gone)
        finally:
            task.cancel()
            try:
                await ws.close()
            except Exception:
                pass


def _has_frames(frames):
    return len(frames) > 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8780")
    args = p.parse_args()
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
