# -*- coding: utf-8 -*-
"""游戏帧率（FPS）采集后端。

通过 Intel PresentMon 控制台版（ETW，不注入/不 Hook 游戏进程）读取当前
游戏的 present 事件，按约 1 秒窗口计算帧率。设计目标：

- 只在检测到「当前游戏」时才启动 PresentMon，游戏退出/切走（保留若干秒后）
  立即终止子进程并清理 ETW 会话，空闲时不保留任何采集进程；
- 无游戏、刚启动探测、PresentMon 无输出/被反作弊或权限拦住、组件缺失时
  分别输出 ``no_game``/``probing``/``blocked``/``error``，绝不返回 ``--``；
- 对 PresentMon 输出格式、编码、行损坏、游戏退出等情况容错，不抛异常。

对外接口：
    FpsCollector(...).start() / snapshot(timeout=None) / close()
    default_sample()   # 新建一份 no_game 样本（供 fallback 使用）

快照 schema（固定，供主进程/前端使用，全部为可 JSON 序列化的纯数据）::

    {"state": "running"|"no_game"|"probing"|"blocked"|"error",
     "fps": float|None, "game": str|None,
     "source": "presentmon", "detail": str|None}

状态语义：
    running  有当前游戏且最近约 1 秒内采集到 present 事件
    probing  检测到疑似游戏，PresentMon 已启动但尚无足够帧/时间跨度
    blocked  疑似游戏在运行，但 PresentMon 无输出、已退出，或被权限/反作弊拦截
    no_game  没有当前游戏（空闲）
    error    采集器组件缺失或启动失败（例如随程序打包的 PresentMon 不存在）

游戏检测（见 ``_foreground_info`` / ``classify_foreground``）：
    读取前台窗口进程与窗口矩形（ctypes user32，不依赖 psutil/第三方库）：
    - 全屏/无边框全屏（覆盖整个显示器）或已最大化的、不在排除表内的进程，
      以及窗口面积占比达到阈值的普通窗口，视为疑似游戏；
    - 浏览器、资源管理器、聊天/视频/音乐/开发工具、启动器、DeepLink 自身等
      常见桌面进程在 ``EXCLUDED_PROCESSES`` 中排除，避免空闲常驻；
    - 全屏（强候选）无帧时会报 blocked；普通大窗口（弱候选）若持续无帧会被
      当作误报自动放弃，避免把普通窗口应用误报成「被反作弊拦截」；
    - 前台切到非游戏（如 alt-tab 到浏览器/桌面）时保留最近游戏
      ``hold_seconds``（默认 10 秒），期间先不启动新的采集；切回游戏或切到
      另一个全屏/最大化游戏则立即切换目标；
    - 可用环境变量 ``DEEPLINK_FPS_GAME_PROCESSES`` 追加白名单进程名
      （逗号分隔，如 ``mygame.exe``），白名单进程即使窗口较小也按游戏处理。

环境变量：
    DEEPLINK_FPS_DISABLE=1           禁用 FPS 采集（始终 no_game）
    DEEPLINK_PRESENTMON_PATH=...     指定 PresentMon 可执行文件（测试/替换）
    DEEPLINK_FPS_HOLD_SECONDS=10     前景切走后保留游戏的秒数
    DEEPLINK_FPS_GAME_PROCESSES=...  额外游戏进程白名单（逗号/分号分隔）

资源与权限说明：
    采集目标的选择：优先 ``--process_id <前台窗口进程 PID>``（最精确，且对
    不同账户/受保护进程仍可尝试跟踪）；若 2.2 秒内无帧且进程名已知，自动改用
    ``--process_name <exe>`` 再试（覆盖呈现进程与前台窗口进程不同、或多进程
    同名的游戏/Electron 类应用）；进程名不可读时只按 PID 采集。实测
    PresentMon 同时给出 --process_id 与 --process_name 时只按 PID 生效，
    因此这里分两次尝试。

    PresentMon 2.x 控制台版在 Windows 10 1809+ x64 运行；普通权限下需要当前
    用户属于 Performance Log Users（否则会报 access denied → blocked），以
    管理员身份运行（DeepLink 的提权传感器助手）时无需额外配置。非提升进程
    无法按名称/句柄跟踪其他账户或受保护进程，但按 PID 仍可跟踪同用户游戏。
    PresentMon 的 stdout 约每秒刷出一次（即使逐行解析也无法更早拿到数据），
    所以 FPS 刷新延迟约 1–2 秒；本模块以 PresentMon 的时间列计算帧率，以本地
    到达时间判断数据是否新鲜。
"""
from __future__ import annotations

import codecs
import collections
import csv
import ctypes
import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger("deeplink.fps")

#: PresentMon 版本与随程序分发的可执行文件名
PRESENTMON_VERSION = "2.6.1"
PRESENTMON_EXE_NAME = "PresentMon-%s-x64.exe" % PRESENTMON_VERSION
#: ETW 会话名；固定名称便于上次异常退出后由 --stop_existing_session 清理
PRESENTMON_SESSION = "DeepLinkFPS"
#: 跨进程互斥锁：避免提权助手与 fallback worker（或两个实例）同时占用 ETW 会话
MUTEX_NAME = "Local\\DeepLink_FpsCollector"

SOURCE = "presentmon"
STATES = ("running", "no_game", "probing", "blocked", "error")

FPS_DISABLE_ENV = "DEEPLINK_FPS_DISABLE"
PRESENTMON_PATH_ENV = "DEEPLINK_PRESENTMON_PATH"
FPS_HOLD_ENV = "DEEPLINK_FPS_HOLD_SECONDS"
FPS_GAMES_ENV = "DEEPLINK_FPS_GAME_PROCESSES"

DEFAULT_POLL_INTERVAL = 0.6
DEFAULT_HOLD_SECONDS = 10.0
DEFAULT_WINDOW_SECONDS = 1.0
DEFAULT_MIN_FPS_SPAN = 0.45
DEFAULT_STALE_AFTER = 2.5
DEFAULT_BLOCKED_AFTER = 3.5
DEFAULT_PROBE_SECONDS = 2.2
DEFAULT_RETRY_BASE = 5.0
DEFAULT_RETRY_MAX = 30.0
DEFAULT_DISMISS_TTL = 120.0

#: 窗口面积占所在显示器比例达到该值视为全屏（无边框全屏/接近铺满）
STRONG_AREA_RATIO = 0.92
#: 普通窗口达到该比例才视为疑似游戏（避免小工具类窗口误报）
MIN_AREA_RATIO = 0.20

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

