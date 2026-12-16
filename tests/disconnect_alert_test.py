# -*- coding: utf-8 -*-
"""异常断连提醒（v1.24）回归测试。

纯本地、无需启动服务或浏览器：
    .venv\\Scripts\\python.exe tests\\disconnect_alert_test.py

覆盖设置默认值/API、主动关闭不提醒、30 秒去重、WebRTC failed、
WindowManager 的任务栏闪烁/系统音调用，以及网页开关与 i18n 接线。
"""
import asyncio
import ctypes
import json
import sys
import tempfile
import time
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gui.window import WindowManager  # noqa: E402
from server.app import SETTINGS_CAMEL, Server, _settings_camel  # noqa: E402
from server.legacy import LegacyPeer  # noqa: E402
from server.settings import Settings  # noqa: E402
from server.webrtc import DevicePeer  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


class DummySettings:
    def __init__(self, disconnect_alert=True):
        self.disconnect_alert = disconnect_alert

    def get(self, key, default=None):
        if key == "disconnect_alert":
            return self.disconnect_alert
        return default


def test_settings():
    print("== 1. 设置默认值、持久化与 API 映射 ==")
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "config.json"
        path.write_text(json.dumps({"pair_code": "1234"}), encoding="utf-8")
        old = Settings(path)
        check("旧配置缺少 disconnect_alert 时默认开启",
              old.get("disconnect_alert") is True, old.get("disconnect_alert"))
        check("as_dict 暴露 disconnect_alert",
              old.as_dict().get("disconnect_alert") is True, old.as_dict())
        check("SETTINGS_CAMEL 暴露驼峰键",
              SETTINGS_CAMEL.get("disconnect_alert") == "disconnectAlert")
        check("_settings_camel 返回 disconnectAlert",
              _settings_camel(old).get("disconnectAlert") is True,
              _settings_camel(old))
        old.set("disconnect_alert", False)
        again = Settings(path)
        check("关闭后重载仍为关闭",
              again.get("disconnect_alert") is False, again.get("disconnect_alert"))


class AlertServer:
    def __init__(self, disconnect_alert=True):
        self.settings = DummySettings(disconnect_alert)
        self.devices = {}
        self.alerts = []

    def notify_disconnect(self, peer, reason=""):
        self.alerts.append((peer, reason))
        return True

    async def _broadcast_devices(self):
        return None


def test_notify():
    print("== 2. notify_disconnect 回调/开关/去重/关闭 ==")
    srv = Server.__new__(Server)
    srv.settings = DummySettings(True)
    srv._alert_handler = None
    srv._shutting_down = False
    calls = []
    srv.set_alert_handler(lambda name, reason: calls.append((name, reason)))
    peer = SimpleNamespace(name="iPhone")
    check("默认开启时触发回调",
          srv.notify_disconnect(peer, "连接异常断开") is True, calls)
    check("回调参数包含设备名与原因",
          calls == [("iPhone", "连接异常断开")], calls)
    check("30 秒内同一设备二次事件不重复提醒",
          srv.notify_disconnect(peer, "音视频连接中断") is False, calls)
    peer._last_disconnect_alert_at = time.time() - 31
    check("冷却后可再次提醒",
          srv.notify_disconnect(peer, "再次断开") is True, calls)
    peer2 = SimpleNamespace(name="iPad")
    check("不同设备各自计时",
          srv.notify_disconnect(peer2, "连接异常断开") is True, calls)
    srv.settings = DummySettings(False)
    check("设置关闭时不提醒",
          srv.notify_disconnect(SimpleNamespace(name="off"), "x") is False, calls)
    srv.settings = DummySettings(True)
    srv._shutting_down = True
    check("服务关闭时不提醒",
          srv.notify_disconnect(SimpleNamespace(name="shutdown"), "x") is False, calls)
    srv._shutting_down = False
    srv.set_alert_handler(None)
    check("没有窗口回调时不提醒",
          srv.notify_disconnect(SimpleNamespace(name="nowindow"), "x") is False, calls)

    def boom(name, reason):
        raise RuntimeError("boom")

    srv.set_alert_handler(boom)
    check("回调抛异常不影响服务端",
          srv.notify_disconnect(SimpleNamespace(name="boom"), "x") is True, calls)


async def test_legacy_close():
    print("== 3. LegacyPeer expected 与异常关闭 ==")
    srv = AlertServer()
    p = LegacyPeer(srv, "legacy-1", "iPhone 5c", "iOS")
    srv.devices[p.id] = p
    await p.close()
    check("legacy 异常关闭触发提醒",
          srv.alerts == [(p, "连接异常断开")], srv.alerts)
    check("legacy 关闭后移出设备表", p.id not in srv.devices)
    await p.close()
    check("legacy 重复关闭不重复提醒", len(srv.alerts) == 1, srv.alerts)
    p2 = LegacyPeer(srv, "legacy-2", "旧浏览器", "iOS")
    srv.devices[p2.id] = p2
    await p2.close(expected=True)
    check("legacy 主动离开/踢出不提醒", srv.alerts == [(p, "连接异常断开")],
          srv.alerts)
    check("legacy 主动 close 仍移出设备表", p2.id not in srv.devices)


