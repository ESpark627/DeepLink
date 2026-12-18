#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepLink 后台内存 / 性能基线探针（只读测量，不改产品代码）.

用 dist\\DeepLink\\DeepLink.exe 启动隔离实例（独立数据目录 + 空闲端口），
按场景记录：启动耗时、进程组 WorkingSet/Private、CPU、线程/句柄、接口延迟、
WS 推送间隔、设置保存/广播延迟。

场景（默认全部）：
  idle_nolhm    空载（无连接），DEEPLINK_DISABLE_LHM=1
  ws_only_nolhm 单台“手机”仅 WS hello，无 offer/媒体
  media_nolhm   旧 WebRTC 对比：单台手机 --mic --speaker + PC 观察者 + full=1 轮询，禁用 LHM
  media_light_nolhm    1.40 后台验收：WebSocket PCM mic+speaker，无观察者/无状态轮询，禁用 LHM
  media_light_pc_nolhm 1.40 常规：WebSocket PCM mic+speaker + 控制台 light 轮询 + /api/status?live=1
  media_lhm     旧 WebRTC 同上，启用 LHM/CLR 硬件传感器
  full_nolhm    无手机，仅 PC 观察者 + full=1 轮询（状态采集），禁用 LHM
  full_lhm      同上，启用 LHM
  legacy_nolhm  旧页面：GET /api/state 无参数（_legacy_full_hold 常驻 runtime），禁用 LHM
  legacy_lhm    同上，启用 LHM
  window_lhm    （--include-window 才跑）--window 模式（WebView2），full 轮询 + LHM

安全约束：
  * 只绑定 127.0.0.1 的 28200+ 空闲端口（P 与 P+1 都探测空闲），绝不触碰 26813/26814/8555。
  * 独立数据目录（默认 F:\\deeplink\\.perf-data\\<scenario>），不读写 %LOCALAPPDATA%\\DeepLink。
  * --multi 避免抢占单实例互斥体；不注册开机自启；不调用 /api/pair（配对码写在隔离 config.json）。
  * 每个场景结束 taskkill /T /F 自己的进程树；默认结束时删除 .perf-data。

用法（在 F:\\deeplink 下）：
  .venv\\Scripts\\python.exe tests\\perf_memory_probe.py                    # 全部场景
  .venv\\Scripts\\python.exe tests\\perf_memory_probe.py --only media_nolhm,full_lhm
  .venv\\Scripts\\python.exe tests\\perf_memory_probe.py --include-window --out .audit\\results\\mem-probe.json
  .venv\\Scripts\\python.exe tests\\perf_memory_probe.py --keep-data        # 保留 .perf-data 供排查

结果 JSON 默认写 .audit\\results\\mem-probe.json；每个场景的日志留在数据目录 logs\\ 下
（--keep-data 时保留；默认随数据目录一起清理）。
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import time
import traceback
from pathlib import Path

import psutil
import aiohttp

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "dist" / "DeepLink" / "DeepLink.exe"
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
FAKE_PHONE = ROOT / "tests" / "fake_phone.py"

# 禁止使用的端口：live 实例 26813/26814、默认 8555/8556 以及安全端口黑名单常用段
RESERVED_PORTS = {26813, 26814, 8555, 8556, 8780, 9333}
PORT_SCAN_START = 28200
PORT_SCAN_END = 28400

PAIR_CODE = "2468"
CREATE_NO_WINDOW = 0x08000000

# ---------------------------------------------------------------------------
# Windows 进程内存：GetProcessMemoryInfo → WorkingSetSize / PrivateUsage
# ---------------------------------------------------------------------------
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_psapi = ctypes.WinDLL("psapi", use_last_error=True)


class _PMC_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


_k32.OpenProcess.restype = wt.HANDLE
_k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_k32.CloseHandle.restype = wt.BOOL
_k32.CloseHandle.argtypes = [wt.HANDLE]
_psapi.GetProcessMemoryInfo.restype = wt.BOOL
_psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PMC_EX), wt.DWORD]

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_VM_READ = 0x0010


def proc_mem_bytes(pid: int):
    """返回 (WorkingSet, PrivateBytes, PeakWorkingSet)；失败抛 OSError。"""
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, int(pid))
    if not h:
        raise OSError(ctypes.get_last_error(), "OpenProcess failed")
    try:
        pmc = _PMC_EX()
        pmc.cb = ctypes.sizeof(_PMC_EX)
        if not _psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo failed")
        return int(pmc.WorkingSetSize), int(pmc.PrivateUsage), int(pmc.PeakWorkingSetSize)
    finally:
        _k32.CloseHandle(h)


