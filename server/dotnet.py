"""pythonnet/CoreCLR 运行时引导 + LHM 兼容程序集加载。

本机装有多版本 .NET (CoreCLR 6/8/10)，但 pythonnet 3.x 的自动探测
会错误地选择 .NET Framework 路径并失败；多线程并发 import clr 也会
把 clr 模块初始化成残缺 stub（缺少 AddReference）。因此这里在第一次
使用前显式强制 CoreCLR，并全局只初始化一次。

用法：
    from .dotnet import init_clr, add_shims
    clr = init_clr()      # 失败返回 None，调用方应降级（传感器不可用）
    if clr:
        add_shims(clr)
"""
import logging
import os
import sys
import threading

from server.paths import LIB_DIR

log = logging.getLogger("deeplink.dotnet")

_INIT_LOCK = threading.Lock()
_INITIALIZED = False
_CLR = None

# pythonnet 3.x 的命名空间导入只支持“命名空间名 == 程序集名”的模块；
# 程序集 System.Windows.Extensions / System.Drawing.Common 的命名空间
# 与程序集名不一致，import 会得到空壳。pywebview(WinForms) 需要
# Microsoft.Win32.SystemEvents 与 System.Drawing.*，这里用代理模块兜底。
_NS_SHIMS = ("Microsoft.Win32", "System.Drawing")


def _install_namespace_shims():
    """把命名空间代理模块塞进 sys.modules（若 pythonnet 的空壳已存在则替换）"""
    import sys
    import types

    def make_shim(ns):
        mod = types.ModuleType(ns)

        def _getattr(name):
            import System
            for asm in System.AppDomain.CurrentDomain.GetAssemblies():
                try:
                    t = asm.GetType(f"{ns}.{name}", False)
                except Exception:
                    continue
                if t is not None:
                    return t
            raise AttributeError(f"module {ns!r} has no attribute {name!r}")

        mod.__getattr__ = _getattr
        return mod

    for ns in _NS_SHIMS:
        existing = sys.modules.get(ns)
        if existing is not None and getattr(existing, "_deeplink_shim", False):
            continue
        mod = make_shim(ns)
        mod._deeplink_shim = True
        sys.modules[ns] = mod


def _coreclr_root():
    for cand in (
        os.environ.get("DOTNET_ROOT"),
        r"C:\Program Files\dotnet",
        r"C:\Program Files (x86)\dotnet",
    ):
        if cand and os.path.isdir(cand):
            return cand
    return None


def _shared_dll(app, name, major=None):
    """在 shared/<app>/<版本>/ 下找指定 DLL 的完整路径。
    major 指定时优先选该主版本（与 runtimeconfig 对齐，避免把 10.x 的
    程序集载入 8.x 运行时导致版本不符加载失败）。"""
    root = _coreclr_root()
    if not root:
        return None
    base = os.path.join(root, "shared", app)
    if not os.path.isdir(base):
        return None
    try:
        vers = [d for d in os.listdir(base)
                if os.path.isdir(os.path.join(base, d))]
        vers.sort(key=lambda v: [int(p) for p in v.split(".")])
    except Exception:
        return None
    if major is not None:
        matched = [v for v in vers if v.split(".")[0] == str(major)]
        vers = matched or vers
    for v in reversed(vers):
        p = os.path.join(base, v, name)
        if os.path.isfile(p):
            return p
    return None


def _preload_framework(clr):
    """按路径显式加载共享框架里“程序集名 != 命名空间名”的关键程序集。

    实测: SystemEvents 在 NETCore.App 的 System.dll、Color/Point/Size
    在 System.Drawing.dll、Icon 在 WindowsDesktop 的
    System.Drawing.Common.dll。pythonnet 的按名 AddReference 对后两者
    会静默失败，必须给全路径。
    """
    targets = (
        ("Microsoft.NETCore.App", "System.dll"),
        ("Microsoft.NETCore.App", "System.Drawing.dll"),
        ("Microsoft.WindowsDesktop.App", "System.Drawing.Common.dll"),
    )
    for app, name in targets:
        path = _shared_dll(app, name, major=8)
        if not path:
            log.warning("找不到共享框架程序集 %s/%s", app, name)
            continue
        try:
            clr.AddReference(path)
            log.debug("已加载 %s", os.path.basename(path))
        except Exception as exc:
            log.warning("程序集加载失败 %s: %s", path, exc)
    # 名称与命名空间一致的按名加载即可
    for asm in ("System.Windows.Extensions",):
        try:
            clr.AddReference(asm)
        except Exception:
            log.debug("预加载 %s 失败（忽略）", asm)


def init_clr():
    """初始化 pythonnet 并返回 clr 模块；失败返回 None。线程安全、幂等。"""
    global _INITIALIZED, _CLR
    if sys.platform != "win32":
        return None
    with _INIT_LOCK:
        if _INITIALIZED:
            return _CLR
        _INITIALIZED = True
        try:
            import clr_loader
            import pythonnet

            root = _coreclr_root()
            if root:
                os.environ.setdefault("DOTNET_ROOT", root)
            # 自定义 runtimeconfig：同时引用 WindowsDesktop.App，
            # 否则 pywebview(WinForms) 与 LHM 需要的程序集无法解析。
            rt_cfg = str(LIB_DIR / "runtimeconfig.json")
            pythonnet.set_runtime(
                clr_loader.get_coreclr(runtime_config=rt_cfg))
            import clr

            if not hasattr(clr, "AddReference"):
                raise RuntimeError("clr 模块异常（缺 AddReference）")
            _preload_framework(clr)
            # 实测(probe_ns.py): 按路径 AddReference 后 pythonnet 原生命名空间
            # 导入即正常(System.Drawing/System.Windows.Forms 可 import 且类型可调用),
            # 命名空间垫片会遮蔽原生导入并返回不可调用的 RuntimeType, 故不再安装。
            for asm in ("System.Windows.Forms", "System.Windows.Extensions",
                        "System.Collections", "System.Reflection", "System.Threading"):
                try:
                    clr.AddReference(asm)
                except Exception:
                    log.debug("按名加载 %s 失败（忽略）", asm)
            _CLR = clr
            log.info("pythonnet CoreCLR 运行时就绪")
        except Exception as exc:
            log.warning("pythonnet 初始化失败，传感器/外设电量功能不可用: %s", exc)
            _CLR = None
        return _CLR


def add_shims(clr):
    """加载 lib\\ 下的 .NET 8+ 兼容程序集（LHM 在 CoreCLR 下必需）。"""
    lib_dir = str(LIB_DIR)
    # System.Management 只加载一个版本（同程序集名不能共存）
    shims = ["System.IO.Ports.dll"]
    for name in ("System.Management.dll", "System.Management7.dll"):
        if os.path.isfile(os.path.join(lib_dir, name)):
            shims.append(name)
            break
    for name in shims:
        path = os.path.join(lib_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            clr.AddReference(path)
            log.debug("已加载兼容程序集 %s", name)
        except Exception as exc:
            log.warning("程序集加载失败 %s: %s", name, exc)
