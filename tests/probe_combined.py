# -*- coding: utf-8 -*-
"""组合探测: LHM + System.Management(netcoreapp2.0 RID 真实现) 同进程共存,
看 Storage 组是否复活(硬盘温度) + WMI 各命名空间访问情况。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.dotnet import init_clr  # noqa: E402

clr = init_clr()
if clr is None:
    sys.exit(1)

sm_path = str(ROOT / "tmp_sm" / "sm47" / "runtimes" / "win" / "lib" / "netcoreapp2.0" / "System.Management.dll")
clr.AddReference(sm_path)
lib = str(ROOT / "lib")
if lib not in sys.path:
    sys.path.insert(0, lib)
clr.AddReference("HidSharp")
clr.AddReference("LibreHardwareMonitorLib")
from LibreHardwareMonitor.Hardware import Computer  # noqa: E402
from System.Management import ManagementObjectSearcher  # noqa: E402

print("== WMI cimv2 ==")
s = ManagementObjectSearcher("root\\cimv2", "SELECT Name FROM Win32_ComputerSystem")
for mo in s.Get():
    print("cimv2 ok:", mo["Name"])

print("== WMI root/wmi ACPI ==")
try:
    s2 = ManagementObjectSearcher("root\\Wmi", "SELECT * FROM MSAcpi_ThermalZoneTemperature")
    n = 0
    for mo in s2.Get():
        raw = int(mo["CurrentTemperature"])
        print(f"ACPI: {round(raw/10-273.15,1)} C (raw {raw})")
        n += 1
    if n == 0:
        print("no ACPI objects")
except Exception as e:
    print("ACPI FAIL:", type(e).__name__, str(e)[:200])

print("== LHM groups ==")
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
for h in c.Hardware:
    h.Update()
    print(f"[{h.HardwareType}] {h.Name}  (sub={len(h.SubHardware)})")
    for sn in h.Sensors:
        st = str(sn.SensorType)
        if st in ("Temperature", "Fan"):
            try:
                v = float(sn.Value)
            except Exception:
                v = None
            print(f"   {st}: {sn.Name} = {v}")
c.Close()