# ---------------------------------------------------------------------------
# 进程树采样
# ---------------------------------------------------------------------------
class TreeSampler:
    def __init__(self, root_pid: int):
        self.root_pid = int(root_pid)
        self.root = psutil.Process(self.root_pid)
        self.phase = "startup"
        self.t0 = time.perf_counter()
        self._prev_cpu = {}       # pid -> (user+system, create_time)
        self._prev_wall = None

    def pids(self):
        out = [self.root_pid]
        try:
            out += [c.pid for c in self.root.children(recursive=True)]
        except psutil.Error:
            pass
        return out

    def sample(self):
        now = time.perf_counter()
        rows = []
        total_ws = total_priv = total_peak = 0
        cpu_delta = 0.0
        threads = handles = 0
        for pid in self.pids():
            try:
                ws, priv, peak = proc_mem_bytes(pid)
                p = psutil.Process(pid)
                name = p.name()
                ct = p.cpu_times()
                nthreads = int(p.num_threads())
                nhandles = int(p.num_handles())
            except (OSError, psutil.Error):
                continue
            key = float(ct.user + ct.system)
            prev = self._prev_cpu.get(pid)
            if prev is not None and self._prev_wall is not None:
                d = key - prev
                if d > 0:
                    cpu_delta += d
            self._prev_cpu[pid] = key
            rows.append({
                "pid": pid, "name": name,
                "ws_mb": round(ws / 2**20, 2),
                "priv_mb": round(priv / 2**20, 2),
                "peak_ws_mb": round(peak / 2**20, 2),
                "threads": nthreads, "handles": nhandles,
            })
            total_ws += ws
            total_priv += priv
            total_peak += peak
            threads += nthreads
            handles += nhandles
        dt = (now - self._prev_wall) if self._prev_wall is not None else None
        cpu_core = (cpu_delta / dt * 100.0) if (dt and dt > 0) else None
        ncpu = psutil.cpu_count() or 1
        self._prev_wall = now
        return {
            "t": round(now - self.t0, 2),
            "phase": self.phase,
            "ws_mb": round(total_ws / 2**20, 2),
            "priv_mb": round(total_priv / 2**20, 2),
            "peak_ws_mb": round(total_peak / 2**20, 2),
            "threads": threads,
            "handles": handles,
            "cpu_core_pct": round(cpu_core, 2) if cpu_core is not None else None,
            "cpu_total_pct": round(cpu_core / ncpu, 3) if cpu_core is not None else None,
            "procs": rows,
        }


async def sample_loop(sampler: TreeSampler, stop: asyncio.Event, out: list, interval=0.5):
    while not stop.is_set():
        try:
            out.append(sampler.sample())
        except Exception as e:  # noqa: BLE001
            out.append({"t": round(time.perf_counter() - sampler.t0, 2),
                        "phase": sampler.phase, "error": repr(e)})
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


# ---------------------------------------------------------------------------
# 隔离实例启动 / 端口 / 配置
# ---------------------------------------------------------------------------
def pick_ports():
    """同时找一对空闲的 (P, P+1)，避开 live 端口。"""
    for p in range(PORT_SCAN_START, PORT_SCAN_END):
        if p in RESERVED_PORTS or (p + 1) in RESERVED_PORTS:
            continue
        socks = []
        ok = True
        for cand in (p, p + 1):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind(("127.0.0.1", cand))
                s.listen(1)
                socks.append(s)
            except OSError:
                ok = False
                s.close()
                break
        for s in socks:
            try:
                s.close()
            except OSError:
                pass
        if ok:
            return p
    raise RuntimeError("no free port pair in scan range")


def write_config(data_dir: Path, port: int):
    cfg = {
        "host": "127.0.0.1",
        "port": port,
        "pair_code": PAIR_CODE,
        "randomize_on_start": False,
        "device_mode": "single",
        "pairing_enabled": True,
        "status_interval": 1,
        "device_name": "perf-probe",
        "minimize_to_tray": True,
        "mix_enabled": False,
        "monitor_enabled": False,
    }
    (data_dir / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def build_env(data_dir: Path, disable_lhm: bool):
    env = os.environ.copy()
    for k in list(env):
        if k.startswith("DEEPLINK_") or k.startswith("ASTRA_"):
            env.pop(k, None)
    env["DEEPLINK_DATA_DIR"] = str(data_dir)
    # 固定不读本机真实传感器助手，测量/回归结果不随安装状态变化。
    env["DEEPLINK_SENSOR_HELPER_FILE"] = str(data_dir / "no-sensor-helper.json")
    if disable_lhm:
        env["DEEPLINK_DISABLE_LHM"] = "1"
    return env


def build_argv(port: int, window: bool):
    argv = [str(EXE)]
    argv += ["--window"] if window else ["--no-window"]
    argv += ["--multi", "--host", "127.0.0.1", "--port", str(port)]
    return argv


def kill_tree(pid: int):
    """taskkill /T /F 自己的进程树（只对 probe 启动的 pid 调用）。"""
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15, creationflags=CREATE_NO_WINDOW)
    except Exception:
        pass
    try:
        p = psutil.Process(pid)
        for c in p.children(recursive=True):
            try:
                c.kill()
            except psutil.Error:
                pass
        p.kill()
    except psutil.Error:
        pass


