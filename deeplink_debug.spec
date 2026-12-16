# -*- mode: python ; coding: utf-8 -*-
# DeepLinkC 调试构建（控制台可见报错）
from PyInstaller.utils.hooks import collect_all

datas = [
    ("web", "web"),
    ("lib", "lib"),
]
binaries = []
hiddenimports = []

for pkg in ("webview", "pythonnet", "clr_loader", "winsdk", "pyvirtualcam"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter", "_tkinter", "unittest", "pydoc", "pydoc_data",
        "test", "tests", "doctest", "matplotlib", "pandas",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DeepLinkC",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon="assets\\deeplink.ico",
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DeepLinkC",
)
