# -*- coding: utf-8 -*-
"""可选的只读传感器助手。

普通权限的 DeepLink 只能通过 LibreHardwareMonitor 读到显卡相关传感器，
CPU/主板风扇（例如 IT8613E SuperIO）通常需要管理员权限。安装器可以按
用户选择注册一个登录时以最高权限启动的计划任务：

    DeepLink.exe --sensor-helper

助手只读取 LHM 的温度/风扇传感器（不读取麦克风、摄像头、网络输入），
周期性写入 ``%LOCALAPPDATA%\\DeepLink\\sensor-helper.json``，由主进程的
StatusCollector 合并到状态和传感器源列表。助手不监听端口，也不接受
来自网络的请求。
"""
from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import sys
import tempfile
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

HELPER_STATUS_NAME = "sensor-helper.json"
HELPER_LOG_NAME = "sensor-helper.log"
HELPER_INTERVAL = 1.0
HELPER_MAX_AGE = 15.0
HELPER_MUTEX_NAME = "Local\\DeepLink_SensorHelper"
HELPER_ALLOW_UNELEVATED_ENV = "DEEPLINK_SENSOR_HELPER_ALLOW_UNELEVATED"
HELPER_FILE_ENV = "DEEPLINK_SENSOR_HELPER_FILE"

log = logging.getLogger("deeplink.sensor_helper")


def helper_status_file():
    """传感器助手共享数据路径（可通过环境变量覆盖，供测试/特殊安装使用）。"""
    override = (os.environ.get(HELPER_FILE_ENV) or "").strip()
    if override:
        return Path(override).expanduser()
    la = (os.environ.get("LOCALAPPDATA") or "").strip()
    if la:
        return Path(la) / "DeepLink" / HELPER_STATUS_NAME
    return Path(tempfile.gettempdir()) / "DeepLink" / HELPER_STATUS_NAME


def _number(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def read_status(path=None, max_age=HELPER_MAX_AGE, now=None):
    """读取助手状态；文件不存在、过期、损坏或助手术知失败时返回 None。"""
    p = Path(path) if path is not None else helper_status_file()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("ok") is not True:
        return None
    try:
        ts = float(data.get("ts"))
    except (TypeError, ValueError):
        return None
    current = time.time() if now is None else float(now)
    if not math.isfinite(ts) or abs(current - ts) > max_age:
        return None
    return data


def _merge_source(dest, extra, value_key, with_kind=False):
    """把助手源合并进本地源；本地已有值的同 ID 传感器优先，缺值项由助手补齐。"""
    by_id = {}
    for item in dest:
        ident = item.get("id")
        if ident and ident not in by_id:
            by_id[ident] = item
    for item in extra or []:
        if not isinstance(item, dict):
            continue
        ident = item.get("id")
        if not ident:
            continue
        value = _number(item.get(value_key))
        if value_key == "rpm" and value is not None and value < 0:
            value = None
        existing = by_id.get(ident)
        if existing is not None:
            if existing.get(value_key) is None and value is not None:
                existing[value_key] = value
            if not existing.get("name") and item.get("name"):
                existing["name"] = str(item["name"])
            if with_kind and not existing.get("kind") and item.get("kind"):
                existing["kind"] = str(item["kind"])
            continue
        copy = {"id": str(ident), "name": str(item.get("name") or ident),
                value_key: value}
        if with_kind:
            copy["kind"] = str(item.get("kind") or "other")
        dest.append(copy)
        by_id[ident] = copy


def merge_sensor_sources(local_temps, local_fans, helper_data):
    """合并本地 LHM 与提权助手提供的温度/风扇源。

    返回新列表，不修改调用方缓存。助手数据为 None/无效时返回本地列表副本。
    """
    temps = [dict(x) for x in (local_temps or []) if isinstance(x, dict)]
    fans = [dict(x) for x in (local_fans or []) if isinstance(x, dict)]
    if isinstance(helper_data, dict) and helper_data.get("ok") is True:
        _merge_source(temps, helper_data.get("temps"), "value", with_kind=True)
        _merge_source(fans, helper_data.get("fans"), "rpm")
    return temps, fans


def _is_elevated():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _close_handle(handle):
    if not handle:
        return
    try:
        k32 = ctypes.WinDLL("kernel32")
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle(handle)
    except Exception:
        pass


def _acquire_mutex():
    """返回 (handle, error)。error 为空表示拿到锁；already_running 表示已有助手。"""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.CreateMutexW(None, False, HELPER_MUTEX_NAME)
        if not handle:
            return None, "CreateMutexW failed"
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(handle)
            return None, "already_running"
        return handle, ""
    except Exception as e:
        return None, str(e)


def _configure_logging(status_file):
    """助手独立日志，避免占用主程序的 app.log。"""
    log_path = status_file.parent / "logs" / HELPER_LOG_NAME
    try:
        status_file.parent.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    root = logging.getLogger()
    if getattr(root, "_deeplink_helper_logging", False):
        return
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        fh = RotatingFileHandler(str(log_path), maxBytes=512 * 1024,
                                 backupCount=2, encoding="utf-8")
        fh.setFormatter(formatter)
        root.addHandler(fh)
    except OSError:
        pass
    try:
        sh = logging.StreamHandler()
        sh.setFormatter(formatter)
        root.addHandler(sh)
    except Exception:
        pass
    root._deeplink_helper_logging = True


def _sanitize_sources(items, value_key, with_kind=False):
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        ident = str(item.get("id") or "").strip()
        if not ident:
            continue
        value = _number(item.get(value_key))
        if value_key == "rpm" and value is not None and value < 0:
            value = None
        out = {"id": ident, "name": str(item.get("name") or ident), value_key: value}
        if with_kind:
            out["kind"] = str(item.get("kind") or "other")
        result.append(out)
    return result


def _fps_payload(fps):
    """取 FPS 快照；采集器缺失或异常时回退到 no_game，绝不影响助手状态写入。"""
    if fps is not None:
        try:
            sample = fps.snapshot()
            if isinstance(sample, dict):
                return sample
        except Exception:
            log.debug("读取 FPS 快照失败", exc_info=True)
    try:
        from .fps_collector import default_sample
        return default_sample()
    except Exception:
        return {"state": "no_game", "fps": None, "game": None,
                "source": "presentmon", "detail": None}


def _start_fps_collector():
    """创建并启动 FPS 采集器；任何失败只记日志，不影响传感器助手。"""
    try:
        from .fps_collector import FpsCollector
        collector = FpsCollector()
        collector.start()
        return collector
    except Exception as exc:
        log.warning("FPS 采集器初始化失败（不影响传感器采集）: %s", exc)
        return None


def _build_payload(collector, fps=None):
    """从完整状态采集器生成助手文件。

    - temps/fans 保持旧格式（rpm/value），兼容旧版主进程；
    - status/sensors 是新版完整状态，主进程可直接使用而无需再启动状态子进程；
    - status["fps"] 是游戏帧率快照（固定 schema，见 fps_collector 模块）；
      fps 未启动/失败时写 no_game 样本，保证字段始终存在。
    """
    status = collector.snapshot()
    if isinstance(status, dict):
        status = dict(status)
    else:
        status = {}
    status["fps"] = _fps_payload(fps)
    sensors = collector.sensors()
    temp_sources = sensors.get("tempSources") or []
    fan_raw = sensors.get("fanSources") or []
    fans = [{"id": item.get("id"), "name": item.get("name"),
             "rpm": item.get("value")} for item in fan_raw if isinstance(item, dict)]
    return {
        "ok": True,
        "elevated": _is_elevated(),
        "pid": os.getpid(),
        "ts": time.time(),
        "fans": fans,
        "temps": temp_sources,
        "status": status,
        "sensors": {
            "tempSources": temp_sources,
            "fanSources": fan_raw,
            "acpiOk": bool(sensors.get("acpiOk")),
            "current": sensors.get("current") or {},
        },
    }


def _write_status(path, payload):
    """原子写入状态文件，避免主进程读到半截 JSON。"""
    tmp = path.with_name(path.name + ".%d.tmp" % os.getpid())
    try:
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        text = json.dumps({"ok": False, "ts": time.time(),
                           "error": "传感器数据序列化失败"}, ensure_ascii=False)
    for _ in range(3):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text, encoding="utf-8")
            os.replace(str(tmp), str(path))
            return True
        except OSError:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            time.sleep(0.05)
    return False


