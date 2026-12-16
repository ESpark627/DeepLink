"""v1.04 联调验证：设备可见性 / 主控 / 开关同步 / 观察者 / 配对 / HTTPS。

用法: python tests\\ws_sync_test.py --url http://127.0.0.1:8780 --code 7439
"""
import argparse
import asyncio
import json
import sys

import aiohttp

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ((" :: " + str(detail)) if detail else ""))


class Client:
    def __init__(self, url, label):
        self.ws_url = url.replace("http", "ws", 1) + "/ws"
        self.label = label
        self.ws = None
        self.msgs = []
        self._task = None

    async def open(self):
        self.session = aiohttp.ClientSession()
        self.ws = await self.session.ws_connect(self.ws_url)
        self._task = asyncio.ensure_future(self._reader())

    async def _reader(self):
        async for m in self.ws:
            if m.type == aiohttp.WSMsgType.TEXT:
                try:
                    self.msgs.append(json.loads(m.data))
                except Exception:
                    pass

    async def send(self, obj):
        await self.ws.send_str(json.dumps(obj, ensure_ascii=False))

    async def wait_for(self, pred, timeout=4.0):
        loop = asyncio.get_event_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            for m in self.msgs:
                if pred(m):
                    return m
            await asyncio.sleep(0.05)
        return None

    async def close(self):
        if self._task:
            self._task.cancel()
        if self.ws:
            await self.ws.close()
        await self.session.close()