#: 常见桌面/非游戏进程（小写、不含 .exe）。命中则直接判定不是游戏。
EXCLUDED_PROCESSES = frozenset({
    # 桌面 / 系统 / 外壳
    "explorer", "deeplink", "deeplinkhelper", "taskmgr", "regedit", "control",
    "systemsettings", "applicationframehost", "shellhost",
    "startmenuexperiencehost", "searchapp", "searchhost", "searchui",
    "widgetservice", "widgetboard", "lockapp", "logonui", "winlogon",
    "csrss", "smss", "services", "svchost", "dwm", "fontdrvhost", "sihost",
    "taskhostw", "runtimebroker", "textinputhost", "ctfmon", "conhost",
    "cmd", "powershell", "pwsh", "windowsterminal", "wt", "openconsole",
    "msedgewebview2", "webviewhost", "shellexperiencehost", "useroobebroker",
    "deepseek harness", "deepseek-harness", "electron",
    "compattelrunner", "mousocoreworker", "smartscreen", "securityhealthsystray",
    "securityhealthservice", "msmpeng", "nissrv", "vssvc", "dllhost",
    # 浏览器 / 网页应用
    "chrome", "msedge", "firefox", "opera", "brave", "vivaldi", "iexplore",
    "360se", "360chrome", "360chromex", "qqbrowser", "sogouexplorer",
    "ucbrowser", "quark", "arc", "yandex", "thorium", "waterfox", "palemoon",
    "maxthon", "2345explorer", "liebao", "centbrowser", "sleipnir",
    # 开发 / 终端 / 虚拟机
    "code", "code - insiders", "cursor", "windsurf", "devenv", "idea64",
    "pycharm64", "webstorm64", "goland64", "clion64", "rider64",
    "phpstorm64", "androidstudio64", "sublime_text", "notepad++", "notepad",
    "notepad3", "vim", "nvim", "gvim", "emacs", "eclipse", "python",
    "pythonw", "py", "idle", "jupyter", "git-bash", "mintty", "xshell",
    "putty", "mobaxterm", "winscp", "filezilla", "postman", "insomnia",
    "dbeaver", "navicat", "sqlyog", "ssms", "vmware", "vmplayer",
    "vmware-vmx", "virtualbox", "virtualboxvm", "qemu-system-x86_64",
    # 聊天 / 会议 / 远程
    "wechat", "weixin", "qq", "tim", "dingtalk", "feishu", "lark", "telegram",
    "discord", "slack", "teams", "ms-teams", "zoom", "tencentmeeting",
    "wemeetapp", "wemeet", "skype", "whatsapp", "line", "kook", "yy", "yylive",
    "voovmeeting", "sunloginclient", "todesk", "anydesk", "teamviewer",
    # 音乐 / 视频 / 播放器 / 录制
    "cloudmusic", "qqmusic", "kugou", "kuwo", "spotify", "itunes",
    "zunemusic", "zunevideo", "music.ui", "video.ui", "microsoft.media.player",
    "microsoft.zunemusic", "microsoft.zunevideo", "potplayermini64",
    "potplayermini", "potplayer64", "potplayer", "vlc", "mpc-hc64", "mpc-hc",
    "mpc-be64", "mpc-be", "mpv", "kmplayer", "kmp", "bilibili", "bilibilipc",
    "iqiyi", "qiyi", "youku", "douyin", "tiktok", "qqlive", "qqliveplayer",
    "uusee", "ppstream", "pptv", "obs64", "obs32", "obs", "streamlabs",
    "bandicam", "fraps", "action", "camtasia", "snippingtool", "snipaste",
    "sharex", "pixpin", "faststone", "photoviewer", "photos", "imageglass",
    "honeyview", "2345pic", "irfanview", "xnview", "mspaint", "paint",
    "paintdotnet", "krita", "photoshop", "gimp", "blender", "autocad",
    "solidworks", "3dsmax", "maya",
    # 办公 / 文档 / 压缩 / 文件
    "wps", "wpspdf", "winword", "excel", "powerpnt", "onenote", "outlook",
    "acrobat", "acrord32", "sumatrapdf", "foxit", "foxitreader", "foxitpdfreader",
    "winrar", "7zfm", "bandizip", "winzip", "totalcmd", "everything",
    "listary", "wox", "utools", "ditto", "winword", "calculator", "calc",
    "clock", "calendar", "mail", "store", "camera", "maps", "weather", "news",
    "wordpad", "write",
    # 游戏平台 / 启动器 / 硬件工具（它们也会出帧，但不是游戏本身）
    "steam", "steamwebhelper", "steamservice", "epicgameslauncher",
    "battle.net", "riotclient", "riotclientux", "upc", "ubisoftconnect",
    "ubisoftconnectlauncher", "galaxyclient", "goggalaxy", "eaapp",
    "eadesktop", "origin", "wegame", "tgp", "xboxapp", "gamingapp",
    "gamingservices", "gamingservicesnet", "msi afterburner", "rtss",
    "rivatuner", "hwinfo", "hwinfo64", "cpuz", "gpuz", "coretemp", "lghub",
    "logitech", "razer synapse", "razersynapse", "razer central", "icue",
    "corsair", "armoury crate", "armourycrate", "aurora", "openrgb",
    "fancontrol", "nvidia app", "nvidia share", "geforce experience",
    "amd software", "radeonsoftware", "wallpaper32", "wallpaper64",
    "translucenttb",
})


# ---------------------------------------------------------------------------
# 快照 schema
# ---------------------------------------------------------------------------

def make_sample(state="no_game", fps=None, game=None, detail=None):
    """构造一份符合固定 schema 的快照（纯 dict，可 JSON 序列化）。"""
    if state not in STATES:
        state = "error"
    value = None
    if state == "running" and fps is not None:
        try:
            value = float(fps)
        except (TypeError, ValueError):
            value = None
        if value is not None and (not math.isfinite(value) or value <= 0):
            value = None
    if state != "running" or value is None:
        if state == "running":
            state = "probing"
        value = None
    return {
        "state": state,
        "fps": value,
        "game": str(game) if game else None,
        "source": SOURCE,
        "detail": str(detail)[:64] if detail else None,
    }


def default_sample(detail=None):
    """新建一份 no_game 快照；每次返回新对象，调用方可安全修改。"""
    return make_sample("no_game", detail=detail)


# ---------------------------------------------------------------------------
# 进程名 / 编码 / CSV 解析（纯函数，便于单测）
# ---------------------------------------------------------------------------

def _basename(path):
    text = str(path or "").strip().strip('"')
    if not text:
        return ""
    text = text.replace("\\", "/")
    return text.rsplit("/", 1)[-1].strip()


def _proc_key(name):
    """进程名归一化：取 basename、转小写、去掉 .exe 后缀。"""
    base = _basename(name).lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base.strip()


