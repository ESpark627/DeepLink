# -*- coding: utf-8 -*-
"""状态采集子进程回归测试（无界面、隔离数据目录）。

    .venv\\Scripts\\python.exe -X utf8 tests\\status_worker_test.py

覆盖：
- StatusClient 启动、首个快照、传感器源结构；
- 运行中 configure 更新采样间隔/温度源/风扇源；
- stop 后进程退出、快照清空、传感器标记不可用；
- 停止后可再次启动恢复采集。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="deeplink-status-worker-")
os.environ["DEEPLINK_DATA_DIR"] = _TMP
os.environ["DEEPLINK_DISABLE_LHM"] = "1"
os.environ["DEEPLINK_SENSOR_HELPER_FILE"] = os.path.join(
    _TMP, "no-sensor-helper.json")

from server.status_client import StatusClient  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


def main():
    client = StatusClient(interval=0.5, temp_source="auto", fan_source="auto")
    print("== 1. 启动与首个快照 ==")
    client.start()
    snap = client.wait_first(15.0)
    check("子进程运行中", client.is_alive())
    check("收到状态快照", isinstance(snap, dict) and bool(snap))
    if isinstance(snap, dict):
        check("cpu 字段", isinstance(snap.get("cpu"), dict))
        check("ram 字段", isinstance(snap.get("ram"), dict))
        check("net 字段", isinstance(snap.get("net"), dict))
        check("gpu 字段", isinstance(snap.get("gpu"), dict))
        check("ts 时间戳", isinstance(snap.get("ts"), (int, float)))
    sensors = client.sensors()
    check("sensors.available", sensors.get("available") is True)
    check("sensors.tempSources 列表", isinstance(sensors.get("tempSources"), list))
    check("sensors.fanSources 列表", isinstance(sensors.get("fanSources"), list))
    check("sensors.current", sensors.get("current") == {"tempSource": "auto", "fanSource": "auto"})

    print("== 2. 运行中修改配置 ==")
    client.configure(interval=2.0, temp_source="acpi", fan_source="fan-x")
    sensors = client.sensors()
    check("温度源/风扇源回显", sensors.get("current") == {"tempSource": "acpi", "fanSource": "fan-x"})
    check("采样间隔更新", abs(float(client._interval) - 2.0) < 1e-6)

    print("== 3. 停止与清理 ==")
    proc = getattr(client, "_proc", None)
    client.stop()
    check("停止后 is_alive False", client.is_alive() is False)
    check("停止后快照为 None", client.snapshot() is None)
    check("停止后 sensors.available False", client.sensors().get("available") is False)
    check("进程对象已退出", proc is None or proc.poll() is not None)

    print("== 4. 重启恢复 ==")
    client.start()
    snap2 = client.wait_first(15.0)
    check("重启后仍在运行", client.is_alive())
    check("重启后收到快照", isinstance(snap2, dict) and bool(snap2))
    check("重启后 sensors.available", client.sensors().get("available") is True)
    client.stop()
    check("二次停止成功", client.is_alive() is False)

    print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
