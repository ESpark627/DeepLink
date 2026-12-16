"""多开实例编号（由 main.py 启动早期写入环境变量）。"""
import os


def current_id():
    try:
        return max(1, int(os.environ.get("DEEPLINK_INSTANCE", "1")))
    except Exception:
        return 1


def title_suffix(instance=None):
    i = int(instance or current_id())
    return "" if i <= 1 else f" #{i}"


def window_title(instance=None):
    return "DeepLink深度连接" + title_suffix(instance)