def _env_truthy(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _env_float(name, default):
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    return value


def _split_csv_row(line):
    """把一行 CSV 切成字段；损坏行返回 None。"""
    if not line:
        return None
    try:
        rows = list(csv.reader([line]))
    except csv.Error:
        return None
    if not rows:
        return None
    return rows[0]


def make_incremental_decoder(first_chunk):
    """根据首个字节块判断 PresentMon 输出编码并返回增量解码器。

    实测 PresentMon 2.6.1：stdout 被管道读取时为 UTF-8/ASCII；重定向到文件
    或部分环境为 UTF-16LE（带 BOM）；--output_file 为 UTF-8 BOM。这里全部兼容，
    并对损坏字节做替换而不是抛异常。
    """
    head = bytes(first_chunk or b"")
    if head.startswith(b"\xff\xfe") or head.startswith(b"\xfe\xff"):
        return codecs.getincrementaldecoder("utf-16")(errors="replace")
    if head.startswith(b"\xef\xbb\xbf"):
        return codecs.getincrementaldecoder("utf-8-sig")(errors="replace")
    sample = head[:64]
    if len(sample) >= 8:
        even = sample[0::2]
        odd = sample[1::2]
        # NUL 集中在奇数位 → UTF-16LE；集中在偶数位 → UTF-16BE
        if odd.count(0) >= max(3, int(len(odd) * 0.6)) and even.count(0) <= 1:
            return codecs.getincrementaldecoder("utf-16-le")(errors="replace")
        if even.count(0) >= max(3, int(len(even) * 0.6)) and odd.count(0) <= 1:
            return codecs.getincrementaldecoder("utf-16-be")(errors="replace")
    return codecs.getincrementaldecoder("utf-8")(errors="replace")


#: 时间列优先级：TimeInMs（毫秒相对）→ TimeInSeconds（秒相对）→
#: CPUStartTimeInMs（毫秒相对）→ CPUStartQPCTimeInMs（绝对 QPC 毫秒）。
#: 注意：本模块不向 PresentMon 传 --qpc_time_ms，因此 TimeInSeconds 是秒。
_TIME_SPECS = (
    ("timeinms", 0.001, False),
    ("timeinseconds", 1.0, False),
    ("cpustarttimeinms", 0.001, False),
    ("cpustartqpctimeinms", 0.001, True),
)


def parse_header(line):
    """解析 PresentMon CSV 表头；不是表头返回 None。

    返回 ``{"columns": [...], "app": idx, "pid": idx, "time": idx|None,
    "time_scale": float, "time_absolute": bool}``，列名大小写不敏感、顺序任意，
    以便兼容 PresentMon 默认 / --v1_metrics / 未来增删列的输出。
    """
    fields = _split_csv_row(str(line or "").lstrip("\ufeff").strip())
    if not fields or len(fields) < 2:
        return None
    names = [str(f).strip() for f in fields]
    lower = [n.lower() for n in names]
    if "application" not in lower:
        return None
    pid = None
    for key in ("processid", "process_id", "pid"):
        if key in lower:
            pid = lower.index(key)
            break
    app = lower.index("application")
    time_col = None
    scale = 1.0
    absolute = False
    for key, sc, ab in _TIME_SPECS:
        if key in lower:
            time_col = lower.index(key)
            scale = sc
            absolute = ab
            break
    if pid is None and time_col is None and len(fields) < 4:
        return None
    return {
        "columns": names,
        "app": app,
        "pid": pid,
        "time": time_col,
        "time_scale": scale,
        "time_absolute": absolute,
    }


def parse_row(line, header):
    """按表头解析一行 PresentMon CSV；损坏/字段数不符返回 None。

    返回 ``{"app": str|None, "pid": int|None, "time": float|None}``；
    ``time`` 保留原始数值（未乘比例/未减基准），由调用方换算。
    """
    if not header:
        return None
    fields = _split_csv_row(str(line or "").rstrip("\r\n"))
    if fields is None:
        return None
    if len(fields) != len(header["columns"]):
        return None
    app = None
    idx = header.get("app")
    if idx is not None and idx < len(fields):
        app = fields[idx].strip()
    pid = None
    idx = header.get("pid")
    if idx is not None and idx < len(fields):
        raw = fields[idx].strip()
        try:
            pid = int(raw)
        except (TypeError, ValueError):
            pid = None
    time_val = None
    idx = header.get("time")
    if idx is not None and idx < len(fields):
        raw = fields[idx].strip()
        if raw and raw.upper() not in ("NA", "N/A", "NAN", "NULL", ""):
            try:
                value = float(raw)
            except (TypeError, ValueError):
                value = None
            if value is not None and math.isfinite(value):
                time_val = value
    return {"app": app, "pid": pid, "time": time_val}


def compute_fps(events, window_seconds=DEFAULT_WINDOW_SECONDS,
                min_span=DEFAULT_MIN_FPS_SPAN, arrival=False, now=None):
    """由 present 事件时间戳计算最近约 1 秒窗口的 FPS（四舍五入 1 位）。

    - 事件时间模式（arrival=False）：events 为 PresentMon 时间列（秒，单调
      递增）。取最后一个事件前 ``window_seconds`` 秒内的事件，按
      ``(n-1)/(t_last-t_first)`` 计算；时间跨度不足 ``min_span`` 返回 None
      （对应 probing）。
    - 到达时间模式（arrival=True）：PresentMon 输出格式变化导致没有可用时间
      列时的降级方案。events 为本地到达时间；统计 ``[now-window, now]`` 内
      的事件数并除以窗口长度（PresentMon 输出约每秒一批，按窗内计数仍能
      得到近似帧率）；历史不足一个窗口时返回 None。
    """
    if not events:
        return None
    if arrival:
        current = events[-1] if now is None else float(now)
        if current - events[0] < window_seconds:
            return None
        cut = current - window_seconds
        count = 0
        for ts in reversed(events):
            if ts >= cut:
                count += 1
            else:
                break
        if count < 2:
            return None
        fps = count / float(window_seconds)
    else:
        pts = list(events)
        last = max(pts)
        cut = last - window_seconds
        window = [ts for ts in pts if ts >= cut]
        if len(window) < 2:
            return None
        span = max(window) - min(window)
        if span < min_span or span <= 0:
            return None
        fps = (len(window) - 1) / span
    if not math.isfinite(fps) or fps <= 0:
        return None
    return round(float(fps), 1)


# ---------------------------------------------------------------------------
# Windows 前台窗口 / 进程探测（ctypes，无第三方依赖）
# ---------------------------------------------------------------------------

def _process_exe(pid):
    """返回进程可执行文件名（basename）；失败返回 None。"""
    pid = int(pid)
    if sys.platform == "win32":
        name = None
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
            k32.QueryFullProcessImageNameW.restype = ctypes.c_bool
            k32.QueryFullProcessImageNameW.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p,
                ctypes.POINTER(ctypes.c_ulong)]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = k32.OpenProcess(0x1000, False, pid)
            if handle:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = ctypes.c_ulong(len(buf))
                    if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                        name = _basename(buf.value)
                finally:
                    k32.CloseHandle(handle)
        except Exception:
            name = None
        if name:
            return name
    # 回退：psutil（项目已依赖；仅 ctypes 拿不到时使用）
    try:
        import psutil
        return _basename(psutil.Process(pid).name())
    except Exception:
        return None