async def test_device_close():
    print("== 4. DevicePeer expected 与异常关闭 ==")
    srv = AlertServer()
    p = DevicePeer(srv, None, "dev-1", "Android", "Android")
    srv.devices[p.id] = p
    await p.close()
    check("现代设备异常关闭触发提醒",
          srv.alerts == [(p, "连接异常断开")], srv.alerts)
    check("现代设备关闭后移出设备表", p.id not in srv.devices)
    p2 = DevicePeer(srv, None, "dev-2", "iPhone", "iOS")
    srv.devices[p2.id] = p2
    await p2.close(close_ws=True, expected=True)
    check("被顶替/主动踢出不提醒", len(srv.alerts) == 1, srv.alerts)
    check("被顶替设备仍被移除", p2.id not in srv.devices)


class FakeOfferPC:
    def __init__(self):
        self.handlers = {}
        self.connectionState = "new"
        self.iceGatheringState = "complete"
        self.localDescription = SimpleNamespace(type="answer", sdp="v=0")
        self.closed = False

    def on(self, event):
        def decorator(fn):
            self.handlers[event] = fn
            return fn

        return decorator

    async def setRemoteDescription(self, desc):
        self.remote = desc

    async def createAnswer(self):
        return SimpleNamespace(type="answer", sdp="v=0")

    async def setLocalDescription(self, desc):
        self.localDescription = desc

    async def close(self):
        self.closed = True


async def test_webrtc_failed():
    print("== 5. WebRTC 当前 PC failed 触发提醒 ==")
    srv = AlertServer()
    peer = DevicePeer(srv, None, "rtc-1", "Phone", "Android")
    with patch("server.webrtc.RTCPeerConnection", FakeOfferPC):
        await peer.handle_offer("v=0", {"mic": False, "speaker": False,
                                        "cam": False}, seq=1)
    pc = peer.pc
    check("handle_offer 建立当前 PC", isinstance(pc, FakeOfferPC), pc)
    pc.connectionState = "failed"
    await pc.handlers["connectionstatechange"]()
    check("WebRTC failed 触发提醒",
          srv.alerts == [(peer, "音视频连接中断")], srv.alerts)
    check("WebRTC failed 后丢弃当前 PC",
          peer.pc is None and pc.closed, (peer.pc, pc.closed))
    await pc.handlers["connectionstatechange"]()
    check("旧 PC 的重复失败事件不再提醒", len(srv.alerts) == 1, srv.alerts)


async def test_webrtc_disconnected():
    print("== 5b. WebRTC disconnected 宽限期与恢复 ==")
    srv = AlertServer()
    peer = DevicePeer(srv, None, "rtc-2", "Phone", "Android")
    with patch("server.webrtc.RTCPeerConnection", FakeOfferPC), \
            patch("server.webrtc.PC_DISCONNECT_GRACE", 0.02):
        await peer.handle_offer("v=0", {"mic": False, "speaker": False,
                                        "cam": False}, seq=1)
        pc = peer.pc
        pc.connectionState = "disconnected"
        await pc.handlers["connectionstatechange"]()
        await asyncio.sleep(0.05)
        check("WebRTC disconnected 超过宽限期后提醒",
              srv.alerts == [(peer, "音视频连接中断")], srv.alerts)

    srv2 = AlertServer()
    peer2 = DevicePeer(srv2, None, "rtc-3", "Phone", "Android")
    with patch("server.webrtc.RTCPeerConnection", FakeOfferPC), \
            patch("server.webrtc.PC_DISCONNECT_GRACE", 0.05):
        await peer2.handle_offer("v=0", {"mic": False, "speaker": False,
                                         "cam": False}, seq=1)
        pc2 = peer2.pc
        pc2.connectionState = "disconnected"
        await pc2.handlers["connectionstatechange"]()
        pc2.connectionState = "connected"
        await pc2.handlers["connectionstatechange"]()
        await asyncio.sleep(0.08)
        check("WebRTC 在宽限期内恢复时不提醒", srv2.alerts == [], srv2.alerts)


