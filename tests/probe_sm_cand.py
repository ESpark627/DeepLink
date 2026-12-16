# -*- coding: utf-8 -*-
"""加载指定路径的 System.Management 候选并尝试构造 ManagementObjectSearcher。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.dotnet import init_clr  # noqa: E402

clr = init_clr()
if clr is None:
    sys.exit(1)
cand = sys.argv[1]
clr.AddReference(cand)
import System  # noqa: E402

asm = None
for a in System.AppDomain.CurrentDomain.GetAssemblies():
    n = a.GetName()
    if n.Name == "System.Management" and (a.Location or "").lower() == cand.lower():
        asm = a
        break
print("loaded:", asm.GetName().Version if asm else "NOT FOUND", "|", cand)
t = asm.GetType("System.Management.ManagementObjectSearcher")
from System import Activator  # noqa: E402
try:
    s = Activator.CreateInstance(t, "root\\cimv2", "SELECT Name FROM Win32_ComputerSystem")
    for mo in s.Get():
        print("RESULT OK:", mo["Name"])
        break
except Exception as e:
    inner = getattr(e, "InnerException", None)
    print(f"RESULT FAIL: {type(e).__name__}: {e}")
    if inner is not None:
        print(f"  inner: {inner.GetType().FullName}: {inner.Message}")