def _foreground_info():
    """读取当前前台窗口信息；失败/无窗口返回 None。

    返回 ``{"pid": int, "exe": str|None, "fullscreen": bool,
    "maximized": bool, "area_ratio": float, "hwnd": int, "title": None}``。
    """
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
    except Exception:
        return None
    try:
        from ctypes import wintypes

        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetForegroundWindow.argtypes = []
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.IsZoomed.restype = wintypes.BOOL
        user32.IsZoomed.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        if user32.IsIconic(hwnd):
            return None
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_value = int(pid.value)
        if pid_value <= 0:
            return None
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        width = int(rect.right - rect.left)
        height = int(rect.bottom - rect.top)
        if width <= 0 or height <= 0:
            return None

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        mon_w = 0
        mon_h = 0
        try:
            mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            if mon:
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                    mon_w = int(mi.rcMonitor.right - mi.rcMonitor.left)
                    mon_h = int(mi.rcMonitor.bottom - mi.rcMonitor.top)
        except Exception:
            mon_w = mon_h = 0
        if mon_w <= 0 or mon_h <= 0:
            mon_w = int(user32.GetSystemMetrics(0)) or 1920
            mon_h = int(user32.GetSystemMetrics(1)) or 1080
        area_ratio = (float(width) * float(height)) / (float(mon_w) * float(mon_h))
        fullscreen = False
        try:
            mon = user32.MonitorFromWindow(hwnd, 2)
            if mon:
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                    tol = 2
                    fullscreen = (
                        abs(int(rect.left) - int(mi.rcMonitor.left)) <= tol
                        and abs(int(rect.top) - int(mi.rcMonitor.top)) <= tol
                        and abs(int(rect.right) - int(mi.rcMonitor.right)) <= tol
                        and abs(int(rect.bottom) - int(mi.rcMonitor.bottom)) <= tol)
        except Exception:
            fullscreen = False
        if not fullscreen and area_ratio >= 0.98:
            fullscreen = True
        maximized = bool(user32.IsZoomed(hwnd))
        return {
            "pid": pid_value,
            "exe": _process_exe(pid_value),
            "fullscreen": bool(fullscreen),
            "maximized": maximized,
            "area_ratio": round(min(area_ratio, 2.0), 4),
            "hwnd": int(hwnd),
            "title": None,
        }
    except Exception:
        log.debug("读取前台窗口失败", exc_info=True)
        return None


