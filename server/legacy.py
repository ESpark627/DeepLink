"""HTTP 轮询/SSE 被控端会话。

给不支持 WebSocket/WebRTC 的老浏览器（例如 iPhone 5c 的 iOS 10.3 Safari）使用：
设备通过 HTTPS 轮询/POST 接收推送，不再依赖 wss:// 或 EventSource，也不会触发
自签证书在旧 Safari 上的 WebSocket 校验问题。它只提供配对、设备列表、状态与
监控面板；麦克风/扬声器/摄像头/防睡眠等能力不可用。
"""
import asyncio
import json
import time


class LegacyPeer:
    """与 DevicePeer 保持相同的最小接口，供服务器设备列表/广播/控制复用。"""

    legacy = True

    def __init__(self, server, device_id, name, os_name):
        self.server = server
        self.ws = None
        self.id = device_id
        self.name = name
        self.os = os_name
        self.pc = None
        # 旧浏览器无法使用实时音视频，也没有 Wake Lock
        self.features = {"mic": False, "speaker": False, "cam": False,
                         "monitor": True, "wakelock": False}
        self.cam_facing = "user"
        self.battery = None
        self.battery_note = None
        self.latency_ms = None
        self.last_seen = time.time()
        self.connected_at = time.time()
        self._q = asyncio.Queue(maxsize=256)
        self.polling = False
        self.last_poll_status_at = 0.0

    async def send(self, obj):
        try:
            self._q.put_nowait(json.dumps(obj, ensure_ascii=False))
        except Exception:
            pass

    async def close(self, close_ws=False, expected=False):
        removed = self.server.devices.pop(self.id, None)
        if removed is not None and not expected:
            self.server.notify_disconnect(self, "连接异常断开")
        try:
            self._q.put_nowait(None)
        except Exception:
            pass

    def as_dict(self, master=False):
        return {"id": self.id, "name": self.name, "os": self.os,
                "battery": self.battery, "batteryNote": self.battery_note,
                "latencyMs": self.latency_ms,
                "features": dict(self.features),
                "camFacing": self.cam_facing,
                "master": bool(master),
                "lastSeen": round(time.time() - self.last_seen, 1),
                "connectedAt": round(self.connected_at, 1),
                "legacy": True,
                "caps": {"rtc": False, "wakelock": False}}
