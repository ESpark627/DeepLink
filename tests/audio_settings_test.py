"""音频设置/缓冲/Opus 编码器测试（v1.21）。

需要在独立测试服务上运行（默认 http://127.0.0.1:8780）：
    .venv\\Scripts\\python.exe tests\\audio_settings_test.py --url http://127.0.0.1:8780

覆盖：
- 新设置项 speaker_kbps / speaker_latency_ms 的默认值与 API/WS 广播
- PC 观察者和设备 welcome 都带 settings
- 设置值范围钳制，结束后恢复原设置
- AudioPlayer 缓冲可调、按帧截断旧数据
- TunableOpusEncoder 的码率参数确实改变编码输出字节率
- DevicePeer.handle_offer 会把扬声器编码器注入 sender，并按延迟设置广播/订阅队列
"""
import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.audio_devices import AudioPlayer, CHUNK  # noqa: E402
from server.app import MonitorPlayer, Server  # noqa: E402
from server.settings import Settings  # noqa: E402
from server.webrtc import DevicePeer, TunableOpusEncoder, make_audio_frame  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ((" :: " + str(detail)) if detail else ""))


class Client:
    def __init__(self, url, label):
        self.ws_url = url.replace("http", "ws", 1) + "/ws"
        self.label = label
        self.session = None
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

    async def wait_for(self, pred, timeout=5.0):
        end = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < end:
            for m in list(self.msgs):
                if pred(m):
                    return m
            await asyncio.sleep(0.05)
        return None

    async def close(self):
        if self._task:
            self._task.cancel()
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass
        if self.session:
            await self.session.close()


async def http(url, method="GET", body=None):
    async with aiohttp.ClientSession() as s:
        async with s.request(method, url, json=body) as r:
            try:
                data = await r.json()
            except Exception:
                data = None
            return r.status, data


def default_code():
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return str(cfg.get("pair_code") or "")
    except Exception:
        return ""


