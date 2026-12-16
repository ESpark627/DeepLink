# -*- coding: utf-8 -*-
"""探测 ACPI 热区温度——用 System.Management 8.0.0 (net8.0) 按路径加载,
反射取类型避开 pythonnet 命名空间歧义(LHM 绑 4.0.x, 我们绑 8.0.0)。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.dotnet import init_clr  # noqa: E402

clr = init_clr()
if clr is None:
    print("pythonnet 不可用")
    sys.exit(1)

path = str(ROOT / "lib" / "System.Management8.dll")
clr.AddReference(path)
import System  # noqa: E402

asm = None
for a in System.AppDomain.CurrentDomain.GetAssemblies():
    if a.GetName().Name == "System.Management" and a.GetName().Version.Major == 8:
        asm = a
        break
print("loaded:", asm.FullName if asm else "NOT FOUND")

searcher_t = asm.GetType("System.Management.ManagementObjectSearcher")
mo_t = asm.GetType("System.Management.ManagementObject")
print("types:", searcher_t, mo_t)

try:
    from System import Activator  # noqa: E402

    print("--- test root/cimv2 ---")
    s2 = Activator.CreateInstance(searcher_t, "root\\cimv2", "SELECT Name FROM Win32_ComputerSystem")
    for mo in s2.Get():
        print("cimv2 ok:", mo["Name"])

    print("--- test root/wmi ---")
    searcher = Activator.CreateInstance(
        searcher_t, "root\\Wmi", "SELECT * FROM MSAcpi_ThermalZoneTemperature")
    items = searcher.Get()
    n = 0
    for mo in items:
        try:
            raw = int(mo["CurrentTemperature"])
            c = round(raw / 10 - 273.15, 1)
            name = str(mo["InstanceName"])
            print(f"ACPI ThermalZone: {c} C (raw {raw}, name={name})")
            n += 1
        except Exception as e:
            print(f"item error: {e}")
    if n == 0:
        print("no ACPI thermal zone objects (主板未暴露或驱动未启用)")
except Exception as e:
    print(f"ACPI query failed: {type(e).__name__}: {e}")