def run_sensor_helper():
    """助手进程入口；正常常驻直到用户注销/系统关闭。"""
    status_path = helper_status_file()
    _configure_logging(status_path)
    if not _is_elevated() and os.environ.get(HELPER_ALLOW_UNELEVATED_ENV) != "1":
        log.error("传感器助手需要管理员权限；非管理员进程退出")
        return 2
    handle, err = _acquire_mutex()
    if not handle:
        if err == "already_running":
            log.info("传感器助手已在运行，本次退出")
            return 0
        log.error("无法获取传感器助手互斥锁: %s", err)
        return 1
    collector = None
    fps = None
    try:
        from .paths import LIB_DIR
        from .status import StatusCollector

        # 助手直接运行完整的状态采集线程（psutil + LHM + ACPI），把完整快照
        # 写入状态文件；主进程读取后无需再启动 --status-worker。
        collector = StatusCollector(str(LIB_DIR), interval=HELPER_INTERVAL,
                                    use_helper=False)
        collector.start()
        # 复用已提权的助手进程采集当前游戏 FPS（PresentMon/ETW），不新增常驻服务；
        # 只在检测到当前游戏时才启动 PresentMon，空闲时仅一个极轻量轮询线程。
        fps = _start_fps_collector()
        log.info("传感器助手启动 pid=%s elevated=%s interval=%.1fs",
                 os.getpid(), _is_elevated(), HELPER_INTERVAL)
        # 等第一轮真实采集完成，避免主进程读到空的初始快照。
        initial_ts = collector.snapshot().get("ts")
        wait_until = time.monotonic() + 20.0
        while collector.is_alive() and time.monotonic() < wait_until:
            snap = collector.snapshot()
            if snap.get("ts") != initial_ts:
                break
            time.sleep(0.1)
        last_ts = object()
        while True:
            snap = collector.snapshot()
            ts = snap.get("ts")
            if ts != last_ts:
                last_ts = ts
                try:
                    payload = _build_payload(collector, fps)
                    payload["ts"] = time.time()
                except Exception as e:
                    log.warning("读取传感器失败: %s", e)
                    payload = {"ok": False, "elevated": _is_elevated(),
                               "pid": os.getpid(), "ts": time.time(),
                               "error": str(e)}
                if not _write_status(status_path, payload):
                    log.warning("无法写入传感器状态文件: %s", status_path)
            if not collector.is_alive():
                log.error("状态采集线程已退出，传感器助手停止")
                break
            time.sleep(0.25)
    except KeyboardInterrupt:
        log.info("传感器助手收到退出信号")
        return 0
    finally:
        if fps is not None:
            try:
                fps.close()
            except Exception:
                log.debug("关闭 FPS 采集器失败", exc_info=True)
        if collector is not None:
            try:
                collector.stop()
            except Exception:
                pass
        _close_handle(handle)