def test_objects():
    print("== 1. Settings / AudioPlayer / OpusEncoder ==")
    with tempfile.TemporaryDirectory() as d:
        s = Settings(Path(d) / "config.json")
        dct = s.as_dict()
        check("Settings 默认 speaker_latency_ms=80", s.get("speaker_latency_ms") == 80, s.get("speaker_latency_ms"))
        check("Settings 默认 speaker_kbps=256", s.get("speaker_kbps") == 256, s.get("speaker_kbps"))
        check("Settings.as_dict 暴露新音频键",
              dct.get("speaker_latency_ms") == 80 and dct.get("speaker_kbps") == 256, dct)

    p = AudioPlayer(label="test-unused")
    p.set_buffer_ms(60)
    check("AudioPlayer 60ms 缓冲字节数", p._maxlen == 3 * CHUNK * 2 * 4, p._maxlen)
    frame = np.zeros((CHUNK, 2), dtype=np.float32)
    for _ in range(9):
        p.put(frame)
    check("AudioPlayer 超出缓冲时丢旧数据", len(p._buf) == p._maxlen, len(p._buf))
    p.set_buffer_ms(300)
    check("AudioPlayer 300ms 缓冲字节数", p._maxlen == 15 * CHUNK * 2 * 4, p._maxlen)
    check("AudioPlayer 调大缓冲保留现有数据", len(p._buf) == 3 * CHUNK * 2 * 4, len(p._buf))

    # 抖动缓冲预填充：未攒够目标缓冲前输出静音，攒够才开始消耗；欠载后重新预填充。
    p.set_buffer_ms(60)
    p._buf = b""
    p._primed = False
    p.underruns = 0
    need = CHUNK * 2 * 4
    data, _cont = p._cb(None, CHUNK, None, 0)
    check("AudioPlayer 缓冲未满时输出静音", len(data) == need and data == b"\x00" * need and not p._primed)
    tone = np.full((CHUNK, 2), 0.25, dtype=np.float32)
    p.put(tone)
    p.put(tone)
    data, _cont = p._cb(None, CHUNK, None, 0)
    check("AudioPlayer 未攒满 60ms 仍不消耗数据",
          data == b"\x00" * need and len(p._buf) == 2 * need and not p._primed)
    p.put(tone)
    data, _cont = p._cb(None, CHUNK, None, 0)
    check("AudioPlayer 攒满缓冲后开始输出真实音频",
          p._primed and len(data) == need and data[:4] != b"\x00\x00\x00\x00" and len(p._buf) == 2 * need,
          (p._primed, len(p._buf)))
    data, _cont = p._cb(None, CHUNK, None, 0)
    check("AudioPlayer 预填充后继续消耗剩余缓冲", p._primed and len(p._buf) == need, len(p._buf))
    data, _cont = p._cb(None, CHUNK, None, 0)
    check("AudioPlayer 消耗最后一段缓冲", p._primed and len(p._buf) == 0, len(p._buf))
    data, _cont = p._cb(None, CHUNK, None, 0)
    check("AudioPlayer 欠载时输出剩余数据并重新预填充",
          len(data) == need and not p._primed and len(p._buf) == 0 and p.underruns == 1,
          (p._primed, p.underruns))
    p._buf = b""
    for _ in range(3):
        p.put(tone)
    p._cb(None, CHUNK, None, 0)
    check("AudioPlayer 重新预填充成功", p._primed)
    p.set_buffer_ms(120)
    check("AudioPlayer 调大缓冲后重新预填充", not p._primed)

    # 本机试听：独立抖动缓冲（不跟麦克风延迟一起压到 20ms），关闭不阻塞事件循环。
    check("试听缓冲独立下限 140ms", Server._monitor_buffer_ms(SimpleNamespace(settings={"latency_ms": 60})) == 140)
    check("试听缓冲上限 300ms", Server._monitor_buffer_ms(SimpleNamespace(settings={"latency_ms": 300})) == 300)
    mp = MonitorPlayer(lambda: None, lambda: None, buffer_ms=140)
    check("MonitorPlayer 保存试听缓冲", mp._buffer_ms == 140, mp._buffer_ms)

    class _FakePlayer:
        def __init__(self):
            self.calls = []

        def stop(self, wait=True):
            self.calls.append(wait)

    fp = _FakePlayer()
    mp.player = fp
    mp.stop(wait=False)
    check("MonitorPlayer 非阻塞停止", fp.calls == [False] and mp.player is None, fp.calls)

    def measure(kbps, frames=100):
        enc = TunableOpusEncoder(kbps=kbps, application="audio")
        opts_before = dict(enc.codec.options)
        rng = np.random.default_rng(12345)
        x = rng.uniform(-0.3, 0.3, (CHUNK, 2)).astype(np.float32)
        pcm = (x * 32767).astype(np.int16)
        total = 0
        for i in range(frames):
            packets, _pts = enc.encode(make_audio_frame(pcm, i * CHUNK))
            total += sum(len(v) for v in packets)
        return total * 8 / (frames * 0.02) / 1000.0, enc, opts_before

    r96, e96, _o96 = measure(96)
    r256, e256, o256 = measure(256)
    r510, e510, _o510 = measure(510)
    print("    实测码率(kbps): 96=%.1f 256=%.1f 510=%.1f" % (r96, r256, r510))
    check("OpusEncoder 应用配置码率/编码模式",
          e256.codec.bit_rate == 256000 and o256.get("application") == "audio",
          (e256.codec.bit_rate, o256))
    check("OpusEncoder 96kbps 实际输出接近目标", 40 <= r96 <= 180, round(r96, 1))
    check("OpusEncoder 256kbps 实际输出高于 96kbps", r256 > r96 * 1.5, (round(r96, 1), round(r256, 1)))
    check("OpusEncoder 510kbps 实际输出高于 256kbps", r510 > r256 * 1.25, (round(r256, 1), round(r510, 1)))
    e256.set_kbps(320)
    e256.reset()
    check("OpusEncoder reset 后保持新码率", e256.codec.bit_rate == 320000, e256.codec.bit_rate)


class FakeBroadcaster:
    def __init__(self):
        self.subscribed = []
        self.unsubscribed = []

    def subscribe(self, loop=None, maxsize=6):
        q = asyncio.Queue(maxsize=maxsize)
        self.subscribed.append((q, maxsize))
        return q

    def unsubscribe(self, q):
        self.unsubscribed.append(q)


async def test_offer_audio():
    from types import SimpleNamespace
    from aiortc import RTCPeerConnection

    print("== 2. DevicePeer offer 扬声器编码器/队列 ==")
    broadcaster = FakeBroadcaster()

    async def broadcast_devices():
        return None

    server = SimpleNamespace(
        settings={"speaker_kbps": 384, "speaker_latency_ms": 120},
        broadcaster=broadcaster,
        _broadcast_devices=broadcast_devices,
    )
    peer = DevicePeer(server, None, "audio-inject", "Audio Inject", "Test")
    client = RTCPeerConnection()
    try:
        client.addTransceiver("audio", direction="recvonly")
        offer = await client.createOffer()
        await client.setLocalDescription(offer)
        await peer.handle_offer(client.localDescription.sdp,
                                {"mic": False, "speaker": True}, seq=7)

        sent = []
        while not peer._send_q.empty():
            sent.append(json.loads(peer._send_q.get_nowait()))
        answer = next((m for m in sent if m.get("type") == "answer"), None)
        check("设备 Peer 生成 answer", bool(answer and answer.get("seq") == 7), answer)
        check("广播队列按 speaker_latency_ms=120 设置为 6 帧",
              bool(broadcaster.subscribed) and broadcaster.subscribed[0][1] == 6,
              [m for _, m in broadcaster.subscribed])

        senders = [s for s in peer.pc.getSenders()
                   if s.track is not None and s.track.kind == "audio"]
        sender = senders[0] if senders else None
        encoder = getattr(sender, "_RTCRtpSender__encoder", None) if sender else None
        check("扬声器 sender 已注入 TunableOpusEncoder",
              isinstance(encoder, TunableOpusEncoder), type(encoder).__name__)
        check("扬声器 Opus 码率/模式来自设置",
              bool(encoder and encoder.kbps == 384 and encoder.application == "audio"),
              (getattr(encoder, "kbps", None), getattr(encoder, "application", None)))
    finally:
        await peer._close_pc()
        await client.close()