def collect_modules(pid: int, top=40):
    """只读列出某进程已加载模块（用于归因 WS）：排除 Windows/Defender 系统 DLL。"""
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        f"$p=Get-Process -Id {int(pid)};"
        "if($p){ $p.Modules | ForEach-Object { '{0}|{1}|{2}' -f $_.ModuleName,$_.ModuleMemorySize,$_.FileName } }"
    )
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                            capture_output=True, text=True, timeout=25,
                            creationflags=CREATE_NO_WINDOW)
    except Exception:
        return None
    mods = []
    skipped_bytes = 0
    for ln in cp.stdout.splitlines():
        parts = ln.strip().split("|")
        if len(parts) != 3:
            continue
        name, size_s, path = parts
        try:
            size = int(size_s)
        except ValueError:
            continue
        if "\\Windows\\" in path or "\\ProgramData\\Microsoft\\Windows Defender\\" in path:
            skipped_bytes += size
            continue
        mods.append({"name": name, "mb": round(size / 2**20, 1), "path": path})
    mods.sort(key=lambda m: -m["mb"])
    return {
        "non_windows_count": len(mods),
        "non_windows_mb": round(sum(m["mb"] for m in mods), 1),
        "windows_mb": round(skipped_bytes / 2**20, 1),
        "top": mods[:top],
    }


# ---------------------------------------------------------------------------
# HTTP / WS 客户端
# ---------------------------------------------------------------------------
async def wait_ready(session, base, proc, timeout=45.0):
    """轮询 /api/state?light=1 直到 200；返回 (startup_s)。"""
    t0 = time.perf_counter()
    deadline = t0 + timeout
    last = None
    while time.perf_counter() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"DeepLink exited early rc={proc.returncode}")
        try:
            async with session.get(base + "/api/state?light=1",
                                   timeout=aiohttp.ClientTimeout(total=2)) as r:
                await r.read()
                if r.status == 200:
                    return time.perf_counter() - t0
                last = f"HTTP {r.status}"
        except Exception as e:  # noqa: BLE001
            last = type(e).__name__
        await asyncio.sleep(0.05)
    raise TimeoutError(f"server not ready within {timeout}s ({last})")


def _stats(samples):
    if not samples:
        return None
    return {
        "n": len(samples),
        "median_ms": round(statistics.median(samples), 2),
        "mean_ms": round(statistics.mean(samples), 2),
        "min_ms": round(min(samples), 2),
        "max_ms": round(max(samples), 2),
        "p95_ms": round(sorted(samples)[max(0, int(len(samples) * 0.95) - 1)], 2),
    }


async def probe_http(session, url, n=10, json_body=None):
    ms = []
    statuses = []
    for _ in range(n):
        t = time.perf_counter()
        try:
            if json_body is None:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as r:
                    await r.read()
                    statuses.append(r.status)
            else:
                async with session.post(url, json=json_body,
                                        timeout=aiohttp.ClientTimeout(total=5)) as r:
                    await r.read()
                    statuses.append(r.status)
        except Exception as e:  # noqa: BLE001
            ms.append(float("nan"))
            statuses.append(repr(e))
            continue
        ms.append((time.perf_counter() - t) * 1000.0)
    good = [m for m in ms if m == m]
    out = _stats(good) or {}
    out["statuses"] = sorted({str(s) for s in statuses})
    return out


class WsClient:
    """通用 WS 客户端：记录每条消息 (t, type, data)；支持 PC observer / phone hello。"""

    def __init__(self, session, url, hello):
        self.session = session
        self.url = url
        self.hello = hello
        self.msgs = []
        self.welcome = None
        self.err = None
        self.task = None
        self.ws = None
        self.connected_at = None
        self.binary = 0
        self.pcm_sent = 0

    async def start(self, wait_welcome=5.0):
        self.ws = await self.session.ws_connect(self.url, heartbeat=None, max_msg_size=0)
        self.connected_at = time.perf_counter()
        await self.ws.send_json(self.hello)
        self.task = asyncio.create_task(self._reader())
        deadline = time.perf_counter() + wait_welcome
        while time.perf_counter() < deadline:
            if self.welcome is not None or self.err:
                break
            await asyncio.sleep(0.01)
        return self.welcome

    async def _reader(self):
        try:
            async for msg in self.ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    t = time.perf_counter()
                    try:
                        data = json.loads(msg.data)
                    except Exception:
                        data = {"raw": str(msg.data)[:200]}
                    ty = data.get("type") if isinstance(data, dict) else None
                    if isinstance(data, dict) and data.get("type") == "welcome":
                        self.welcome = data
                    self.msgs.append((t, ty, data))
                elif msg.type == aiohttp.WSMsgType.BINARY:
                    self.binary += 1
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.err = repr(e)

    def types(self, since=0.0):
        from collections import Counter
        return dict(Counter(ty for (t, ty, _) in self.msgs if t >= since))

    def gaps(self, mtype, since=0.0, until=None):
        ts = [t for (t, ty, _) in self.msgs if ty == mtype and t >= since and (until is None or t <= until)]
        return [round((b - a) * 1000.0, 1) for a, b in zip(ts, ts[1:])]

    async def wait_type(self, mtype, after, timeout=3.0):
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            for (t, ty, d) in list(self.msgs):
                if ty == mtype and t >= after:
                    return (t - after) * 1000.0, d
            await asyncio.sleep(0.005)
        return None, None

    async def close(self):
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass


