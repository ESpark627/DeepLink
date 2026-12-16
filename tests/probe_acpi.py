# -*- coding: utf-8 -*-
"""探测 ACPI 热区温度(用 pythonnet System.Management, 避开沙箱 CIM 限制)"""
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
from System.Management import ManagementObjectSearcher  # noqa: E402

try:
    searcher = ManagementObjectSearcher("root\\Wmi", "SELECT * FROM MSAcpi_ThermalZoneTemperature")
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
    print(f"ACPI query failed: {e}")
