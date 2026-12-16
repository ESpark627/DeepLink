"""DeepLink HTTP + WebSocket 服务（aiohttp）"""
import asyncio
import hmac
import json
import logging
import os
import queue
import random
import re
import secrets
import socket
import threading
import time
import uuid
from pathlib import Path

from aiohttp import WSMsgType, web

from . import __version__
from .instance import current_id as _instance_id
from .legacy import LegacyPeer
from .ports import pick_free_port, port_problem, random_free_port, safe_port
from .settings import Settings

log = logging.getLogger("deeplink.server")

TUNABLES = ("latency_ms", "opus_kbps", "speaker_latency_ms", "speaker_kbps",
            "cam_width", "cam_height", "cam_fps",
            "port", "device_mode", "temp_source", "fan_source", "mic_aec",
            "monitor_color")
# 蛇形存储键 → 前端驼峰键（对外载荷统一驼峰，POST 两者都认）
SETTINGS_CAMEL = {
    "latency_ms": "latencyMs", "opus_kbps": "opusKbps",
    "speaker_latency_ms": "speakerLatencyMs", "speaker_kbps": "speakerKbps",
    "cam_width": "camWidth", "cam_height": "camHeight",
    "cam_fps": "camFps", "port": "port",
    "device_mode": "deviceMode", "temp_source": "tempSource",
    "fan_source": "fanSource", "mic_aec": "micAec",
    "monitor_color": "monitorColor",
    "public_ip": "publicIp", "pair_code": "pairCode",
    "randomize_on_start": "randomizeOnStart",
    "autostart": "autostart", "minimize_to_tray": "minimizeToTray",
    "disconnect_alert": "disconnectAlert",
    "status_interval": "statusInterval",
    "language": "language",
}
SESSION_IDLE = 30 * 24 * 3600
PAIR_FAIL_WINDOW = 300.0
PAIR_FAIL_MAX = 8
STREAM_PATHS = {"/ws", "/api/cam/stream", "/api/device/events"}
LEGACY_POLL_IDLE = 20.0
LEGACY_POLL_MAX_MESSAGES = 50
LEGACY_KICKED_TTL = 120.0
DISCONNECT_ALERT_COOLDOWN = 30.0
FULL_STATE_LEASE = 8.0       # 显式 full 状态请求的租约，浏览器持续轮询续期
IDLE_RECYCLE_DELAY = 12.0    # 重型库加载过、且所有功能关闭后多久回收进程
STATUS_INTERVAL_MIN = 1
STATUS_INTERVAL_MAX = 10
STATUS_INTERVAL_DEFAULT = 1
STATUS_PUSH_TICK = 0.5        # 状态推送循环的维护粒度（实际发送仍按 status_interval）


def _query_flag(request, name):
    """读取查询串里的布尔开关（1/true/yes/on）。"""
    try:
        return str(request.query.get(name, "")).strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        return False


def _settings_camel(s):
    return {camel: s.get(snake) for snake, camel in SETTINGS_CAMEL.items()}


def _status_interval_seconds(settings):
    """设置中的状态刷新间隔（秒）；坏值回退默认值。"""
    try:
        v = int(round(float(settings.get("status_interval", STATUS_INTERVAL_DEFAULT))))
    except Exception:
        v = STATUS_INTERVAL_DEFAULT
    return float(max(STATUS_INTERVAL_MIN, min(STATUS_INTERVAL_MAX, v)))


def lan_ips():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    ips.discard("127.0.0.1")
    return sorted(ips)


def advertised_ips(settings):
    """当前对外展示/二维码使用的局域网 IP 列表。

    用户可在高级设置中固定一个对外 IP；该 IP 不在当前网卡地址中时自动回退到全部地址。
    """
    ips = lan_ips()
    chosen = str(settings.get("public_ip") or "auto").strip()
    if chosen and chosen != "auto" and chosen in ips:
        return [chosen]
    return ips


def new_pair_code():
    return "".join(str(secrets.randbelow(10)) for _ in range(4))


def randomize_startup_settings(settings, skip_port=False):
    """启动时按设置随机化对外 IP、端口、配对码（默认开关关闭）。"""
    if not settings.get("randomize_on_start"):
        return False
    changed = False
    host = str(settings.get("host") or "0.0.0.0")
    if not skip_port:
        p = random_free_port(host, exclude=settings.get("port"))
        if p is not None:
            settings.set("port", p)
            changed = True
    ips = lan_ips()
    if ips:
        chosen = random.choice(ips)
        if settings.get("public_ip") != chosen:
            settings.set("public_ip", chosen)
            changed = True
    old_code = str(settings.get("pair_code") or "")
    code = new_pair_code()
    for _ in range(5):
        if code != old_code:
            break
        code = new_pair_code()
    settings.set("pair_code", code)
    changed = True
    log.info("启动随机化: 对外IP=%s 端口=%s 配对码=%s",
             settings.get("public_ip"), settings.get("port"), code)
    return changed


class _Observer:
    """只收推送的 PC 端连接（不注册为设备、不参与 WebRTC、不占主控）"""

    def __init__(self, ws):
        self.ws = ws
        self._q = asyncio.Queue(maxsize=256)
        self._task = asyncio.ensure_future(self._loop())

    async def _loop(self):
        try:
            while True:
                item = await self._q.get()
                if item is None:
                    break
                await self.ws.send_str(item)
        except Exception:
            pass

    async def send(self, obj):
        try:
            self._q.put_nowait(json.dumps(obj, ensure_ascii=False))
        except Exception:
            pass

    async def close(self):
        try:
            self._q.put_nowait(None)
        except Exception:
            pass
        try:
            await asyncio.wait_for(self._task, timeout=1.0)
        except Exception:
            self._task.cancel()


class MixPlayer:
    """环回声音 -> 虚拟麦克风（Soundpad 式混音，独立线程+独立播放器）"""

    def __init__(self, broadcaster, get_target):
        self._bc = broadcaster
        self._get_target = get_target
        self._thread = None
        self._stop = None
        self.player = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.running:
            return
        from .audio_devices import AudioPlayer
        self._stop = threading.Event()
        self.player = AudioPlayer(self._get_target(), label="mix")
        self.player.start()
        self._thread = threading.Thread(target=self._run, daemon=True, name="mix-player")
        self._thread.start()
        log.info("混音(电脑声音->虚拟麦克风)已开启")

    def stop(self):
        if self.player is not None:
            self.player.stop()
            self.player = None
        if self._stop is not None:
            self._stop.set()
        self._thread = None
        log.info("混音已关闭")

    def set_target(self, target_id):
        if self.player is not None:
            self.player.set_target(target_id)

    def _run(self):
        q = self._bc.subscribe(maxsize=6)
        try:
            while not self._stop.is_set():
                try:
                    data = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if self.player is not None:
                    self.player.put(data)
        finally:
            self._bc.unsubscribe(q)


class MonitorPlayer:
    """本机试听：把手机麦克风的声音在本机某个输出设备上播放（测试麦克风输入是否有效）"""

    def __init__(self, get_target, fallback, buffer_ms=60):
        self._get_target = get_target
        self._fallback = fallback
        try:
            self._buffer_ms = max(20, min(300, int(buffer_ms)))
        except Exception:
            self._buffer_ms = 60
        self._lock = threading.Lock()
        self.player = None

    @property
    def running(self):
        return self.player is not None

    @property
    def target(self):
        p = self.player
        return p.running_target if p is not None else None

    @property
    def last_error(self):
        p = self.player
        return p.last_error if p is not None else None

    def start(self):
        from .audio_devices import AudioPlayer
        with self._lock:
            if self.player is not None:
                return
            p = AudioPlayer(self._get_target(), label="monitor",
                            fallback=self._fallback, buffer_ms=self._buffer_ms)
            self.player = p
            p.start()
        log.info("本机试听(手机麦克风->本机输出)已开启: %s", self._get_target())

    def set_buffer_ms(self, ms):
        try:
            ms = max(20, min(300, int(ms)))
        except Exception:
            ms = 60
        with self._lock:
            self._buffer_ms = ms
            p = self.player
        if p is not None:
            p.set_buffer_ms(ms)

    def stop(self):
        with self._lock:
            p, self.player = self.player, None
        if p is not None:
            p.stop()
            log.info("本机试听已关闭")

    def restart(self):
        """试听输出目标变化时重开（若正在试听）"""
        p = self.player
        if p is not None:
            p.set_target(self._get_target())

    def put(self, frame):
        p = self.player
        if p is not None:
            p.put(frame)


class _Runtime:
    """按需创建的重型运行时：音频和传感器。空闲时不加载。"""
    __slots__ = ("broadcaster", "player", "capture", "status",
                 "mix", "monitor")

    def __init__(self, broadcaster=None, player=None, capture=None,
                 status=None, mix=None, monitor=None):
        self.broadcaster = broadcaster
        self.player = player
        self.capture = capture
        self.status = status
        self.mix = mix
        self.monitor = monitor

    def stop(self):
        for name in ("monitor", "mix", "player", "capture", "status"):
            component = getattr(self, name, None)
            if component is None:
                continue
            try:
                component.stop()
            except Exception:
                log.debug("停止运行时组件失败: %s", name, exc_info=True)


