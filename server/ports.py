"""端口工具：浏览器"不安全端口"黑名单 + 端口自检/自动避让。

背景：Chromium / Edge / 安卓各家基于 Chromium 的浏览器会屏蔽一批历史协议端口
（net/base/port_util.cc 的 kRestrictedPorts），访问时直接报 ERR_UNSAFE_PORT，
页面上看起来就是"无法访问此网站 / 可能已永久移至新网址"。
服务端能监听、curl 能通，但浏览器打不开——所以必须在选端口时就拦住。

DeepLink 会同时占用 主端口(HTTP) 和 主端口+1(HTTPS)，两个都要避开黑名单。
"""
import random
import socket

# Chromium kRestrictedPorts 中 >=1024 的部分（http/https 常用范围）
BLOCKED_PORTS = {
    1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
    6665, 6666, 6667, 6668, 6669, 6697, 10080,
}
MIN_PORT = 1024
MAX_PORT = 65534   # 还需要为 HTTPS 留出 主端口+1


def port_problem(port):
    """检查主端口是否可用；可用返回 None，否则返回中文原因。"""
    try:
        p = int(port)
    except Exception:
        return "端口必须是数字"
    if p < MIN_PORT or p > MAX_PORT:
        return "端口需在 %d–%d 之间" % (MIN_PORT, MAX_PORT)
    if p in BLOCKED_PORTS:
        return "端口 %d 会被浏览器屏蔽（ERR_UNSAFE_PORT），打不开页面，请换一个（建议 8000–8999 之间）" % p
    if (p + 1) in BLOCKED_PORTS:
        return "主端口 %d 的 +1 安全端口 %d 会被浏览器屏蔽，请换一个主端口（建议 8000–8999 之间）" % (p, p + 1)
    return None


def safe_port(port, default=8555):
    """把被屏蔽/越界的端口换成可用的：优先回默认 8555，其次向后找。"""
    try:
        p = int(port)
    except Exception:
        p = default
    if port_problem(p) is None:
        return p
    if port_problem(default) is None:
        return default
    for cand in range(max(MIN_PORT, p + 1), MAX_PORT + 1):
        if port_problem(cand) is None:
            return cand
    return 8555


def _bindable(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def pick_free_port(host, port, tries=30):
    """启动时选一个真正能绑的端口；同时尽量保证 端口+1（HTTPS）也没被占。"""
    for cand in range(int(port), int(port) + tries):
        if port_problem(cand) is not None:
            continue
        if _bindable(host, cand) and _bindable(host, cand + 1):
            return cand
    return int(port)


def random_free_port(host, exclude=None, tries=300, low=10000, high=30000):
    """随机选一个主端口与 +1 都可用、且未被浏览器屏蔽的端口；找不到返回 None。"""
    try:
        exclude = int(exclude) if exclude is not None else None
    except Exception:
        exclude = None
    for _ in range(tries):
        cand = random.randint(low, high)
        if exclude is not None and cand == exclude:
            continue
        if port_problem(cand) is not None:
            continue
        if _bindable(host, cand) and _bindable(host, cand + 1):
            return cand
    return None
