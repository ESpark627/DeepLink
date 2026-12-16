"""摄像头切换集成测试（需要先单独启动一台测试服务，勿占用 8555）。

启动示例（PowerShell）::

    $env:DEEPLINK_DISABLE_VCAM = '1'
    .venv\\Scripts\\python.exe tests\\fake_phone.py --help   # 环境自检
    .venv\\Scripts\\python.exe main.py --no-window --multi --port 8780

再运行::

    .venv\\Scripts\\python.exe tests\\camera_switch_test.py --url http://127.0.0.1:8780 --code 7439

本脚本用两台真实的 aiortc 假手机持续推彩色画面，验证：
1. 两台手机都开摄像头时，只有“控制对象”的画面被发布；
2. PC 端切控制对象后 /api/state 与 /api/cam/snapshot.jpg 立即跟随；
3. 非控制对象持续推流时测试服务 RSS 不增长（防止旧的 aiortc 队列泄漏）；
4. 被控端换前后摄（重新协商新视频轨）后，同一设备 ID 的来源画面正确替换；
5. 连续快速切换控制对象/连续重复 offer 后最终状态一致。
"""
import argparse
import asyncio
import io
import json
import sys
import time
from fractions import Fraction
from pathlib import Path

import aiohttp
import numpy as np
import psutil
from aiortc import RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from aiortc.mediastreams import VideoFrame
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
COLORS = {
    "red": (230, 30, 30),
    "blue": (30, 30, 230),
    "green": (30, 210, 30),
    "orange": (230, 140, 20),
}


