# -*- coding: utf-8 -*-
r"""Windows GPU 引擎负载读取（PDH 性能计数器）。

LibreHardwareMonitor 在部分虚拟 GPU、较新显卡或驱动上读不到 GPU 负载时，
Windows 的 ``\GPU Engine(*)\Utilization Percentage`` 计数器通常仍可用。
这里把同一引擎的多个进程实例相加，再取最忙的引擎，口径接近任务管理器的
“GPU 利用率”。

读取失败返回 None，调用方会继续显示 ``--%``。
"""
import ctypes
import logging
import math
import re
import sys
import threading
import time
from ctypes import wintypes

from .cpu_freq import (
    PDH_FMT_DOUBLE, PDH_FMT_NOCAP100, PDH_MORE_DATA, PDH_SUCCESS, _PdhItem)

log = logging.getLogger("deeplink.gpu_load")

COUNTER_PATH = r"\GPU Engine(*)\Utilization Percentage"
MIN_SAMPLE_INTERVAL = 0.25
GPU_INSTANCE_RE = re.compile(r"^pid_\d+_(.+)$")


def pick_gpu_utilization(instances):
    """把 (实例名, 百分比) 列表聚合成最忙引擎的 GPU 利用率。

    实例名示例::

        pid_13580_luid_0x00000000_0x0000dda8_phys_0_eng_0_engtype_3d

    同一引擎会按进程拆成多个实例，因此先去掉 ``pid_<pid>_`` 前缀，
    按剩余部分分组求和，再取最大值并限制到 0–100。
    """
    groups = {}
    for name, value in instances or []:
        try:
            v = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(v) or v < 0:
            continue
        sname = str(name or "").strip()
        if not sname or sname.lower() in ("_total", "total"):
            continue
        m = GPU_INSTANCE_RE.match(sname)
        key = m.group(1) if m else sname
        groups[key] = groups.get(key, 0.0) + v
    if not groups:
        return None
    return min(100.0, max(groups.values()))


class WindowsGpuLoad:
    """用 PDH 读取 Windows GPU Engine 负载（百分比）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._pdh = None
        self._query = None
        self._counter = None
        self._ok = False
        self._last_collect = 0.0
        self._init()

    def _init(self):
        if sys.platform != "win32":
            return
        try:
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
                query, COUNTER_PATH, None, ctypes.byref(counter))
            if rc != PDH_SUCCESS:
                raise OSError(f"PdhAddEnglishCounterW 失败: 0x{rc:08X}")
            self._counter = counter
            self._ok = True
            # 预热一次，下一次 read 的采样区间才有效。
            pdh.PdhCollectQueryData(self._query)
            self._last_collect = time.monotonic()
            log.debug("Windows GPU 负载计数器已启用")
        except Exception as e:
            self.close()
            log.debug("Windows GPU 负载计数器不可用: %s", e)

    def read(self):
        """返回 0–100 的 GPU 利用率，或读取失败时返回 None。"""
        if not self._ok or self._pdh is None:
            return None
        with self._lock:
            try:
                if time.monotonic() - self._last_collect < MIN_SAMPLE_INTERVAL:
                    return None
                if self._pdh.PdhCollectQueryData(self._query) != PDH_SUCCESS:
                    return None
                self._last_collect = time.monotonic()
                size = wintypes.DWORD(0)
                count = wintypes.DWORD(0)
                rc = self._pdh.PdhGetFormattedCounterArrayW(
                    self._counter, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
                    ctypes.byref(size), ctypes.byref(count), None)
                if rc != PDH_MORE_DATA or size.value == 0 or count.value == 0:
                    return None
                buf = (ctypes.c_byte * size.value)()
                rc = self._pdh.PdhGetFormattedCounterArrayW(
                    self._counter, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100,
                    ctypes.byref(size), ctypes.byref(count),
                    ctypes.cast(buf, ctypes.POINTER(_PdhItem)))
                if rc != PDH_SUCCESS:
                    return None
                items = ctypes.cast(buf, ctypes.POINTER(_PdhItem))
                samples = []
                for i in range(count.value):
                    item = items[i]
                    # CStatus 0/1 分别是 PDH_CSTATUS_VALID_DATA/NEW_DATA。
                    if int(item.FmtValue.CStatus) not in (0, 1):
                        continue
                    samples.append((item.szName, item.FmtValue.doubleValue))
                return pick_gpu_utilization(samples)
            except Exception as e:
                log.debug("Windows GPU 负载读取异常: %s", e)
                return None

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
