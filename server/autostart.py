"""Windows 开机自启（当前用户 Run 注册表项）与实例相关命令。"""
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("deeplink.autostart")

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _instance(instance=None):
    if instance is not None:
        return max(1, int(instance))
    try:
        return max(1, int(os.environ.get("DEEPLINK_INSTANCE", "1")))
    except Exception:
        return 1


def value_name(instance=None):
    i = _instance(instance)
    return "DeepLink" if i <= 1 else f"DeepLink-{i}"


def launch_command(instance=None):
    """注册表 Run 中保存的启动命令行（使用绝对路径并加引号）。"""
    i = _instance(instance)
    if getattr(sys, "frozen", False):
        cmd = f'"{sys.executable}"'
    else:
        root = Path(__file__).resolve().parent.parent
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            exe = pyw
        cmd = f'"{exe}" "{root / "main.py"}"'
    if i > 1:
        cmd += f" --instance {i}"
    return cmd


def is_enabled(instance=None):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                            winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, value_name(instance))
        return bool(value)
    except (FileNotFoundError, OSError):
        return False
    except Exception:
        return False


def set_enabled(enabled, instance=None):
    """写入/删除当前用户的 Run 值；失败抛出异常由调用方返回错误。"""
    import winreg
    name = value_name(instance)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                           winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, launch_command(instance))
        else:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
    log.info("开机自启已%s (%s)", "开启" if enabled else "关闭", name)
