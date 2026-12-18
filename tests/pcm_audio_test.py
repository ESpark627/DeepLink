# -*- coding: utf-8 -*-
"""WebSocket PCM 音频（无摄像头纯音频通道）纯本地回归测试。

不启动服务、不打开真实音频设备、不需要浏览器：
    .venv\\Scripts\\python.exe tests\\pcm_audio_test.py

覆盖：
  - 导入 server.app/webrtc 不加载 numpy/aiortc/av/psutil
  - 手机麦克风 PCM -> 播放器/试听：单声道->立体声 float32、峰值、8/24k 重采样
  - 电脑声音 float32(一维交错) -> int16 立体声 PCM -> WS 二进制帧：
    量程裁剪、24k 降采样、writer 发送 bytes
  - PCM 扬声器订阅只在 pcm_audio+speaker+非 legacy+无 PC 时启用；PC 存在/关闭时停
  - 关闭设备停止 PCM 任务并退订，不产生异常断连提醒
"""
import array
import asyncio
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.app import Server  # noqa: E402
from server.webrtc import DevicePeer  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


class Recorder:
    def __init__(self):
        self.frames = []

    def put(self, frame):
        self.frames.append(frame)


class FakeBroadcaster:
    def __init__(self):
        self.subs = []
        self.sub_sizes = []

    def subscribe(self, loop, maxsize=8):
        q = asyncio.Queue(maxsize=maxsize)
        self.subs.append(q)
        self.sub_sizes.append(maxsize)
        return q

    def unsubscribe(self, q):
        self.subs = [x for x in self.subs if x is not q]

    def publish(self, frame):
        for q in list(self.subs):
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                pass


