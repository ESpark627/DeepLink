# -*- coding: utf-8 -*-
"""CPU 频率与 GPU 负载读取回归测试。

不需要启动服务或浏览器：
    .venv\\Scripts\\python.exe -X utf8 tests\\status_reading_test.py

覆盖：
- GPU Load 选择 D3D 引擎最大值（不被 GPU Memory 覆盖）；
- 无效的 LHM CPU Clock（None/0）不会覆盖有效频率；
- LHM 没有有效频率时使用 Windows 性能计数器 / psutil 回退；
- Windows PDH 频率源能返回当前的逻辑处理器频率。
"""
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 单元测试不读取本机正在运行的传感器助手文件，避免 hardwareSensors 断言受环境影响。
os.environ["DEEPLINK_SENSOR_HELPER_FILE"] = os.path.join(
    tempfile.gettempdir(), "deeplink-test-no-sensor-helper.json")

from server.cpu_freq import WindowsCpuFrequency  # noqa: E402
from server.gpu_load import WindowsGpuLoad, pick_gpu_utilization  # noqa: E402
from server.status import StatusCollector, pick_gpu_load  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


def sensor(st, name, value):
    return SimpleNamespace(SensorType=st, Name=name, Value=value)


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
        self.closed = 0

    def Close(self):
        self.closed += 1


class StubFrequency:
    def __init__(self, clocks):
        self.clocks = clocks

    def read_clocks(self):
        return self.clocks


class StubGpuLoad:
    def __init__(self, value):
        self.value = value

    def read(self):
        return self.value

    def close(self):
        pass


def collector_with(cpu_sensors, gpu_sensors, windows_clocks=None):
    cpu = FakeHW("Cpu", "Intel Test CPU", cpu_sensors)
    gpu = FakeHW("GpuAmd", "AMD Test GPU", gpu_sensors)
    col = StatusCollector(lib_dir=str(ROOT / "lib"))
    col._lhw_ok = True
    col._lhw = FakeComputer([cpu, gpu])
    col._cpu_freq = StubFrequency(windows_clocks or [])
    col._read_acpi = lambda: None
    return col


def test_gpu_load_selection():
    print("== 1. GPU Load 选择 ==")
    loads = [
        ("D3D 3D", 26.28),
        ("D3D Copy", 0.17),
        ("D3D Copy", 0.0),
        ("CPU Total", 98.0),
        ("GPU Core", 3.0),
        ("GPU Memory", 0.0),
    ]
    check("优先 D3D 引擎最大值", pick_gpu_load(loads) == 26.28, pick_gpu_load(loads))
    check("无 D3D 时退回 GPU Core",
          pick_gpu_load([("GPU Core", 8.5), ("GPU Memory", 0.0)]) == 8.5)
    check("GPU Memory 不被当成 GPU 负载",
          pick_gpu_load([("GPU Memory", 0.0)]) is None)
    check("忽略缺失值/无效值",
          pick_gpu_load([("D3D 3D", None), ("D3D Copy", "bad"), ("GPU Core", 4.0)]) == 4.0)


def test_lhm_clocks_and_gpu_load():
    print("== 2. 状态采集使用 LHM 有效数据 ==")
    col = collector_with(
        [
            sensor("Clock", "CPU Core #1", 3500.0),
            sensor("Clock", "CPU Core #2", None),
            sensor("Clock", "CPU Core #3", 0.0),
            sensor("Load", "CPU Total", 42.0),
        ],
        [
            sensor("Load", "D3D 3D", 26.28),
            sensor("Load", "GPU Core", 3.0),
            sensor("Load", "GPU Memory", 0.0),
            sensor("Temperature", "GPU Core", 46.0),
            sensor("SmallData", "GPU Memory Used", 1443.0),
            sensor("Load", "GPU Memory", 0.0),
        ],
        windows_clocks=[{"name": "核心1", "mhz": 4000}],
    )
    col._tick(True)
    data = col.snapshot()
    clocks = data["cpu"]["clocks"]
    check("有效 LHM CPU Clock 被保留",
          clocks == [{"name": "CPU Core #1", "mhz": 3500.0}], clocks)
    check("无效 CPU Clock 不显示 0MHz",
          all(c["mhz"] is not None and c["mhz"] > 0 for c in clocks), clocks)
    check("LHM GPU 负载保留", data["gpu"]["load"] == 26.3, data["gpu"])
    check("CPU 负载为有效百分比",
          0.0 <= data["cpu"]["load"] <= 100.0, data["cpu"]["load"])
    check("GPU 内存占用仍能读取", data["gpu"]["mem"] == 1.4, data["gpu"])
    check("GPU 温度仍能读取", data["gpu"]["temp"] == 46.0, data["gpu"])
    check("有温度传感器时 hardwareSensors=true",
          data.get("hardwareSensors") is True, data.get("hardwareSensors"))


