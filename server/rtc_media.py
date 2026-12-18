"""WebRTC 媒体层（延迟导入，避免设备连接/轮询时加载 aiortc/numpy）。

只在实际收到 offer/轨道时由 server.webrtc 按需导入。把 Opus 编码器、
AudioFrame 转换和广播音轨集中在这里，方便按需加载并保持测试接口稳定。
"""
import asyncio

import numpy

from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import AudioFrame, MediaStreamError

try:
    from aiortc.codecs.opus import OpusEncoder as _AiortcOpusEncoder
except Exception:  # pragma: no cover - 兼容未来 aiortc 结构变化
    _AiortcOpusEncoder = None

_OPUS_KBPS_DEFAULT = 256
_OPUS_KBPS_MIN = 16
_OPUS_KBPS_MAX = 510


def _opus_kbps(value):
    try:
        return max(_OPUS_KBPS_MIN, min(_OPUS_KBPS_MAX, int(round(float(value)))))
    except Exception:
        return _OPUS_KBPS_DEFAULT


if _AiortcOpusEncoder is not None:
    class TunableOpusEncoder(_AiortcOpusEncoder):
        """可配置码率/编码模式的 aiortc Opus 编码器。

        aiortc 1.17.x 的 RTCRtpSender 没有公开码率参数，且默认将音频固定为
        96 kbps / voip。覆盖 reset() 可以在每帧采样率、声道数不变的情况下
        应用设置；RTCRtpSender 换 track 时会再次调用 reset()，因此这里每次
        都重新写入码率与编码模式。
        """

        def __init__(self, kbps=_OPUS_KBPS_DEFAULT, application="audio"):
            self.kbps = _opus_kbps(kbps)
            self.application = application if application in ("audio", "voip") else "audio"
            super().__init__()

        def reset(self):
            super().reset()
            self.codec.bit_rate = self.kbps * 1000
            self.codec.options = {"application": self.application}

        def set_kbps(self, kbps):
            self.kbps = _opus_kbps(kbps)
            try:
                self.codec.bit_rate = self.kbps * 1000
            except Exception:
                pass
else:  # pragma: no cover
    class TunableOpusEncoder:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            raise RuntimeError("当前 aiortc 不支持 OpusEncoder")


def make_audio_frame(pcm, timestamp, sample_rate=48000):
    """构造 aiortc AudioFrame（av 19 的 from_ndarray 签名已变，用构造器+planes 兼容各版本）"""
    frame = AudioFrame(format="s16", layout="stereo", samples=pcm.shape[0])
    frame.planes[0].update(pcm.tobytes())
    frame.sample_rate = sample_rate
    frame.pts = timestamp
    return frame


def frame_to_pcm(frame):
    """收到的音频帧 -> float32 (frames, 2)，范围 [-1, 1]（兼容 packed/planar 与 int16/float 数据）"""
    arr = frame.to_ndarray()
    fmt = frame.format.name if frame.format is not None else ""
    planar = fmt.endswith("p")
    mono = frame.layout is not None and frame.layout.name == "mono"
    ch = 1 if mono else 2
    if planar:
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        if arr.shape[0] == ch:
            x = arr.T
        else:
            x = arr.reshape(-1, ch)
    else:
        flat = arr.reshape(-1)
        if ch == 1:
            x = numpy.stack([flat, flat], axis=1)
        else:
            n = (flat.size // 2) * 2
            x = flat[:n].reshape(-1, 2)
    x = x.astype(numpy.float32, copy=False)
    if x.size and float(numpy.max(numpy.abs(x))) > 2.0:
        x = x / 32768.0
    return numpy.ascontiguousarray(x, dtype=numpy.float32)


class BroadcastAudioTrack(MediaStreamTrack):
    """把 FrameBroadcaster 的 PCM 帧转为 WebRTC 音轨（按需拉帧，丢旧控延迟）"""
    kind = "audio"

    def __init__(self, queue, sample_rate=48000):
        super().__init__()
        self.q = queue
        self._sr = sample_rate
        self._ts = 0

    async def recv(self):
        while True:
            if self.readyState != "live":
                raise MediaStreamError("track ended")
            try:
                buf = self.q.get_nowait()
                break
            except asyncio.QueueEmpty:
                try:
                    buf = await asyncio.wait_for(self.q.get(), timeout=0.25)
                    break
                except asyncio.TimeoutError:
                    continue
        x = numpy.asarray(buf, dtype=numpy.float32)              # (samples, 2) 或交错一维
        if x.ndim == 1:
            x = x[:(x.size // 2) * 2].reshape(-1, 2)
        pcm = (numpy.clip(x, -1.0, 1.0) * 32767.0).astype(numpy.int16)
        frame = make_audio_frame(pcm, self._ts, self._sr)
        self._ts += pcm.shape[0]
        return frame