# ---------------------------------------------------------------------------
# 场景定义
# ---------------------------------------------------------------------------
SCENARIOS = {
    "idle_nolhm":    {"lhm": False, "phone": None, "observer": False, "poll": None,     "hold": 9.0,  "desc": "空载无连接，禁用 LHM"},
    "ws_only_nolhm": {"lhm": False, "phone": "hello", "observer": True, "poll": None,  "hold": 11.0, "desc": "单机仅 WS hello，无 offer/媒体，禁用 LHM"},
    "media_nolhm":   {"lhm": False, "phone": "av", "observer": True, "poll": "full",   "hold": 32.0, "desc": "旧 WebRTC 对比场景：单机 mic+speaker + PC 观察者 + full=1 轮询，禁用 LHM"},
    "media_light_nolhm": {"lhm": False, "phone": "pcm", "observer": False, "poll": None, "hold": 26.0, "desc": "v1.40 后台验收场景：单台手机 mic+speaker（WebSocket PCM，不开摄像头/无观察者/无状态轮询），禁用 LHM"},
    "media_light_pc_nolhm": {"lhm": False, "phone": "pcm", "observer": False, "poll": "light", "hold": 26.0, "desc": "v1.40 常规场景：单台手机 mic+speaker（WebSocket PCM），电脑控制台打开（light 轮询 + /api/status?live=1），禁用 LHM"},
    "pc_light_nolhm": {"lhm": False, "phone": None, "observer": False, "poll": "light", "hold": 15.0, "desc": "v1.40 电脑控制台空载：无手机，仅 light 轮询 + /api/status?live=1，禁用 LHM"},
    "media_lhm":     {"lhm": True,  "phone": "av", "observer": True, "poll": "full",   "hold": 32.0, "desc": "验收场景 + LHM/CLR 硬件传感器"},
    "multi_media_nolhm": {"lhm": False, "phone": "av2", "observer": True, "poll": "full", "hold": 30.0, "desc": "多设备：两台手机同时 mic+speaker（1.39 为 1 对 1 模式，后接入者顶掉前者，实际仍≈单机）"},
    "full_nolhm":    {"lhm": False, "phone": None, "observer": True, "poll": "full",   "hold": 13.0, "desc": "无手机，仅 PC 观察者 + full=1 轮询（状态采集），禁用 LHM"},
    "full_lhm":      {"lhm": True,  "phone": None, "observer": True, "poll": "full",   "hold": 13.0, "desc": "无手机，仅 PC 观察者 + full=1 轮询 + LHM"},
    "legacy_nolhm":  {"lhm": False, "phone": None, "observer": True, "poll": "legacy", "hold": 13.0, "desc": "旧页面：GET /api/state 无参数（_legacy_full_hold 常驻 runtime），禁用 LHM"},
    "legacy_lhm":    {"lhm": True,  "phone": None, "observer": True, "poll": "legacy", "hold": 13.0, "desc": "旧页面：GET /api/state 无参数 + LHM"},
    "window_lhm":    {"lhm": True,  "phone": None, "observer": True, "poll": "full",   "hold": 14.0, "window": True,
                      "desc": "--window 模式（WebView2） + full=1 轮询 + LHM"},
}

DEFAULT_SCENARIO_ORDER = [
    "idle_nolhm", "ws_only_nolhm", "media_nolhm", "media_light_nolhm", "media_light_pc_nolhm", "pc_light_nolhm",
    "media_lhm", "multi_media_nolhm",
    "full_nolhm", "full_lhm", "legacy_nolhm", "legacy_lhm",
]


def phase_stats(samples, phase):
    rows = [s for s in samples if s.get("phase") == phase and "ws_mb" in s]
    if not rows:
        return None
    ws = [r["ws_mb"] for r in rows]
    priv = [r["priv_mb"] for r in rows]
    cpu = [r["cpu_core_pct"] for r in rows if r.get("cpu_core_pct") is not None]
    threads = [r["threads"] for r in rows]
    handles = [r["handles"] for r in rows]

    def agg(xs):
        return {"n": len(xs), "median": round(statistics.median(xs), 2),
                "mean": round(statistics.mean(xs), 2),
                "min": round(min(xs), 2), "max": round(max(xs), 2)}

    return {
        "ws_mb": agg(ws), "priv_mb": agg(priv),
        "cpu_core_pct": agg(cpu) if cpu else None,
        "threads": agg(threads), "handles": agg(handles),
    }


def _sizes(sampler: TreeSampler):
    try:
        snap = sampler.sample()
    except Exception:
        return []
    return [{"pid": p["pid"], "name": p["name"], "ws_mb": p["ws_mb"],
             "priv_mb": p["priv_mb"], "threads": p["threads"], "handles": p["handles"]}
            for p in snap.get("procs", [])]