def test_windows_gpu_load():
    print("== 3. Windows GPU Engine 负载汇总与回退 ==")
    samples = [
        ("pid_1_luid_0x0_0x1_phys_0_eng_0_engtype_3d", 10.0),
        ("pid_2_luid_0x0_0x1_phys_0_eng_0_engtype_3d", 5.0),
        ("pid_3_luid_0x0_0x1_phys_0_eng_0_engtype_copy", 40.0),
        ("pid_4_luid_0x0_0x1_phys_0_eng_0_engtype_copy", 70.0),
        ("_Total", 99.0),
    ]
    check("同一引擎的多个进程实例相加后取最忙引擎",
          pick_gpu_utilization(samples) == 100.0,
          pick_gpu_utilization(samples))
    check("忽略无效/负值/空数据",
          pick_gpu_utilization([("pid_1_x", None), ("pid_2_x", -1)]) is None)
    col = collector_with([], [])
    col._gpu_load = StubGpuLoad(57.34)
    col._tick(True)
    data = col.snapshot()
    check("LHM 无 GPU 负载时采用 Windows 回退",
          data["gpu"]["load"] == 57.3, data["gpu"])
    check("没有任何硬件温度/风扇/显存时 hardwareSensors=false",
          data.get("hardwareSensors") is False, data.get("hardwareSensors"))
    reader = WindowsGpuLoad()
    gpu_load = reader.read()
    if gpu_load is None:
        time.sleep(0.3)
        gpu_load = reader.read()
    reader.close()
    check("Windows GPU Engine 计数器可用且范围正确",
          gpu_load is not None and 0.0 <= gpu_load <= 100.0, gpu_load)


def test_windows_frequency_fallback():
    print("== 4. LHM 无频率时 Windows 回退 ==")
    col = collector_with(
        [sensor("Clock", "CPU Core #1", None), sensor("Clock", "CPU Core #2", 0.0)],
        [],
        windows_clocks=[{"name": "核心1", "mhz": 4000}, {"name": "核心2", "mhz": 3990}],
    )
    col._tick(True)
    clocks = col.snapshot()["cpu"]["clocks"]
    check("LHM 时钟无效时采用 Windows 动态频率",
          len(clocks) == 2 and clocks[0]["mhz"] == 4000, clocks)


def test_windows_pdh_reader():
    print("== 5. Windows CPU 频率读取器 ==")
    reader = WindowsCpuFrequency()
    clocks = []
    for _ in range(8):
        clocks = reader.read_clocks()
        if clocks:
            break
        time.sleep(0.2)
    reader.close()
    check("PDH 返回逻辑处理器频率",
          bool(clocks) and all(isinstance(c.get("mhz"), int) and c["mhz"] > 0 for c in clocks),
          clocks[:2])
    check("频率在合理范围（100..10000MHz）",
          bool(clocks) and all(100 <= c["mhz"] <= 10000 for c in clocks), clocks[:2])


class LifecycleCollector(StatusCollector):
    """只验证线程收尾：用假 Computer 记录 Close，跳过真实枚举/采集。"""

    def __init__(self):
        super().__init__(lib_dir=str(ROOT / "lib"), interval=0.05)
        self.computer = FakeComputer([])

    def _init_lhw(self):
        self._lhw = self.computer
        self._lhw_ok = True

    def _tick(self, first):
        pass


def test_status_collector_close():
    print("== 6. 状态采集器生命周期 ==")
    col = LifecycleCollector()
    col.start()
    started = col.is_alive()
    col.stop()
    time.sleep(0.1)
    check("采集线程能够启动", started)
    check("stop() 等待并终止采集线程", not col.is_alive())
    check("采集线程退出时关闭 LHM Computer", col.computer.closed >= 1,
          col.computer.closed)


def main():
    test_gpu_load_selection()
    test_lhm_clocks_and_gpu_load()
    test_windows_gpu_load()
    test_windows_frequency_fallback()
    test_windows_pdh_reader()
    test_status_collector_close()
    print("\nPASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED: " + ", ".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