async def test_server(base, code):
    print("== 3. Settings API / WS welcome / 广播 ==")
    pc = Client(base, "pc")
    dev = Client(base, "dev")
    baseline = None
    try:
        await pc.open()
        await pc.send({"type": "hello", "role": "pc", "name": "DeepLink PC", "os": "Windows"})
        w = await pc.wait_for(lambda m: m.get("type") == "welcome")
        check("PC 观察者 welcome ok", bool(w and w.get("ok") and w.get("role") == "pc"), w)
        check("PC welcome 带 settings 和扬声器新键",
              bool(w and isinstance(w.get("settings"), dict)
                   and w["settings"].get("speakerKbps") is not None
                   and w["settings"].get("speakerLatencyMs") is not None),
              (w or {}).get("settings"))

        status, state0 = await http(base + "/api/state")
        baseline = (state0 or {}).get("settings") or {}
        check("/api/state settings 暴露四项音频参数",
              all(k in baseline for k in ("opusKbps", "latencyMs", "speakerKbps", "speakerLatencyMs")), baseline)

        await dev.open()
        await dev.send({"type": "hello", "name": "Audio-Test-Device", "os": "Audio Test", "code": code})
        dw = await dev.wait_for(lambda m: m.get("type") == "welcome")
        check("设备 welcome ok 且带 settings",
              bool(dw and dw.get("ok") and (dw.get("settings") or {}).get("speakerKbps") is not None), dw)
        devices = ((await http(base + "/api/state"))[1] or {}).get("devices", [])
        check("测试设备已接入", any(d.get("name") == "Audio-Test-Device" for d in devices),
              [d.get("name") for d in devices])

        # 正常值 -> 广播给观察者和设备
        test_settings = {"speakerKbps": 384, "speakerLatencyMs": 120,
                         "opusKbps": 160, "latencyMs": 80}
        s, r = await http(base + "/api/settings", "POST", test_settings)
        check("POST 音频设置成功", s == 200 and r and r.get("ok"), r)
        check("响应包含新键", bool(r and r.get("settings", {}).get("speakerKbps") == 384
                                   and r["settings"].get("speakerLatencyMs") == 120), r)
        pm = await pc.wait_for(lambda m: m.get("type") == "settings"
                               and (m.get("settings") or {}).get("speakerKbps") == 384)
        dm = await dev.wait_for(lambda m: m.get("type") == "settings"
                                and (m.get("settings") or {}).get("speakerKbps") == 384)
        check("PC 观察者收到 settings 广播", bool(pm), pm)
        check("设备收到 settings 广播", bool(dm), dm)
        st = ((await http(base + "/api/state"))[1] or {}).get("settings", {})
        check("状态接口已更新四项音频设置",
              st.get("speakerKbps") == 384 and st.get("speakerLatencyMs") == 120
              and st.get("opusKbps") == 160 and st.get("latencyMs") == 80, st)

        # 上下界钳制
        s, r = await http(base + "/api/settings", "POST", {
            "speakerKbps": 999, "speakerLatencyMs": 999, "opusKbps": 1, "latencyMs": 1})
        got = (r or {}).get("settings", {})
        check("码率/延迟上界钳制", s == 200 and got.get("speakerKbps") == 510
              and got.get("speakerLatencyMs") == 300, got)
        check("码率/延迟下界钳制", got.get("opusKbps") == 16 and got.get("latencyMs") == 20, got)
    finally:
        if baseline:
            restore = {k: baseline.get(k) for k in
                       ("speakerKbps", "speakerLatencyMs", "opusKbps", "latencyMs")}
            s, r = await http(base + "/api/settings", "POST", restore)
            restored_ok = bool(s == 200 and all(
                (r or {}).get("settings", {}).get(k) == v for k, v in restore.items()
                if v is not None))
            check("恢复基线设置", restored_ok, (restore, r))
        await dev.close()
        await pc.close()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8780")
    ap.add_argument("--code", default=default_code())
    args = ap.parse_args()
    base = args.url.rstrip("/")
    test_objects()
    try:
        await test_offer_audio()
        await test_server(base, args.code)
    except Exception as e:
        check("异常", False, repr(e))
    print("PASS %d checks / %d failed" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
