# -*- coding: utf-8 -*-
"""提权传感器助手数据合并与状态文件回归测试。

不需要启动服务或管理员：
    .venv\\Scripts\\python.exe -X utf8 tests\\sensor_helper_test.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import sensor_helper as sh  # noqa: E402
from server.status import StatusCollector  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


class FakeHW:
    def __init__(self, hw_type, name, sensors):
        self.HardwareType = hw_type
        self.Name = name
        self.Sensors = sensors
        self.SubHardware = []

    def Update(self):
        pass


class FakeComputer:
    def __init__(self, hardware):
        self.Hardware = hardware


class StubFrequency:
    def read_clocks(self):
        return []


def sensor(st, name, value):
    return SimpleNamespace(SensorType=st, Name=name, Value=value)


def test_status_file_env():
    print("== 1. 状态文件路径与新鲜度 ==")
    old = os.environ.get(sh.HELPER_FILE_ENV)
    with tempfile.TemporaryDirectory(prefix="deeplink-helper-test-") as td:
        path = Path(td) / "helper.json"
        os.environ[sh.HELPER_FILE_ENV] = str(path)
        try:
            check("环境变量可覆盖助手状态路径",
                  sh.helper_status_file() == path, sh.helper_status_file())
            path.write_text(json.dumps({"ok": True, "ts": time.time(), "fans": []}),
                            encoding="utf-8")
            data = sh.read_status(path)
            check("新鲜有效状态可读取", bool(data) and data["ok"] is True)
            check("过期状态被忽略",
                  sh.read_status(path, now=time.time() + sh.HELPER_MAX_AGE + 1) is None)
            path.write_text("{broken", encoding="utf-8")
            check("损坏 JSON 被忽略", sh.read_status(path) is None)
            path.write_text(json.dumps({"ok": False, "ts": time.time()}), encoding="utf-8")
            check("助手失败状态被忽略", sh.read_status(path) is None)
            path.unlink()
            check("缺失文件被忽略", sh.read_status(path) is None)
        finally:
            if old is None:
                os.environ.pop(sh.HELPER_FILE_ENV, None)
            else:
                os.environ[sh.HELPER_FILE_ENV] = old


def test_merge_sources():
    print("== 2. 传感器源合并 ==")
    local_temps = [
        {"id": "Cpu:CPU Package", "name": "Cpu CPU Package", "kind": "cpu", "value": None},
        {"id": "Gpu:GPU Core", "name": "Gpu GPU Core", "kind": "gpu", "value": 46.0},
    ]
    local_fans = [
        {"id": "Gpu:GPU Fan", "name": "Gpu GPU Fan", "rpm": 0.0},
    ]
    helper = {
        "ok": True, "ts": time.time(),
        "temps": [
            {"id": "Cpu:CPU Package", "name": "Cpu CPU Package", "kind": "cpu", "value": 48.2},
            {"id": "Mainboard:Temperature #1", "name": "Mainboard Temperature #1",
             "kind": "other", "value": 35.0},
        ],
        "fans": [
            {"id": "Gpu:GPU Fan", "name": "Gpu GPU Fan", "rpm": 999},
            {"id": "Mainboard:CPU Fan", "name": "Mainboard CPU Fan", "rpm": 1200},
            {"id": "Mainboard:CPU Fan", "name": "Mainboard CPU Fan", "rpm": 1300},
        ],
    }
    temps, fans = sh.merge_sensor_sources(local_temps, local_fans, helper)
    check("本地空温度由助手补齐",
          temps[0]["value"] == 48.2, temps[0])
    check("本地已有温度值不被覆盖",
          temps[1]["value"] == 46.0, temps[1])
    check("助手温度源被追加",
          any(x["id"] == "Mainboard:Temperature #1" for x in temps), temps)
    check("本地已有风扇值不被覆盖",
          fans[0]["rpm"] == 0.0, fans[0])
    check("助手 CPU 风扇被追加",
          [x for x in fans if x["id"] == "Mainboard:CPU Fan"][0]["rpm"] == 1200, fans)
    check("同 ID 不重复",
          len({x["id"] for x in fans}) == len(fans) and len(fans) == 2, fans)
    check("不修改调用方原始列表",
          len(local_fans) == 1 and local_fans[0]["rpm"] == 0.0, local_fans)
    check("无效值不覆盖本地空值",
          sh.merge_sensor_sources(
              [{"id": "x", "name": "x", "kind": "cpu", "value": None}], [],
              {"ok": True, "temps": [{"id": "x", "kind": "cpu", "value": "bad"}]})[0][0]["value"]
          is None)


def test_collector_merge():
    print("== 3. 状态采集合并助手源 ==")
    old = os.environ.get(sh.HELPER_FILE_ENV)
    with tempfile.TemporaryDirectory(prefix="deeplink-helper-test-") as td:
        path = Path(td) / "helper.json"
        os.environ[sh.HELPER_FILE_ENV] = str(path)
        try:
            path.write_text(json.dumps({
                "ok": True, "elevated": True, "ts": time.time(),
                "fans": [
                    {"id": "Mainboard:CPU Fan", "name": "Mainboard CPU Fan", "rpm": 1200},
                    {"id": "Gpu:GPU Fan", "name": "Gpu GPU Fan", "rpm": 888},
                ],
                "temps": [
                    {"id": "Cpu:CPU Package", "name": "Cpu CPU Package",
                     "kind": "cpu", "value": 48.2},
                ],
            }), encoding="utf-8")
            amd = FakeHW("GpuAmd", "Gpu", [
                sensor("Fan", "GPU Fan", 0.0),
                sensor("Temperature", "GPU Core", 46.0),
                sensor("Load", "D3D 3D", 26.28),
                sensor("Load", "GPU Memory", 0.0),
            ])
            col = StatusCollector(lib_dir=str(ROOT / "lib"))
            col._lhw_ok = True
            col._lhw = FakeComputer([amd])
            col._cpu_freq = StubFrequency()
            col._read_acpi = lambda: None
            col._tick(True)
            data = col.snapshot()
            check("助手 CPU 源被自动采用",
                  data["cpu"]["temp"] == 48.2 and
                  data["cpu"]["tempSource"] == "Cpu CPU Package", data["cpu"])
            check("状态含助手 CPU 风扇",
                  any(x["name"] == "Mainboard CPU Fan" and x["rpm"] == 1200
                      for x in data["fans"]), data["fans"])
            check("同 ID GPU 风扇只出现一次且保留本机 0 RPM",
                  len(data["fans"]) == 2 and
                  [x for x in data["fans"] if "GPU Fan" in x["name"]][0]["rpm"] == 0,
                  data["fans"])
            sensors = col.sensors()
            check("传感器源列表包含助手风扇",
                  any(x["name"] == "Mainboard CPU Fan" for x in sensors["fanSources"]),
                  sensors["fanSources"])
            old_ts = time.time() - sh.HELPER_MAX_AGE - 5
            path.write_text(json.dumps({"ok": True, "ts": old_ts, "fans":
                [{"id": "Mainboard:CPU Fan", "name": "Mainboard CPU Fan", "rpm": 1200}]}),
                encoding="utf-8")
            col._tick(False)
            check("过期助手数据回退到本地",
                  len(col.snapshot()["fans"]) == 1, col.snapshot()["fans"])
        finally:
            if old is None:
                os.environ.pop(sh.HELPER_FILE_ENV, None)
            else:
                os.environ[sh.HELPER_FILE_ENV] = old


def main():
    test_status_file_env()
    test_merge_sources()
    test_collector_merge()
    print("\nPASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED: " + ", ".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
