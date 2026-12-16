# -*- coding: utf-8 -*-
"""截取主窗口画面验证 WebView2 渲染正常。"""
import ctypes
import os
import sys
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import clr_loader
import pythonnet

pythonnet.set_runtime(clr_loader.get_coreclr(
    runtime_config=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib", "runtimeconfig.json")))
import clr
clr.AddReference(r"C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.0.19\System.dll")
clr.AddReference(r"C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.0.19\System.Drawing.dll")
clr.AddReference(r"C:\Program Files\dotnet\shared\Microsoft.WindowsDesktop.App\8.0.19\System.Drawing.Common.dll")
from System.Drawing import Bitmap, Graphics, Rectangle, CopyPixelOperation  # noqa: E402

user32 = ctypes.windll.user32
hwnd = user32.FindWindowW(None, "DeepLink深度连接")
print("hwnd =", hwnd)
if not hwnd:
    sys.exit(1)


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
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "main_window.png")
os.makedirs(os.path.dirname(out), exist_ok=True)
bmp.Save(out)
print("saved:", out)