def private_ws_mb(pids):
    """专用工作集 MB（Windows 任务管理器“内存”列口径）。

    用 WMI 性能计数器 Win32_PerfFormattedData_PerfProc_Process.WorkingSetPrivate，
    计数器约 1s 刷新一次，因此只在预热后/收尾时采样；失败返回空 dict。
    """
    ids = [int(p) for p in pids if p]
    if not ids:
        return {}
    ps = ("$ids=@(" + ",".join(str(i) for i in ids) + "); "
          "Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | "
          "Where-Object { $ids -contains [int]$_.IDProcess } | "
          "ForEach-Object { '{0} {1}' -f $_.IDProcess, $_.WorkingSetPrivate }")
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=25,
            creationflags=CREATE_NO_WINDOW)
        res = {}
        for ln in (out.stdout or "").splitlines():
            parts = ln.split()
            if len(parts) == 2 and parts[0].isdigit():
                res[int(parts[0])] = round(int(parts[1]) / 1048576.0, 2)
        return res
    except Exception:
        return {}


def _enrich_ws_private(procs):
    """给 proc dict 列表补 ws_private_mb（失败忽略）。"""
    try:
        m = private_ws_mb([p["pid"] for p in procs])
        for p in procs:
            if p["pid"] in m:
                p["ws_private_mb"] = m[p["pid"]]
    except Exception:
        pass


async def pcm_sender(phone, stop):
    """模拟手机麦克风：每 20ms 发送 48kHz 单声道 int16 PCM 20ms 帧。"""
    import array
    import math
    frame = 960
    buf = array.array("h")
    n = 0
    for _ in range(frame):
        buf.append(int(8000 * math.sin(2 * math.pi * 440 * n / 48000.0)))
        n += 1
    payload = buf.tobytes()
    next_t = asyncio.get_running_loop().time() + 0.02
    while not stop.is_set():
        try:
            await phone.ws.send_bytes(payload)
            phone.pcm_sent += len(payload)
        except Exception:
            return
        await asyncio.sleep(max(0.0, next_t - asyncio.get_running_loop().time()))
        next_t += 0.02


async def start_pcm_phone(session, ws_url, stop, extras):
    """建立 WebSocket PCM 手机连接（不走 WebRTC），返回 (phone, task)。"""
    ph = WsClient(session, ws_url, {"type": "hello", "name": "perf-probe-pcm",
                                    "os": "probe", "code": PAIR_CODE})
    w = await ph.start()
    extras["phone_welcome_ok"] = bool(isinstance(w, dict) and w.get("ok"))
    await ph.ws.send_json({"type": "audio-mode", "mode": "pcm", "rate": 48000})
    await ph.ws.send_json({"type": "features", "features": {
        "mic": True, "speaker": True, "cam": False, "monitor": False, "wakelock": False}})
    return ph, asyncio.create_task(pcm_sender(ph, stop))


