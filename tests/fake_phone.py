"""模拟一台被控手机，用于无头联调：

    .venv\\Scripts\\python tests\\fake_phone.py --mic --speaker --cam --seconds 15
    .venv\\Scripts\\python tests\\fake_phone.py --url ws://192.168.1.5:8555/ws --code 1234

不传 --code 时自动读取项目根 config.json 的 pair_code。
"""
import argparse
import asyncio
import json
import sys
import time
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiortc import (AudioStreamTrack, RTCPeerConnection,
                    RTCSessionDescription, VideoStreamTrack)
from aiortc.mediastreams import VideoFrame

from server.webrtc import make_audio_frame   # noqa: E402

SR, CHUNK = 48000, 960


def default_code():
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return cfg.get("pair_code")
    except Exception:
        return None


class SineTrack(AudioStreamTrack):
    kind = "audio"

    def __init__(self, freq=440.0):
        super().__init__()
        self.freq = freq
        self._ts = 0

    async def recv(self):
        t = (np.arange(CHUNK) + self._ts) / SR
        tone = 0.08 * np.sin(2 * np.pi * self.freq * t)
        pcm = (np.column_stack([tone, tone]) * 32767.0).astype(np.int16)
        frame = make_audio_frame(pcm, self._ts, SR)
        self._ts += CHUNK
        return frame


class ColorTrack(VideoStreamTrack):
    kind = "video"

    def __init__(self, w=1280, h=720, fps=30):
        super().__init__()
        self.w, self.h, self.fps = w, h, fps
        self._n = 0

    async def recv(self):
        self._n += 1
        hue = int(self._n * 3) % 256
        img = np.zeros((self.h, self.w, 3), dtype=np.uint8)
        img[:, :, 0] = np.linspace(0, 255, self.w, dtype=np.uint8)
        img[:, :, 1] = hue
        img[:, :, 2] = 255 - hue
        x0 = (self._n * 14) % (self.w - 60)
        img[20:80, x0:x0 + 60] = 255            # 移动白块 = 时间戳
        frame = VideoFrame.from_ndarray(img, format="bgr24")
        frame.pts = self._n * (90000 // self.fps)
        frame.time_base = Fraction(1, 90000)
        return frame


async def run(args):
    import aiohttp
    counts = {"status": 0, "audio": 0, "errors": []}
    got_answer = False
    recv_task = []
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(args.url, timeout=10, heartbeat=10) as ws:
            await ws.send_json({"type": "hello", "name": "fake-phone",
                                "os": "test", "code": args.code})
            welcome = await ws.receive_json(timeout=8)
            print("welcome:", welcome)
            if not welcome.get("ok"):
                print("配对失败：需要正确的 4 位 code")
                return 1

            pc = RTCPeerConnection()
            features = {"mic": args.mic, "speaker": args.speaker, "cam": args.cam,
                        "monitor": True, "wakelock": False}
            # 与 web/app.js doSync 保持一致的 offer 结构：麦克风/摄像头各一条 sendonly 通道，
            # 「电脑声音→手机」单独一条 recvonly 音频通道（手机同时开麦+电脑声音时会有两条音频 m-line）
            if args.mic:
                pc.addTransceiver(SineTrack(args.freq), direction="sendonly")
            if args.cam:
                pc.addTransceiver(ColorTrack(), direction="sendonly")
            if args.speaker:
                pc.addTransceiver("audio", direction="recvonly")

            @pc.on("track")
            def on_track(track):
                print("收到远端音轨:", track.kind)
                if track.kind == "audio":
                    async def _recv_audio():
                        while True:
                            try:
                                await track.recv()
                                counts["audio"] += 1
                            except Exception:
                                break
                    t = asyncio.ensure_future(_recv_audio())
                    recv_task.append(t)
                    t.add_done_callback(lambda _t: None)

            offer = await pc.createOffer()
            await pc.setLocalDescription(offer)
            for _ in range(200):                # 等 ICE 收集完成(无 trickle)
                if pc.iceGatheringState == "complete":
                    break
                await asyncio.sleep(0.05)
            await ws.send_json({"type": "offer",
                                "sdp": {"type": "offer", "sdp": pc.localDescription.sdp},
                                "features": features})

            end = time.time() + args.seconds
            while time.time() < end:
                try:
                    msg = await asyncio.wait_for(ws.receive_json(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                t = msg.get("type")
                if t == "answer":
                    await pc.setRemoteDescription(
                        RTCSessionDescription(sdp=msg["sdp"]["sdp"], type="answer"))
                    got_answer = True
                    print("ANSWER OK, connectionState:", pc.connectionState)
                elif t == "ice":
                    try:
                        await pc.addIceCandidate(json.loads(msg["candidate"]))
                    except Exception:
                        pass
                elif t == "remote-toggle":
                    features[msg["feature"]] = bool(msg["enabled"])
                    print("remote-toggle:", msg["feature"], "->", msg["enabled"])
                    await ws.send_json({"type": "features", "features": dict(features)})
                elif t == "status":
                    counts["status"] += 1
                    st = msg.get("status") or {}
                    cpu, gpu, fans = st.get("cpu", {}), st.get("gpu", {}), st.get("fans", [])
                    print(f"status#{counts['status']} cpu={cpu.get('temp')}°C "
                          f"load={cpu.get('load')}% gpu={gpu.get('temp')}°C fans={len(fans)}")
                elif t == "error":
                    counts["errors"].append(msg["message"])
                    print("SERVER ERROR:", msg["message"])
                if got_answer and pc.connectionState == "failed":
                    print("ICE/DTLS 连接失败")
                    break

            print(f"完成。收到 status {counts['status']} 条, 远端音频帧 {counts['audio']} 帧, "
                  f"错误 {len(counts['errors'])} 条")
            await pc.close()
    return 0 if got_answer else 1


def main():
    p = argparse.ArgumentParser(description="DeepLink 模拟手机端")
    p.add_argument("--url", default="ws://127.0.0.1:8555/ws")
    p.add_argument("--code", default=default_code())
    p.add_argument("--mic", action="store_true", help="开启麦克风(会向虚拟声卡播放 440Hz 测试音)")
    p.add_argument("--speaker", action="store_true", help="接收电脑声音")
    p.add_argument("--cam", action="store_true", help="发送测试视频")
    p.add_argument("--freq", type=float, default=440.0)
    p.add_argument("--seconds", type=int, default=12)
    args = p.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
