"""测试辅助：保持若干台「假手机」WS 连接（用于截图/人工检查设备面板），到时间自动退出。

用法: python tests\\hold_devices.py --url http://127.0.0.1:8780 --code 7439 --seconds 40
"""
import argparse
import asyncio
import json

import aiohttp

DEVICES = [
    {"name": "小米平板", "os": "Android 16", "features": {"mic": True, "speaker": True, "cam": False, "monitor": True, "wakelock": False}},
    {"name": "iPhone 15", "os": "iOS 18", "features": {"mic": False, "speaker": True, "cam": True, "monitor": True, "wakelock": True}},
]


async def one(url, code, info, stop):
    ws_url = url.replace("http", "ws", 1).rstrip("/") + "/ws"
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(ws_url) as ws:
            await ws.send_str(json.dumps({"type": "hello", "name": info["name"], "os": info["os"], "code": code},
                                         ensure_ascii=False))
            await asyncio.sleep(0.4)
            await ws.send_str(json.dumps({"type": "features", "features": info["features"]}, ensure_ascii=False))
            while not stop.is_set():
                try:
                    m = await asyncio.wait_for(ws.receive(), timeout=1.0)
                    if m.type == aiohttp.WSMsgType.CLOSED or m.type == aiohttp.WSMsgType.CLOSE:
                        break
                except asyncio.TimeoutError:
                    pass


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8780")
    ap.add_argument("--code", default="")
    ap.add_argument("--seconds", type=int, default=40)
    args = ap.parse_args()
    stop = asyncio.Event()
    tasks = [asyncio.ensure_future(one(args.url, args.code, d, stop)) for d in DEVICES]
    await asyncio.sleep(args.seconds)
    stop.set()
    for t in tasks:
        t.cancel()
    print("hold_devices done")


if __name__ == "__main__":
    asyncio.run(main())