def _process_alive(pid):
    """进程是否存活：True=存活，False=已退出，None=无法判断（如受保护进程）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        k32.WaitForSingleObject.restype = ctypes.c_ulong
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
        handle = k32.OpenProcess(0x00100000 | 0x1000, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err in (5, 87):  # ACCESS_DENIED / INVALID_PARAMETER
                return None if err == 5 else False
            return None
        try:
            result = int(k32.WaitForSingleObject(handle, 0))
        finally:
            k32.CloseHandle(handle)
        if result == 0x00000102:  # WAIT_TIMEOUT → 仍存活
            return True
        if result == 0:  # WAIT_OBJECT_0 → 已退出
            return False
        return None
    except Exception:
        return None


def classify_foreground(info, extra_games=None, own_pid=None):
    """根据前台窗口信息判断是否像游戏；返回候选 dict 或 None。

    候选：``{"pid", "exe", "strong", "whitelisted", "hwnd"}``。
    strong=True 表示全屏/无边框全屏或白名单（无帧时报告 blocked）；
    strong=False 表示普通大窗口/最大化（无帧时先探测，超时按误报放弃）。
    """
    if not isinstance(info, dict):
        return None
    try:
        pid = int(info.get("pid") or 0)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if own_pid is not None and pid == int(own_pid):
        return None
    exe = _basename(info.get("exe"))
    key = _proc_key(exe)
    if key:
        if key in EXCLUDED_PROCESSES or key.startswith("deeplink") or "webview" in key:
            return None
    whitelist = set(extra_games or ())
    whitelisted = bool(key and key in whitelist)
    try:
        area = float(info.get("area_ratio") or 0.0)
    except (TypeError, ValueError):
        area = 0.0
    if not math.isfinite(area):
        area = 0.0
    fullscreen = bool(info.get("fullscreen"))
    maximized = bool(info.get("maximized"))
    strong = bool(fullscreen or area >= STRONG_AREA_RATIO or whitelisted)
    weak = bool(maximized or area >= MIN_AREA_RATIO)
    if not (strong or weak):
        return None
    if not key and not fullscreen:
        # 进程名不可读（如受保护进程）仅在全屏时按游戏处理
        return None
    return {
        "pid": pid,
        "exe": exe or None,
        "strong": strong,
        "whitelisted": whitelisted,
        "hwnd": info.get("hwnd"),
    }


# ---------------------------------------------------------------------------
# PresentMon 路径 / 会话 / 权限线索
# ---------------------------------------------------------------------------

def resolve_presentmon_executable(explicit=None):
    """定位 PresentMon 可执行文件；源码运行与 PyInstaller 冻结运行均支持。

    查找顺序：显式参数 → 环境变量 DEEPLINK_PRESENTMON_PATH → 冻结目录
    （sys._MEIPASS、exe 相邻目录、_internal）/ 源码仓库根目录下的
    ``vendor/presentmon/PresentMon-<version>-x64.exe``（或 PresentMon*.exe）。
    找不到返回 None。
    """
    if explicit:
        path = Path(str(explicit)).expanduser()
        return path if path.is_file() else None
    override = (os.environ.get(PRESENTMON_PATH_ENV) or "").strip()
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    roots = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
        try:
            exe_dir = Path(sys.executable).resolve().parent
        except Exception:
            exe_dir = Path(sys.executable).parent
        roots.extend([exe_dir, exe_dir / "_internal"])
    else:
        try:
            roots.append(Path(__file__).resolve().parent.parent)
        except Exception:
            roots.append(Path.cwd())
    for root in roots:
        folder = root / "vendor" / "presentmon"
        preferred = folder / PRESENTMON_EXE_NAME
        if preferred.is_file():
            return preferred
        if folder.is_dir():
            for pattern in ("PresentMon*-x64.exe", "PresentMon*.exe"):
                matches = sorted(folder.glob(pattern))
                for item in matches:
                    if item.is_file():
                        return item
    return None


def _logman_path():
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or ""
    if root:
        candidate = Path(root) / "System32" / "logman.exe"
        if candidate.is_file():
            return str(candidate)
    return "logman"


def stop_etw_session(session_name=PRESENTMON_SESSION):
    """停止指定 ETW 会话（PresentMon 被强杀后会话可能残留，需显式清理）。"""
    if not session_name:
        return
    kwargs = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  stdin=subprocess.DEVNULL, check=False)
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        subprocess.run([_logman_path(), "stop", str(session_name), "-ets"],
                       timeout=4.0, **kwargs)
    except Exception:
        log.debug("清理 ETW 会话失败: %s", session_name, exc_info=True)


def _permission_hint(lines):
    """从 PresentMon 输出中判断是否是权限/ETW 会话被拒；忽略无害的降权警告。"""
    parts = []
    for raw in lines or ():
        low = str(raw or "").strip().lower()
        if not low:
            continue
        if ("requires elevated privilege" in low
                or "short-running or started on another account" in low
                or "listed as '<unknown>'" in low
                or "terminate_on_proc_exit" in low):
            continue
        parts.append(low)
    text = " ".join(parts)
    if not text:
        return False
    markers = ("access denied", "access is denied", "failed to start trace",
               "trace session", "permission", "privilege", "elevat",
               "administrator", "0x80070005", "access_denied")
    return any(marker in text for marker in markers)


# ---------------------------------------------------------------------------
# 跨进程互斥锁（避免助手与 fallback worker 同时启动 ETW 会话）
# ---------------------------------------------------------------------------

def _acquire_named_mutex(name=MUTEX_NAME):
    """返回 (handle, error)；error 为空表示拿到锁，already_running 表示被占用。"""
    if sys.platform != "win32":
        return None, "unsupported"
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.CreateMutexW(None, False, name)
        if not handle:
            return None, "CreateMutexW failed"
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(handle)
            return None, "already_running"
        return handle, ""
    except Exception as exc:
        return None, str(exc)


def _close_named_mutex(handle):
    if not handle:
        return
    try:
        k32 = ctypes.WinDLL("kernel32")
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle(handle)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# FpsCollector
# ---------------------------------------------------------------------------

def _elapsed_since(target, now):
    """距目标开始采集的秒数；started_mono 恰好为 0.0 时也按 0 处理。"""
    started = target.get("started_mono")
    try:
        return float(now) - float(now if started is None else started)
    except (TypeError, ValueError):
        return 0.0


class FpsCollector:
    """游戏 FPS 采集器：后台轮询前台窗口，按需启动/停止 PresentMon。

    参数（均可选，主要供测试/调优）：
        executable          指定 PresentMon 路径（默认按 resolve_presentmon_executable）
        command_prefix      命令前缀（测试用；如 [python, fake_presentmon.py]）
        foreground_provider 返回前台窗口信息的函数（默认 _foreground_info）
        process_alive       进程存活探测函数（默认 _process_alive）
        popen_factory       创建子进程的函数（默认 subprocess.Popen）
        session_stopper     清理 ETW 会话的函数（默认 stop_etw_session）
        clock               单调时钟（默认 time.monotonic）
        poll_interval       前景轮询间隔（秒）
        hold_seconds        前台切走后保留游戏的秒数
        window_seconds      FPS 统计窗口（秒）
        min_fps_span        判定 running 所需的最小事件时间跨度（秒）
        stale_after         已有帧但超过该秒数无新行 → blocked
        blocked_after       启动后超过该秒数仍无帧 → blocked（强候选）
        probe_seconds       无帧探测超时：已知进程名时先从 PID 目标切到
                            --process_name 重试；弱候选之后按误报放弃
        retry_base/retry_max PresentMon 异常退出后的重试退避（秒）
        dismiss_ttl         被判定为误报的窗口再次探测的冷却时间（秒）
        session_name        ETW 会话名
        extra_games         额外游戏进程白名单（进程名，可带/不带 .exe）
        use_mutex           是否使用跨进程互斥锁（生产默认 True）
    """

    def __init__(self, *, executable=None, command_prefix=None,
                 foreground_provider=None, process_alive=None,
                 clock=None, popen_factory=None, session_stopper=None,
                 poll_interval=DEFAULT_POLL_INTERVAL,
                 hold_seconds=None, window_seconds=DEFAULT_WINDOW_SECONDS,
                 min_fps_span=DEFAULT_MIN_FPS_SPAN,
                 stale_after=DEFAULT_STALE_AFTER,
                 blocked_after=DEFAULT_BLOCKED_AFTER,
                 probe_seconds=DEFAULT_PROBE_SECONDS,
                 retry_base=DEFAULT_RETRY_BASE,
                 retry_max=DEFAULT_RETRY_MAX,
                 dismiss_ttl=DEFAULT_DISMISS_TTL,
                 session_name=PRESENTMON_SESSION,
                 extra_games=None,
                 use_mutex=True):
        self._explicit_exe = executable
        self._command_prefix = [str(x) for x in command_prefix] if command_prefix else None
        self._foreground_provider = foreground_provider
        self._process_alive_fn = process_alive
        self._clock = clock or time.monotonic
        self._popen_factory = popen_factory or subprocess.Popen
        self._session_stopper = session_stopper or stop_etw_session
        self._poll_interval = max(0.02, float(poll_interval))
        if hold_seconds is None:
            hold_seconds = _env_float(FPS_HOLD_ENV, DEFAULT_HOLD_SECONDS)
        self._hold_seconds = max(0.0, float(hold_seconds))
        self._window_seconds = max(0.1, float(window_seconds))
        self._min_fps_span = max(0.0, float(min_fps_span))
        self._stale_after = max(0.2, float(stale_after))
        self._blocked_after = max(0.2, float(blocked_after))
        self._probe_seconds = max(0.1, float(probe_seconds))
        self._retry_base = max(0.05, float(retry_base))
        self._retry_max = max(self._retry_base, float(retry_max))
        self._dismiss_ttl = max(0.1, float(dismiss_ttl))
        self._session_name = str(session_name or PRESENTMON_SESSION)
        self._use_mutex = bool(use_mutex)
        if extra_games is None:
            raw = os.environ.get(FPS_GAMES_ENV) or ""
            items = [x for x in raw.replace(";", ",").split(",")]
        else:
            items = list(extra_games)
        self._extra_games = frozenset(k for k in (_proc_key(x) for x in items) if k)
        self._disabled = _env_truthy(os.environ.get(FPS_DISABLE_ENV))

        self._lock = threading.RLock()
        self._tick_cond = threading.Condition()
        self._tick_seq = 0
        self._stop_event = threading.Event()
        self._thread = None
        self._started = False
        self._closed = False
        self._passive = False
        self._mutex_handle = None
        self._mutex_owned = False

        # 目标游戏
        self._target = None
        self._dismissed = {}

        # PresentMon 子进程与输出状态
        self._proc = None
        self._reader = None
        self._gen = 0
        self._fatal = None          # "presentmon_missing" / "spawn_failed"
        self._exit_detail = None    # "permission_denied" / "presentmon_exited"
        self._events = collections.deque(maxlen=6000)
        self._timeline = None       # "event" / "arrival"
        self._header = None
        self._time_base = None
        self._last_row_mono = None
        self._frames_total = 0
        self._stderr_tail = collections.deque(maxlen=24)
        self._format_errors = 0

    # ----- 生命周期 -----

    def start(self):
        """启动后台轮询线程（幂等）。返回 self 方便链式调用。"""
        with self._lock:
            if self._started and not self._closed:
                return self
            self._stop_event.clear()
            self._closed = False
            self._started = True
            self._passive = False
            self._disabled = _env_truthy(os.environ.get(FPS_DISABLE_ENV))
        if self._disabled:
            log.info("FPS 采集已通过环境变量禁用")
            return self
        if self._use_mutex and sys.platform == "win32":
            handle, err = _acquire_named_mutex(MUTEX_NAME)
            if handle:
                with self._lock:
                    self._mutex_handle = handle
                    self._mutex_owned = True
            else:
                with self._lock:
                    self._passive = True
                log.info("FPS 采集器由其他进程持有（%s），本进程不启动 PresentMon", err)
        if self._passive:
            return self
        thread = threading.Thread(target=self._run, name="deeplink-fps",
                                  daemon=True)
        with self._lock:
            self._thread = thread
        thread.start()
        return self

    def close(self, timeout=5.0):
        """停止轮询线程、终止 PresentMon、清理 ETW 会话；幂等。"""
        with self._lock:
            if self._closed and self._thread is None and self._proc is None:
                return
            self._closed = True
            self._stop_event.set()
            thread = self._thread
            self._thread = None
            self._target = None
            self._fatal = None
            self._exit_detail = None
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=max(0.1, float(timeout)))
            except Exception:
                pass
        try:
            self._stop_presentmon(clear_session=True)
        except Exception:
            log.debug("关闭 FPS 采集器时清理 PresentMon 失败", exc_info=True)
        with self._lock:
            handle, self._mutex_handle = self._mutex_handle, None
            self._mutex_owned = False
        _close_named_mutex(handle)

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    @property
    def disabled(self):
        return self._disabled

    @property
    def passive(self):
        return self._passive

    # ----- 快照 -----

    def snapshot(self, timeout=None):
        """返回纯 JSON dict 快照（固定 schema，见模块文档）。

        timeout>0 时最多等待下一次前台轮询完成（用于需要新鲜状态的调用方）；
        超时或未启动时仍立即返回当前快照。
        """
        if timeout is not None:
            try:
                wait = float(timeout)
            except (TypeError, ValueError):
                wait = 0.0
            thread = self._thread
            if (wait > 0 and thread is not None and thread.is_alive()
                    and not self._stop_event.is_set()
                    and threading.current_thread() is not thread):
                self._wait_next_tick(wait)
        now = self._clock()
        with self._lock:
            return self._snapshot_locked(now)

    def _wait_next_tick(self, timeout):
        deadline = time.monotonic() + timeout
        with self._tick_cond:
            seq = self._tick_seq
            while self._tick_seq == seq:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._tick_cond.wait(remaining)

    def _tick_done(self):
        with self._tick_cond:
            self._tick_seq += 1
            self._tick_cond.notify_all()

    def _snapshot_locked(self, now):
        if self._passive:
            return default_sample()
        target = self._target
        if target is None:
            if self._disabled:
                return default_sample("disabled")
            return default_sample()
        game = target.get("name")
        if self._fatal:
            return make_sample("error", game=game, detail=self._fatal)
        proc = self._proc
        if proc is None:
            if self._exit_detail:
                return make_sample("blocked", game=game,
                                   detail=self._exit_detail)
            elapsed = _elapsed_since(target, now)
            if elapsed < 2.0:
                return make_sample("probing", game=game)
            return make_sample("blocked", game=game,
                               detail="presentmon_not_running")
        try:
            rc = proc.poll()
        except Exception:
            rc = None
        if rc is not None:
            return make_sample("blocked", game=game,
                               detail=self._exit_detail or "presentmon_exited")
        frames = self._frames_total
        if frames <= 0:
            elapsed = _elapsed_since(target, now)
            if elapsed >= self._blocked_after and target.get("strong"):
                return make_sample("blocked", game=game, detail="no_frames")
            return make_sample("probing", game=game)
        last_row = self._last_row_mono
        if last_row is None or now - last_row > self._stale_after:
            return make_sample("blocked", game=game,
                               detail="no_recent_frames")
        fps = self._fps_locked(now)
        if fps is None:
            elapsed = _elapsed_since(target, now)
            if elapsed >= self._blocked_after:
                return make_sample("blocked", game=game,
                                   detail="no_valid_frames")
            return make_sample("probing", game=game)
        return make_sample("running", fps=fps, game=game)

    def _fps_locked(self, now):
        try:
            if self._timeline == "arrival":
                return compute_fps(self._events, self._window_seconds,
                                   self._min_fps_span, arrival=True, now=now)
            return compute_fps(self._events, self._window_seconds,
                               self._min_fps_span, arrival=False)
        except Exception:
            log.debug("计算 FPS 失败", exc_info=True)
            return None

    # ----- 轮询线程 -----

    def _run(self):
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception:
                log.warning("FPS 采集轮询异常", exc_info=True)
            self._stop_event.wait(self._poll_interval)

    def poll_once(self):
        """执行一次前台检测与生命周期推进（供测试/嵌入式驱动；线程内会自动调用）。"""
        self._tick()

    def _tick(self):
        now = self._clock()
        provider = self._foreground_provider or _foreground_info
        try:
            info = provider()
        except Exception:
            log.debug("前台窗口探测异常", exc_info=True)
            info = None
        cand = classify_foreground(info, self._extra_games, own_pid=os.getpid())
        # 只有全屏/无边框全屏/面积接近铺满/白名单（strong）才算游戏候选；
        # 普通最大化窗口（编辑器、文件管理器、Electron 应用等）不启动 PresentMon，
        # 避免把任何最大化窗口的合成帧误报成“游戏 FPS”。窗口化游戏可用环境变量
        # DEEPLINK_FPS_GAME_PROCESSES 加入白名单后强制采集。
        if cand is not None and not cand.get("strong"):
            cand = None
        expired = None
        with self._lock:
            target = self._target
            if target is not None:
                alive = self._safe_alive(target.get("pid"))
                if alive is False:
                    expired = "target_exited"
                elif cand is not None and cand["pid"] == target["pid"]:
                    target["last_seen"] = now
                    target["strong"] = bool(target["strong"] or cand["strong"])
                    target["whitelisted"] = bool(target["whitelisted"]
                                                 or cand["whitelisted"])
                    if cand.get("exe") and not target.get("exe"):
                        target["exe"] = cand["exe"]
                        target["name"] = cand["exe"]
                elif cand is not None and cand["strong"]:
                    expired = "switch"
                elif cand is not None:
                    if (now - float(target["last_seen"]) > self._hold_seconds
                            and not self._dismissed_locked(cand, now)):
                        expired = "switch"
                elif now - float(target["last_seen"]) > self._hold_seconds:
                    expired = "hold_expired"
            else:
                if cand is not None and not self._dismissed_locked(cand, now):
                    expired = "new"

        if expired in ("new", "switch"):
            try:
                self._set_target(cand, now)
            finally:
                self._tick_done()
            return
        if expired in ("target_exited", "hold_expired"):
            with self._lock:
                self._target = None
                self._fatal = None
                self._exit_detail = None
            try:
                self._stop_presentmon(clear_session=True)
            finally:
                self._tick_done()
            return

        with self._lock:
            target = self._target
            proc = self._proc
        if target is None:
            self._tick_done()
            return
        if proc is not None:
            try:
                exited = proc.poll() is not None
            except Exception:
                exited = False
            if exited:
                try:
                    self._handle_pm_exit(now)
                finally:
                    self._tick_done()
                return
        else:
            with self._lock:
                retry_at = target.get("retry_at")
            if retry_at is None or now >= retry_at:
                try:
                    self._start_presentmon(now)
                finally:
                    self._tick_done()
                return
            # 退避等待中：PresentMon 未运行，跳过下面的无帧/重试判断
            self._tick_done()
            return
        # PresentMon 存活但一直没有帧：先尝试按进程名重试；弱候选再按误报放弃
        with self._lock:
            frames = self._frames_total
            elapsed = _elapsed_since(target, now)
            weak = not target.get("strong")
            target_mode = target.get("target_mode") or "pid"
            exe_known = bool(target.get("exe"))
            switches = int(target.get("mode_switches") or 0)
        # 弱候选（普通窗口，如最大化的编辑器）先按误报放弃，不做 PID→名称重试
        if weak and frames <= 0 and elapsed >= self._probe_seconds:
            try:
                self._dismiss_target(now)
            finally:
                self._tick_done()
            return
        if (frames <= 0 and target_mode == "pid" and exe_known
                and switches == 0 and elapsed >= self._probe_seconds):
            try:
                self._switch_target_mode("name", now)
            finally:
                self._tick_done()
            return
        self._tick_done()

    # ----- 目标与子进程管理 -----

    def _safe_alive(self, pid):
        fn = self._process_alive_fn or _process_alive
        try:
            return fn(pid)
        except Exception:
            return None

    @staticmethod
    def _dismiss_key(item):
        return (item.get("pid"), item.get("hwnd"))

    def _dismissed_locked(self, cand, now):
        key = self._dismiss_key(cand)
        until = self._dismissed.get(key)
        if until is None:
            return False
        if now >= until:
            self._dismissed.pop(key, None)
            return False
        return True

    def _dismiss_target(self, now):
        with self._lock:
            target = self._target
            if target is not None:
                self._dismissed[self._dismiss_key(target)] = now + self._dismiss_ttl
                self._target = None
                self._fatal = None
                self._exit_detail = None
        self._stop_presentmon(clear_session=True)

    def _set_target(self, cand, now):
        with self._lock:
            self._target = None
            self._fatal = None
            self._exit_detail = None
        self._stop_presentmon(clear_session=False)
        with self._lock:
            name = cand.get("exe") or ("pid:%d" % int(cand["pid"]))
            self._target = {
                "pid": int(cand["pid"]),
                "exe": cand.get("exe"),
                "name": name,
                "hwnd": cand.get("hwnd"),
                "strong": bool(cand.get("strong")),
                "whitelisted": bool(cand.get("whitelisted")),
                "last_seen": now,
                "started_mono": now,
                "ever_frames": False,
                "attempt": 0,
                "retry_at": None,
                "target_mode": "pid",
                "mode_switches": 0,
            }
            self._reset_reader_state_locked()
            self._stderr_tail.clear()
            self._format_errors = 0
        self._start_presentmon(now)

    def _reset_reader_state_locked(self):
        self._events.clear()
        self._last_row_mono = None
        self._frames_total = 0
        self._timeline = None
        self._header = None
        self._time_base = None
        self._gen += 1

    def _build_command(self, exe, pid, target_mode="pid", game_exe=None):
        cmd = []
        if self._command_prefix:
            cmd.extend(self._command_prefix)
        else:
            cmd.append(str(exe))
        cmd.extend([
            "--output_stdout",
            "--no_console_stats",
            "--no_track_gpu",
            "--no_track_input",
            "--no_track_display",
        ])
        if target_mode == "name" and game_exe:
            cmd.extend(["--process_name", str(game_exe)])
        else:
            cmd.extend(["--process_id", str(int(pid))])
        cmd.extend([
            "--session_name", self._session_name,
            "--stop_existing_session",
        ])
        return cmd

    def _start_presentmon(self, now):
        with self._lock:
            target = self._target
        if target is None:
            return False
        exe = None
        if not self._command_prefix:
            exe = resolve_presentmon_executable(self._explicit_exe)
            if exe is None:
                with self._lock:
                    if self._target is target:
                        self._fatal = "presentmon_missing"
                        self._exit_detail = None
                        target["retry_at"] = now + self._retry_max
                log.warning("未找到 PresentMon 可执行文件（vendor/presentmon）")
                return False
        cmd = self._build_command(exe, target["pid"],
                                  target.get("target_mode") or "pid",
                                  target.get("exe"))
        try:
            proc = self._popen_factory(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, bufsize=0,
                creationflags=_CREATE_NO_WINDOW)
        except Exception as exc:
            with self._lock:
                if self._target is target:
                    self._fatal = "spawn_failed"
                    self._exit_detail = None
                    target["retry_at"] = now + self._retry_min_retry()
            log.warning("启动 PresentMon 失败: %s", exc)
            return False
        dropped = False
        with self._lock:
            if self._target is not target or self._stop_event.is_set():
                dropped = True
            else:
                self._gen += 1
                gen = self._gen
                self._proc = proc
                self._fatal = None
                self._exit_detail = None
                self._reset_reader_state_locked()
                # _reset_reader_state_locked 已自增 gen，这里取最新值
                gen = self._gen
                self._stderr_tail.clear()
                self._format_errors = 0
                target["started_mono"] = now
                target["retry_at"] = None
                target["attempt"] = int(target.get("attempt") or 0) + 1
                reader = threading.Thread(
                    target=self._reader_loop, args=(proc, gen),
                    name="deeplink-fps-reader", daemon=True)
                self._reader = reader
        if dropped:
            self._terminate_proc(proc)
            return False
        try:
            reader.start()
        except Exception:
            log.warning("无法启动 PresentMon 输出读取线程", exc_info=True)
        return True

    def _retry_min_retry(self):
        return self._retry_base

    def _handle_pm_exit(self, now):
        """PresentMon 意外退出：判断权限/反作弊、记录重试退避、必要时放弃弱候选。"""
        with self._lock:
            proc = self._proc
            reader = self._reader
            self._proc = None
            self._reader = None
            self._gen += 1
        if reader is not None and reader is not threading.current_thread():
            try:
                reader.join(timeout=0.6)
            except Exception:
                pass
        with self._lock:
            target = self._target
            frames = self._frames_total
            hint = _permission_hint(self._stderr_tail)
            self._reset_reader_state_locked()
            self._exit_detail = None
            if target is not None:
                target["attempt"] = int(target.get("attempt") or 0) + 1
                backoff = min(
                    self._retry_base * (2 ** min(target["attempt"] - 1, 5)),
                    self._retry_max)
                target["retry_at"] = now + backoff
                weak = not target.get("strong")
                can_try_name = (
                    not hint and frames <= 0
                    and (target.get("target_mode") or "pid") == "pid"
                    and bool(target.get("exe"))
                    and int(target.get("mode_switches") or 0) == 0)
                if can_try_name:
                    # PID 目标未出帧且 PresentMon 退出：改用 --process_name 立即重试
                    target["target_mode"] = "name"
                    target["mode_switches"] = 1
                    target["retry_at"] = now
                elif hint:
                    self._exit_detail = "permission_denied"
                elif weak and frames <= 0:
                    # 普通窗口、从未出帧且无权限线索：按非游戏处理并冷却
                    self._dismissed[self._dismiss_key(target)] = (
                        now + self._dismiss_ttl)
                    self._target = None
                else:
                    self._exit_detail = "presentmon_exited"
        if proc is not None:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
        self._stop_session()

    def _switch_target_mode(self, mode, now):
        """同一目标切换 PresentMon 目标方式（pid → name）并重启采集。"""
        with self._lock:
            target = self._target
            if target is None:
                return
            target["target_mode"] = mode
            target["mode_switches"] = int(target.get("mode_switches") or 0) + 1
            target["started_mono"] = now
            target["retry_at"] = None
            target["attempt"] = 0
        self._stop_presentmon(clear_session=False)
        with self._lock:
            if self._target is not None:
                self._reset_reader_state_locked()
                self._stderr_tail.clear()
                self._format_errors = 0
        self._start_presentmon(now)

    def _stop_presentmon(self, clear_session=True):
        """终止当前 PresentMon 子进程并等待退出；必要时清理残留 ETW 会话。"""
        with self._lock:
            proc = self._proc
            reader = self._reader
            self._proc = None
            self._reader = None
            self._reset_reader_state_locked()
        if proc is not None:
            self._terminate_proc(proc)
        if reader is not None and reader is not threading.current_thread():
            try:
                reader.join(timeout=2.0)
            except Exception:
                pass
        if proc is not None:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
        if clear_session:
            self._stop_session()

    def _terminate_proc(self, proc):
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        log.warning("PresentMon 子进程未能退出")
        except Exception:
            log.debug("终止 PresentMon 子进程异常", exc_info=True)

    def _stop_session(self):
        if not self._session_name:
            return
        try:
            self._session_stopper(self._session_name)
        except Exception:
            log.debug("清理 ETW 会话失败", exc_info=True)

    # ----- PresentMon 输出读取与解析 -----

    def _reader_loop(self, proc, gen):
        stream = getattr(proc, "stdout", None)
        if stream is None:
            return
        decoder = None
        buf = ""
        prefix = b""
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                if decoder is None:
                    prefix += chunk
                    if len(prefix) < 4:
                        continue
                    decoder = make_incremental_decoder(prefix)
                    piece = prefix
                    prefix = b""
                else:
                    piece = chunk
                text = decoder.decode(piece)
                if not text:
                    continue
                buf += text
                while True:
                    idx = buf.find("\n")
                    if idx < 0:
                        break
                    line = buf[:idx]
                    buf = buf[idx + 1:]
                    self._on_line(line, gen)
            if decoder is None and prefix:
                decoder = make_incremental_decoder(prefix)
                buf += decoder.decode(prefix)
            if decoder is not None:
                buf += decoder.decode(b"", final=True)
            for line in buf.splitlines():
                self._on_line(line, gen)
        except Exception:
            log.debug("读取 PresentMon 输出异常", exc_info=True)
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _on_line(self, line, gen):
        text = str(line or "").strip("\r\n")
        if text.startswith("\ufeff"):
            text = text.lstrip("\ufeff")
        if not text.strip():
            return
        with self._lock:
            if gen != self._gen:
                return
            target = self._target
            if target is None:
                self._remember_stderr_locked(text)
                return
            header = self._header
            if header is None:
                parsed_header = parse_header(text)
                if parsed_header is not None:
                    self._header = parsed_header
                else:
                    self._remember_stderr_locked(text)
                return
            row = parse_row(text, header)
            if row is None:
                self._format_errors += 1
                self._remember_stderr_locked(text)
                return
            self._on_row_locked(row, header, target)

    def _remember_stderr_locked(self, line):
        clean = str(line or "").strip()
        if clean:
            self._stderr_tail.append(clean[:240])

    def _on_row_locked(self, row, header, target):
        pid = row.get("pid")
        target_pid = target.get("pid")
        target_mode = target.get("target_mode") or "pid"
        if target_mode == "name":
            # 按进程名采集：接受该 exe 的任意 PID（呈现进程可能是前台窗口的子进程）
            app = _proc_key(row.get("app"))
            tkey = _proc_key(target.get("exe"))
            if not tkey or app != tkey:
                return
        else:
            if pid is not None:
                if target_pid is not None and int(pid) != int(target_pid):
                    return
            else:
                # 没有可解析的 PID 时按进程名兜底匹配（旧格式/格式变化）
                if header.get("pid") is not None:
                    return
                app = _proc_key(row.get("app"))
                tkey = _proc_key(target.get("exe"))
                if not tkey or app != tkey:
                    return
        arrival = self._clock()
        raw_time = row.get("time")
        time_value = None
        if raw_time is not None:
            try:
                if header.get("time_absolute"):
                    if self._time_base is None:
                        self._time_base = float(raw_time)
                    time_value = (float(raw_time) - self._time_base) * float(
                        header.get("time_scale") or 1.0)
                else:
                    time_value = float(raw_time) * float(
                        header.get("time_scale") or 1.0)
                if not math.isfinite(time_value):
                    time_value = None
            except (TypeError, ValueError):
                time_value = None

        mode = self._timeline
        if mode is None:
            elapsed = _elapsed_since(target, arrival)
            if time_value is not None and -5.0 <= time_value <= elapsed + 10.0:
                mode = "event"
            else:
                mode = "arrival"
            self._timeline = mode
        if mode == "event":
            if time_value is None:
                return
            elapsed = _elapsed_since(target, arrival)
            if time_value > elapsed + 10.0 or time_value < -5.0:
                # 时间列单位/基准异常（如把毫秒当秒）→ 退回到达时间
                self._timeline = "arrival"
                self._events.clear()
                mode = "arrival"
            else:
                events = self._events
                if events and time_value < events[-1] - 0.5:
                    events.clear()
                events.append(time_value)
                cutoff = events[-1] - 2.0 * self._window_seconds
                while events and events[0] < cutoff:
                    events.popleft()
        if mode == "arrival":
            events = self._events
            events.append(arrival)
            cutoff = arrival - max(3.0, 2.0 * self._window_seconds)
            while events and events[0] < cutoff:
                events.popleft()
        self._frames_total += 1
        self._last_row_mono = arrival
        target["ever_frames"] = True
        target["attempt"] = 0
