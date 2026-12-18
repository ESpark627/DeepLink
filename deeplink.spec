# -*- mode: python ; coding: utf-8 -*-
# DeepLink PyInstaller 打包配置（onedir）
# 用法: .venv\Scripts\pyinstaller.exe --noconfirm deeplink.spec

from PyInstaller.utils.hooks import collect_all

datas = [
    ("web", "web"),
    ("lib", "lib"),
    ("assets", "assets"),
    # 游戏 FPS 采集器：官方 PresentMon 控制台版（MIT），运行时由
    # server/fps_collector.py 从 _internal/vendor/presentmon 定位并启动。
    # 仅作为数据文件随包分发，不注册服务、不写入系统目录。
    ("vendor/presentmon", "vendor/presentmon"),
]
binaries = []
hiddenimports = []
# aiortc 的 VideoFrame.to_image() 在运行期导入 Pillow；没有直接 import 语句，
# PyInstaller 不会自动收集，必须在打包配置里显式列出。
hiddenimports += ["PIL", "PIL.Image"]

# 带数据/依赖的包整体收集
for pkg in ("webview", "pythonnet", "clr_loader", "pyvirtualcam", "pycaw", "comtypes"):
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
    name="DeepLink",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets\\deeplink.ico",
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DeepLink",
)
