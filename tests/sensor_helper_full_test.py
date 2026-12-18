# -*- coding: utf-8 -*-
"""提权传感器助手完整状态链路测试（无界面、隔离文件）。

    .venv\\Scripts\\python.exe -X utf8 tests\\sensor_helper_full_test.py

覆盖：
- 助手文件含 status/sensors 时，主进程客户端不启动 --status-worker；
- 主进程按 temp_source/fan_source 重新选择传感器；
- 助手失效后回退到按需状态子进程；
- 真实 StatusCollector 生成的完整 payload 可写可读；
- run_sensor_helper 的采集循环能持续写入 status/sensors。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="deeplink-helper-full-")
os.environ["DEEPLINK_DATA_DIR"] = _TMP
os.environ["DEEPLINK_DISABLE_LHM"] = "1"
os.environ["DEEPLINK_SENSOR_HELPER_FILE"] = os.path.join(_TMP, "helper.json")
os.environ["DEEPLINK_SENSOR_HELPER_ALLOW_UNELEVATED"] = "1"

from server.status_client import StatusClient  # noqa: E402
from server import sensor_helper  # noqa: E402
from server.status import StatusCollector  # noqa: E402
from server.paths import LIB_DIR  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


def helper_path():
    return Path(os.environ["DEEPLINK_SENSOR_HELPER_FILE"])


def make_payload():
    now = time.time()
    return {
        "ok": True,
        "elevated": True,
        "pid": os.getpid(),
        "ts": now,
        "fans": [{"id": "Fan:CPU Fan", "name": "CPU Fan", "rpm": 1200}],
        "temps": [{"id": "Cpu:CPU Package", "name": "CPU Package",
                   "kind": "cpu", "value": 48.2}],
        "status": {
            "cpu": {"name": "Fake CPU", "temp": 99.0, "tempSource": "auto",
                    "tempSourceId": "auto", "load": 12.0, "clocks": []},
            "gpu": {"name": "Fake GPU", "temp": 41.0, "load": 2.0, "mem": 1.0},
            "ram": {"used": 4.0, "total": 16.0, "load": 25.0},
            "fans": [{"name": "CPU Fan", "rpm": 5}],
            "pcBattery": None,
            "net": {"up": 0.1, "down": 0.2},
            "sensorsOk": True,
            "sensorsErr": None,
            "hardwareSensors": False,
            "ts": now,
        },
        "sensors": {
            "tempSources": [
                {"id": "Cpu:CPU Package", "name": "CPU Package",
                 "kind": "cpu", "value": 48.2},
                {"id": "Gpu:GPU Core", "name": "GPU Core",
                 "kind": "gpu", "value": 41.0},
            ],
            "fanSources": [
                {"id": "Fan:CPU Fan", "name": "CPU Fan", "value": 1200},
                {"id": "Fan:GPU Fan", "name": "GPU Fan", "value": 0},
            ],
            "acpiOk": True,
            "current": {},
        },
    }


class FakeCollector:
    """替代真实 StatusCollector 的最小实现，供 run_sensor_helper 循环测试。"""
    def __init__(self, lib_dir, interval=1.0, settings_provider=None,
                 use_helper=True):
        self._ts = time.time()
        self._alive = False
        self._lock = threading.Lock()

    def start(self):
        self._alive = True
        self._stop = threading.Event()
        deadline = time.monotonic() + 2.0

        def tick():
            while not self._stop.is_set() and time.monotonic() < deadline:
                with self._lock:
                    self._ts = time.time()
                time.sleep(0.1)
            self._alive = False

        threading.Thread(target=tick, daemon=True).start()

    def snapshot(self):
        with self._lock:
            ts = self._ts
        return {"cpu": {"temp": 50.0, "tempSource": "CPU Package",
                        "tempSourceId": "Cpu:CPU Package", "load": 1.0,
                        "clocks": []},
                "gpu": {"name": "Fake GPU", "temp": 40.0, "load": 1.0,
                        "mem": 1.0},
                "ram": {"used": 1.0, "total": 8.0, "load": 12.5},
                "fans": [{"name": "CPU Fan", "rpm": 900}],
                "pcBattery": None, "net": {"up": 0.0, "down": 0.0},
                "sensorsOk": True, "sensorsErr": None,
                "hardwareSensors": True, "ts": ts}

    def sensors(self):
        return {
            "tempSources": [{"id": "Cpu:CPU Package", "name": "CPU Package",
                             "kind": "cpu", "value": 50.0}],
            "fanSources": [{"id": "Fan:CPU Fan", "name": "CPU Fan",
                            "value": 900}],
            "current": {"tempSource": "auto", "fanSource": "auto"},
            "acpiOk": False,
        }

    def is_alive(self):
        return self._alive

    def stop(self):
        self._alive = False
        if hasattr(self, "_stop"):
            self._stop.set()


def main():
    path = helper_path()
    path.write_text(json.dumps(make_payload(), ensure_ascii=False),
                    encoding="utf-8")

    print("== 1. 助手完整状态：主进程不启动 worker ==")
    client = StatusClient(interval=0.5, temp_source="auto", fan_source="auto")
    client.start()
    check("没有创建状态子进程", client._proc is None)
    check("助手有效时 is_alive", client.is_alive() is True)
    snap = client.snapshot()
    check("收到助手快照", isinstance(snap, dict))
    if isinstance(snap, dict):
        check("自动温度选择 CPU Package",
              snap["cpu"].get("temp") == 48.2
              and snap["cpu"].get("tempSourceId") == "Cpu:CPU Package",
              snap.get("cpu"))
        check("自动风扇选择全部",
              [f.get("rpm") for f in snap.get("fans", [])] == [1200, 0],
              snap.get("fans"))
        check("hardwareSensors 由助手源重新计算",
              snap.get("hardwareSensors") is True)
    sensors = client.sensors()
    check("助手传感器列表 available",
          sensors.get("available") is True
          and len(sensors.get("tempSources", [])) == 2
          and len(sensors.get("fanSources", [])) == 2)
    check("助手传感器 current",
          sensors.get("current") == {"tempSource": "auto", "fanSource": "auto"})

    print("== 2. 主进程按设置选择助手源 ==")
    client.configure(temp_source="Gpu:GPU Core", fan_source="Fan:CPU Fan")
    snap = client.snapshot()
    check("指定 GPU 温度源",
          snap["cpu"].get("temp") == 41.0
          and snap["cpu"].get("tempSource") == "GPU Core",
          snap.get("cpu"))
    check("指定 CPU 风扇源",
          snap.get("fans") == [{"name": "CPU Fan", "rpm": 1200}],
          snap.get("fans"))
    check("仍不启动 worker", client._proc is None)

    print("== 3. 助手失效后回退到按需 worker ==")
    path.unlink()
    time.sleep(0.6)
    check("助手缺失后 is_alive False", client.is_alive() is False)
    client.start()
    check("启动按需 worker", client._proc is not None and client.is_alive())
    snap = client.wait_first(20.0)
    check("worker 返回快照", isinstance(snap, dict) and bool(snap))
    check("worker sensors available", client.sensors().get("available") is True)
    client.stop()
    check("停止 worker 后 is_alive False", client.is_alive() is False)

    print("== 4. 真实采集器生成完整助手 payload ==")
    collector = StatusCollector(str(LIB_DIR), interval=0.2, use_helper=False)
    collector.start()
    first_ts = collector.snapshot().get("ts")
    deadline = time.monotonic() + 10.0
    while collector.is_alive() and time.monotonic() < deadline:
        if collector.snapshot().get("ts") != first_ts:
            break
        time.sleep(0.05)
    payload = sensor_helper._build_payload(collector)
    collector.stop()
    check("payload 含完整 status", isinstance(payload.get("status"), dict)
          and isinstance(payload["status"].get("cpu"), dict)
          and isinstance(payload["status"].get("ram"), dict))
    check("payload 含 sensors 清单",
          isinstance(payload.get("sensors"), dict)
          and isinstance(payload["sensors"].get("tempSources"), list)
          and isinstance(payload["sensors"].get("fanSources"), list))
    check("payload 保留旧格式 temps/fans",
          isinstance(payload.get("temps"), list)
          and isinstance(payload.get("fans"), list)
          and all("rpm" in f for f in payload.get("fans", [])))
    check("payload 可序列化写入", sensor_helper._write_status(path, payload))
    raw = sensor_helper.read_status(path)
    check("读回完整助手状态",
          isinstance(raw, dict) and isinstance(raw.get("status"), dict)
          and isinstance(raw.get("sensors"), dict))

    print("== 5. run_sensor_helper 循环写入 ==")
    path.unlink()
    orig_mutex = sensor_helper._acquire_mutex
    orig_close = sensor_helper._close_handle
    orig_elev = sensor_helper._is_elevated
    import server.status as status_mod
    orig_status_cls = status_mod.StatusCollector
    status_mod.StatusCollector = FakeCollector
    sensor_helper._acquire_mutex = lambda: (12345, "")
    sensor_helper._close_handle = lambda handle: None
    sensor_helper._is_elevated = lambda: False
    thread = threading.Thread(target=sensor_helper.run_sensor_helper,
                              name="fake-helper", daemon=True)
    try:
        thread.start()
        deadline = time.monotonic() + 8.0
        got = None
        while time.monotonic() < deadline:
            got = sensor_helper.read_status(path)
            if isinstance(got, dict) and isinstance(got.get("status"), dict):
                break
            time.sleep(0.05)
        check("助手循环写入 status/sensors",
              isinstance(got, dict) and isinstance(got.get("status"), dict)
              and isinstance(got.get("sensors"), dict))
        thread.join(timeout=4.0)
        check("助手采集线程退出后循环结束", not thread.is_alive())
    finally:
        status_mod.StatusCollector = orig_status_cls
        sensor_helper._acquire_mutex = orig_mutex
        sensor_helper._close_handle = orig_close
        sensor_helper._is_elevated = orig_elev
    print("== 6. 助手存在时采集器跳过本机 LHM ==")
    path.write_text(json.dumps(make_payload(), ensure_ascii=False),
                    encoding="utf-8")
    old_disable = os.environ.pop("DEEPLINK_DISABLE_LHM", None)
    try:
        collector2 = StatusCollector(str(LIB_DIR), interval=0.2,
                                     use_helper=True)
        collector2._init_lhw()
        check("不加载本机 LHM", collector2._lhw is None)
        check("标记为使用助手", collector2._lhw_skipped_for_helper is True)
        collector2.stop()
    finally:
        if old_disable is not None:
            os.environ["DEEPLINK_DISABLE_LHM"] = old_disable
    print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