async def run_scenario(name, cfg, args):
    port = pick_ports()
    base = f"http://127.0.0.1:{port}"
    ws_url = f"ws://127.0.0.1:{port}/ws"
    data_dir = args.base_dir / name
    if data_dir.exists():
        shutil.rmtree(data_dir, ignore_errors=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    write_config(data_dir, port)
    env = build_env(data_dir, disable_lhm=not cfg["lhm"])
    argv = build_argv(port, window=bool(cfg.get("window")))
    logf = open(data_dir / "stdout.log", "wb")
    result = {
        "scenario": name, "desc": cfg["desc"], "port": port,
        "data_dir": str(data_dir), "argv": argv,
        "disable_lhm": not cfg["lhm"], "window": bool(cfg.get("window")),
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    proc = None
    phone_proc = None
    phone_logf = None
    phone_procs = []
    phone_logfs = []
    sampler = None
    stop = asyncio.Event()
    samples = []
    sampler_task = None
    session = None
    ws_clients = []
    pcm_tasks = []
    pcm_phones = []
    t_wall0 = time.time()
    try:
        t0 = time.perf_counter()
        proc = subprocess.Popen(argv, cwd=str(ROOT), env=env,
                                stdout=logf, stderr=subprocess.STDOUT,
                                creationflags=CREATE_NO_WINDOW)
        sampler = TreeSampler(proc.pid)
        sampler.t0 = t0
        result["root_pid"] = proc.pid
        sampler_task = asyncio.create_task(sample_loop(sampler, stop, samples))
        session = aiohttp.ClientSession()
        startup_s = await wait_ready(session, base, proc)
        result["startup_s"] = round(startup_s, 3)
        result["procs_after_startup"] = _sizes(sampler)

        # settle
        sampler.phase = "settle"
        await asyncio.sleep(1.5)
        result["procs_settle"] = _sizes(sampler)

        extras = {}
        observer = None
        poller_task = None
        poll_ms = []

        async def _poller():
            while True:
                t = time.perf_counter()
                try:
                    if cfg["poll"] == "full":
                        async with session.get(base + "/api/state?full=1",
                                               timeout=aiohttp.ClientTimeout(total=5)) as r:
                            await r.read()
                    elif cfg["poll"] == "light":
                        async with session.get(base + "/api/state?light=1",
                                               timeout=aiohttp.ClientTimeout(total=5)) as r:
                            await r.read()
                        async with session.get(base + "/api/status?live=1",
                                               timeout=aiohttp.ClientTimeout(total=5)) as r:
                            await r.read()
                    else:
                        async with session.get(base + "/api/state",
                                               timeout=aiohttp.ClientTimeout(total=5)) as r:
                            await r.read()
                    poll_ms.append((time.perf_counter() - t) * 1000.0)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                try:
                    await asyncio.sleep(1.0)
                except asyncio.CancelledError:
                    raise

        sampler.phase = "action"
        # ---- 建立连接 / 启动负载 ----
        if cfg.get("phone") == "hello":
            ph = WsClient(session, ws_url, {"type": "hello", "name": "perf-probe-phone",
                                            "os": "probe", "code": PAIR_CODE})
            w = await ph.start()
            ws_clients.append(ph)
            extras["phone_welcome_ok"] = bool(isinstance(w, dict) and w.get("ok"))
            # 额外再连一个 PC 观察者
            pc = WsClient(session, ws_url, {"type": "hello", "role": "pc", "name": "perf-probe-pc"})
            await pc.start()
            ws_clients.append(pc)
            extras["pc_welcome_ok"] = bool(isinstance(pc.welcome, dict) and pc.welcome.get("ok"))
            observer = pc
        else:
            if cfg.get("observer"):
                pc = WsClient(session, ws_url, {"type": "hello", "role": "pc", "name": "perf-probe-pc"})
                await pc.start()
                ws_clients.append(pc)
                extras["pc_welcome_ok"] = bool(isinstance(pc.welcome, dict) and pc.welcome.get("ok"))
                observer = pc
            if cfg.get("phone") in ("av", "av2"):
                n_phones = 2 if cfg.get("phone") == "av2" else 1
                pids = []
                for pi in range(n_phones):
                    plf = open(data_dir / f"fake_phone{'' if pi == 0 else pi + 1}.log", "wb")
                    phone_logfs.append(plf)
                    pargs = [str(VENV_PY), str(FAKE_PHONE), "--url", ws_url, "--code", PAIR_CODE,
                             "--mic", "--speaker", "--freq", str(440 + 110 * pi),
                             "--seconds", str(int(cfg["hold"] + 8))]
                    pp = subprocess.Popen(pargs, cwd=str(ROOT), env=build_env(data_dir, True),
                                          stdout=plf, stderr=subprocess.STDOUT,
                                          creationflags=CREATE_NO_WINDOW)
                    phone_procs.append(pp)
                    pids.append(pp.pid)
                phone_proc = phone_procs[0]
                phone_logf = phone_logfs[0]
                extras["phone_pid"] = pids[0] if len(pids) == 1 else pids
                # 等 fake_phone 日志出现 "connected"/"offer" 或固定等待
                await asyncio.sleep(2.5)
            elif cfg.get("phone") == "pcm":
                ph, ptask = await start_pcm_phone(session, ws_url, stop, extras)
                ws_clients.append(ph)
                pcm_phones.append(ph)
                pcm_tasks.append(ptask)
                # 等音频链路建立并流出若干帧
                await asyncio.sleep(2.5)
        if cfg.get("poll"):
            poller_task = asyncio.create_task(_poller())

        # ---- 预热 ----
        await asyncio.sleep(3.0)
        result["procs_after_warmup"] = _sizes(sampler)
        _enrich_ws_private(result["procs_after_warmup"])
        warmups = {r["pid"]: r for r in result["procs_after_warmup"]}

        # ---- 状态推送间隔（观察者收到的 status 消息） ----
        gap_start = time.perf_counter()
        gap_window = 5.0
        await asyncio.sleep(gap_window)
        gap_end = time.perf_counter()
        if observer is not None:
            gaps = observer.gaps("status", since=gap_start, until=gap_end)
            extras["ws_status_gaps_ms"] = gaps
            if gaps:
                extras["ws_status_gap"] = {
                    "n": len(gaps), "median_ms": round(statistics.median(gaps), 1),
                    "mean_ms": round(statistics.mean(gaps), 1),
                    "max_ms": round(max(gaps), 1),
                }
            extras["ws_msg_types"] = observer.types(since=gap_start)
            extras["observer_count_during_window"] = len([1 for (t, ty, _) in observer.msgs if ty == "status"])

        # ---- 接口延迟 ----
        probes = {}
        probes["light"] = await probe_http(session, base + "/api/state?light=1", n=10)
        if cfg.get("poll") == "full" or cfg.get("poll") == "legacy":
            probes["full"] = await probe_http(session, base + "/api/state?full=1", n=10)
        if cfg.get("poll") == "legacy":
            probes["legacy"] = await probe_http(session, base + "/api/state", n=10)
        probes["sensors"] = await probe_http(session, base + "/api/sensors", n=5)
        probes["settings_post"] = await probe_http(session, base + "/api/settings", n=10,
                                                   json_body={"status_interval": 1})
        # 设置广播延迟：改成 2 再改回 1，测 observer 收到 settings 的延迟
        bcast = []
        if observer is not None:
            for val in (2, 1, 2, 1):
                t_post = time.perf_counter()
                try:
                    async with session.post(base + "/api/settings", json={"status_interval": val},
                                            timeout=aiohttp.ClientTimeout(total=5)) as r:
                        await r.read()
                except Exception:
                    pass
                lat, _d = await observer.wait_type("settings", t_post, timeout=2.0)
                bcast.append(round(lat, 2) if lat is not None else None)
            try:
                async with session.post(base + "/api/settings", json={"status_interval": 1},
                                        timeout=aiohttp.ClientTimeout(total=5)) as r:
                    await r.read()
            except Exception:
                pass
            extras["settings_broadcast_ms"] = bcast
        extras["http_probes"] = probes

        # ---- 保持到 hold 时长 ----
        elapsed = time.perf_counter() - (gap_start - 3.0 - 0.0)
        remaining = cfg["hold"] - elapsed
        if remaining > 0:
            await asyncio.sleep(remaining)
        extras["poll_ms"] = _stats(poll_ms) if poll_ms else None
        extras["poll_count"] = len(poll_ms)
        if pcm_phones:
            extras["pcm_sent_bytes"] = sum(p.pcm_sent for p in pcm_phones)
            extras["pcm_rx_frames"] = sum(p.binary for p in pcm_phones)

        # 收尾采样
        result["procs_final"] = _sizes(sampler)
        _enrich_ws_private(result["procs_final"])
        result["extras"] = extras
    except Exception as e:  # noqa: BLE001
        result["error"] = repr(e)
        result["traceback"] = traceback.format_exc()[-3000:]
    finally:
        stop.set()
        if sampler_task is not None:
            try:
                sampler_task.cancel()
                await sampler_task
            except (asyncio.CancelledError, Exception):
                pass
        for t in pcm_tasks:
            try:
                t.cancel()
                await t
            except (asyncio.CancelledError, Exception):
                pass
        for c in ws_clients:
            try:
                await c.close()
            except Exception:
                pass
        if session is not None:
            try:
                await session.close()
            except Exception:
                pass
        if proc is not None and proc.poll() is None and sampler is not None:
            try:
                final = _sizes(sampler)
                _enrich_ws_private(final)
                result["procs_final"] = final
                result["modules"] = {str(p["pid"]): collect_modules(p["pid"]) for p in final}
            except Exception as e:  # noqa: BLE001
                result["modules_error"] = repr(e)
        for pp in phone_procs:
            if pp.poll() is None:
                kill_tree(pp.pid)
        if proc is not None:
            kill_tree(proc.pid)
            try:
                proc.wait(timeout=8)
            except Exception:
                pass
        try:
            logf.close()
        except Exception:
            pass
        for plf in phone_logfs:
            try:
                plf.close()
            except Exception:
                pass

    # ---- 汇总 ----
    result["duration_s"] = round(time.perf_counter() - t0, 1) if proc is not None else None
    if samples:
        result["samples_phases"] = sorted({s.get("phase") for s in samples if s.get("phase")})
        for phase in ("startup", "settle", "action"):
            st = phase_stats(samples, phase)
            if st:
                result[f"phase_{phase}"] = st
                    # 峰值与终值（action 阶段）
        act = [s for s in samples if s.get("phase") == "action" and "ws_mb" in s]
        if act:
            result["action_peak_ws_mb"] = max(s["ws_mb"] for s in act)
            result["action_peak_priv_mb"] = max(s["priv_mb"] for s in act)
            result["action_peak_threads"] = max(s["threads"] for s in act)
            result["action_peak_handles"] = max(s["handles"] for s in act)
    result["samples"] = samples

    # 日志尾部（排查音频设备是否失败等）
    logs_dir = data_dir / "logs"
    log_tail = []
    if logs_dir.exists():
        for lf in sorted(logs_dir.glob("*.log")):
            try:
                raw = lf.read_bytes()
                lines = None
                for enc in ("utf-8", "gbk"):
                    try:
                        lines = raw.decode(enc).splitlines()
                        break
                    except UnicodeDecodeError:
                        continue
                if lines is None:
                    lines = raw.decode("utf-8", errors="replace").splitlines()
            except Exception:
                continue
            keep = [ln for ln in lines if any(k in ln for k in (
                "ERROR", "WARNING", "Traceback", "audio", "Audio", "声卡", "设备", "LHM", "LHW",
                "传感器", "播放", "采集", "关闭", "启动"))]
            log_tail.append({"file": lf.name, "lines": ("\n".join(lines[-8:]) + "\n---\n" + "\n".join(keep[-40:]))[-4000:]})
    result["log_tail"] = log_tail
    if not args.keep_data:
        shutil.rmtree(data_dir, ignore_errors=True)
    return result


def print_row(name, res):
    if res.get("error"):
        print(f"  [FAIL] {name}: {res['error']}", flush=True)
        return
    icon = "  "
    dur = res.get("duration_s")
    act = res.get("phase_action") or {}
    ws = act.get("ws_mb") or {}
    pv = act.get("priv_mb") or {}
    cp = act.get("cpu_core_pct") or {}
    def f(d, k):
        return d.get(k) if isinstance(d, dict) else None
    print(f"  {name:14s} startup={res.get('startup_s')}s  action WS med={f(ws,'median')} max={f(ws,'max')}MB  "
          f"priv med={f(pv,'median')} max={f(pv,'max')}MB  cpu(core) med={f(cp,'median')}% "
          f"threads={f(act.get('threads') or {},'median')}  dur={dur}s", flush=True)


async def main_async(args):
    if not EXE.exists():
        print(f"missing {EXE}", file=sys.stderr)
        return 2
    if not VENV_PY.exists():
        print(f"missing {VENV_PY}", file=sys.stderr)
        return 2
    if not FAKE_PHONE.exists():
        print(f"missing {FAKE_PHONE}", file=sys.stderr)
        return 2

    names = list(DEFAULT_SCENARIO_ORDER)
    if args.include_window:
        names.append("window_lhm")
    if args.only:
        wanted = [x.strip() for x in args.only.split(",") if x.strip()]
        bad = [w for w in wanted if w not in SCENARIOS]
        if bad:
            print(f"unknown scenario(s): {bad}; known={list(SCENARIOS)}", file=sys.stderr)
            return 2
        names = wanted

    # 保护：确认 live 端口当前属于别的进程，探针绝不绑定
    args.base_dir = (ROOT / args.base_dir).resolve() if not Path(args.base_dir).is_absolute() else Path(args.base_dir)
    args.base_dir.mkdir(parents=True, exist_ok=True)
    results = {
        "meta": {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "exe": str(EXE), "exe_mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(EXE.stat().st_mtime)),
            "host": "127.0.0.1", "port_scan": [PORT_SCAN_START, PORT_SCAN_END],
            "reserved_ports": sorted(RESERVED_PORTS),
            "python": sys.version.split()[0], "psutil": psutil.__version__,
            "aiohttp": aiohttp.__version__, "cpu_count": psutil.cpu_count(),
            "mem_total_gb": round(psutil.virtual_memory().total / 2**30, 1),
        },
        "scenarios": {},
    }
    print(f"DeepLink perf/memory baseline probe | exe={EXE} | {results['meta']['generated_at']}", flush=True)
    print(f"scenarios: {names}", flush=True)

    for i, name in enumerate(names, 1):
        print(f"\n=== [{i}/{len(names)}] {name}: {SCENARIOS[name]['desc']} ===", flush=True)
        t = time.perf_counter()
        res = await run_scenario(name, SCENARIOS[name], args)
        results["scenarios"][name] = res
        print_row(name, res)
        print(f"      elapsed {time.perf_counter()-t:.1f}s", flush=True)
        if res.get("log_tail"):
            for lt in res["log_tail"]:
                tail = lt["lines"].replace("\r", "")
                if any(k in tail for k in ("ERROR", "WARNING", "Traceback", "失败", "不可用")):
                    print(f"      [{lt['file']}] has warnings/errors (see JSON log_tail)", flush=True)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nJSON -> {out_path}", flush=True)

    # 汇总表
    print("\n================ SUMMARY ================")
    print(f"{'scenario':15s} {'startup':>8s} {'WS_med':>8s} {'WS_max':>8s} {'Priv_med':>9s} {'Priv_max':>9s} {'CPU%':>6s} {'thr':>5s} {'light':>7s} {'full':>7s} {'sensors':>8s}")
    for name in names:
        r = results["scenarios"][name]
        if r.get("error"):
            print(f"{name:15s} FAILED: {r['error']}")
            continue
        act = r.get("phase_action") or {}
        ex = r.get("extras") or {}
        hp = ex.get("http_probes") or {}
        def med(key):
            d = (hp.get(key) or {})
            return d.get("median_ms")
        def wsmed(k):
            d = act.get(k) or {}
            return d.get("median") if isinstance(d, dict) else None
        ws, pv = act.get("ws_mb") or {}, act.get("priv_mb") or {}
        cp = act.get("cpu_core_pct") or {}
        print(f"{name:15s} {str(r.get('startup_s')):>8s} {str(ws.get('median')):>8s} {str(ws.get('max')):>8s} "
              f"{str(pv.get('median')):>9s} {str(pv.get('max')):>9s} {str(cp.get('median')):>6s} {str(wsmed('threads')):>5s} "
              f"{str(med('light')):>7s} {str(med('full') or med('legacy')):>7s} {str(med('sensors')):>8s}")
    if args.base_dir.exists():
        try:
            left = [p.name for p in args.base_dir.iterdir()]
            if not left:
                args.base_dir.rmdir()
        except Exception:
            pass
    return 0 if not any(r.get("error") for r in results["scenarios"].values()) else 1


def main():
    ap = argparse.ArgumentParser(description="DeepLink dist 实例内存/性能基线探针（只读）")
    ap.add_argument("--only", default="", help="逗号分隔的场景名；默认跑全部（不含 window_lhm）")
    ap.add_argument("--include-window", action="store_true", help="额外跑 window_lhm（会弹出窗口，默认不跑）")
    ap.add_argument("--out", default=".audit/results/mem-probe.json", help="结果 JSON 路径")
    ap.add_argument("--base-dir", default=".perf-data", help="隔离数据目录根（项目内相对路径）")
    ap.add_argument("--keep-data", action="store_true", help="保留 .perf-data（日志/配置）")
    args = ap.parse_args()
    try:
        rc = asyncio.run(main_async(args))
    except KeyboardInterrupt:
        rc = 130
    sys.exit(rc)


if __name__ == "__main__":
    main()