async def http(url, method="GET", body=None):
    async with aiohttp.ClientSession() as s:
        async with s.request(method, url, json=body) as r:
            try:
                data = await r.json()
            except Exception:
                data = None
            return r.status, data


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8780")
    ap.add_argument("--code", default="")
    args = ap.parse_args()
    base = args.url.rstrip("/")

    print("== 1. PC 观察者接入 ==")
    pc = Client(base, "pc")
    await pc.open()
    await pc.send({"type": "hello", "role": "pc", "name": "DeepLink PC", "os": "Windows"})
    w = await pc.wait_for(lambda m: m.get("type") == "welcome")
    check("PC 观察者 welcome ok + role=pc", bool(w and w.get("ok") and w.get("role") == "pc"), w and w.get("role"))
    dc = await pc.wait_for(lambda m: m.get("type") == "devices-changed")
    check("PC 观察者收到 devices-changed", bool(dc))
    st = await pc.wait_for(lambda m: m.get("type") == "status")
    check("PC 观察者收到 status 推送", bool(st))
    s0, state0 = await http(base + "/api/state")
    check("观察者不进入设备列表", s0 == 200 and len(state0.get("devices", [])) == 0,
          "devices=%d" % len(state0.get("devices", [])))
    check("/api/state 含 httpsPort", bool(state0.get("server", {}).get("httpsPort")),
          state0.get("server", {}).get("httpsPort"))
    hp = state0["server"]["httpsPort"]
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get("https://127.0.0.1:%d/api/state" % hp, ssl=False) as r:
                check("HTTPS 端口可用", r.status == 200, r.status)
    except Exception as e:
        check("HTTPS 端口可用", False, e)

    print("== 2. 两台手机接入 ==")
    ph1 = Client(base, "phone1")
    await ph1.open()
    await ph1.send({"type": "hello", "name": "小米平板", "os": "Android 16", "code": args.code})
    w1 = await ph1.wait_for(lambda m: m.get("type") == "welcome")
    check("手机1 welcome ok", bool(w1 and w1.get("ok")), w1)
    await ph1.send({"type": "features", "features": {"mic": False, "speaker": False, "cam": False,
                                                     "monitor": True, "wakelock": False}})
    await asyncio.sleep(0.3)
    ph2 = Client(base, "phone2")
    await ph2.open()
    await ph2.send({"type": "hello", "name": "iPhone", "os": "iOS 18", "code": args.code})
    w2 = await ph2.wait_for(lambda m: m.get("type") == "welcome")
    check("手机2 welcome ok", bool(w2 and w2.get("ok")), w2)
    await ph2.send({"type": "features", "features": {"mic": False, "speaker": False, "cam": False,
                                                     "monitor": False, "wakelock": False}})
    await asyncio.sleep(0.4)

    s, state = await http(base + "/api/state")
    devs = state.get("devices", [])
    check("两台手机都在设备列表", s == 200 and len(devs) == 2, [d["name"] for d in devs])
    check("设备含 master 字段且恰有一台主控", sum(1 for d in devs if d.get("master")) == 1,
          [(d["name"], d.get("master")) for d in devs])
    check("primaryDevice 指向主控", state.get("primaryDevice") in [d["id"] for d in devs],
          state.get("primaryDevice"))
    p1 = next((d for d in devs if d["name"] == "小米平板"), None)
    p2 = next((d for d in devs if d["name"] == "iPhone"), None)
    check("手机端也能拿到完整设备列表（含 features）", bool(p1 and "features" in p1 and "features" in p2))
    check("手机2 的 features 已同步到服务端", bool(p2 and p2["features"].get("monitor") is False), p2)

    print("== 3. 开关同步（PC 远程改手机开关） ==")
    ph1.msgs.clear()
    pc.msgs.clear()
    s, r = await http(base + "/api/devices/%s/toggle" % p1["id"], "POST", {"feature": "mic", "enabled": True})
    check("PC 切换手机1 mic → ok", s == 200 and r and r.get("ok"), r)
    rt = await ph1.wait_for(lambda m: m.get("type") == "remote-toggle")
    check("手机1 收到 remote-toggle(mic=true)", bool(rt and rt.get("feature") == "mic" and rt.get("enabled") is True), rt)
    dc2 = await pc.wait_for(lambda m: m.get("type") == "devices-changed" and
                            any(d["id"] == p1["id"] and d["features"].get("mic") for d in m.get("devices", [])))
    check("PC 观察者即时收到 devices-changed（含最新 mic 状态）", bool(dc2))
    await asyncio.sleep(0.3)
    s, state = await http(base + "/api/state")
    p1b = next((d for d in state["devices"] if d["id"] == p1["id"]), None)
    check("服务端设备状态 mic=true（PC 卡片数据源）", bool(p1b and p1b["features"].get("mic") is True))
    s, r = await http(base + "/api/devices/%s/toggle" % p1["id"], "POST", {"feature": "mic", "enabled": False})
    rt2 = await ph1.wait_for(lambda m: m.get("type") == "remote-toggle" and m.get("enabled") is False)
    check("手机1 收到 remote-toggle(mic=false)", bool(rt2))
    await asyncio.sleep(0.3)

    print("== 4. 手机本地改开关 → 服务端/PC 同步 ==")
    ph2.msgs.clear()
    pc.msgs.clear()
    await ph2.send({"type": "features", "features": {"mic": False, "speaker": True, "cam": False,
                                                     "monitor": False, "wakelock": True}})
    await asyncio.sleep(0.5)
    s, state = await http(base + "/api/state")
    p2b = next((d for d in state["devices"] if d["id"] == p2["id"]), None)
    check("手机2 发 features 后服务端同步 speaker=true", bool(p2b and p2b["features"].get("speaker") is True),
          p2b and p2b["features"])
    check("PC 观察者收到 devices-changed", any(m.get("type") == "devices-changed" for m in pc.msgs))

    print("== 5. 主控切换 ==")
    pc.msgs.clear()
    s, r = await http(base + "/api/devices/%s/primary" % p2["id"], "POST", {})
    check("设 iPhone 为主控 → ok", s == 200 and r and r.get("ok"), r)
    dc3 = await pc.wait_for(lambda m: m.get("type") == "devices-changed" and m.get("primaryDevice") == p2["id"])
    check("主控切换即时广播到 PC 观察者", bool(dc3))
    s, state = await http(base + "/api/state")
    devs = state["devices"]
    check("新主控在列表首位且 master=true", devs[0]["id"] == p2["id"] and devs[0].get("master") is True
          and sum(1 for d in devs if d.get("master")) == 1, [(d["name"], d.get("master")) for d in devs])

    print("== 6. 配对开关接口 ==")
    s, r = await http(base + "/api/pairing", "POST", {"enabled": False})
    check("POST /api/pairing 关闭 → ok", s == 200 and r and r.get("ok") and r.get("pairing") is False, r)
    s, r = await http(base + "/api/pairing", "POST", {"enabled": True})
    check("POST /api/pairing 开启 → ok", s == 200 and r and r.get("ok") and r.get("pairing") is True, r)

    print("== 6b. 配对码校验 ==")
    bad = Client(base, "bad")
    await bad.open()
    await bad.send({"type": "hello", "name": "错误码设备", "os": "Android", "code": "0000" if args.code != "0000" else "1111"})
    wb = await bad.wait_for(lambda m: m.get("type") == "welcome")
    check("错误配对码 → welcome ok:false + pairRequired", bool(wb and wb.get("ok") is False and wb.get("pairRequired")), wb)
    await bad.close()

    print("== 6c. 一对一模式踢旧设备 ==")
    ph1.msgs.clear()  # 必须在 POST 前清空：服务端在返回响应前就会发完 error 并关闭 ws
    s, r = await http(base + "/api/settings", "POST", {"deviceMode": "single"})
    check("切一对一模式 → ok", s == 200 and r and r.get("ok"), r)
    await asyncio.sleep(0.8)
    s, state = await http(base + "/api/state")
    check("一对一下只保留 1 台设备", len(state["devices"]) == 1, [d["name"] for d in state["devices"]])
    kicked = await ph1.wait_for(lambda m: m.get("type") == "error", timeout=2.0)
    check("被踢的旧设备收到 error 提示", bool(kicked and "一对一" in str(kicked.get("message"))), kicked)
    check("被踢提示带 kicked 标记", bool(kicked and kicked.get("kicked") is True), kicked)
    await asyncio.sleep(0.4)
    check("被踢后服务端关闭其 WebSocket", bool(ph1.ws.closed), None)
    room = state["devices"][0] if state["devices"] else None
    check("保留的是最近活跃的手机2(iPhone)", bool(room and room["id"] == p2["id"]), room and room["name"])
    ph3 = Client(base, "phone3")
    await ph3.open()
    await ph3.send({"type": "hello", "name": "新手机", "os": "Android 15", "code": args.code})
    w3 = await ph3.wait_for(lambda m: m.get("type") == "welcome")
    check("一对一下新设备可接入", bool(w3 and w3.get("ok")), w3)
    await asyncio.sleep(0.9)
    s, state = await http(base + "/api/state")
    check("新设备接入后仍只有 1 台", len(state["devices"]) == 1 and state["devices"][0]["name"] == "新手机",
          [d["name"] for d in state["devices"]])
    s, r = await http(base + "/api/settings", "POST", {"deviceMode": "multi"})
    check("切回一对多模式 → ok", s == 200 and r and r.get("ok"))
    await ph3.close()
    await asyncio.sleep(0.6)

    print("== 7. 断开后设备移除 + 广播 ==")
    pa = Client(base, "pa")
    await pa.open()
    await pa.send({"type": "hello", "name": "备用机A", "os": "Android", "code": args.code})
    wa = await pa.wait_for(lambda m: m.get("type") == "welcome")
    pb = Client(base, "pb")
    await pb.open()
    await pb.send({"type": "hello", "name": "备用机B", "os": "Android", "code": args.code})
    wb2 = await pb.wait_for(lambda m: m.get("type") == "welcome")
    await asyncio.sleep(0.5)
    s, state = await http(base + "/api/state")
    check("多模式下两台备用机都接入", s == 200 and len(state["devices"]) == 2, [d["name"] for d in state["devices"]])
    pc.msgs.clear()
    await pb.close()
    await asyncio.sleep(0.8)
    dc4 = await pc.wait_for(lambda m: m.get("type") == "devices-changed" and
                            all(d["name"] != "备用机B" for d in m.get("devices", [])), timeout=3.0)
    check("设备断开后广播 devices-changed", bool(dc4))
    s, state = await http(base + "/api/state")
    check("设备列表剩 1 台", len(state["devices"]) == 1, [d["name"] for d in state["devices"]])
    check("主控回退到在线设备", state.get("primaryDevice") == state["devices"][0]["id"],
          state.get("primaryDevice"))

    await pa.close()
    await ph1.close()
    await ph2.close()
    await pc.close()
    print("\n==== 汇总: PASS %d / FAIL %d ====" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项: " + ", ".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