def default_code():
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return cfg.get("pair_code")
    except Exception:
        return None


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class SolidTrack(VideoStreamTrack):
    """按真实帧率推送纯色帧（bgr24，与 tests/fake_phone.py 保持一致）。"""

    kind = "video"

    def __init__(self, color, w=1280, h=720, fps=24):
        super().__init__()
        self.w, self.h, self.fps = w, h, fps
        r, g, b = color
        self._arr = np.empty((h, w, 3), dtype=np.uint8)
        self._arr[:, :] = (b, g, r)
        self._n = 0
        self._t0 = None

    async def recv(self):
        if self._t0 is None:
            self._t0 = time.monotonic()
        else:
            due = self._t0 + self._n / self.fps
            wait = due - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
        self._n += 1
        frame = VideoFrame.from_ndarray(self._arr, format="bgr24")
        frame.pts = self._n * (90000 // self.fps)
        frame.time_base = Fraction(1, 90000)
        return frame


class FakePhone:
    def __init__(self, base_url, code, name, color, facing="user", os_name="test"):
        self.base_url = base_url.rstrip("/")
        self.ws_url = self.base_url.replace("http://", "ws://").replace("https://", "wss://") + "/ws"
        self.code = code
        self.name = name
        self.os_name = os_name
        self.facing = facing
        self.track_color = color
        self.features = {"mic": False, "speaker": False, "cam": True,
                         "monitor": False, "wakelock": False}
        self.device_id = None
        self.ws = None
        self.pc = None
        self.reader = None
        self.inbox = []
        self.errors = []
        self.answers = []
        self.stale_answers = 0
        self.offer_seq = None
        self._next_seq = 0
        self._closed = False

    async def connect(self, session):
        self.ws = await session.ws_connect(self.ws_url, timeout=10, heartbeat=10)
        await self.ws.send_json({"type": "hello", "name": self.name,
                                 "os": self.os_name, "code": self.code,
                                 "facing": self.facing})
        deadline = time.monotonic() + 8
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("等待 welcome 超时")
            msg = await self.ws.receive_json(timeout=left)
            if msg.get("type") == "welcome":
                if not msg.get("ok"):
                    raise AssertionError(f"配对被拒绝: {msg}")
                self.device_id = msg["deviceId"]
                break
        self.reader = asyncio.create_task(self._read_loop())
        log(f"{self.name} 接入，设备 ID {self.device_id}")
        await self.renegotiate()

    async def _read_loop(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED,
                                    aiohttp.WSMsgType.ERROR):
                        break
                    continue
                data = json.loads(msg.data)
                mtype = data.get("type")
                if mtype == "status":
                    continue
                self.inbox.append(data)
                if mtype == "answer":
                    seq = data.get("seq")
                    self.answers.append(seq)
                    if self.offer_seq is None or seq != self.offer_seq:
                        self.stale_answers += 1
                        continue
                    pc = self.pc
                    if pc is not None:
                        try:
                            await pc.setRemoteDescription(RTCSessionDescription(
                                sdp=data["sdp"]["sdp"], type="answer"))
                        except Exception as e:
                            self.errors.append(f"setRemoteDescription: {e!r}")
                elif mtype == "error":
                    self.errors.append(str(data.get("message")))
                elif mtype == "remote-toggle":
                    self.features[data.get("feature")] = bool(data.get("enabled"))
                elif mtype == "cam-face":
                    self.facing = "environment" if data.get("facing") == "environment" else "user"
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if not self._closed:
                self.errors.append(f"reader: {e!r}")

    async def renegotiate(self, color=None):
        if color is not None:
            self.track_color = COLORS[color]
        # 先让旧 answer 失效，避免新 PC 还没发 offer 时被旧 answer 误用
        self.offer_seq = None
        old = self.pc
        if old is not None:
            try:
                await old.close()
            except Exception:
                pass
        pc = RTCPeerConnection()
        self.pc = pc
        pc.addTransceiver(SolidTrack(self.track_color), direction="sendonly")
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        t0 = time.monotonic()
        while pc.iceGatheringState != "complete" and time.monotonic() - t0 < 6:
            await asyncio.sleep(0.05)
        self._next_seq += 1
        seq = self._next_seq
        self.offer_seq = seq
        await self.ws.send_json({"type": "offer", "seq": seq,
                                 "sdp": {"type": "offer", "sdp": pc.localDescription.sdp},
                                 "features": dict(self.features)})
        return seq

    async def wait_msg(self, mtype, facing=None, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for m in self.inbox:
                if m.get("type") == mtype and (facing is None or m.get("facing") == facing):
                    return m
            await asyncio.sleep(0.1)
        raise AssertionError(f"{self.name} 未收到 {mtype} facing={facing} 消息")

    async def wait_answer(self, seq, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if seq in self.answers:
                return
            await asyncio.sleep(0.1)
        raise AssertionError(f"{self.name} 未收到 offer seq={seq} 的 answer")

    async def close(self):
        self._closed = True
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
        if self.reader is not None:
            self.reader.cancel()
            try:
                await self.reader
            except (asyncio.CancelledError, Exception):
                pass
        if self.pc is not None:
            try:
                await self.pc.close()
            except Exception:
                pass


def classify(rgb):
    r, g, b = [float(x) for x in rgb]
    if r > 140 and g < 100 and b < 100:
        return "red"
    if b > 140 and r < 100 and g < 100:
        return "blue"
    if g > 130 and r < 110 and b < 110:
        return "green"
    if r > 140 and g > 90 and b < 90:
        return "orange"
    return f"unknown({r:.0f},{g:.0f},{b:.0f})"


async def api(session, method, url, payload=None):
    async with session.request(method, url, json=payload) as r:
        text = await r.text()
        if r.status != 200:
            raise AssertionError(f"{method} {url} -> {r.status}: {text[:300]}")
        return json.loads(text)


async def state(session, base):
    return await api(session, "GET", base + "/api/state")


async def snapshot_color(session, base):
    async with session.get(base + "/api/cam/snapshot.jpg") as r:
        if r.status != 200:
            raise RuntimeError(f"快照 HTTP {r.status}")
        raw = await r.read()
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    w, h = img.size
    crop = img.crop((w // 2 - 40, h // 2 - 40, w // 2 + 40, h // 2 + 40))
    mean = np.asarray(crop, dtype=np.float32).reshape(-1, 3).mean(axis=0)
    return classify(mean), mean


async def wait_until(fn, timeout, label, interval=0.25):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            value = await fn()
            if value:
                return value
        except Exception as e:
            last = e
        await asyncio.sleep(interval)
    raise AssertionError(f"等待超时: {label}; 最后异常: {last!r}")


async def wait_camera(session, base, device_id, color, timeout=10):
    async def check():
        st = await state(session, base)
        cam = st.get("camera") or {}
        if not cam.get("active") or cam.get("device") != device_id:
            return False
        name, mean = await snapshot_color(session, base)
        if name != color:
            return False
        assert cam.get("target") == device_id, cam
        dev = next((d for d in st.get("devices", []) if d["id"] == device_id), None)
        assert dev is not None, "设备不在列表"
        assert dev.get("master") is True, "控制对象没有 master 标记"
        assert cam.get("deviceName") == dev.get("name"), (cam, dev)
        return {"state": st, "mean": mean}

    return await wait_until(check, timeout, f"camera={device_id} color={color}")


async def memory_window(pid, seconds, label, limit_mb=150):
    if not pid:
        log(f"{label}: 跳过 RSS 检查（未提供 --server-pid）")
        return
    proc = psutil.Process(pid)
    await asyncio.sleep(1.5)             # 切换/重协商后的稳定期
    mb = lambda x: round(x / 1048576.0, 1)
    start = proc.memory_info().rss
    peak = start
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        await asyncio.sleep(0.25)
        rss = proc.memory_info().rss
        if rss > peak:
            peak = rss
    end = proc.memory_info().rss
    delta = (peak - start) / 1048576.0
    log(f"{label}: RSS {mb(start)} MB -> 峰值 {mb(peak)} MB -> 结束 {mb(end)} MB "
        f"(增长 {delta:.1f} MB / {seconds:.0f}s)")
    if delta > limit_mb:
        raise AssertionError(f"{label}: 服务内存增长 {delta:.1f} MB 超过 {limit_mb} MB，疑似视频队列泄漏")


async def run(args):
    base = args.url.rstrip("/")
    phone_a = FakePhone(base, args.code, "CAM-A", COLORS["red"], os_name="android")
    phone_b = FakePhone(base, args.code, "CAM-B", COLORS["blue"], os_name="ipados")
    async with aiohttp.ClientSession() as session:
        st = await state(session, base)
        if st.get("devices"):
            raise AssertionError("测试服务已有设备接入，请先重启干净的测试服务")
        log(f"测试服务 v{(st.get('server') or {}).get('version')}，{base}")
        try:
            await phone_a.connect(session)
            a = phone_a.device_id
            await wait_camera(session, base, a, "red")
            log("A 单机画面正常（红）")

            await phone_b.connect(session)
            b = phone_b.device_id
            async def both_cams_ready():
                s = await state(session, base)
                return (len(s.get("devices", [])) == 2
                        and all(d.get("features", {}).get("cam") for d in s["devices"])
                        and s.get("primaryDevice") == a)

            await wait_until(both_cams_ready, 10, "A/B 两台摄像头均已接入且 A 仍是控制对象")
            await wait_camera(session, base, a, "red")
            log("B 接入后仍显示控制对象 A（红）")

            r = await api(session, "POST", base + f"/api/devices/{b}/primary", {})
            assert r.get("primaryDevice") == b, r
            await wait_camera(session, base, b, "blue")
            log("切换控制对象到 B 成功：/api/state 与快照都变成 B（蓝）")

            await memory_window(args.server_pid, args.memory_seconds, "B 为控制对象、A 继续推流")

            await api(session, "POST", base + f"/api/devices/{a}/primary", {})
            await wait_camera(session, base, a, "red")
            await memory_window(args.server_pid, args.memory_seconds, "A 为控制对象、B 继续推流")

            for did in (b, a, b, a, b):
                await api(session, "POST", base + f"/api/devices/{did}/primary", {})
            await wait_camera(session, base, b, "blue", timeout=12)
            log("连续切换控制对象结束，最终仍正确显示 B（蓝）")

            r = await api(session, "POST", base + f"/api/devices/{b}/cam-face", {"facing": "environment"})
            assert r.get("facing") == "environment", r
            await phone_b.wait_msg("cam-face", facing="environment")
            st = await state(session, base)
            dev = next(d for d in st["devices"] if d["id"] == b)
            assert dev.get("camFacing") == "environment", dev
            log("PC 端切后摄：B 收到 cam-face，服务端记录 environment")

            # 模拟连续快速前后摄：两次立即重协商，第二次（橙）必须胜出
            seq1 = await phone_b.renegotiate(color="green")
            seq2 = await phone_b.renegotiate(color="orange")
            await phone_b.wait_answer(seq2)
            await wait_camera(session, base, b, "orange", timeout=12)
            assert phone_b.stale_answers >= 1 or phone_b.answers.count(seq1) >= 1, phone_b.answers
            log(f"连续重协商（seq {seq1}/{seq2}）后同设备源已换成最新画面（橙）")

            # 手机端自己切回前摄：先发 cam-face，再重新协商
            await phone_b.ws.send_json({"type": "cam-face", "facing": "user"})
            async def phone_facing_user():
                s = await state(session, base)
                dev = next((d for d in s["devices"] if d["id"] == b), {})
                return dev.get("camFacing") == "user"

            await wait_until(phone_facing_user, 6, "手机端 cam-face 广播到服务端")
            await phone_b.renegotiate(color="blue")
            await wait_camera(session, base, b, "blue", timeout=12)
            log("手机端切回前摄：同一设备画面恢复蓝色")

            await wait_camera(session, base, b, "blue")
            for p in (phone_a, phone_b):
                if p.errors:
                    raise AssertionError(f"{p.name} 收到错误: {p.errors}")
            log("PASS")
        finally:
            await phone_a.close()
            await phone_b.close()
            await asyncio.sleep(0.5)
            try:
                st = await state(session, base)
                log(f"清理后仍在线设备: {[d.get('name') for d in st.get('devices', [])]}")
            except Exception as e:
                log(f"清理后查询状态失败（测试服务可能已退出）: {e!r}")
    return 0


def main():
    p = argparse.ArgumentParser(description="DeepLink 摄像头切换/内存集成测试")
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--code", default=default_code())
    p.add_argument("--server-pid", type=int, default=0,
                   help="测试服务进程 PID，用于检查非控制对象推流时 RSS 不增长")
    p.add_argument("--memory-seconds", type=float, default=8.0)
    args = p.parse_args()
    try:
        return asyncio.run(run(args))
    except AssertionError as e:
        print("FAIL:", e, file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
