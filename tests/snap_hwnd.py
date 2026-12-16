# -*- coding: utf-8 -*-
"""按 hwnd 截取窗口画面（通用版）。用法: python snap_hwnd.py <hwnd十进制> [输出文件名]"""
import ctypes
import os
import sys
from ctypes import wintypes

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, root)
import clr_loader
import pythonnet

pythonnet.set_runtime(clr_loader.get_coreclr(
    runtime_config=os.path.join(root, "lib", "runtimeconfig.json")))
import clr
clr.AddReference(r"C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.0.19\System.dll")
clr.AddReference(r"C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.0.19\System.Drawing.dll")
clr.AddReference(r"C:\Program Files\dotnet\shared\Microsoft.WindowsDesktop.App\8.0.19\System.Drawing.Common.dll")
from System.Drawing import Bitmap, Graphics, Rectangle, CopyPixelOperation  # noqa: E402

hwnd = int(sys.argv[1])
user32 = ctypes.windll.user32


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


r = RECT()
user32.GetWindowRect(hwnd, ctypes.byref(r))
w, h = r.right - r.left, r.bottom - r.top
print("rect:", r.left, r.top, w, h)
bmp = Bitmap(w, h)
g = Graphics.FromImage(bmp)
g.CopyFromScreen(r.left, r.top, 0, 0, Rectangle(0, 0, w, h).Size, CopyPixelOperation.SourceCopy)
out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(root, "logs", "snap_hwnd.png")
os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
bmp.Save(out)
print("saved:", out)
