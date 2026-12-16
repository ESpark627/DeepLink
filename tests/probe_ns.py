# -*- coding: utf-8 -*-
"""验证: 按路径 AddReference 加载共享框架程序集后, pythonnet 3.0.5 原生命名空间
导入 (import System.Drawing 等) 是否可用、类型是否可调用。可用则 dotnet.py 可弃用
命名空间垫片方案。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import clr_loader
import pythonnet

pythonnet.set_runtime(clr_loader.get_coreclr(
    runtime_config=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib", "runtimeconfig.json")))
import clr

root = r"C:\Program Files\dotnet"
paths = [
    (r"shared\Microsoft.NETCore.App", "System.dll"),
    (r"shared\Microsoft.NETCore.App", "System.Drawing.dll"),
    (r"shared\Microsoft.WindowsDesktop.App", "System.Drawing.Common.dll"),
]


def shared(app, name, major=8):
    base = os.path.join(root, app)
    vers = sorted(os.listdir(base), key=lambda v: [int(p) for p in v.split(".")])
    vers = [v for v in vers if v.split(".")[0] == str(major)] or vers
    return os.path.join(base, vers[-1], name)


for app, name in paths:
    p = shared(app, name)
    try:
        clr.AddReference(p)
        print("AddReference OK:", os.path.basename(p))
    except Exception as e:
        print("AddReference FAIL:", p, e)

clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Windows.Extensions")

print("assemblies:", len(clr.ListAssemblies(True)))

# 原生命名空间导入测试
try:
    import System.Drawing
    print("import System.Drawing OK")
    from System.Drawing import SizeF, Point, Color
    s = SizeF(96.0, 96.0)
    print("SizeF callable OK ->", s)
    p = Point(1, 2)
    print("Point callable OK ->", p)
    c = Color.FromArgb(255, 0, 0, 0)
    print("Color static OK ->", c)
except Exception as e:
    print("System.Drawing FAIL:", type(e).__name__, e)

try:
    import System.Windows.Forms
    from System.Windows.Forms import Form, FormWindowState
    print("import System.Windows.Forms OK, Form =", Form)
except Exception as e:
    print("System.Windows.Forms FAIL:", type(e).__name__, e)

try:
    from System.Drawing.Common import Icon  # 可能不在该命名空间
    print("Icon OK:", Icon)
except Exception as e:
    print("System.Drawing.Common/Icon FAIL:", type(e).__name__, e)

# 垫片 GetClrType 方案备用验证
try:
    from System import Type
    t = Type.GetType("System.Drawing.SizeF, System.Drawing, Version=8.0.0.0, Culture=neutral, PublicKeyToken=b03f5f7f11d50a3a")
    print("GetType ->", t)
    wt = clr.GetClrType(t) if hasattr(clr, "GetClrType") else None
    print("clr.GetClrType exists:", wt is not None)
    if wt is not None:
        s2 = wt(96.0, 96.0)
        print("GetClrType callable OK ->", s2)
except Exception as e:
    print("GetClrType probe FAIL:", type(e).__name__, e)
