# -*- coding: utf-8 -*-
"""Dump 全部 LibreHardwareMonitor 传感器（诊断温度/转速源，用法:
.venv\\Scripts\\python.exe -X utf8 tests\\dump_sensors.py）"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.dotnet import init_clr, add_shims  # noqa: E402

clr = init_clr()
if clr is None:
    print("pythonnet 不可用")
    sys.exit(1)
add_shims(clr)
lib = str(ROOT / "lib")
if lib not in sys.path:
    sys.path.insert(0, lib)
clr.AddReference("HidSharp")
clr.AddReference("LibreHardwareMonitorLib")
from LibreHardwareMonitor.Hardware import Computer  # noqa: E402

c = Computer()
c.IsCpuEnabled = True
c.IsGpuEnabled = True
c.IsMemoryEnabled = True
c.IsMotherboardEnabled = True
c.IsControllerEnabled = True
c.IsNetworkEnabled = True
c.IsStorageEnabled = True
c.IsPsuEnabled = True
c.IsBatteryEnabled = True
c.Open()


def walk(hw, depth=0):
    hw.Update()
    htype = str(hw.HardwareType)
    hname = str(hw.Name)
    sensors = []
    for s in hw.Sensors:
        try:
            v = float(s.Value)
        except Exception:
            v = None
        sensors.append((str(s.SensorType), str(s.Name), v))
    print("  " * depth + f"[{htype}] {hname}")
    for st, name, v in sensors:
        print("  " * (depth + 1) + f"{st:14s} {name:28s} = {v}")
    for sub in hw.SubHardware:
        walk(sub, depth + 1)


for h in c.Hardware:
    walk(h)
c.Close()
print("DONE")
