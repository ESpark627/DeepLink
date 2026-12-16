# -*- coding: utf-8 -*-
r"""Windows 当前 CPU 频率读取。

LibreHardwareMonitor 在部分平台拿不到 CPU Clock 传感器，仅靠 psutil 又只能
拿到 Windows 上报的基准频率。这里使用 PDH 的
``\Processor Information(*)\% Processor Performance`` 性能计数器，
按逻辑处理器读取并乘以基准频率，得到接近任务管理器的当前频率。

读取失败时返回空列表；调用方会退回 psutil/LHM 的处理器频率。
"""
import ctypes
import logging
import math
import re
import sys
import threading
import time
from ctypes import wintypes

import psutil

log = logging.getLogger("deeplink.cpu_freq")

PDH_FMT_DOUBLE = 0x00000200
PDH_FMT_NOCAP100 = 0x00008000
PDH_SUCCESS = 0
PDH_MORE_DATA = 0x800007D2
MIN_SAMPLE_INTERVAL = 0.25
PERF_COUNTER_PATH = r"\Processor Information(*)\% Processor Performance"
PERF_INSTANCE_RE = re.compile(r"^(\d+),(\d+)$")


class _PdhCounterValue(ctypes.Structure):
    class _Value(ctypes.Union):
        _fields_ = [
            ("longValue", wintypes.LONG),
            ("doubleValue", ctypes.c_double),
            ("largeValue", ctypes.c_longlong),
            ("AnsiStringValue", ctypes.c_char_p),
            ("WideStringValue", ctypes.c_wchar_p),
        ]

    _anonymous_ = ("_value",)
    _fields_ = [("CStatus", wintypes.DWORD), ("_value", _Value)]


class _PdhItem(ctypes.Structure):
    _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", _PdhCounterValue)]


class WindowsCpuFrequency:
    """按逻辑处理器读取 Windows 当前频率（MHz）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._pdh = None
        self._query = None
        self._counter = None
        self._base_mhz = 0.0
        self._ok = False
        self._last_collect = 0.0
        self._init()

    def _init(self):
        if sys.platform != "win32":
            return
        try:
            freq = psutil.cpu_freq()
            base = float(freq.max or freq.current or 0) if freq else 0.0
            if base <= 0:
                raise RuntimeError("Windows 未提供 CPU 基准频率")
            pdh = ctypes.WinDLL("pdh", use_last_error=True)
            pdh.PdhOpenQueryW.argtypes = [
                wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            pdh.PdhOpenQueryW.restype = ctypes.c_ulong
            pdh.PdhAddEnglishCounterW.argtypes = [
                ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p)]
            pdh.PdhAddEnglishCounterW.restype = ctypes.c_ulong
            pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
            pdh.PdhCollectQueryData.restype = ctypes.c_ulong
            pdh.PdhGetFormattedCounterArrayW.argtypes = [
                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_PdhItem)]
            pdh.PdhGetFormattedCounterArrayW.restype = ctypes.c_ulong
            pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
            pdh.PdhCloseQuery.restype = ctypes.c_ulong

            self._pdh = pdh
            query = ctypes.c_void_p()
            rc = pdh.PdhOpenQueryW(None, None, ctypes.byref(query))
            if rc != PDH_SUCCESS:
                raise OSError(f"PdhOpenQueryW 失败: 0x{rc:08X}")
            self._query = query
            counter = ctypes.c_void_p()
            rc = pdh.PdhAddEnglishCounterW(
                query, PERF_COUNTER_PATH, None, ctypes.byref(counter))
            if rc != PDH_SUCCESS:
                raise OSError(f"PdhAddEnglishCounterW 失败: 0x{rc:08X}")
            self._counter = counter
            self._base_mhz = base
            self._ok = True
            # 预热一次，下一 tick 就有可用的百分比。
            self._pdh.PdhCollectQueryData(self._query)
            self._last_collect = time.monotonic()
            log.debug("Windows CPU 频率计数器已启用（基准 %.0fMHz）", base)
        except Exception as e:
            self.close()
            log.debug("Windows CPU 频率计数器不可用: %s", e)

    def read_clocks(self):
        """返回 [{"name": "核心1", "mhz": ...}, ...]；不可用时返回 []。"""
        if not self._ok or self._pdh is None:
            return []
        with self._lock:
            try:
                # 查询刚建立后立刻二次采样时，计数器的采样区间近乎为零，
                # 可能返回 200% 以上的异常瞬时值。首次 tick 使用 psutil 基准频率，
                # 等采样区间足够长再采用 PDH 动态频率。
                if time.monotonic() - self._last_collect < MIN_SAMPLE_INTERVAL:
                    return []
                if self._pdh.PdhCollectQueryData(self._query) != PDH_SUCCESS:
                    return []
                self._last_collect = time.monotonic()
                size = wintypes.DWORD(0)
                count = wintypes.DWORD(0)
                rc = self._pdh.PdhGetFormattedCounterArrayW(
                    self._counter, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
                    ctypes.byref(size), ctypes.byref(count), None)
                if rc != PDH_MORE_DATA or size.value == 0 or count.value == 0:
                    return []
                buf = (ctypes.c_byte * size.value)()
                rc = self._pdh.PdhGetFormattedCounterArrayW(
                    self._counter, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
                    ctypes.byref(size), ctypes.byref(count),
                    ctypes.cast(buf, ctypes.POINTER(_PdhItem)))
                if rc != PDH_SUCCESS:
                    return []
                items = ctypes.cast(buf, ctypes.POINTER(_PdhItem))
                found = []
                for i in range(count.value):
                    item = items[i]
                    m = PERF_INSTANCE_RE.match(item.szName or "")
                    if not m or item.FmtValue.CStatus != PDH_SUCCESS:
                        continue
                    perf = item.FmtValue.doubleValue
                    if not math.isfinite(perf) or perf <= 0:
                        continue
                    mhz = int(round(self._base_mhz * perf / 100.0))
                    if mhz > 0:
                        found.append(((int(m.group(1)), int(m.group(2))), mhz))
                found.sort()
                return [{"name": f"核心{i + 1}", "mhz": mhz}
                        for i, (_, mhz) in enumerate(found[:12])]
            except Exception as e:
                log.debug("Windows CPU 频率读取异常: %s", e)
                return []

    def close(self):
        with getattr(self, "_lock", threading.Lock()):
            pdh, query = self._pdh, self._query
            self._ok = False
            self._pdh = None
            self._query = None
            self._counter = None
            if pdh is not None and query is not None:
                try:
                    pdh.PdhCloseQuery(query)
                except Exception:
                    pass