class FakeSettings:
    def __init__(self, **values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class FakeServer:
    def __init__(self, **settings):
        values = {"speaker_latency_ms": 80, "monitor_enabled": False}
        values.update(settings)
        self.settings = FakeSettings(**values)
        self.devices = {}
        self.player = Recorder()
        self.monitor = Recorder()
        self.mic_level = 0.0
        self.broadcaster = FakeBroadcaster()
        self.alerts = []

    def notify_disconnect(self, peer, reason=""):
        self.alerts.append((peer, reason))
        return True

    async def _broadcast_devices(self):
        return None

    def sync_media_lifecycle(self):
        return None

    def mark_heavy_used(self):
        return None


class FakeWs:
    def __init__(self):
        self.bytes_sent = []
        self.text_sent = []

    async def send_bytes(self, data):
        self.bytes_sent.append(bytes(data))

    async def send_str(self, data):
        self.text_sent.append(data)

    async def close(self):
        return None


async def test_imports_light():
    print("== 1. 模块导入不加载重型依赖 ==")
    heavy = [m for m in ("numpy", "aiortc", "av", "psutil") if m in sys.modules]
    check("server.app 导入后无 numpy/aiortc/av/psutil", not heavy, heavy)


async def test_mic_feed():
    print("== 2. 手机麦克风 PCM -> 播放器/试听 ==")
    srv = FakeServer(monitor_enabled=False)
    ws = FakeWs()
    peer = DevicePeer(srv, ws, "pcm-1", "Phone", "Android")
    peer.features["mic"] = True
    raw = array.array("h", [0, 16384, -32768, 32767]).tobytes()
    peer.feed_pcm_audio(raw)
    check("PCM 一帧写入播放器", len(srv.player.frames) == 1, len(srv.player.frames))
    out = srv.player.frames[0]
    check("4 个单声道样本 -> 8 个 float32 立体声样本",
          len(out) == 8, list(out))
    check("立体声左右声道相等且量程正确",
          out[0] == out[1] == 0.0 and abs(out[2] - 0.5) < 1e-6 and
          out[3] == out[2] and out[4] == -1.0 and out[5] == -1.0,
          list(out))
    check("峰值电平约 1.0", abs(srv.mic_level - 1.0) < 1e-6, srv.mic_level)
    check("monitor_enabled=False 不送试听", srv.monitor.frames == [])

    srv.settings.values["monitor_enabled"] = True
    peer.feed_pcm_audio(raw)
    check("monitor_enabled=True 同步送试听", len(srv.monitor.frames) == 1)
    check("试听与播放器数据一致", srv.monitor.frames[0] == out)

    peer.features["mic"] = False
    peer.feed_pcm_audio(raw)
    check("mic 关闭后忽略 PCM", len(srv.player.frames) == 2, len(srv.player.frames))
    peer.feed_pcm_audio(b"")
    check("空数据不崩溃", len(srv.player.frames) == 2)

    print("== 2b. 非 48k 设备重采样 ==")
    srv2 = FakeServer()
    peer2 = DevicePeer(srv2, FakeWs(), "pcm-2", "Phone", "Android")
    peer2.features["mic"] = True
    peer2.audio_rate = 24000
    srv2.player.frames.clear()
    peer2.feed_pcm_audio(array.array("h", [1000] * 480).tobytes())
    out2 = srv2.player.frames[-1] if srv2.player.frames else []
    check("24k 单声道 480 样本升到 48k 约 960 样本（立体声 1920）",
          len(out2) > 1500, len(out2))
    check("重采样后幅度仍约 1000/32768", out2 and abs(out2[0] - 1000 / 32768.0) < 0.01,
          out2[:2])


async def test_speaker_pcm():
    print("== 3. 电脑声音 float32 -> int16 PCM -> WS 二进制 ==")
    srv = FakeServer()
    ws = FakeWs()
    peer = DevicePeer(srv, ws, "pcm-3", "Phone", "Android")
    peer.pcm_audio = True
    peer.features["speaker"] = True
    peer.start_writer()
    await peer.sync_pcm_audio()
    check("PCM speaker 订阅 broadcaster", len(srv.broadcaster.subs) == 1)
    check("按 speaker_latency_ms(80) 队列约 4 帧", srv.broadcaster.sub_sizes == [4],
          srv.broadcaster.sub_sizes)
    check("启动 PCM speaker 任务", peer._pcm_task is not None and not peer._pcm_task.done())
    frame = array.array("f", [0.0, 0.0, 0.5, 0.5, -0.5, -0.5, 1.5, -1.5])
    srv.broadcaster.publish(frame)
    await asyncio.sleep(0.05)
    check("WS 收到一个二进制帧", len(ws.bytes_sent) == 1, len(ws.bytes_sent))
    if ws.bytes_sent:
        vals = struct.unpack("<8h", ws.bytes_sent[0])
        check("float32 立体声 -> int16 little-endian 裁剪正确",
              vals == (0, 0, 16383, 16383, -16383, -16383, 32767, -32767),
              vals)

    print("== 3b. 24k 设备降采样 ==")
    peer.audio_rate = 24000
    ws.bytes_sent.clear()
    srv.broadcaster.publish(array.array("f", [0.25, 0.25] * 8))
    await asyncio.sleep(0.05)
    got = ws.bytes_sent[-1] if ws.bytes_sent else b""
    check("24k 降采样后输出字节更短且为偶数", 0 < len(got) < 32 and len(got) % 2 == 0,
          len(got))

    print("== 4. 启用/停用条件 ==")
    peer.pc = SimpleNamespace()
    await peer.sync_pcm_audio()
    check("存在 WebRTC PC 时停止 PCM 订阅", srv.broadcaster.subs == [] and
          peer._pcm_q is None)
    peer.pc = None
    await peer.sync_pcm_audio()
    check("PC 关闭后重新订阅", len(srv.broadcaster.subs) == 1)
    peer.features["speaker"] = False
    await peer.sync_pcm_audio()
    check("speaker 关闭后停止 PCM 订阅", srv.broadcaster.subs == [])
    peer.features["speaker"] = True
    peer.pcm_audio = False
    await peer.sync_pcm_audio()
    check("非 PCM 模式不订阅", srv.broadcaster.subs == [])

    print("== 5. 关闭设备清理 ==")
    peer.pcm_audio = True
    peer.features["speaker"] = True
    await peer.sync_pcm_audio()
    srv.devices[peer.id] = peer
    await peer.close()
    check("close 后 pcm_audio=False", peer.pcm_audio is False)
    check("close 后取消 PCM 任务并退订", srv.broadcaster.subs == [] and
          (peer._pcm_task is None or peer._pcm_task.done()))
    check("异常 close 触发一次断连提醒", srv.alerts == [(peer, "连接异常断开")],
          srv.alerts)
    peer2 = DevicePeer(srv, FakeWs(), "pcm-4", "Phone", "Android")
    srv.devices[peer2.id] = peer2
    await peer2.close(expected=True)
    check("expected close 不触发断连提醒", len(srv.alerts) == 1, srv.alerts)
    await peer._stop_pcm_speaker()
    if peer._send_task is not None:
        peer._send_task.cancel()


async def main():
    await test_imports_light()
    await test_mic_feed()
    await test_speaker_pcm()
    print("\nPASS=%d FAIL=%d" % (len(PASS), len(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
