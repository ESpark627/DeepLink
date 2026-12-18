# -*- coding: utf-8 -*-
"""主进程侧的状态采集子进程客户端。

psutil / pythonnet / LibreHardwareMonitor 全部隔离在独立子进程中运行；主进程
（HTTP/托盘/音频）只通过管道接收轻量的状态 JSON，不导入重型库。
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time
import copy

log = logging.getLogger("deeplink.status.client")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class StatusClient:
    def __init__(self, interval=1.0, temp_source="auto", fan_source="auto"):
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._proc = None
        self._reader = None
        self._snapshot = None
        self._sensors = {
            "available": False,
            "tempSources": [],
            "fanSources": [],
            "current": {"tempSource": temp_source or "auto",
                        "fanSource": fan_source or "auto"},
            "acpiOk": False,
        }
        self._interval = float(interval)
        self._temp = temp_source or "auto"
        self._fan = fan_source or "auto"
        self._write_lock = threading.Lock()
        self._mode = "worker"
        self._helper_cache = (0.0, None)
        self._helper_logged = False

    # ---------- 进程管理 ----------

    def is_alive(self):
        if self._helper_full() is not None:
            return True
        with self._lock:
            proc = self._proc
            return proc is not None and proc.poll() is None

    def _build_command(self):
        from server.paths import DATA_DIR
        env = os.environ.copy()
        env["DEEPLINK_DATA_DIR"] = str(DATA_DIR)
        env["DEEPLINK_STATUS_INTERVAL"] = str(self._interval)
        env["DEEPLINK_TEMP_SOURCE"] = self._temp
        env["DEEPLINK_FAN_SOURCE"] = self._fan
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--status-worker"]
            cwd = os.path.dirname(os.path.abspath(sys.executable))
        else:
            main_py = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "main.py")
            cmd = [sys.executable, main_py, "--status-worker"]
            cwd = os.path.dirname(main_py)
        return cmd, env, cwd

    def start(self):
        helper = self._helper_full(force=True)
        if helper is not None:
            self._enter_helper(helper)
            return self
        with self._lock:
            self._mode = "worker"
            proc = self._proc
            if proc is not None and proc.poll() is None:
                return self
            self._snapshot = None
            self._sensors = dict(self._sensors)
            try:
                cmd, env, cwd = self._build_command()
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, text=True,
                    encoding="utf-8", errors="replace", cwd=cwd, env=env,
                    bufsize=1, creationflags=_CREATE_NO_WINDOW)
            except Exception:
                log.exception("启动状态采集子进程失败")
                self._proc = None
                return self
            self._proc = proc
            reader = threading.Thread(target=self._read_loop, args=(proc,),
                                      name="status-client-reader", daemon=True)
            self._reader = reader
            reader.start()
        return self

    def configure(self, interval=None, temp_source=None, fan_source=None):
        msg = {}
        with self._lock:
            if interval is not None:
                try:
                    interval = max(0.5, min(60.0, float(interval)))
                except Exception:
                    interval = 1.0
                if interval != self._interval:
                    self._interval = interval
                    msg["interval"] = interval
            if temp_source is not None and str(temp_source) != self._temp:
                self._temp = str(temp_source or "auto")
                msg["tempSource"] = self._temp
                self._sensors.setdefault("current", {})["tempSource"] = self._temp
            if fan_source is not None and str(fan_source) != self._fan:
                self._fan = str(fan_source or "auto")
                msg["fanSource"] = self._fan
                self._sensors.setdefault("current", {})["fanSource"] = self._fan
            alive = self._proc is not None and self._proc.poll() is None
        if msg and alive:
            self._send({"type": "config", **msg})

    def _send(self, obj):
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            with self._write_lock:
                proc.stdin.write(line)
                proc.stdin.flush()
            return True
        except Exception:
            return False

    def _read_loop(self, proc):
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if msg.get("type") != "status":
                    continue
                with self._lock:
                    if self._proc is not proc:
                        return
                    status = msg.get("status")
                    if isinstance(status, dict):
                        self._snapshot = status
                    sensors = msg.get("sensors")
                    if isinstance(sensors, dict):
                        sensors = dict(sensors)
                        sensors["available"] = True
                        self._sensors = sensors
                    self._cond.notify_all()
        except Exception:
            log.debug("状态子进程输出读取结束", exc_info=True)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._snapshot = None
                    self._sensors["available"] = False
                self._cond.notify_all()

    def stop(self, timeout=3.0):
        with self._lock:
            proc, self._proc = self._proc, None
            self._snapshot = None
            self._sensors["available"] = False
            reader = self._reader
            self._reader = None
            self._mode = "worker"
            self._helper_cache = (0.0, None)
            self._cond.notify_all()
        if proc is not None:
            self._shutdown_worker(proc, reader, timeout)

    def _shutdown_worker(self, proc, reader=None, timeout=3.0):
        try:
            with self._write_lock:
                if proc.stdin is not None:
                    proc.stdin.write('{"type":"stop"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=timeout)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if reader is not None and reader.is_alive() and \
                reader is not threading.current_thread():
            reader.join(timeout=1.0)

    def _helper_full(self, force=False):
        """读取提权传感器助手的完整状态；旧版助手（只有温度/风扇）返回 None。"""
        now = time.monotonic()
        with self._lock:
            cached_ts, cached = self._helper_cache
            if not force and now - cached_ts < 0.5:
                return cached
        data = None
        try:
            from .sensor_helper import read_status
            raw = read_status()
            if (isinstance(raw, dict)
                    and isinstance(raw.get("status"), dict)
                    and isinstance(raw.get("sensors"), dict)):
                data = raw
        except Exception:
            log.debug("读取提权传感器助手完整状态失败", exc_info=True)
        with self._lock:
            self._helper_cache = (now, data)
        return data

    def _enter_helper(self, helper):
        with self._lock:
            self._mode = "helper"
            proc, self._proc = self._proc, None
            reader, self._reader = self._reader, None
            if proc is not None:
                self._snapshot = None
                self._sensors["available"] = False
            if not self._helper_logged:
                self._helper_logged = True
                log.info("使用提权传感器助手的完整状态，不启动状态采集子进程")
            self._cond.notify_all()
        if proc is not None:
            threading.Thread(target=self._shutdown_worker,
                             args=(proc, reader), name="status-worker-retire",
                             daemon=True).start()

    # ---------- 读取 ----------

    def snapshot(self):
        helper = self._helper_full()
        if helper is not None:
            self._enter_helper(helper)
            return self._apply_helper(helper)
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return None
            snap = self._snapshot
        return snap

    def _apply_helper(self, helper):
        """把主进程的温/风扇源设置应用到助手快照（主进程无需导入 psutil/LHM）。"""
        from .sensor_select import pick_fans, pick_temp
        status = copy.deepcopy(helper.get("status") or {})
        sensors = helper.get("sensors") or {}
        temps = sensors.get("tempSources") or []
        fans = sensors.get("fanSources") or []
        cpu = status.setdefault("cpu", {})
        picked = pick_temp(temps, self._temp)
        if picked is not None:
            cpu["temp"] = picked["value"]
            cpu["tempSource"] = picked["name"]
            cpu["tempSourceId"] = picked["id"]
        elif self._temp != "auto":
            cpu["tempSource"] = self._temp
            cpu["tempSourceId"] = self._temp
        status["fans"] = pick_fans(fans, self._fan)
        has_hardware = (
            any(s.get("value") is not None for s in temps)
            or any((s.get("rpm") if "rpm" in s else s.get("value")) is not None
                   for s in fans)
            or (status.get("gpu") or {}).get("mem") is not None)
        status["hardwareSensors"] = bool(has_hardware)
        if not status.get("ts"):
            status["ts"] = helper.get("ts")
        return status

    def sensors(self):
        helper = self._helper_full()
        if helper is not None:
            self._enter_helper(helper)
            s = helper.get("sensors") or {}
            return {
                "available": True,
                "tempSources": [dict(x) for x in s.get("tempSources", [])],
                "fanSources": [dict(x) for x in s.get("fanSources", [])],
                "current": {"tempSource": self._temp, "fanSource": self._fan},
                "acpiOk": bool(s.get("acpiOk")),
            }
        with self._lock:
            proc = self._proc
            data = {
                "available": bool(proc is not None and proc.poll() is None),
                "tempSources": [dict(x) for x in self._sensors.get("tempSources", [])],
                "fanSources": [dict(x) for x in self._sensors.get("fanSources", [])],
                "current": dict(self._sensors.get("current", {})),
                "acpiOk": bool(self._sensors.get("acpiOk")),
            }
        return data

    def wait_first(self, timeout=10.0):
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            snap = self.snapshot()
            if snap is not None:
                return snap
            with self._cond:
                proc = self._proc
                if proc is None or proc.poll() is not None:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(min(0.25, remaining))