class Server:
    def __init__(self, root=None):
        from server.paths import LIB_DIR
        self.root = Path(root) if root else LIB_DIR.parent
        self._lib_dir = LIB_DIR
        self.settings = Settings()
        self.devices = {}
        self._runtime_lock = threading.RLock()
        self._runtime = None
        self._cam_lock = threading.RLock()
        self._cam = None
        self.mic_level = 0.0
        self.started_at = time.time()
        self._status_task = None
        self._runner = None
        self._sites = {}
        self._observers = {}
        self.primary_id = None
        self.https_port = None
        self._sessions = {}
        self._pair_fails = {}
        self._kicked_ids = {}
        self._server_tag = secrets.token_hex(4)
        self._alert_handler = None
        self._shutting_down = False
        self._legacy_full_hold = False
        self._explicit_full_until = 0.0
        self._heavy_used = False
        self._reclaim_handler = None
        self._reclaim_requested = False
        self._idle_since = None
        self._load_session_handoff()

    def set_alert_handler(self, handler):
        """注册 PC 端异常断连提醒回调（窗口模式在 main 中注入）。"""
        self._alert_handler = handler

    SESSION_HANDOFF_ENV = "DEEPLINK_SESSION_HANDOFF"

    def export_session_handoff(self):
        """序列化配对会话，供空闲回收重启后的新进程继续使用同一批 cookie。"""
        items = sorted(self._sessions.items(),
                       key=lambda kv: float((kv[1] or {}).get("last_seen") or 0),
                       reverse=True)[:64]
        return json.dumps({"tag": self._server_tag, "sessions": dict(items)},
                          ensure_ascii=False, separators=(",", ":"))

    def _load_session_handoff(self):
        raw = os.environ.pop(self.SESSION_HANDOFF_ENV, "")
        if not raw:
            return
        try:
            data = json.loads(raw)
            tag = str(data.get("tag") or "")
            sessions = data.get("sessions")
            if not isinstance(sessions, dict) or len(tag) != 8:
                return
            now = time.time()
            restored = {}
            for token, sess in sessions.items():
                if not isinstance(token, str) or not isinstance(sess, dict):
                    continue
                try:
                    last_seen = float(sess.get("last_seen") or 0)
                    created = float(sess.get("created") or last_seen or now)
                except Exception:
                    continue
                if now - last_seen > SESSION_IDLE:
                    continue
                restored[token[:256]] = {
                    "created": created,
                    "last_seen": last_seen,
                    "remote": str(sess.get("remote") or "")[:96],
                }
            self._server_tag = tag
            self._sessions = restored
            if restored:
                log.info("已交接 %d 个配对会话", len(restored))
        except Exception:
            log.debug("会话交接数据解析失败", exc_info=True)

    def notify_disconnect(self, peer, reason=""):
        """设备/功能连接非预期断开时通知 PC 端。

        同一设备短时间内的 WebRTC 失败与 WebSocket 断开只提醒一次；主动踢出、正常
        离开和服务关闭由调用方传入 expected / 设置 _shutting_down 静默处理。
        """
        if self._shutting_down or self._alert_handler is None:
            return False
        if not self.settings.get("disconnect_alert", True):
            return False
        now = time.time()
        last = float(getattr(peer, "_last_disconnect_alert_at", 0.0) or 0.0)
        if now - last < DISCONNECT_ALERT_COOLDOWN:
            return False
        try:
            peer._last_disconnect_alert_at = now
        except Exception:
            pass
        name = str(getattr(peer, "name", "") or "设备")
        log.info("设备异常断开提醒: %s%s", name,
                 ("（%s）" % reason) if reason else "")
        try:
            self._alert_handler(name, str(reason or ""))
        except Exception:
            log.exception("异常断开提醒回调失败")
        return True

    # ---------- 重型运行时（组件级按需加载/停止） ----------

    def _ensure_container(self):
        rt = self._runtime
        if rt is not None:
            return rt
        with self._runtime_lock:
            rt = self._runtime
            if rt is not None:
                return rt
            if self._shutting_down:
                raise RuntimeError("DeepLink 正在退出")
            self._runtime = _Runtime()
            self._mark_heavy_used()
            return self._runtime

    def _mark_heavy_used(self):
        self._heavy_used = True
        self._idle_since = None

    def mark_heavy_used(self):
        """WebRTC 等路径加载了重型库后，由调用方通知空闲回收计时。"""
        self._mark_heavy_used()

    def _make_player(self):
        from .audio_devices import AudioPlayer
        return AudioPlayer(self._init_mic_target(), label="mic",
                           buffer_ms=self.settings.get("latency_ms", 60))

    def _make_capture(self, broadcaster):
        from .audio_devices import LoopbackCapture
        self._init_loopback()
        return LoopbackCapture(broadcaster, self._loopback_target)

    def _make_status(self):
        from .status import StatusCollector
        return StatusCollector(
            self._lib_dir, settings_provider=lambda: (
                self.settings.get("temp_source"),
                self.settings.get("fan_source")))

    def _make_mix(self, broadcaster):
        return MixPlayer(broadcaster,
                         lambda: self.settings.get("mic_target"))

    def _make_monitor(self):
        from .audio_devices import monitor_output_id
        return MonitorPlayer(self._monitor_target,
                             lambda: monitor_output_id(),
                             buffer_ms=self.settings.get("latency_ms", 60))

    def ensure_broadcaster(self):
        with self._runtime_lock:
            rt = self._ensure_container()
            if rt.broadcaster is None:
                from .audio_devices import FrameBroadcaster
                rt.broadcaster = FrameBroadcaster()
            return rt.broadcaster

    def ensure_player(self):
        with self._runtime_lock:
            rt = self._ensure_container()
            player = rt.player
            if player is not None and not player.is_alive():
                rt.player = player = None
            if player is None:
                player = self._make_player()
                rt.player = player
                try:
                    player.start()
                except Exception:
                    rt.player = None
                    raise
                log.info("麦克风输出播放器已启动")
            return player

    def ensure_capture(self):
        with self._runtime_lock:
            rt = self._ensure_container()
            capture = rt.capture
            if capture is not None and not capture.is_alive():
                rt.capture = capture = None
            if capture is None:
                capture = self._make_capture(self.ensure_broadcaster())
                rt.capture = capture
                try:
                    capture.start()
                except Exception:
                    rt.capture = None
                    raise
                log.info("电脑声音环回采集已启动")
            return capture

    def ensure_status(self):
        with self._runtime_lock:
            rt = self._ensure_container()
            status = rt.status
            if status is not None and not status.is_alive():
                rt.status = status = None
            if status is None:
                status = self._make_status()
                rt.status = status
                try:
                    status.start()
                except Exception:
                    rt.status = None
                    raise
                log.info("状态采集线程已启动")
            return status

    def ensure_mix(self):
        with self._runtime_lock:
            rt = self._ensure_container()
            mix = rt.mix
            if mix is None:
                mix = self._make_mix(self.ensure_broadcaster())
                rt.mix = mix
            mix.start()
            return mix

    def ensure_monitor(self):
        with self._runtime_lock:
            rt = self._ensure_container()
            monitor = rt.monitor
            if monitor is None:
                monitor = self._make_monitor()
                rt.monitor = monitor
            monitor.start()
            return monitor

    def _take_component(self, name):
        with self._runtime_lock:
            rt = self._runtime
            if rt is None:
                return None
            component = getattr(rt, name, None)
            if component is None:
                return None
            setattr(rt, name, None)
            return component

    def stop_player(self):
        player = self._take_component("player")
        if player is not None:
            try:
                player.stop()
            except Exception:
                log.debug("停止麦克风播放器失败", exc_info=True)

    def stop_capture(self):
        capture = self._take_component("capture")
        if capture is not None:
            try:
                capture.stop()
            except Exception:
                log.debug("停止环回采集失败", exc_info=True)

    def stop_status(self):
        status = self._take_component("status")
        if status is not None:
            try:
                status.stop()
            except Exception:
                log.debug("停止状态采集失败", exc_info=True)

    def stop_mix(self):
        mix = self._take_component("mix")
        if mix is not None:
            try:
                mix.stop()
            except Exception:
                log.debug("停止混音失败", exc_info=True)

    def stop_monitor(self):
        monitor = self._take_component("monitor")
        if monitor is not None:
            try:
                monitor.stop()
            except Exception:
                log.debug("停止试听失败", exc_info=True)

    def stop_runtime_components(self):
        self.stop_monitor()
        self.stop_mix()
        self.stop_player()
        self.stop_capture()
        self.stop_status()

    def ensure_runtime(self):
        """兼容旧的全量行为：启动全部音频/状态组件。"""
        try:
            with self._runtime_lock:
                self._ensure_container()
                self.ensure_player()
                self.ensure_capture()
                self.ensure_status()
                if self.settings.get("mix_enabled"):
                    self.ensure_mix()
                if self.settings.get("monitor_enabled"):
                    self.ensure_monitor()
                log.info("音频/状态运行时已就绪")
                return self._runtime
        except Exception:
            log.exception("重型运行时初始化失败")
            self.stop_runtime_components()
            raise

    def _audio_feature_state(self):
        mic = speaker = False
        for peer in list(self.devices.values()):
            features = getattr(peer, "features", None) or {}
            if features.get("mic"):
                mic = True
            if features.get("speaker"):
                speaker = True
        return mic, speaker

    def sync_media_lifecycle(self):
        """按设备开关启停麦克风/手机声音链路；状态采集由显式 full 租约管理。"""
        if self._shutting_down or self._legacy_full_hold:
            return
        mic, speaker = self._audio_feature_state()
        mix = bool(self.settings.get("mix_enabled"))
        monitor = bool(self.settings.get("monitor_enabled")) and mic
        if mic:
            self.ensure_player()
        else:
            self.stop_player()
        if mix:
            self.ensure_mix()
        else:
            self.stop_mix()
        if speaker or mix:
            self.ensure_capture()
        else:
            self.stop_capture()
        if monitor:
            self.ensure_monitor()
        else:
            self.stop_monitor()
        if time.monotonic() < self._explicit_full_until:
            self.ensure_status()
        else:
            self.stop_status()

    @staticmethod
    def _peer_has_media(peer):
        features = getattr(peer, "features", None) or {}
        return any(features.get(k) for k in ("mic", "speaker", "cam"))

    async def _sync_after_feature_change(self, peer=None):
        """功能开关变化后停止不用的音频组件；无媒体时关闭该设备的空 PC。"""
        self.sync_media_lifecycle()
        targets = [peer] if peer is not None else list(self.devices.values())
        for target in targets:
            if target is None or getattr(target, "legacy", False):
                continue
            if self._peer_has_media(target):
                continue
            closer = getattr(target, "close_pc_if_idle", None)
            if closer is None:
                continue
            try:
                await closer()
            except Exception:
                log.debug("关闭空闲媒体连接失败", exc_info=True)

    # ---------- 空闲进程回收（默认托盘模式由 main 注入回调） ----------

    def set_reclaim_handler(self, handler):
        self._reclaim_handler = handler

    def touch_full_state(self):
        self._explicit_full_until = time.monotonic() + self._full_lease_seconds()
        self._idle_since = None

    def _status_interval(self):
        return _status_interval_seconds(self.settings)

    def _full_lease_seconds(self):
        # 刷新间隔大于默认租约时，必须保证下一轮 full 轮询前状态采集不会提前关闭。
        return max(FULL_STATE_LEASE, self._status_interval() + 2.0)

    def _idle_reclaim_allowed(self):
        if self._reclaim_handler is None or self._shutting_down:
            return False
        if self._legacy_full_hold or time.monotonic() < self._explicit_full_until:
            return False
        if not self._heavy_used:
            return False
        rt = self._runtime
        if rt is not None:
            for name in ("player", "capture", "status", "mix", "monitor"):
                if getattr(rt, name, None) is not None:
                    return False
        cam = self._cam
        if cam is not None:
            try:
                if cam.has_sources():
                    return False
            except Exception:
                return False
        for peer in list(self.devices.values()):
            if getattr(peer, "legacy", False):
                return False
            features = getattr(peer, "features", None) or {}
            if features.get("mic") or features.get("speaker") or features.get("cam"):
                return False
        return True

    def _maybe_reclaim_idle(self):
        if not self._idle_reclaim_allowed():
            self._idle_since = None
            return
        now = time.monotonic()
        if self._idle_since is None:
            self._idle_since = now
            return
        if now - self._idle_since < IDLE_RECYCLE_DELAY:
            return
        if self._reclaim_requested:
            return
        self._reclaim_requested = True
        log.info("空闲且重型组件已释放，准备重启服务进程以回收内存")
        try:
            self._reclaim_handler()
        except Exception:
            self._reclaim_requested = False
            log.exception("空闲回收回调失败")

    # ---------- 摄像头服务（按需加载；摄像头关闭后释放） ----------

    def ensure_camera(self):
        """摄像头功能真正开始推流时才创建摄像头管道。"""
        cam = self._cam
        if cam is not None:
            return cam
        with self._cam_lock:
            cam = self._cam
            if cam is not None:
                return cam
            if self._shutting_down:
                raise RuntimeError("DeepLink 正在退出")
            from .cam import CamHub
            cam = CamHub()
            cam.set_target(self._primary())
            self._cam = cam
            self._mark_heavy_used()
            log.info("摄像头服务已启动")
            return cam

    async def _release_camera_later(self, delay):
        try:
            await asyncio.sleep(max(0.0, float(delay)))
        except asyncio.CancelledError:
            return
        self.release_camera_if_idle()

    def release_camera_if_idle(self, delay=0.0):
        """没有摄像头轨道时终止摄像头服务；delay 用于避开重协商的短暂空档。"""
        if delay and delay > 0:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            loop.create_task(self._release_camera_later(delay))
            return
        with self._cam_lock:
            cam = self._cam
            if cam is None:
                return
            try:
                if cam.has_sources():
                    return
            except Exception:
                log.debug("检查摄像头轨道失败", exc_info=True)
                return
            self._cam = None
        try:
            cam.close()
        except Exception:
            log.exception("关闭摄像头服务失败")

    def close_camera(self):
        """退出时无条件释放摄像头服务。"""
        with self._cam_lock:
            cam, self._cam = self._cam, None
        if cam is not None:
            try:
                cam.close()
            except Exception:
                log.exception("关闭摄像头服务失败")

    @property
    def broadcaster(self):
        return self.ensure_broadcaster()

    @property
    def player(self):
        return self.ensure_player()

    @property
    def capture(self):
        return self.ensure_capture()

    @property
    def cam(self):
        return self.ensure_camera()

    @property
    def status(self):
        return self.ensure_status()

    @property
    def mix(self):
        return self.ensure_mix()

    @property
    def monitor(self):
        return self.ensure_monitor()

    # ---------- 配对会话 / 访问控制 ----------

    def _session_cookie_name(self):
        """同一台电脑上多个实例共用主机名，cookie 按实例+进程随机标记区分。"""
        return f"deeplink_session_i{_instance_id()}_{self._server_tag}"

    def _is_loopback_request(self, request):
        remote = str(request.remote or "").strip().lower()
        return remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _get_session(self, request):
        token = request.cookies.get(self._session_cookie_name())
        if not token:
            return None
        sess = self._sessions.get(token)
        if not sess:
            return None
        now = time.time()
        if now - float(sess.get("last_seen") or 0) > SESSION_IDLE:
            self._sessions.pop(token, None)
            return None
        sess["last_seen"] = now
        return sess

    def _pair_failures(self, remote):
        now = time.time()
        bucket = [t for t in self._pair_fails.get(remote, [])
                  if now - t < PAIR_FAIL_WINDOW]
        if bucket:
            self._pair_fails[remote] = bucket
        else:
            self._pair_fails.pop(remote, None)
        return bucket

    def _pair_blocked(self, remote):
        return len(self._pair_failures(remote)) >= PAIR_FAIL_MAX

    def _pair_note_failure(self, remote):
        bucket = self._pair_failures(remote)
        bucket.append(time.time())
        self._pair_fails[remote] = bucket[-PAIR_FAIL_MAX:]

    def _pair_note_success(self, remote):
        self._pair_fails.pop(remote, None)

    def _make_auth_middleware(self):
        """启用配对时，远程未认证的 /api/* 一律只返回配对提示，不泄露状态。"""
        @web.middleware
        async def _mw(request, handler):
            path = request.path or ""
            if path.startswith("/api/") and path != "/api/pair":
                if (not self._is_loopback_request(request)
                        and self.settings.get("pairing_enabled")
                        and self._get_session(request) is None):
                    return web.json_response({"ok": False, "pairRequired": True},
                                             status=401)
            return await handler(request)
        return _mw

    # ---------- HTTP 多站点热绑定 ----------

    async def run_web(self, host, port):
        """跑 HTTP 服务直到进程退出；同一 App 可同时监听多个端口"""
        # 启动自检：被浏览器屏蔽的端口（ERR_UNSAFE_PORT）自动换掉
        why = port_problem(port)
        if why:
            np = safe_port(port)
            log.warning("%s；自动改用端口 %d", why, np)
            port = np
            self.settings.set("port", port)
        self._runner = web.AppRunner(self.build_app(), access_log=None)
        await self._runner.setup()
        try:
            await self._add_site(host, port)
        except OSError:
            # 端口被别的程序占用：向后找一个能绑的安全端口
            cand = pick_free_port(host, port + 1)
            try:
                await self._add_site(host, cand)
            except OSError:
                await self._runner.cleanup()
                raise
            log.warning("端口 %d 已被占用，自动改用端口 %d", port, cand)
            port = cand
            self.settings.set("port", port)
        await self._add_https(host, port + 1)
        await asyncio.Event().wait()
        await self._runner.cleanup()

    async def _add_site(self, host, port, ssl_context=None):
        """新增监听端口；已被占用抛 OSError"""
        site = web.TCPSite(self._runner, host, port, ssl_context=ssl_context)
        await site.start()
        self._sites[(port, bool(ssl_context))] = site
        log.info("%s 监听 %s:%s", "HTTPS" if ssl_context else "HTTP", host, port)
        return site

    async def _add_https(self, host, port):
        """绑定 HTTPS 端口（自签证书）；失败不致命（手机媒体采集会受影响，记警告）"""
        try:
            from .certs import ensure_ssl_context
            ctx = ensure_ssl_context(lan_ips())
        except Exception as e:
            log.warning("HTTPS 证书初始化失败: %s", e)
            return False
        if (port, True) in self._sites:
            self.https_port = port
            return True
        try:
            await self._add_site(host, port, ssl_context=ctx)
        except OSError as e:
            log.warning("HTTPS 端口 %s 未能启用: %s", port, e)
            return False
        self.https_port = port
        return True

    def _make_redirect_middleware(self):
        """非本机的 http 访问统一 302 到 https（手机需要安全上下文才能用麦/摄像头）"""
        @web.middleware
        async def _mw(request, handler):
            if request.scheme == "http" and self.https_port:
                host = (request.host or "").split(":")[0].strip("[]").lower()
                if host not in ("127.0.0.1", "localhost", "::1", ""):
                    raise web.HTTPFound("https://%s:%s%s" % (host, self.https_port, request.path_qs))
            return await handler(request)
        return _mw

    def _make_nocache_middleware(self):
        """禁止浏览器缓存页面/脚本/样式和状态接口。

        手机浏览器会对没有 Cache-Control 的静态资源做「启发式缓存」：装完新版本后，
        手机上的旧页面仍可能一直跑旧版 app.js（新功能/修复不生效，必须手动刷新才正常）。
        统一加 no-store，配合 HTML 里的 ?v=版本号，升级后手机端自动拿到新脚本。
        """
        @web.middleware
        async def _mw(request, handler):
            resp = await handler(request)
            if request.method == "GET" and request.path not in STREAM_PATHS:
                resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                resp.headers["Pragma"] = "no-cache"
                resp.headers["Expires"] = "0"
            return resp
        return _mw

    # ---------- 主控设备（PC 端功能开关控制的那台） ----------

    def _primary(self):
        """当前主控设备 id：用户手选的那台优先，离线后自动落到最近接入的一台"""
        if self.primary_id in self.devices:
            return self.primary_id
        self.primary_id = None
        if self.devices:
            best = max(self.devices.values(), key=lambda p: p.connected_at)
            self.primary_id = best.id
        return self.primary_id

    def _sync_cam_target(self):
        """让摄像头管道跟随当前控制对象：非控制对象只消费不显示"""
        cam = self._cam
        if cam is not None:
            cam.set_target(self._primary())

    def _devices_payload(self):
        pid = self._primary()
        peers = sorted(self.devices.values(),
                       key=lambda p: (p.id != pid, -p.connected_at))
        return [p.as_dict(master=(p.id == pid)) for p in peers]

    async def _broadcast_devices(self):
        msg = {"type": "devices-changed", "devices": self._devices_payload(),
               "primaryDevice": self._primary(),
               "mode": self.settings.get("device_mode")}
        for peer in list(self.devices.values()):
            if getattr(peer, "polling", False):
                continue
            await peer.send(msg)
        for obs in list(self._observers.values()):
            await obs.send(msg)

    async def _broadcast_settings(self):
        msg = {"type": "settings", "settings": _settings_camel(self.settings)}
        for peer in list(self.devices.values()):
            if getattr(peer, "polling", False):
                continue
            await peer.send(msg)
        for obs in list(self._observers.values()):
            await obs.send(msg)

    def _apply_audio_settings(self):
        """把麦克风播放缓冲即时应用到正在使用的播放器（其余音频参数在下一次协商生效）"""
        rt = self._runtime
        if rt is None:
            return
        ms = self.settings.get("latency_ms", 60)
        try:
            if rt.player is not None:
                rt.player.set_buffer_ms(ms)
        except Exception as e:
            log.debug("更新麦克风播放缓冲失败: %s", e)
        try:
            if rt.monitor is not None:
                rt.monitor.set_buffer_ms(ms)
        except Exception as e:
            log.debug("更新试听缓冲失败: %s", e)

    def _init_mic_target(self):
        """选播放目标：设置里的设备仍存在就用它，否则重猜（优先 CABLE 虚拟声卡）"""
        from .audio_devices import guess_mic_target, list_outputs, output_ids
        t = self.settings.get("mic_target")
        outs = output_ids()
        if t is None or (outs and t not in outs):
            newt = guess_mic_target(list_outputs())
            if newt is not None:
                if t is not None:
                    log.warning("原播放设备 %s 已不存在（声卡变化），改用 %s", t, newt)
                t = newt
                self.settings.set("mic_target", t)
        return t

    def _init_loopback(self):
        """环回目标：默认「自动跟随系统默认输出」；只有用户手选且设备仍在时才固定"""
        from .audio_devices import loopback_ids
        t = self.settings.get("loopback")
        explicit = bool(self.settings.get("loopback_explicit"))
        if not t or t == "auto":
            if t != "auto" or explicit:
                self.settings.set("loopback", "auto")
                self.settings.set("loopback_explicit", False)
            return "auto"
        if not explicit:
            # 旧配置（此前版本自动写入的默认环回 id）：迁移为「自动跟随」，
            # 否则用户改了 Windows 默认输出后，这里还采着旧设备 → 手机没声音。
            log.info("环回采集改为「自动跟随系统默认输出」（原固定设备 %s）", t)
            self.settings.set("loopback", "auto")
            self.settings.set("loopback_explicit", False)
            return "auto"
        loops = loopback_ids()
        if loops and t not in loops:
            log.warning("原环回设备 %s 已不可用（声卡变化），改为自动跟随默认环回", t)
            self.settings.set("loopback", "auto")
            self.settings.set("loopback_explicit", False)
            return "auto"
        return t

    def _loopback_target(self):
        """LoopbackCapture 的目标解析：自动模式返回 None（→ 跟随系统默认环回）"""
        if self.settings.get("loopback_explicit"):
            t = self.settings.get("loopback")
            if t and t != "auto":
                return t
        return None

    def _monitor_target(self):
        """试听输出：手选且存在就用它，否则自动选真实扬声器/耳机（避开虚拟声卡/CABLE）"""
        from .audio_devices import list_outputs, monitor_output_id, output_ids
        t = self.settings.get("monitor_target") or "auto"
        outs = output_ids()
        if t != "auto" and t in outs:
            return t
        return monitor_output_id(list_outputs())

    def _echo_info(self, rt=None):
        """回声风险检测: 「手机麦克风→电脑」的播放目标与「电脑声音→手机」的环回采集
        是同一块输出设备时, 手机麦克风的声音会被环回采到、再传回手机 → 平板听到回声。
        典型场景: Windows 默认输出设成 CABLE Input, 环回采集=自动跟随默认输出。
        「本机试听」开启且试听输出正是环回采集的那块设备时, 试听声音也会被采到 →
        同时开「电脑声音→手机」会被回传, 作为 monitorEcho 一并返回。
        返回 (risk, loopName, micName, monitorEcho, monitorName)。
        """
        from .audio_devices import default_loopback_id, list_inputs, list_outputs
        rt = self._runtime if rt is None else rt
        capture = getattr(rt, "capture", None) if rt is not None else None
        monitor = getattr(rt, "monitor", None) if rt is not None else None
        try:
            outs = list_outputs()
            ins = list_inputs()
        except Exception:
            return False, "", "", False, ""
        out_by_id = {o["id"]: o["name"] for o in outs}
        in_by_id = {i["id"]: i["name"] for i in ins}
        mic_name = out_by_id.get(self.settings.get("mic_target"), "")
        loop_id = capture.running_device if capture is not None else None
        if not loop_id:
            t = self.settings.get("loopback")
            if self.settings.get("loopback_explicit") and t and t != "auto" and t in in_by_id:
                loop_id = t
            elif t == "auto" or not t:
                loop_id = default_loopback_id()
        loop_name = in_by_id.get(loop_id, "")
        mon_name = ""
        monitor_running = bool(monitor is not None and monitor.running)
        if monitor_running:
            mon_id = monitor.target or self._monitor_target()
            mon_name = out_by_id.get(mon_id, "")
        monitor_echo = bool(monitor_running and mon_name and loop_name and mon_name == loop_name)
        return (bool(loop_name and mic_name and loop_name == mic_name), loop_name, mic_name,
                monitor_echo, mon_name)

    # ---------- 线程启动/停止 ----------

    def start_threads(self):
        self._legacy_full_hold = True
        self.ensure_runtime()

    def stop_threads(self):
        self.close_camera()
        with self._runtime_lock:
            rt, self._runtime = self._runtime, None
        if rt is not None:
            rt.stop()

    # ---------- 应用组装 ----------

    def build_app(self):
        from server.paths import WEB_DIR
        app = web.Application(middlewares=[self._make_redirect_middleware(),
                                           self._make_nocache_middleware(),
                                           self._make_auth_middleware()])
        web_dir = WEB_DIR

        def _html(name, request=None):
            text = (web_dir / name).read_text(encoding="utf-8").replace("__VERSION__", __version__)
            # 本机访问标记：本机浏览器打开首页时按「主控端」处理（不询问角色）
            local = "0"
            if request is not None:
                try:
                    if self._is_loopback_request(request):
                        local = "1"
                except Exception:
                    pass
            text = text.replace("__LOCAL__", local)
            return web.Response(text=text, content_type="text/html", charset="utf-8")

        app.router.add_get("/", lambda r: _html("index.html", r))
        app.router.add_get("/float", lambda r: _html("float.html"))
        app.router.add_get("/cam", lambda r: _html("cam.html"))   # 给 OBS 浏览器源用的纯画面页
        app.router.add_post("/api/pair", self._h_pair)
        app.router.add_post("/api/randomize", self._h_randomize)
        app.router.add_get("/api/state", self._h_state)
        app.router.add_get("/api/status", self._h_status)
        app.router.add_get("/api/sensors", self._h_sensors)
        app.router.add_get("/api/settings", self._h_settings)
        app.router.add_post("/api/settings", self._h_settings_post)
        app.router.add_post("/api/audio/select", self._h_audio_select)
        app.router.add_post("/api/mix", self._h_mix)
        app.router.add_post("/api/monitor", self._h_monitor)
        app.router.add_post("/api/pairing", self._h_pairing)
        app.router.add_post("/api/devices/{device_id}/toggle", self._h_device_toggle)
        app.router.add_post("/api/devices/{device_id}/primary", self._h_device_primary)
        app.router.add_post("/api/devices/{device_id}/cam-face", self._h_device_cam_face)
        app.router.add_get("/api/device/events", self._h_device_events)
        app.router.add_post("/api/device/register", self._h_device_register)
        app.router.add_post("/api/device/poll", self._h_device_poll)
        app.router.add_post("/api/device/leave", self._h_device_leave)
        app.router.add_post("/api/device/features", self._h_device_features)
        app.router.add_post("/api/device/telemetry", self._h_device_telemetry)
        app.router.add_get("/api/cam/snapshot.jpg", self._h_cam_snapshot)
        app.router.add_get("/api/cam/stream", self._h_cam_stream)
        app.router.add_get("/ws", self._ws)
        app.router.add_static("/", web_dir, show_index=False)   # css/js 等静态资源
        app.on_startup.append(self._on_startup)
        app.on_shutdown.append(self._on_shutdown)
        return app

    # ---------- HTTP 处理 ----------

    def _state_payload(self, full=True):
        """状态快照。

        full=False 且运行时尚未加载时不触碰音频/传感器组件，避免一次状态轮询
        就把数百 MB 的重型依赖拉起来；full=True 保持旧的完整行为。
        """
        rt = self.ensure_runtime() if full else self._runtime
        s = self.settings
        status = None
        audio = None
        if rt is not None:
            from .audio_devices import list_inputs, list_outputs
            capture = getattr(rt, "capture", None)
            player = getattr(rt, "player", None)
            mix = getattr(rt, "mix", None)
            monitor = getattr(rt, "monitor", None)
            status_obj = getattr(rt, "status", None)
            echo_risk, echo_loop, echo_mic, monitor_echo, monitor_name = self._echo_info(rt)
            status = status_obj.snapshot() if status_obj is not None else None
            audio = {"outputs": list_outputs(), "inputs": list_inputs(),
                     "micTarget": s.get("mic_target"),
                     "loopback": s.get("loopback") or "auto",
                     "loopbackExplicit": bool(s.get("loopback_explicit")),
                     "loopbackDevice": capture.running_device if capture is not None else None,
                     "mixEnabled": bool(s.get("mix_enabled")) and bool(mix is not None and mix.running),
                     "playerError": player.last_error if player is not None else None,
                     "captureError": capture.last_error if capture is not None else None,
                     "captureDevice": capture.running_device if capture is not None else None,
                     "captureLevel": round(float(getattr(capture, "level", 0.0) or 0.0), 3) if capture is not None else 0.0,
                     "micLevel": round(float(getattr(self, "mic_level", 0.0) or 0.0), 3),
                     "monitorEnabled": bool(monitor is not None and monitor.running),
                     "monitorTarget": s.get("monitor_target") or "auto",
                     "monitorDevice": monitor.target if monitor is not None else None,
                     "monitorError": monitor.last_error if monitor is not None else None,
                     "echoRisk": echo_risk,
                     "echoLoopName": echo_loop,
                     "echoMicName": echo_mic,
                     "monitorEcho": monitor_echo,
                     "monitorName": monitor_name}
        return {
            "server": {"name": s.get("device_name"), "version": __version__,
                       "ips": advertised_ips(s), "allIps": lan_ips(),
                       "publicIp": s.get("public_ip") or "auto",
                       "port": s.get("port"),
                       "httpsPort": self.https_port,
                       "pairing": s.get("pairing_enabled"),
                       "pairCode": s.get("pair_code"),
                       "uptime": round(time.time() - self.started_at)},
            "status": status,
            "devices": self._devices_payload(),
            "primaryDevice": self._primary(),
            "audio": audio,
            "camera": self._camera_payload(),
            "settings": _settings_camel(s),
        }

    def _camera_payload(self):
        cam_obj = self._cam
        if cam_obj is None:
            return {"obs": False, "active": False, "target": self._primary(),
                    "width": 0, "height": 0, "fps": 0.0, "device": None}
        cam = cam_obj.state()
        did = cam.get("device")
        if did:
            peer = self.devices.get(did)
            cam["deviceName"] = peer.name if peer else did
        return cam

    async def _h_state(self, request):
        explicit_full = _query_flag(request, "full")
        light = _query_flag(request, "light")
        if explicit_full:
            self.touch_full_state()
            if not self._legacy_full_hold:
                self.sync_media_lifecycle()
            return web.json_response(self._state_payload(full=self._legacy_full_hold))
        if light:
            return web.json_response(self._state_payload(full=False))
        # 无参数的旧 API 保持完整状态，并把本次运行固定为兼容模式（直到进程重启）。
        self._legacy_full_hold = True
        return web.json_response(self._state_payload(full=True))

    async def _h_pair(self, request):
        """远程设备用配对码换取 30 天会话；走普通 HTTPS fetch，不依赖 wss。"""
        try:
            data = await request.json()
        except Exception:
            data = {}
        remote = str(request.remote or "")
        local = self._is_loopback_request(request)
        if not self.settings.get("pairing_enabled"):
            return web.json_response({"ok": True, "pairing": False})
        if not local and self._pair_blocked(remote):
            log.warning("配对尝试过多，暂时拒绝: %s", remote or "?")
            return web.json_response(
                {"ok": False, "error": "尝试次数过多，请稍后再试",
                 "pairRequired": True},
                status=429, headers={"Retry-After": "60"})
        code = str(data.get("code") or "").strip()
        expected = str(self.settings.get("pair_code") or "")
        ok = bool(expected) and hmac.compare_digest(
            code.encode("utf-8"), expected.encode("utf-8"))
        if not ok:
            if not local:
                self._pair_note_failure(remote)
            log.warning("配对失败: 来自 %s", remote or "?")
            return web.json_response(
                {"ok": False, "error": "配对码错误", "pairRequired": True},
                status=403)
        if not local:
            self._pair_note_success(remote)
        token = secrets.token_urlsafe(32)
        now = time.time()
        self._sessions[token] = {"created": now, "last_seen": now,
                                 "remote": remote}
        log.info("配对成功: 来自 %s", remote or "?")
        resp = web.json_response({"ok": True, "pairing": True})
        resp.set_cookie(self._session_cookie_name(), token,
                        max_age=SESSION_IDLE, path="/", httponly=True,
                        secure=(request.scheme == "https"), samesite="Strict")
        return resp

    async def _h_randomize(self, request):
        """立即随机化对外 IP、端口、配对码（高级设置里的一键随机按钮）。"""
        host = str(self.settings.get("host") or "0.0.0.0")
        old_port = int(self.settings.get("port") or 8555)
        new_port = random_free_port(host, exclude=old_port)
        if new_port is None:
            return web.json_response(
                {"ok": False, "error": "找不到可用的随机端口，请稍后再试"}, status=500)
        why = port_problem(new_port)
        if why:
            return web.json_response({"ok": False, "error": why}, status=400)
        host = str(self.settings.get("host") or "0.0.0.0")
        if (new_port, False) not in self._sites:
            try:
                await self._add_site(host, new_port)
            except OSError:
                return web.json_response(
                    {"ok": False, "error": "端口 %d 已被占用" % new_port}, status=400)
        self.settings.set("port", new_port)
        https_ok = await self._add_https(host, new_port + 1)
        ips = lan_ips()
        new_ip = random.choice(ips) if ips else "auto"
        old_code = str(self.settings.get("pair_code") or "")
        code = new_pair_code()
        for _ in range(5):
            if code != old_code:
                break
            code = new_pair_code()
        self.settings.set("public_ip", new_ip)
        self.settings.set("pair_code", code)
        out = {"port": new_port, "httpsPort": self.https_port,
               "publicIp": new_ip, "pairCode": code}
        if not https_ok:
            out["warning"] = (
                "随机端口 %d 已生效，但安全端口 %d 未能启用（可能被其他程序占用）；"
                "手机麦克风/摄像头需要安全端口，建议再点一次随机" % (new_port, new_port + 1))
        log.info("一键随机: 对外IP=%s 端口=%s 配对码=%s", new_ip, new_port, code)
        self._apply_audio_settings()
        await self._broadcast_settings()
        return web.json_response({"ok": True, "settings": out})

    async def _h_status(self, request):
        rt = self._runtime
        status = getattr(rt, "status", None) if rt is not None else None
        return web.json_response({"status": status.snapshot() if status is not None else None})

    async def _h_sensors(self, request):
        rt = self._runtime
        status = getattr(rt, "status", None) if rt is not None else None
        if status is None:
            return web.json_response({"available": False,
                                      "tempSources": [], "fanSources": []})
        data = status.sensors()
        data["available"] = True
        return web.json_response(data)

    async def _h_settings(self, request):
        return web.json_response({"settings": _settings_camel(self.settings)})

    async def _h_settings_post(self, request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        # 端口变更: 先校验(浏览器屏蔽的端口会 ERR_UNSAFE_PORT 打不开)再绑定, 成功才落盘
        out = {}
        if "port" in data:
            try:
                v = int(data["port"])
            except Exception:
                v = None
            if v is None:
                return web.json_response(
                    {"ok": False, "error": "端口必须是数字"}, status=400)
            if v != self.settings.get("port"):
                why = port_problem(v)
                if why:
                    return web.json_response({"ok": False, "error": why}, status=400)
                host = self.settings.get("host") or "0.0.0.0"
                if (v, False) not in self._sites:
                    try:
                        await self._add_site(host, v)
                    except OSError:
                        return web.json_response(
                            {"ok": False, "error": "端口 %d 已被占用" % v}, status=400)
                self.settings.set("port", v)
                # HTTPS 端口(v+1) 同步尝试绑定；被占用只告警，不阻塞主端口
                https_ok = await self._add_https(host, v + 1)
                out["port"] = v
                out["httpsPort"] = self.https_port
                if not https_ok:
                    out["warning"] = (
                        "主端口已切换到 %d，但安全端口 %d 未能启用（可能被其他程序占用）；"
                        "手机麦克风/摄像头需要安全端口，建议换一个主端口" % (v, v + 1))
        # 对外展示的局域网 IP：auto=使用全部可用地址
        if "public_ip" in data or "publicIp" in data:
            v = str(data.get("public_ip", data.get("publicIp")) or "auto").strip() or "auto"
            if v != "auto" and v not in lan_ips():
                return web.json_response(
                    {"ok": False, "error": "该 IP 不在当前电脑的局域网地址中"}, status=400)
            self.settings.set("public_ip", v)
            out["publicIp"] = v
        if "pair_code" in data or "pairCode" in data:
            v = str(data.get("pair_code", data.get("pairCode")) or "").strip()
            if not re.match(r"^\d{4}$", v):
                return web.json_response(
                    {"ok": False, "error": "配对码必须是 4 位数字"}, status=400)
            self.settings.set("pair_code", v)
            out["pairCode"] = v
        def _as_bool(v):
            if isinstance(v, str):
                return v.strip().lower() not in ("0", "false", "off", "no", "")
            return bool(v)
        if "randomize_on_start" in data or "randomizeOnStart" in data:
            v = _as_bool(data.get("randomize_on_start", data.get("randomizeOnStart")))
            self.settings.set("randomize_on_start", v)
            out["randomizeOnStart"] = v
        if "autostart" in data or "autostartEnabled" in data:
            v = _as_bool(data.get("autostart", data.get("autostartEnabled")))
            try:
                from .autostart import set_enabled
                set_enabled(v)
            except Exception as e:
                return web.json_response(
                    {"ok": False, "error": "设置开机自启失败: %s" % e}, status=500)
            self.settings.set("autostart", v)
            out["autostart"] = v
        if "minimize_to_tray" in data or "minimizeToTray" in data:
            v = _as_bool(data.get("minimize_to_tray", data.get("minimizeToTray")))
            self.settings.set("minimize_to_tray", v)
            out["minimizeToTray"] = v
        if "disconnect_alert" in data or "disconnectAlert" in data:
            v = _as_bool(data.get("disconnect_alert", data.get("disconnectAlert")))
            self.settings.set("disconnect_alert", v)
            out["disconnectAlert"] = v
        if "language" in data:
            v = str(data.get("language") or "auto").strip() or "auto"
            if v != "auto" and not re.match(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$", v):
                return web.json_response(
                    {"ok": False, "error": "语言代码格式不正确"}, status=400)
            self.settings.set("language", v)
            out["language"] = v
        limits = {"latency_ms": (20, 300), "speaker_latency_ms": (20, 300),
                  "opus_kbps": (16, 510), "speaker_kbps": (16, 510),
                  "cam_width": (160, 1920), "cam_height": (120, 1080),
                  "cam_fps": (5, 60),
                  "status_interval": (STATUS_INTERVAL_MIN, STATUS_INTERVAL_MAX)}
        # 手机麦克风回声消除（AEC）开关（布尔）
        if "mic_aec" in data or "micAec" in data:
            v = data.get("mic_aec", data.get("micAec"))
            if isinstance(v, str):
                v = v.strip().lower() not in ("0", "false", "off", "no", "")
            else:
                v = bool(v)
            self.settings.set("mic_aec", v)
            out["micAec"] = v
        # 监控面板（息屏桌面时钟）自定义颜色: #rrggbb
        if "monitor_color" in data or "monitorColor" in data:
            v = str(data.get("monitor_color", data.get("monitorColor")) or "").strip()
            if not re.match(r"^#[0-9a-fA-F]{6}$", v):
                v = "#00e5ff"
            v = v.lower()
            self.settings.set("monitor_color", v)
            out["monitorColor"] = v
        # 字符串类设置: 设备模式 / 温度源 / 风扇源
        for snake in ("device_mode", "temp_source", "fan_source"):
            camel = SETTINGS_CAMEL[snake]
            if snake not in data and camel not in data:
                continue
            v = data.get(snake, data.get(camel))
            if snake == "device_mode":
                v = "single" if str(v) == "single" else "multi"
                if v == "single" and len(self.devices) > 1:
                    # 切到一对一: 只保留最近活跃的一台
                    peers = sorted(self.devices.values(),
                                   key=lambda p: p.last_seen, reverse=True)
                    for old in peers[1:]:
                        log.info("切到一对一模式: 断开 %s (%s)", old.name, old.id)
                        try:
                            await old.send({"type": "error",
                                            "message": "PC 已切换到一对一模式，本设备已断开；需要重新接入请点「验证」",
                                            "kicked": True})
                        except Exception:
                            pass
                        await old.close(close_ws=True, expected=True)
                    self._sync_cam_target()
            else:
                v = str(v)[:120] or "auto"
            self.settings.set(snake, v)
            out[camel] = v
        for snake, camel in SETTINGS_CAMEL.items():
            if snake in ("port", "device_mode", "temp_source", "fan_source", "mic_aec",
                         "monitor_color", "public_ip", "pair_code",
                         "randomize_on_start", "autostart", "minimize_to_tray",
                         "disconnect_alert",
                         "language") or \
                    (snake not in data and camel not in data):
                continue
            try:
                v = int(data.get(snake, data.get(camel)))
            except Exception:
                continue
            lo, hi = limits[snake]
            v = max(lo, min(hi, v))
            self.settings.set(snake, v)
            out[camel] = v
        if "statusInterval" in out and time.monotonic() < self._explicit_full_until:
            # 修改刷新间隔时同步续期，避免旧租约在客户端应用新间隔前到期。
            self.touch_full_state()
        self._apply_audio_settings()
        await self._broadcast_settings()
        return web.json_response({"ok": True, "settings": out})

    async def _h_audio_select(self, request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        container = self._runtime
        if "micTarget" in data:
            t = data["micTarget"]
            self.settings.set("mic_target", t)
            if container is not None and getattr(container, "player", None) is not None:
                container.player.set_target(t)
            if container is not None and getattr(container, "mix", None) is not None:
                container.mix.set_target(t)
        if "loopback" in data:
            t = data.get("loopback")
            if not t or t == "auto":
                self.settings.set("loopback", "auto")
                self.settings.set("loopback_explicit", False)
                log.info("环回采集: 自动跟随系统默认输出")
            else:
                self.settings.set("loopback", t)
                self.settings.set("loopback_explicit", True)
                log.info("环回采集: 手动指定 %s", t)
            if container is not None and getattr(container, "capture", None) is not None:
                container.capture.restart()
        if "monitorTarget" in data:
            t = data.get("monitorTarget") or "auto"
            self.settings.set("monitor_target", t)
            if container is not None and getattr(container, "monitor", None) is not None:
                container.monitor.restart()
        return web.json_response({"ok": True})

    async def _h_mix(self, request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        enabled = bool(data.get("enabled"))
        self.settings.set("mix_enabled", enabled)
        if self._legacy_full_hold:
            if enabled:
                self.ensure_mix()
                self.ensure_capture()
            else:
                self.stop_mix()
        elif enabled:
            self.sync_media_lifecycle()
        else:
            self.sync_media_lifecycle()
        return web.json_response({"ok": True, "enabled": enabled})

    async def _h_monitor(self, request):
        """本机试听开关（把手机麦克风的声音在本机播放，方便测试输入）"""
        try:
            data = await request.json()
        except Exception:
            data = {}
        enabled = bool(data.get("enabled"))
        self.settings.set("monitor_enabled", enabled)
        if self._legacy_full_hold:
            if enabled:
                self.ensure_monitor()
            else:
                self.stop_monitor()
        elif enabled:
            self.sync_media_lifecycle()
        else:
            self.sync_media_lifecycle()
        return web.json_response({"ok": True, "enabled": enabled})

    async def _h_pairing(self, request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        if "enabled" in data:
            self.settings.set("pairing_enabled", bool(data["enabled"]))
        elif "pairing" in data:
            self.settings.set("pairing_enabled", bool(data["pairing"]))
        if not self.settings.get("pairing_enabled"):
            self._sessions.clear()
        return web.json_response({"ok": True,
                                  "pairing": bool(self.settings.get("pairing_enabled")),
                                  "pairCode": self.settings.get("pair_code")})

    async def _h_device_primary(self, request):
        """手动指定「控制对象」（PC 端功能开关/状态显示对应哪台被控设备）"""
        did = request.match_info["device_id"]
        if did not in self.devices:
            raise web.HTTPNotFound(text="设备不在线")
        self.primary_id = did
        self._sync_cam_target()
        log.info("控制对象切换为: %s (%s)", self.devices[did].name, did)
        await self._broadcast_devices()
        return web.json_response({"ok": True, "primaryDevice": did})

    async def _h_device_toggle(self, request):
        peer = self.devices.get(request.match_info["device_id"])
        if peer is None:
            raise web.HTTPNotFound(text="设备不在线")
        try:
            data = await request.json()
        except Exception:
            data = {}
        feature = str(data.get("feature") or "")
        enabled = bool(data.get("enabled"))
        if getattr(peer, "legacy", False) and feature in ("mic", "speaker", "cam", "wakelock"):
            return web.json_response({"ok": False, "error": "该设备不支持此功能"},
                                     status=400)
        if feature in ("mic", "speaker", "cam", "monitor", "wakelock"):
            peer.features[feature] = enabled
            await peer.send({"type": "remote-toggle", "feature": feature,
                             "enabled": enabled})
            await self._broadcast_devices()
            self.sync_media_lifecycle()
            await self._sync_after_feature_change(peer)
        return web.json_response({"ok": True, "features": dict(peer.features)})

    async def _h_device_cam_face(self, request):
        """PC 端远程切换手机摄像头（前摄/后摄）"""
        peer = self.devices.get(request.match_info["device_id"])
        if peer is None:
            raise web.HTTPNotFound(text="设备不在线")
        if getattr(peer, "legacy", False):
            return web.json_response({"ok": False, "error": "该设备不支持摄像头切换"},
                                     status=400)
        try:
            data = await request.json()
        except Exception:
            data = {}
        facing = "environment" if data.get("facing") == "environment" else "user"
        peer.cam_facing = facing
        await peer.send({"type": "cam-face", "facing": facing})
        await self._broadcast_devices()
        log.info("已切换 %s 摄像头: %s", peer.name, "后摄" if facing == "environment" else "前摄")
        return web.json_response({"ok": True, "facing": facing})

    async def _h_device_events(self, request):
        """旧浏览器设备端 SSE：下发欢迎/设备列表/状态/远程开关等事件。"""
        if self.settings.get("pairing_enabled") and self._get_session(request) is None:
            return web.json_response({"ok": False, "pairRequired": True}, status=401)
        resp = web.StreamResponse(headers={
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        })
        await resp.prepare(request)
        name = str(request.query.get("name") or "设备")[:40]
        os_name = str(request.query.get("os") or "?")[:30]
        facing = request.query.get("facing")
        if self.settings.get("device_mode") == "single" and self.devices:
            for old in list(self.devices.values()):
                log.info("一对一模式: 新设备顶掉 %s (%s)", old.name, old.id)
                if getattr(old, "legacy", False):
                    self._kicked_ids[old.id] = time.time()
                try:
                    await old.send({"type": "error",
                                    "message": "已被新设备顶替（一对一模式）；需要重新接入请点「验证」",
                                    "kicked": True})
                except Exception:
                    pass
                try:
                    await old.close(close_ws=True, expected=True)
                except Exception:
                    pass
            self.sync_media_lifecycle()
        peer = LegacyPeer(self, uuid.uuid4().hex[:8], name, os_name)
        if facing in ("user", "environment"):
            peer.cam_facing = facing
        self.devices[peer.id] = peer
        self._sync_cam_target()
        await peer.send({"type": "welcome", "ok": True, "deviceId": peer.id,
                         "pc": self.settings.get("device_name"),
                         "mode": self.settings.get("device_mode"),
                         "settings": _settings_camel(self.settings),
                         "legacy": True})
        await peer.send({"type": "devices-changed",
                         "devices": self._devices_payload(),
                         "primaryDevice": self._primary(),
                         "mode": self.settings.get("device_mode")})
        log.info("设备接入(legacy/SSE): %s (%s)", name, os_name)
        await self._broadcast_devices()
        try:
            while True:
                try:
                    item = await asyncio.wait_for(peer._q.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    peer.last_seen = time.time()
                    await resp.write(b": ping\n\n")
                    continue
                if item is None:
                    break
                peer.last_seen = time.time()
                await resp.write(b"data: " + item.encode("utf-8") + b"\n\n")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("legacy/SSE 连接结束: %s", e)
        finally:
            await peer.close()
            self._sync_cam_target()
            await self._broadcast_devices()
            self.sync_media_lifecycle()
        return resp

    async def _h_device_register(self, request):
        """旧浏览器设备注册（纯 HTTPS 轮询模式，不依赖 WSS/EventSource）。"""
        if self.settings.get("pairing_enabled") and self._get_session(request) is None:
            return web.json_response({"ok": False, "pairRequired": True}, status=401)
        try:
            data = await request.json()
        except Exception:
            data = {}
        name = str(data.get("name") or "设备")[:40]
        os_name = str(data.get("os") or "?")[:30]
        facing = data.get("facing")
        if self.settings.get("device_mode") == "single" and self.devices:
            for old in list(self.devices.values()):
                log.info("一对一模式: 新设备顶掉 %s (%s)", old.name, old.id)
                if getattr(old, "legacy", False):
                    self._kicked_ids[old.id] = time.time()
                try:
                    await old.send({"type": "error",
                                    "message": "已被新设备顶替（一对一模式）；需要重新接入请点「验证」",
                                    "kicked": True})
                except Exception:
                    pass
                try:
                    await old.close(close_ws=True, expected=True)
                except Exception:
                    pass
            self.sync_media_lifecycle()
        peer = LegacyPeer(self, uuid.uuid4().hex[:8], name, os_name)
        peer.polling = True
        if facing in ("user", "environment"):
            peer.cam_facing = facing
        self.devices[peer.id] = peer
        self._sync_cam_target()
        welcome = {
            "type": "welcome", "ok": True, "deviceId": peer.id,
            "pc": self.settings.get("device_name"),
            "mode": self.settings.get("device_mode"),
            "settings": _settings_camel(self.settings),
            "legacy": True, "polling": True,
        }
        devices_msg = {
            "type": "devices-changed",
            "devices": self._devices_payload(),
            "primaryDevice": self._primary(),
            "mode": self.settings.get("device_mode"),
        }
        log.info("设备接入(legacy/轮询): %s (%s)", name, os_name)
        await self._broadcast_devices()
        return web.json_response({"ok": True, "id": peer.id,
                                  "messages": [welcome, devices_msg]})

    async def _h_device_poll(self, request):
        """旧浏览器设备轮询：取走服务器下发的 remote-toggle/cam-face 等消息。"""
        if self.settings.get("pairing_enabled") and self._get_session(request) is None:
            return web.json_response({"ok": False, "pairRequired": True}, status=401)
        try:
            data = await request.json()
        except Exception:
            data = {}
        did = str(data.get("id") or "")
        peer = self.devices.get(did)
        if peer is None or not getattr(peer, "legacy", False):
            if did in self._kicked_ids:
                return web.json_response(
                    {"ok": False, "kicked": True, "pairRequired": True,
                     "error": "已被新设备顶替（一对一模式）；需要重新接入请点「验证」"},
                    status=409)
            return web.json_response({"ok": False, "gone": True,
                                      "error": "设备已离线，请重新接入"}, status=404)
        if not getattr(peer, "polling", False):
            return web.json_response({"ok": False, "error": "该设备未使用轮询模式"},
                                     status=400)
        peer.last_seen = time.time()
        messages = []
        while len(messages) < LEGACY_POLL_MAX_MESSAGES:
            try:
                item = peer._q.get_nowait()
            except asyncio.QueueEmpty:
                break
            if item is None:
                break
            try:
                messages.append(json.loads(item))
            except Exception:
                continue
        rt = self._runtime
        status = getattr(rt, "status", None) if rt is not None else None
        if time.monotonic() - float(getattr(peer, "last_poll_status_at", 0.0)) >= self._status_interval():
            peer.last_poll_status_at = time.monotonic()
            messages.append({"type": "status",
                             "status": status.snapshot() if status is not None else None})
        return web.json_response({"ok": True, "messages": messages})

    async def _h_device_leave(self, request):
        """旧浏览器设备主动离开（页面关闭/刷新）。"""
        if self.settings.get("pairing_enabled") and self._get_session(request) is None:
            return web.json_response({"ok": False, "pairRequired": True}, status=401)
        try:
            data = await request.json()
        except Exception:
            try:
                data = json.loads(await request.text())
            except Exception:
                data = {}
        peer = self.devices.get(str(data.get("id") or ""))
        if peer is not None and getattr(peer, "legacy", False):
            log.info("设备主动离开(legacy): %s (%s)", peer.name, peer.id)
            await peer.close(expected=True)
            self._sync_cam_target()
            await self._broadcast_devices()
            self.sync_media_lifecycle()
        return web.json_response({"ok": True})

    async def _h_device_features(self, request):
        if self.settings.get("pairing_enabled") and self._get_session(request) is None:
            return web.json_response({"ok": False, "pairRequired": True}, status=401)
        try:
            data = await request.json()
        except Exception:
            data = {}
        peer = self.devices.get(str(data.get("id") or ""))
        if peer is None or not getattr(peer, "legacy", False):
            raise web.HTTPNotFound(text="设备不在线")
        feats = data.get("features") or {}
        if isinstance(feats, dict):
            for key in ("mic", "speaker", "cam", "wakelock"):
                peer.features[key] = False
            if "monitor" in feats:
                peer.features["monitor"] = bool(feats["monitor"])
            peer.last_seen = time.time()
        await self._broadcast_devices()
        self.sync_media_lifecycle()
        return web.json_response({"ok": True, "features": dict(peer.features)})

    async def _h_device_telemetry(self, request):
        if self.settings.get("pairing_enabled") and self._get_session(request) is None:
            return web.json_response({"ok": False, "pairRequired": True}, status=401)
        try:
            data = await request.json()
        except Exception:
            data = {}
        peer = self.devices.get(str(data.get("id") or ""))
        if peer is None or not getattr(peer, "legacy", False):
            raise web.HTTPNotFound(text="设备不在线")
        if "battery" in data:
            peer.battery = data.get("battery") if isinstance(data.get("battery"), dict) else None
            if peer.battery is not None:
                peer.battery_note = None
        if "batteryNote" in data and peer.battery is None:
            note = data.get("batteryNote")
            peer.battery_note = str(note).strip()[:80] if note else None
        if data.get("latencyMs") is not None:
            peer.latency_ms = data["latencyMs"]
        peer.last_seen = time.time()
        return web.json_response({"ok": True})

    async def _h_cam_snapshot(self, request):
        cam = self._cam
        jpeg = cam.latest_jpeg if cam is not None else None
        if not jpeg:
            raise web.HTTPNotFound(text="暂无摄像头画面")
        return web.Response(body=jpeg, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

    async def _h_cam_stream(self, request):
        cam = self._cam
        if cam is None:
            raise web.HTTPNotFound(text="摄像头未启动")
        resp = web.StreamResponse()
        resp.headers["Content-Type"] = "multipart/x-mixed-replace; boundary=deeplink"
        resp.headers["Cache-Control"] = "no-store"
        await resp.prepare(request)
        q = cam.subscribe()
        idle = 0
        try:
            while True:
                try:
                    jpeg = await asyncio.wait_for(q.get(), timeout=3.0)
                    idle = 0
                except asyncio.TimeoutError:
                    idle += 1
                    if not cam.active and idle >= 3:
                        break
                    continue
                payload = (b"--deeplink\r\nContent-Type: image/jpeg\r\n"
                           b"Content-Length: " + str(len(jpeg)).encode() +
                           b"\r\n\r\n" + jpeg + b"\r\n")
                try:
                    await resp.write(payload)
                except Exception:
                    break
        finally:
            cam.unsubscribe(q)
        return resp

    # ---------- WebSocket ----------

    async def _ws(self, request):
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=1 << 20)
        await ws.prepare(request)
        peer = None
        observer = None
        ws_session = self._get_session(request)
        ws_trusted = (self._is_loopback_request(request)
                      or not self.settings.get("pairing_enabled")
                      or ws_session is not None)
        remote = str(request.remote or "")
        local = self._is_loopback_request(request)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                mtype = data.get("type")
                if mtype == "hello":
                    if peer is not None or observer is not None:
                        continue
                    if data.get("role") == "pc":
                        # PC 端界面只是观察者: 不进设备列表、不参与 WebRTC、不占主控
                        if not ws_trusted:
                            log.warning("未配对 PC 观察者被拒绝: %s", remote or "?")
                            await ws.send_json({"type": "welcome", "ok": False,
                                                "pairRequired": True})
                            await ws.close()
                            return ws
                        observer = _Observer(ws)
                        self._observers[id(observer)] = observer
                        await observer.send({"type": "welcome", "ok": True,
                                             "role": "pc", "pc": self.settings.get("device_name"),
                                             "mode": self.settings.get("device_mode"),
                                             "settings": _settings_camel(self.settings)})
                        await observer.send({"type": "devices-changed",
                                             "devices": self._devices_payload(),
                                             "primaryDevice": self._primary(),
                                             "mode": self.settings.get("device_mode")})
                        rt = self._runtime
                        status = getattr(rt, "status", None) if rt is not None else None
                        await observer.send({
                            "type": "status",
                            "status": status.snapshot() if status is not None else None})
                        log.info("PC 观察者已接入 (共 %d 个)", len(self._observers))
                        continue
                    if self.settings.get("pairing_enabled") and ws_session is None:
                        if not local and self._pair_blocked(remote):
                            log.warning("配对尝试过多，暂时拒绝 WebSocket: %s", remote or "?")
                            await ws.send_json({"type": "welcome", "ok": False,
                                                "pairRequired": True})
                            await ws.close()
                            return ws
                        if data.get("code") != self.settings.get("pair_code"):
                            if not local:
                                self._pair_note_failure(remote)
                            log.warning("配对失败(WebSocket): %s", remote or "?")
                            await ws.send_json({"type": "welcome", "ok": False,
                                                "pairRequired": True})
                            await ws.close()
                            return ws
                        if not local:
                            self._pair_note_success(remote)
                    name = str(data.get("name") or "设备")[:40]
                    os_name = str(data.get("os") or "?")[:30]
                    # 一对一模式: 新设备接入时顶掉已配对的旧设备
                    if self.settings.get("device_mode") == "single" and self.devices:
                        for old in list(self.devices.values()):
                            log.info("一对一模式: 新设备顶掉 %s (%s)", old.name, old.id)
                            try:
                                await old.send({"type": "error",
                                                "message": "已被新设备顶替（一对一模式）；需要重新接入请点「验证」",
                                                "kicked": True})
                            except Exception:
                                pass
                            await old.close(close_ws=True, expected=True)
                    from . import webrtc as _webrtc
                    peer = _webrtc.DevicePeer(self, ws, uuid.uuid4().hex[:8],
                                              name, os_name)
                    if data.get("facing") in ("user", "environment"):
                        peer.cam_facing = data["facing"]
                    peer.start_writer()
                    self.devices[peer.id] = peer
                    self._sync_cam_target()
                    await peer.send({"type": "welcome", "ok": True,
                                     "deviceId": peer.id,
                                     "pc": self.settings.get("device_name"),
                                     "mode": self.settings.get("device_mode"),
                                     "settings": _settings_camel(self.settings)})
                    await peer.send({"type": "devices-changed",
                                     "devices": self._devices_payload(),
                                     "primaryDevice": self._primary(),
                                     "mode": self.settings.get("device_mode")})
                    log.info("设备接入: %s (%s)", name, os_name)
                    await self._broadcast_devices()
                    self.sync_media_lifecycle()
                elif observer is not None:
                    if mtype == "ping":
                        await observer.send({"type": "pong", "t": data.get("t", 0)})
                    elif mtype == "hello":
                        continue
                elif peer is None:
                    continue
                elif mtype == "offer":
                    self.mark_heavy_used()
                    try:
                        await peer.handle_offer(data.get("sdp", {}).get("sdp", ""),
                                                data.get("features") or {},
                                                data.get("seq"))
                        self.sync_media_lifecycle()
                        await self._sync_after_feature_change(peer)
                    except Exception as e:
                        log.warning("offer 处理失败: %s", e)
                        await peer.send({"type": "error", "message": f"offer 处理失败: {e}"})
                elif mtype == "ice":
                    if peer.pc is not None:
                        raw = data.get("candidate")
                        try:
                            cand = json.loads(raw) if isinstance(raw, str) else raw
                            if isinstance(cand, dict) and cand.get("candidate"):
                                from aiortc.sdp import candidate_from_sdp
                                cstr = cand["candidate"]
                                c = candidate_from_sdp(cstr.split(":", 1)[1] if ":" in cstr else cstr)
                                c.sdpMid = cand.get("sdpMid")
                                c.sdpMLineIndex = cand.get("sdpMLineIndex")
                                await peer.pc.addIceCandidate(c)
                        except Exception as e:
                            log.debug("忽略无法解析的 ICE 候选: %s", e)
                elif mtype == "features":
                    peer.features.update(data.get("features") or {})
                    peer.last_seen = time.time()
                    await self._broadcast_devices()
                    self.sync_media_lifecycle()
                    await self._sync_after_feature_change(peer)
                elif mtype == "cam-face":
                    facing = "environment" if data.get("facing") == "environment" else "user"
                    if peer.cam_facing != facing:
                        peer.cam_facing = facing
                        await self._broadcast_devices()
                elif mtype == "telemetry":
                    if "battery" in data:
                        peer.battery = data.get("battery") if isinstance(data.get("battery"), dict) else None
                        if peer.battery is not None:
                            peer.battery_note = None
                    if "batteryNote" in data and peer.battery is None:
                        note = data.get("batteryNote")
                        peer.battery_note = str(note).strip()[:80] if note else None
                    if data.get("latencyMs") is not None:
                        peer.latency_ms = data["latencyMs"]
                    peer.last_seen = time.time()
                elif mtype == "ping":
                    await peer.send({"type": "pong", "t": data.get("t", 0)})
        finally:
            if observer is not None:
                self._observers.pop(id(observer), None)
                await observer.close()
            if peer is not None:
                await peer.close()
                self._sync_cam_target()
                await self._broadcast_devices()
                self.sync_media_lifecycle()
            else:
                try:
                    await ws.close()
                except Exception:
                    pass
        return ws

    # ---------- 生命周期 ----------

    async def _push_status(self):
        seen_ids = None
        last_status_sent = -1e9
        last_decay = time.monotonic()
        while True:
            await asyncio.sleep(STATUS_PUSH_TICK)
            try:
                now = time.time()
                mono = time.monotonic()
                for token, sess in list(self._sessions.items()):
                    if now - float(sess.get("last_seen") or 0) > SESSION_IDLE:
                        self._sessions.pop(token, None)
                for did, ts in list(self._kicked_ids.items()):
                    if now - ts > LEGACY_KICKED_TTL:
                        self._kicked_ids.pop(did, None)
                expired = [p for p in list(self.devices.values())
                           if getattr(p, "legacy", False) and getattr(p, "polling", False)
                           and now - p.last_seen > LEGACY_POLL_IDLE]
                for p in expired:
                    log.info("设备离线(legacy 轮询超时): %s (%s)", p.name, p.id)
                    await p.close()
                if expired:
                    self._sync_cam_target()
                    await self._broadcast_devices()
                    self.sync_media_lifecycle()
                if self._explicit_full_until and mono >= self._explicit_full_until:
                    self._explicit_full_until = 0.0
                    self.sync_media_lifecycle()
                # 手机麦克风电平：没有新帧时自然衰减，避免关闭麦克风后电平条一直挂着
                decay_dt = max(0.0, mono - last_decay)
                last_decay = mono
                if decay_dt:
                    self.mic_level = (float(getattr(self, "mic_level", 0.0) or 0.0)
                                      * (0.3 ** (decay_dt / 1.5)))
                rt = self._runtime
                status = getattr(rt, "status", None) if rt is not None else None
                snap = status.snapshot() if status is not None else None
                ids = tuple(sorted(self.devices))
                if ids != seen_ids:
                    seen_ids = ids
                    await self._broadcast_devices()
                if snap is not None and (mono - last_status_sent) >= self._status_interval():
                    for peer in list(self.devices.values()):
                        if getattr(peer, "polling", False):
                            continue
                        await peer.send({"type": "status", "status": snap})
                    for obs in list(self._observers.values()):
                        await obs.send({"type": "status", "status": snap})
                    last_status_sent = mono
                self._maybe_reclaim_idle()
            except asyncio.CancelledError:
                raise
            except Exception:
                # 单个设备/组件异常不能让整个推送循环（含超时清理、空闲回收）停摆。
                log.exception("状态推送循环异常（下一轮继续）")

    async def _on_startup(self, app):
        self._shutting_down = False
        self._status_task = asyncio.ensure_future(self._push_status())
        log.info("DeepLink 服务已启动 (v%s)", __version__)

    async def _on_shutdown(self, app):
        self._shutting_down = True
        if self._status_task is not None:
            self._status_task.cancel()
        self.stop_threads()
        log.info("DeepLink 服务已停止")
