# -*- coding: utf-8 -*-
"""麦克风轨道关闭后的 drain 回归测试（不需要启动服务）。

覆盖已知会导致 aiortc 无界队列增长的路径：
DevicePeer._mic_loop 因 features.mic 关闭而 break 时，必须停止接收器
或持续 drain 遥控轨道，否则未消费的音频帧会在内存中堆积。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.webrtc import DevicePeer  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


class FakeTrack:
    kind = "audio"

    def __init__(self, peer=None, wait_forever=False):
        self.peer = peer
        self.wait_forever = wait_forever
        self.recv_calls = 0

    async def recv(self):
        self.recv_calls += 1
        if self.wait_forever:
            await asyncio.sleep(3600)
        # 取到一帧后模拟客户端关闭麦克风：_mic_loop 应在处理前 break 并 drain。
        self.peer.features["mic"] = False
        return object()


class DummyPeer:
    def __init__(self, mic=True):
        self.features = {"mic": mic}
        self.server = SimpleNamespace(
            player=SimpleNamespace(put=lambda x: None),
            settings={},
            mic_level=0.0,
        )
        self.dropped = []

    async def _drop_track(self, track, pc=None):
        self.dropped.append((track, pc))


def test_toggle_off_drains():
    print("== 1. 采集中途关闭麦克风 ==")
    peer = DummyPeer(mic=True)
    track = FakeTrack(peer)
    asyncio.run(DevicePeer._mic_loop(peer, track, None))
    check("不再消费的麦克风轨道被 drain",
          len(peer.dropped) == 1 and peer.dropped[0][0] is track)
    check("不会继续读取后续音频帧", track.recv_calls == 1, track.recv_calls)


def test_off_at_start_drains():
    print("== 2. 进入采集时麦克风已关闭 ==")
    peer = DummyPeer(mic=False)
    track = FakeTrack(peer)
    asyncio.run(DevicePeer._mic_loop(peer, track, None))
    check("一开始就关闭也会 drain 轨道", len(peer.dropped) == 1)
    check("不读取任何音频帧", track.recv_calls == 0, track.recv_calls)


def test_cancel_does_not_drain_twice():
    print("== 3. 任务取消时交给外层统一收尾 ==")
    peer = DummyPeer(mic=True)
    track = FakeTrack(peer, wait_forever=True)

    async def run():
        task = asyncio.create_task(DevicePeer._mic_loop(peer, track, None))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    check("取消路径不另行 drain", len(peer.dropped) == 0)


def main():
    test_toggle_off_drains()
    test_off_at_start_drains()
    test_cancel_does_not_drain_twice()
    print("\nPASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED: " + ", ".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
