# -*- coding: utf-8 -*-
"""探测 pythonnet 下 OperatingSystem.IsWindows / RuntimeInformation 与 System.Management 守卫"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.dotnet import init_clr, add_shims  # noqa: E402

clr = init_clr()
add_shims(clr)
from System import OperatingSystem, Environment  # noqa: E402
from System.Runtime.InteropServices import RuntimeInformation, OSPlatform  # noqa: E402

print("OperatingSystem.IsWindows():", OperatingSystem.IsWindows())
print("IsOSPlatform(Windows):", RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
print("FrameworkDescription:", RuntimeInformation.FrameworkDescription)
print("OSDescription:", RuntimeInformation.OSDescription)
