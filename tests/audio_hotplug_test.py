# -*- coding: utf-8 -*-
"""音频设备热插拔/本机试听稳定性回归测试（无需真实声卡）。

    .venv\\Scripts\\python.exe -X utf8 tests\\audio_hotplug_test.py
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="deeplink-audio-hotplug-")
os.environ["DEEPLINK_DATA_DIR"] = _TMP
os.environ["DEEPLINK_DISABLE_LHM"] = "1"
os.environ["DEEPLINK_SENSOR_HELPER_FILE"] = os.path.join(_TMP, "no-sensor-helper.json")

from server import audio_devices as ad  # noqa: E402
from server.app import Server  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


class FakePa:
    def __init__(self, devices=None, open_error=None):
        self.devices = devices or []
        self.open_error = open_error
        self.opened = []

    def get_wasapi_device_info_generator(self):
        return iter(self.devices)

    def open(self, **kwargs):
        self.opened.append(kwargs)
        if self.open_error:
            raise self.open_error
        raise RuntimeError("fake stream")


def fake_devices():
    return [
        {"index": 1, "name": "扬声器 (USB Headset)", "isLoopbackDevice": False,
         "maxOutputChannels": 2, "maxInputChannels": 0},
        {"index": 2, "name": "显示器 (HDMI Audio)", "isLoopbackDevice": False,
         "maxOutputChannels": 2, "maxInputChannels": 0},
        {"index": 3, "name": "CABLE Input (VB-Audio Virtual Cable)", "isLoopbackDevice": False,
         "maxOutputChannels": 2, "maxInputChannels": 0},
        {"index": 4, "name": "麦克风 (WO Mic Device)", "isLoopbackDevice": False,
         "maxOutputChannels": 0, "maxInputChannels": 1},
        {"index": 5, "name": "扬声器 (USB Headset) [Loopback]", "isLoopbackDevice": True,
         "maxOutputChannels": 0, "maxInputChannels": 2},
        {"index": 6, "name": "扬声器 (HDMI Audio) [Loopback]", "isLoopbackDevice": True,
         "maxOutputChannels": 0, "maxInputChannels": 2},
    ]


SNAP = (
    (0, "扬声器 (USB Headset)", "render-usb"),
    (0, "CABLE Input (VB-Audio Virtual Cable)", "render-cable"),
    (1, "麦克风 (WO Mic Device)", "capture-womic"),
)


def main():
    orig_list_outputs = ad.list_outputs
    orig_list_inputs = ad.list_inputs
    orig_new_pa = ad._new_pa
    orig_snapshot = ad.active_endpoint_snapshot
    orig_default = ad.default_output_id
    orig_monitor = ad.monitor_output_id
    try:
        print("== 1. 用 Core Audio 活动端点过滤 PortAudio 旧设备列表 ==")
        ad.active_endpoint_snapshot = lambda force=False: SNAP
        ad._new_pa = lambda: FakePa(fake_devices())
        outs = ad.list_outputs()
        ins = ad.list_inputs()
        out_names = [o["name"] for o in outs]
        in_names = [i["name"] for i in ins]
        check("已拔出的 HDMI 输出被过滤", "显示器 (HDMI Audio)" not in out_names, out_names)
        check("活动 USB 输出保留", "扬声器 (USB Headset)" in out_names, out_names)
        check("CABLE 输出未被过滤", "CABLE Input (VB-Audio Virtual Cable)" in out_names, out_names)
        check("已拔出的 HDMI 环回被过滤",
              "扬声器 (HDMI Audio)" not in [i for i in in_names if i],
              [(i["id"], i["name"], i["loopback"]) for i in ins])
        check("活动环回与麦克风保留",
              any(i["loopback"] and i["name"] == "扬声器 (USB Headset)" for i in ins) and
              any((not i["loopback"]) and i["name"] == "麦克风 (WO Mic Device)" for i in ins),
              [(i["id"], i["name"], i["loopback"]) for i in ins])

        print("== 2. 本机试听自动输出选择 ==")
        ad.default_output_id = lambda: "out-2"
        only_hdmi = [
            {"id": "out-1", "name": "CABLE Input (VB-Audio Virtual Cable)"},
            {"id": "out-2", "name": "显示器 (HDMI Audio)"},
            {"id": "out-4", "name": "扬声器 (Steam Streaming Speakers)"},
        ]
        check("只有 HDMI/虚拟设备时仍返回 HDMI（真实输出），不选 CABLE/虚拟",
              ad.monitor_output_id(only_hdmi) == "out-2")
        no_real = [o for o in only_hdmi if o["id"] != "out-2"]
        check("没有真实扬声器/耳机时返回 None，不会回落到 CABLE/虚拟声卡",
              ad.monitor_output_id(no_real) is None,
              ad.monitor_output_id(no_real))
        with_usb = only_hdmi + [{"id": "out-5", "name": "扬声器 (USB Headset)"}]
        check("USB 耳机优先于 HDMI 默认", ad.monitor_output_id(with_usb) == "out-5")

        print("== 3. AudioPlayer 打开失败/设备消失时重新选择 ==")
        ad.default_output_id = lambda: "out-2"
        ad.list_outputs = lambda: [{"id": "out-2", "name": "扬声器 (USB Headset)"}]
        ad.list_inputs = orig_list_inputs
        p = ad.AudioPlayer("out-1", fallback=lambda: None, buffer_ms=120,
                           guess_fallback=False)
        raised = None
        try:
            p._open()
        except Exception as e:
            raised = e
        check("试听目标消失且无其他真实输出：报错并清空目标，避免无限重试",
              raised is not None and p.target is None, f"{raised!r} target={p.target}")

        ad._new_pa = lambda: FakePa([], open_error=RuntimeError("device open failed"))
        ad.list_outputs = lambda: [
            {"id": "out-1", "name": "扬声器 (USB Headset)"},
            {"id": "out-2", "name": "扬声器 (USB Headset 2)"},
        ]
        p2 = ad.AudioPlayer("out-1", label="monitor", fallback=lambda: "out-2",
                            buffer_ms=120, guess_fallback=False)
        p2.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and p2.target != "out-2":
            time.sleep(0.05)
        p2.stop()
        check("试听打开失败后自动切换到备选真实输出",
              p2.target == "out-2", p2.target)

        print("== 3b. 本机试听欠载不再反复清空预缓冲 ==")
        p3 = ad.AudioPlayer("out-1", label="monitor", fallback=lambda: None,
                            buffer_ms=140, guess_fallback=False,
                            reprime_on_underrun=False)
        p3._primed = True
        p3._buf = b"\x00" * 8
        data, _ = p3._cb(None, 960, None, None)
        check("试听欠载后继续播放且保持已预热",
              p3._primed and len(data) == 960 * 2 * 4, (p3._primed, len(data)))
        p4 = ad.AudioPlayer("out-1", label="mic", fallback=lambda: None,
                            buffer_ms=140, guess_fallback=False)
        p4._primed = True
        p4._buf = b"\x00" * 8
        p4._cb(None, 960, None, None)
        check("主播放链路欠载仍重新预缓冲", p4._primed is False)

        print("== 4. 设备变化监听与刷新流程 ==")
        server = Server()
        calls = []
        server.request_audio_refresh = lambda reason="": calls.append(reason)
        server._check_audio_devices_once(SNAP)
        server._check_audio_devices_once(SNAP)
        check("首次快照只记录基线，不触发刷新", calls == [], calls)
        server._check_audio_devices_once(SNAP + ((0, "扬声器 (新耳机)", "render-new"),))
        check("端点集合变化触发一次刷新", len(calls) == 1, calls)
        server._check_audio_devices_once(SNAP + ((0, "扬声器 (新耳机)", "render-new"),))
        check("同一快照不重复触发刷新", len(calls) == 1, calls)

        class FakeComp:
            def __init__(self, name):
                self.name = name
                self.stopped = 0

            def stop(self):
                self.stopped += 1

        class FakeRT:
            pass

        rt = FakeRT()
        comps = {}
        for name in ("monitor", "mix", "player", "capture"):
            comps[name] = FakeComp(name)
            setattr(rt, name, comps[name])
        server._runtime = rt
        events = []
        orig_shutdown = ad.shutdown_audio
        ad.shutdown_audio = lambda: events.append("shutdown_audio")
        server.sync_media_lifecycle = lambda: events.append("sync")
        try:
            server._audio_refresh_worker("测试")
        finally:
            ad.shutdown_audio = orig_shutdown
        check("刷新时停止全部音频组件",
              all(c.stopped == 1 for c in comps.values()),
              {k: c.stopped for k, c in comps.items()})
        check("刷新时释放 PortAudio 设备缓存",
              events == ["shutdown_audio", "sync"], events)
        check("刷新完成后组件已摘除并复位刷新标记",
              server._audio_refreshing is False and
              all(getattr(rt, n) is None for n in comps) and
              server._audio_refresh_pending is False)

        print("== 5. 刷新期间事件循环调用不阻塞 ==")
        server2 = Server()
        called = []
        server2._sync_audio_runtime = lambda: called.append("sync")
        server2._audio_refreshing = True
        server2.sync_media_lifecycle()
        check("刷新期间 sync_media_lifecycle 直接返回", called == [], called)
        server2._audio_refreshing = False
        server2._explicit_full_until = 0.0
        server2.stop_status_async = lambda: called.append("stop_status")
        server2.sync_media_lifecycle()
        check("非刷新期间正常执行", called == ["sync", "stop_status"], called)
    finally:
        ad.list_outputs = orig_list_outputs
        ad.list_inputs = orig_list_inputs
        ad._new_pa = orig_new_pa
        ad.active_endpoint_snapshot = orig_snapshot
        ad.default_output_id = orig_default
        ad.monitor_output_id = orig_monitor
        try:
            shutil.rmtree(_TMP, ignore_errors=True)
        except Exception:
            pass

    print("\n===== SUMMARY =====")
    for name in FAIL:
        print("FAIL:", name)
    print(f"total={len(PASS) + len(FAIL)} passed={len(PASS)} failed={len(FAIL)}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
