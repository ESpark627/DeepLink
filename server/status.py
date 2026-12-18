# -*- coding: utf-8 -*-
"""PC 状态监控：CPU/GPU/硬盘/ACPI 温度与风扇转速（LibreHardwareMonitorLib + WMI）+ psutil

温度/转速源可由用户选择（temp_source / fan_source 设置）：
- "auto" 温度按 CPU Package → Core Max → ACPI 热区 → GPU 核心 → GPU 热点 → 其他 择优；
- "auto" 转速 = 全部风扇；
- 指定 id 时只读该传感器（无读数则返回 None，主界面显示 --）。
"""
import logging
import math
import os
import platform
import threading
import time

import psutil

from .sensor_select import pick_fans, pick_temp
from .sensor_helper import merge_sensor_sources, read_status as read_helper_status

log = logging.getLogger("deeplink.status")


def pick_gpu_load(loads):
    """从 LHM 的 GPU Load 传感器中选择最接近 Windows 任务管理器的数值。

    Windows 的 GPU 利用率取最忙引擎；LHM 将各 D3D 引擎分别暴露为
    ``D3D 3D``/``D3D Copy`` 等 Load 传感器。没有引擎计数器时退回
    ``GPU Core``；内存控制器占用不参与 GPU 计算负载。
    """
    d3d, core, other = [], [], []
    for name, value in loads or []:
        if value is None:
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(v):
            continue
        lname = str(name).strip().lower()
        if "memory" in lname:
            continue
        if lname.startswith("d3d"):
            d3d.append(v)
        elif lname in ("gpu core", "gpu package", "gpu total"):
            core.append(v)
        elif "gpu" in lname:
            other.append(v)
    if d3d:
        return max(d3d)
    if core:
        return max(core)
    if other:
        return max(other)
    return None


