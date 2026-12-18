# -*- coding: utf-8 -*-
"""状态采集子进程入口（由 main.py --status-worker 启动）。

协议（每行一个 JSON）：
  主进程 → 子进程： {"type":"config","interval":1.0,"tempSource":"auto","fanSource":"auto"}
                   {"type":"stop"}
  子进程 → 主进程： {"type":"status","status":{...},"sensors":{...}}
"""
import json
import logging
import os
import sys
import threading
import time

log = logging.getLogger("deeplink.status.worker")


def _setup_worker_logging():
    """子进程使用独立日志文件，避免与主进程争抢 app.log。"""
    try:
        from logging.handlers import RotatingFileHandler
        from server.paths import LOG_DIR
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(str(LOG_DIR / "status-worker.log"),
                                      maxBytes=300_000, backupCount=1,
                                      encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s [%(name)s] %(message)s", "%H:%M:%S"))
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(handler)
    except Exception:
        pass


def _env_float(name, default):
    try:
        return max(0.5, min(60.0, float(os.environ.get(name, default))))
    except Exception:
        return default


def _attach_fps(snap, fps):
    """把 FPS 快照附加到状态字典副本（不改调用方对象）。

    未提权/无助手时状态 worker 也会尝试采集 FPS；采集器缺失或异常时写
    no_game 样本，保证 status["fps"] 字段始终符合固定 schema，绝不让状态采集失败。
    """
    if not isinstance(snap, dict):
        return snap
    out = dict(snap)
    sample = None
    if fps is not None:
        try:
            sample = fps.snapshot()
        except Exception:
            log.debug("读取 FPS 快照失败", exc_info=True)
            sample = None
    if not isinstance(sample, dict):
        try:
            from server.fps_collector import default_sample
            sample = default_sample()
        except Exception:
            sample = {"state": "no_game", "fps": None, "game": None,
                      "source": "presentmon", "detail": None}
    out["fps"] = sample
    return out


def run_status_worker():
    try:
        _setup_worker_logging()
    except Exception:
        pass
    from server.paths import LIB_DIR
    from server.status import StatusCollector

    fps = None
    try:
        from server.fps_collector import FpsCollector
        fps = FpsCollector()
        fps.start()
    except Exception:
        log.warning("FPS 采集器初始化失败（不影响状态采集）", exc_info=True)
        fps = None

    cfg = {
        "interval": _env_float("DEEPLINK_STATUS_INTERVAL", 1.0),
        "temp": os.environ.get("DEEPLINK_TEMP_SOURCE", "auto") or "auto",
        "fan": os.environ.get("DEEPLINK_FAN_SOURCE", "auto") or "auto",
    }
    out_lock = threading.Lock()
    stop_event = threading.Event()

    def emit(obj):
        try:
            line = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            return
        try:
            with out_lock:
                sys.stdout.write(line)
                sys.stdout.write("\n")
                sys.stdout.flush()
        except Exception:
            pass

    collector = StatusCollector(
        LIB_DIR, interval=cfg["interval"],
        settings_provider=lambda: (cfg["temp"], cfg["fan"]))

    def output_loop():
        last_ts = object()
        last_sensors = object()
        while not stop_event.is_set():
            try:
                snap = _attach_fps(collector.snapshot(), fps)
                sensors = collector.sensors()
                ts = snap.get("ts") if isinstance(snap, dict) else None
                if ts != last_ts or sensors != last_sensors:
                    last_ts = ts
                    last_sensors = sensors
                    data = dict(sensors)
                    data["available"] = True
                    emit({"type": "status", "status": snap, "sensors": data})
            except Exception:
                log.debug("状态输出异常", exc_info=True)
            stop_event.wait(0.2)

    collector.start()
    out_thread = threading.Thread(target=output_loop, name="status-out",
                                  daemon=True)
    out_thread.start()
    log.info("状态采集子进程已启动（interval=%.1fs, temp=%s, fan=%s）",
             cfg["interval"], cfg["temp"], cfg["fan"])
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            mtype = msg.get("type")
            if mtype == "stop":
                break
            if mtype == "config":
                changed = []
                if "interval" in msg:
                    try:
                        v = max(0.5, min(60.0, float(msg["interval"])))
                        cfg["interval"] = v
                        collector.interval = v
                        changed.append("interval=%.1f" % v)
                    except Exception:
                        pass
                if "tempSource" in msg:
                    cfg["temp"] = str(msg.get("tempSource") or "auto")
                    changed.append("temp=%s" % cfg["temp"])
                if "fanSource" in msg:
                    cfg["fan"] = str(msg.get("fanSource") or "auto")
                    changed.append("fan=%s" % cfg["fan"])
                if changed:
                    log.info("状态采集配置更新: %s", " ".join(changed))
    except Exception:
        pass
    finally:
        stop_event.set()
        if fps is not None:
            try:
                fps.close()
            except Exception:
                log.debug("关闭 FPS 采集器失败", exc_info=True)
        try:
            collector.stop()
        except Exception:
            pass
        try:
            out_thread.join(timeout=1.0)
        except Exception:
            pass
    return 0