async def test_settings_post():
    print("== 6. /api/settings POST 提醒开关 ==")
    with tempfile.TemporaryDirectory() as d:
        srv = Server.__new__(Server)
        srv.settings = Settings(Path(d) / "config.json")
        srv._apply_audio_settings = lambda: None
        broadcasts = []

        async def broadcast():
            broadcasts.append(True)

        srv._broadcast_settings = broadcast

        class Req:
            def __init__(self, body):
                self.body = body

            async def json(self):
                return self.body

        resp = await srv._h_settings_post(Req({"disconnectAlert": False}))
        body = json.loads(resp.text)
        check("驼峰 POST 返回 disconnectAlert=False",
              resp.status == 200 and body.get("settings", {}).get("disconnectAlert") is False,
              body)
        check("驼峰 POST 已持久化关闭",
              srv.settings.get("disconnect_alert") is False,
              srv.settings.get("disconnect_alert"))
        resp = await srv._h_settings_post(Req({"disconnect_alert": "true"}))
        body = json.loads(resp.text)
        check("蛇形 POST 兼容并解析字符串 true",
              body["settings"].get("disconnectAlert") is True and
              srv.settings.get("disconnect_alert") is True, body)
        check("每次 POST 都广播设置", len(broadcasts) == 2, broadcasts)


def test_window_alert():
    print("== 7. WindowManager 提醒开关/闪烁/系统音 ==")
    wm = WindowManager.__new__(WindowManager)
    wm._quitting = False
    wm.settings = DummySettings(True)
    wm._main_hwnd = 0x1234
    calls = []
    wm._flash_taskbar = lambda: calls.append("flash")
    wm._play_alert_sound = lambda: calls.append("sound")
    check("开启时调用闪烁和系统音",
          wm.alert_disconnect("iPhone", "连接异常断开") is True and
          calls == ["flash", "sound"], calls)
    calls.clear()
    wm.settings = DummySettings(False)
    check("关闭时既不闪烁也不响",
          wm.alert_disconnect("iPhone") is False and calls == [], calls)
    wm.settings = DummySettings(True)
    wm._quitting = True
    check("退出过程中不提醒",
          wm.alert_disconnect("iPhone") is False and calls == [], calls)

    # 单独验证 _flash_taskbar 的 FLASHWINFO 标志与 ctypes 调用
    direct = WindowManager.__new__(WindowManager)
    direct._quitting = False
    direct._main_hwnd = 0x1234
    direct.settings = DummySettings(True)
    orig_windll = ctypes.windll
    flag_values = []

    class FakeUser32:
        def FlashWindowEx(self, info):
            obj = getattr(info, "_obj", None)
            flag_values.append(getattr(obj, "dwFlags", None))
            return 1

    class FakeWindll:
        user32 = FakeUser32()

    try:
        ctypes.windll = FakeWindll()
        direct._flash_taskbar()
    finally:
        ctypes.windll = orig_windll
    check("FlashWindowEx 使用 FLASHW_ALL|FLASHW_TIMERNOFG",
          flag_values == [0x0000000F], flag_values)

    # 单独验证系统音用 winsound.MessageBeep(MB_ICONEXCLAMATION)
    import sys as _sys
    old_winsound = _sys.modules.get("winsound")
    beeps = []
    fake_winsound = types.SimpleNamespace(
        MB_ICONEXCLAMATION=48,
        MessageBeep=lambda flag: beeps.append(flag))
    try:
        _sys.modules["winsound"] = fake_winsound
        direct._play_alert_sound()
    finally:
        if old_winsound is None:
            _sys.modules.pop("winsound", None)
        else:
            _sys.modules["winsound"] = old_winsound
    check("系统提示音使用 MessageBeep(MB_ICONEXCLAMATION)",
          beeps == [48], beeps)


def test_frontend_wiring():
    print("== 8. 前端开关与 i18n 接线 ==")
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    check("高级设置含 disconnect-alert-switch",
          'id="disconnect-alert-switch"' in html)
    check("开关标签为连接异常断开时提醒",
          "连接异常断开时提醒" in html)
    check("renderServerSettings 默认按开启渲染",
          "setCheck('disconnect-alert-switch', s.disconnectAlert !== false)" in js)
    check("开关 change 发送 disconnectAlert",
          "postSettings({ disconnectAlert: on }" in js)
    raw = (ROOT / "web" / "i18n-data.js").read_text(encoding="utf-8")
    obj = json.loads(raw.split("=", 1)[1].strip().rstrip(";"))
    label = "连接异常断开时提醒"
    check("i18n source 包含新开关文案", label in obj["source"])
    try:
        idx = obj["source"].index(label)
        check("9 种语言新文案数组对齐",
              all(len(arr) == len(obj["source"]) and arr[idx]
                  for arr in obj["data"].values()))
    except ValueError:
        check("9 种语言新文案数组对齐", False, "source 中找不到新文案")


async def main_async():
    await test_legacy_close()
    await test_device_close()
    await test_webrtc_failed()
    await test_webrtc_disconnected()
    await test_settings_post()


def main():
    test_settings()
    test_notify()
    asyncio.run(main_async())
    test_window_alert()
    test_frontend_wiring()
    print("\n通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项: " + "; ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