class StatusCollector(threading.Thread):
    def __init__(self, lib_dir, interval=1.0, settings_provider=None,
                 use_helper=True):
        super().__init__(daemon=True, name="status")
        self.interval = interval
        self.lib_dir = str(lib_dir)
        self.settings_provider = settings_provider
        self.use_helper = bool(use_helper)
        self._lock = threading.Lock()
        self._data = self._empty()
        self._sensors = {"temp": [], "fan": [], "acpiOk": None}
        self._sensors_lock = threading.Lock()
        self._lhw = None
        self._lhw_ok = False
        self._lhw_err = None
        self._lhw_retry_allowed = True
        self._lhw_skipped_for_helper = False
        self._cpu_freq = None
        self._gpu_load = None
        self._stop_event = threading.Event()
        self._net_last = None
        self._net_ts = time.time()
        self._acpi_next = 0.0
        self._acpi_val = None
        self._acpi_err = None
        self._helper_active = False
        try:
            psutil.cpu_percent(None)   # 预热
            self._net_last = psutil.net_io_counters()
        except Exception:
            pass

    def _empty(self):
        return {"cpu": {"name": "", "temp": None, "tempSource": None, "tempSourceId": "auto",
                        "load": 0.0, "clocks": []},
                "gpu": {"name": "", "temp": None, "load": None, "mem": None},
                "ram": {"used": 0.0, "total": 0.0, "load": 0.0},
                "fans": [], "pcBattery": None,
                "net": {"up": 0.0, "down": 0.0},
                "sensorsOk": False, "sensorsErr": None,
                "hardwareSensors": False, "ts": time.time()}

    def stop(self):
        self._stop_event.set()
        # 等待采集线程退出后再释放组件，避免旧/新 StatusCollector 同时持有 LHM。
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=2.0)

    def _sel(self):
        t, f = "auto", "auto"
        try:
            if self.settings_provider:
                got = self.settings_provider()
                if got:
                    t, f = got
        except Exception:
            pass
        return t or "auto", f or "auto"

    # ---------- LibreHardwareMonitor ----------

    def _init_lhw(self):
        import sys
        if os.environ.get("DEEPLINK_DISABLE_LHM") == "1":
            self._lhw_ok = False
            self._lhw_err = "硬件传感器已禁用 (DEEPLINK_DISABLE_LHM=1)"
            self._lhw_retry_allowed = False
            log.info("%s", self._lhw_err)
            return
        if self.use_helper:
            try:
                helper = read_helper_status()
            except Exception:
                helper = None
            if isinstance(helper, dict) and isinstance(helper.get("status"), dict):
                self._lhw_ok = False
                self._lhw_skipped_for_helper = True
                if not self._lhw_err:
                    log.info("提权传感器助手已提供完整状态，跳过本机 LibreHardwareMonitor")
                self._lhw_err = "使用提权传感器助手的完整状态"
                self._lhw_retry_allowed = True
                return
        self._lhw_skipped_for_helper = False
        try:
            from .dotnet import init_clr, add_shims

            clr = init_clr()
            if clr is None:
                raise RuntimeError("pythonnet 不可用")
            add_shims(clr)
            if self.lib_dir not in sys.path:
                sys.path.insert(0, self.lib_dir)
            clr.AddReference("HidSharp")
            clr.AddReference("LibreHardwareMonitorLib")
            from LibreHardwareMonitor.Hardware import Computer
            c = Computer()
            c.IsCpuEnabled = True
            c.IsGpuEnabled = True
            c.IsMemoryEnabled = True
            c.IsMotherboardEnabled = True
            c.IsControllerEnabled = True
            c.IsNetworkEnabled = True
            c.IsStorageEnabled = True
            c.IsPsuEnabled = True
            c.IsBatteryEnabled = True
            c.Open()
            self._lhw = c
            self._lhw_ok = True
            log.info("LibreHardwareMonitor 传感器已加载")
        except Exception as e:
            self._lhw_ok = False
            self._lhw_err = f"温度/风扇传感器不可用: {e}"
            log.warning("%s", self._lhw_err)

    def _walk(self, hw, out, depth=0):
        """遍历 LHM 传感器：同时填状态字段与传感器源清单。"""
        if depth > 4:
            return
        try:
            hw.Update()
        except Exception:
            pass
        try:
            htype = str(hw.HardwareType).lower()
            hname = str(hw.Name)
            is_cpu = htype.startswith("cpu")
            is_gpu = htype.startswith("gpu") or "radeon" in hname.lower() or "geforce" in hname.lower()
            for s in hw.Sensors:
                st = str(s.SensorType)
                sname = str(s.Name)
                try:
                    v = float(s.Value)
                except Exception:
                    v = None
                if st == "Temperature":
                    kind = "cpu" if is_cpu else "gpu" if is_gpu else "other"
                    out["temps"].append({"id": f"{hname}:{sname}", "name": f"{hname} {sname}",
                                         "kind": kind, "value": v})
                    if v is None:
                        continue
                    if is_cpu:
                        if sname in ("CPU Package", "Core Average", "Core Max", "CPU Core", "CPU"):
                            out["cpu_temp"] = v
                        elif out["cpu_temp"] is None:
                            out["cpu_temp"] = v
                    elif is_gpu:
                        if out["gpu"]["temp"] is None or v > out["gpu"]["temp"]:
                            out["gpu"]["temp"] = v
                elif st == "Clock":
                    if (is_cpu and "core" in sname.lower()
                            and v is not None and math.isfinite(v) and v > 0
                            and len(out["clocks"]) < 12):
                        out["clocks"].append({"name": sname, "mhz": v})
                elif st == "Load":
                    if is_cpu and sname in ("CPU Total", "CPU 总负载"):
                        out["cpu_load"] = v
                    elif is_gpu and v is not None:
                        out["gpu_loads"].append((sname, v))
                elif st == "Fan":
                    out["fans"].append({"id": f"{hname}:{sname}",
                                        "name": f"{hname} {sname}", "rpm": v})
                elif st == "SmallData":
                    if is_gpu and "memory" in sname.lower() and "used" in sname.lower():
                        out["gpu"]["mem"] = v / 1024.0     # MB -> GB
            if is_gpu and out["gpu"]["name"] is None:
                out["gpu"]["name"] = hname
            for sub in list(hw.SubHardware):
                self._walk(sub, out, depth + 1)
        except Exception:
            pass

    def _read_lhw(self):
        out = {"cpu_temp": None, "cpu_load": None, "clocks": [],
               "gpu": {"name": None, "temp": None, "load": None, "mem": None},
               "fans": [], "temps": [], "gpu_loads": []}
        try:
            for hw in list(self._lhw.Hardware):
                self._walk(hw, out)
        except Exception as e:
            log.debug("LHW 读取异常: %s", e)
        out["gpu"]["load"] = pick_gpu_load(out["gpu_loads"])
        return out

    # ---------- ACPI 热区（可选温度源，主板/系统支持时可用） ----------

    def _read_acpi(self):
        """通过 WMI root\\Wmi 读 ACPI 热区温度；不可用返回 None 并记录原因。"""
        now = time.time()
        if now < self._acpi_next:
            return self._acpi_val
        self._acpi_next = now + 10.0     # 最多每 10 秒试一次
        try:
            from System.Management import ManagementObjectSearcher
            searcher = ManagementObjectSearcher(
                "root\\Wmi", "SELECT * FROM MSAcpi_ThermalZoneTemperature")
            for mo in searcher.Get():
                raw = int(mo["CurrentTemperature"])
                val = round(raw / 10.0 - 273.15, 1)
                if 0 <= val <= 125:
                    self._acpi_val = val
                    self._acpi_err = None
                    return val
            self._acpi_val = None
            self._acpi_err = "ACPI 热区无数据"
            return None
        except Exception as e:
            self._acpi_val = None
            self._acpi_err = str(e)
            return None

    # ---------- 主循环 ----------

    def run(self):
        log.info("状态采集线程启动")
        self._init_lhw()
        try:
            from .cpu_freq import WindowsCpuFrequency
            self._cpu_freq = WindowsCpuFrequency()
        except Exception as e:
            self._cpu_freq = None
            log.debug("Windows CPU 频率回退不可用: %s", e)
        try:
            from .gpu_load import WindowsGpuLoad
            self._gpu_load = WindowsGpuLoad()
        except Exception as e:
            self._gpu_load = None
            log.debug("Windows GPU 负载回退不可用: %s", e)
        first = True
        next_lhw_retry = time.monotonic() + 30.0
        try:
            while not self._stop_event.is_set():
                t0 = time.time()
                try:
                    self._tick(first)
                    first = False
                except Exception as e:
                    log.debug("状态采集异常: %s", e)
                dt = time.time() - t0
                if (not self._lhw_ok and self._lhw_retry_allowed
                        and not self._stop_event.is_set()
                        and time.monotonic() >= next_lhw_retry):
                    self._init_lhw()
                    next_lhw_retry = time.monotonic() + (
                        0.0 if self._lhw_ok else 30.0)
                self._stop_event.wait(max(0.1, self.interval - dt))
        finally:
            if self._gpu_load is not None:
                try:
                    self._gpu_load.close()
                except Exception:
                    pass
            if self._cpu_freq is not None:
                try:
                    self._cpu_freq.close()
                except Exception:
                    pass
            # LHM 的 Computer 持有硬件枚举/原生传感器句柄，不会靠终结器及时释放；
            # 线程退出时必须显式 Close，否则反复开关状态页会在进程内累积。
            lhw, self._lhw = self._lhw, None
            if lhw is not None:
                try:
                    lhw.Close()
                except Exception:
                    pass
            self._lhw_ok = False
            log.info("状态采集线程退出")

    def _tick(self, first):
        data = self._empty()
        try:
            vm = psutil.virtual_memory()
            data["ram"] = {"used": round(vm.used / 2**30, 1),
                           "total": round(vm.total / 2**30, 1),
                           "load": vm.percent}
            data["cpu"]["load"] = psutil.cpu_percent(None)
            data["cpu"]["name"] = platform.processor() or "CPU"
            freqs = psutil.cpu_freq(percpu=True)
            if freqs:
                data["cpu"]["clocks"] = [
                    {"name": f"核心{i+1}", "mhz": int(f.current)}
                    for i, f in enumerate(freqs[:12]) if f and f.current]
            n = psutil.net_io_counters()
            now = time.time()
            if self._net_last and now > self._net_ts:
                up = (n.bytes_sent - self._net_last.bytes_sent) / (now - self._net_ts) / 2**20
                down = (n.bytes_recv - self._net_last.bytes_recv) / (now - self._net_ts) / 2**20
                data["net"] = {"up": round(max(0.0, up), 2), "down": round(max(0.0, down), 2)}
            self._net_last, self._net_ts = n, now
            bat = psutil.sensors_battery()
            if bat is not None:
                data["pcBattery"] = {"level": round(bat.percent, 0), "charging": bool(bat.power_plugged)}
        except Exception as e:
            log.debug("psutil 采集异常: %s", e)

        temp_sel, fan_sel = self._sel()
        lhm_clocks = []
        if self._lhw_ok:
            try:
                lh = self._read_lhw()
                self._last_lhw_temps = lh["temps"]
                self._last_lhw_fans = lh["fans"]
                if lh["cpu_temp"] is not None:
                    data["cpu"]["temp"] = round(lh["cpu_temp"], 1)
                if lh["cpu_load"] is not None and not data["cpu"]["load"]:
                    data["cpu"]["load"] = round(lh["cpu_load"], 1)
                lhm_clocks = lh["clocks"] or []
                if lhm_clocks:
                    data["cpu"]["clocks"] = lhm_clocks
                if lh["gpu"]["name"]:
                    data["gpu"] = {
                        "name": lh["gpu"]["name"],
                        "temp": round(lh["gpu"]["temp"], 1) if lh["gpu"]["temp"] is not None else None,
                        "load": round(lh["gpu"]["load"], 1) if lh["gpu"]["load"] is not None else None,
                        "mem": round(lh["gpu"]["mem"], 1) if lh["gpu"]["mem"] is not None else None}
                data["sensorsOk"] = True
            except Exception as e:
                log.debug("LHW 采集异常: %s", e)
        if data["gpu"]["load"] is None and self._gpu_load is not None:
            try:
                gpu_load = self._gpu_load.read()
                if gpu_load is not None:
                    data["gpu"]["load"] = round(gpu_load, 1)
            except Exception as e:
                log.debug("Windows GPU 负载回退异常: %s", e)
        if not lhm_clocks and self._cpu_freq is not None:
            try:
                dyn = self._cpu_freq.read_clocks()
                if dyn:
                    data["cpu"]["clocks"] = dyn
            except Exception as e:
                log.debug("Windows CPU 频率回退异常: %s", e)

        # 可选的提权传感器助手（CPU/主板风扇等只读传感器）
        helper_data = None
        if self.use_helper:
            try:
                helper_data = read_helper_status()
            except Exception as e:
                log.debug("读取传感器助手状态失败: %s", e)
            if (isinstance(helper_data, dict)
                    and isinstance(helper_data.get("status"), dict)
                    and self._lhw is not None):
                # 助手已能提供完整状态，本子进程不再保留第二份 LHM。
                lhw, self._lhw = self._lhw, None
                try:
                    lhw.Close()
                except Exception:
                    pass
                self._lhw_ok = False
                self._lhw_err = "使用提权传感器助手的完整状态"
                self._lhw_skipped_for_helper = True
                log.info("提权传感器助手已提供完整状态，已释放本机 LibreHardwareMonitor")
        helper_active = bool(helper_data)
        if helper_active != self._helper_active:
            if helper_active:
                log.info("提权传感器助手数据已接入")
            else:
                log.info("提权传感器助手数据不可用，已回退到本机传感器")
            self._helper_active = helper_active
        if helper_active:
            data["sensorsOk"] = True

        # 可选 ACPI 热区（机器支持时才有值）
        acpi_val = self._read_acpi()

        # 汇总传感器源清单 + 应用用户选择
        temp_sources, fan_sources = merge_sensor_sources(
            getattr(self, "_last_lhw_temps", None),
            getattr(self, "_last_lhw_fans", None),
            helper_data)
        if acpi_val is not None:
            temp_sources.append({
                "id": "acpi", "name": "ACPI 热区", "kind": "cpu", "value": acpi_val})
        # “温度/风扇/GPU 硬件传感器”是否至少读到一项；GPU 负载的 Windows
        # 性能计数器回退不算硬件传感器。界面据此提示虚拟机或传感器缺失。
        has_hardware_sensors = (
            any(s.get("value") is not None for s in temp_sources)
            or any(s.get("value") is not None for s in fan_sources)
            or data["gpu"]["mem"] is not None)
        data["hardwareSensors"] = bool(has_hardware_sensors)
        with self._sensors_lock:
            self._sensors = {"temp": temp_sources, "fan": fan_sources,
                             "acpiOk": acpi_val is not None}

        # 应用温度源
        picked = self._pick_temp(temp_sources, temp_sel)
        if picked is not None:
            data["cpu"]["temp"] = picked["value"]
            data["cpu"]["tempSource"] = picked["name"]
            data["cpu"]["tempSourceId"] = picked["id"]
        else:
            if temp_sel != "auto":
                data["cpu"]["tempSource"] = temp_sel
                data["cpu"]["tempSourceId"] = temp_sel
        data["fans"] = self._pick_fans(fan_sources, fan_sel)
        data["ts"] = time.time()
        with self._lock:
            self._data = data

    def _pick_temp(self, sources, sel):
        """按选择挑温度源（规则在 sensor_select，便于主进程共用）。"""
        return pick_temp(sources, sel)

    def _pick_fans(self, sources, sel):
        return pick_fans(sources, sel)

    def sensors(self):
        """传感器源清单（/api/sensors 用）"""
        with self._sensors_lock:
            t, f = self._sel()
            return {
                "tempSources": [{"id": s["id"], "name": s["name"], "kind": s["kind"],
                                 "value": s.get("value")} for s in self._sensors["temp"]],
                "fanSources": [{"id": s["id"], "name": s["name"],
                                "value": s.get("rpm")} for s in self._sensors["fan"]],
                "current": {"tempSource": t, "fanSource": f},
                "acpiOk": bool(self._sensors.get("acpiOk")),
            }

    def snapshot(self):
        with self._lock:
            return {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
                    for k, v in self._data.items()}
