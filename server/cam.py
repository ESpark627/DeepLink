"""摄像头管道：多设备远端视频轨 -> 当前控制对象画面 -> MJPEG + OBS 虚拟摄像头（可选）"""
import asyncio
import io
import logging
import os
import threading
import time

import numpy as np

log = logging.getLogger("deeplink.cam")


class CamHub:
    """消费所有设备的摄像头轨，只发布服务器当前控制对象（primary）的画面。

    所有视频轨都必须持续读取：aiortc 会把解码帧放进无界队列，没人消费就会
    无限占用内存。非控制对象的轨道只读取并丢弃，不编码、不进入 MJPEG/OBS。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.latest_jpeg = None
        self.active = False
        self.active_device = None
        self.width = 0
        self.height = 0
        self._frames_ts = []
        self._vcam = None
        self._obs_checked = False
        self._obs_retry_at = 0.0
        self._obs_failures = 0
        self._obs_logged_failure = False
        self.obs_ok = False
        self._subs = set()
        self._target = None            # 当前控制对象设备 id
        self._sources = {}             # device_id -> 最新一帧轨道的 token

    def state(self):
        fps = 0.0
        with self._lock:
            now = time.time()
            self._frames_ts = [t for t in self._frames_ts if now - t < 2.0]
            if len(self._frames_ts) >= 2 and self._frames_ts[-1] > self._frames_ts[0]:
                fps = (len(self._frames_ts) - 1) / (self._frames_ts[-1] - self._frames_ts[0])
            return {"obs": self.obs_ok, "active": self.active,
                    "target": self._target,
                    "width": self.width, "height": self.height,
                    "fps": round(fps, 1), "device": self.active_device}

    def set_target(self, device_id):
        """切换当前控制对象；旧画面立即失效，等待新对象出帧。"""
        device_id = device_id or None
        if device_id == self._target:
            return
        old = self._target
        self._target = device_id
        has_source = bool(device_id and device_id in self._sources)
        with self._lock:
            self.latest_jpeg = None
            self.width = self.height = 0
            self._frames_ts = []
            self.active = has_source
            self.active_device = device_id if has_source else None
        if not has_source:
            self._close_vcam()
        else:
            # 新控制对象自带视频轨：立即重试 OBS，不沿用旧目标的失败状态
            self._obs_retry_at = 0.0
        log.info("摄像头目标切换: %s -> %s（%s）",
                 old or "无", device_id or "无",
                 "已有视频轨" if has_source else "暂无视频轨")

    def _close_vcam(self):
        self._release_vcam()
        self._obs_retry_at = 0.0
        self._obs_failures = 0
        self._obs_logged_failure = False

    def _release_vcam(self):
        """关闭当前虚拟摄像头句柄；保留失败计数和重试时间。"""
        vcam, self._vcam = self._vcam, None
        self.obs_ok = False
        if vcam is not None:
            try:
                vcam.close()
            except Exception:
                pass

    def _obs_failed(self, reason):
        """OBS 打开/发送失败后关闭句柄并按退避重试，不永久放弃。"""
        self._release_vcam()
        self._obs_failures += 1
        delay = min(10, 2 ** min(self._obs_failures - 1, 4))
        self._obs_retry_at = time.monotonic() + delay
        if not self._obs_logged_failure:
            self._obs_logged_failure = True
            log.info("OBS 虚拟摄像头不可用(需安装并运行过 OBS): %s；%d 秒后自动重试",
                     reason, delay)
        else:
            log.debug("OBS 虚拟摄像头仍不可用: %s；%d 秒后重试", reason, delay)

    def subscribe(self):
        q = asyncio.Queue(maxsize=4)
        self._subs.add(q)
        return q

    def unsubscribe(self, q):
        self._subs.discard(q)

    def has_sources(self):
        """是否还有设备在向本摄像头管道推流。"""
        return bool(self._sources)

    def close(self):
        """释放虚拟摄像头等资源；调用方应保证当前没有轨道在运行。"""
        self._close_vcam()
        self.latest_jpeg = None
        with self._lock:
            self._frames_ts = []
            self.active = False
            self.active_device = None
        log.info("摄像头服务已终止")

    async def run_track(self, track, device_id):
        """消费远端视频轨直到结束；只有当前控制对象的帧会被发布。"""
        token = object()
        self._sources[device_id] = token
        if device_id == self._target:
            with self._lock:
                self.latest_jpeg = None
                self.width = self.height = 0
                self._frames_ts = []
                self.active = True
                self.active_device = device_id
            log.info("摄像头管道已连接控制对象: %s", device_id)
            self._obs_retry_at = 0.0
        else:
            log.info("已接入摄像头轨: %s（当前控制对象: %s，不显示）",
                     device_id, self._target or "无")
        try:
            while True:
                try:
                    frame = await track.recv()
                except Exception:
                    break
                if self._sources.get(device_id) is not token:
                    continue               # 同一设备重协商后的旧轨，继续消费丢弃
                if device_id != self._target:
                    continue               # 不是当前控制对象，只消费不发布
                img = frame.to_image()     # PIL.Image
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=82)
                jpeg = buf.getvalue()
                with self._lock:
                    self.latest_jpeg = jpeg
                    self.width, self.height = img.size
                    self._frames_ts.append(time.time())
                await self._publish(jpeg)
                self._maybe_vcam(img)
        except asyncio.CancelledError:
            raise
        finally:
            if self._sources.get(device_id) is token:
                del self._sources[device_id]
                if device_id == self._target:
                    with self._lock:
                        self.latest_jpeg = None
                        self.width = self.height = 0
                        self._frames_ts = []
                        self.active = False
                        self.active_device = None
                    self._close_vcam()
                    log.info("摄像头管道已释放: %s", device_id)

    def _maybe_vcam(self, img):
        """尝试把画面送入 OBS 虚拟摄像头（OBS 安装并运行过一次才有）"""
        if os.environ.get("DEEPLINK_DISABLE_VCAM", "").strip() == "1":
            return
        if not self._obs_checked:
            self._obs_checked = True
            try:
                from server.obs_reg import ensure_obs_virtualcam
                ensure_obs_virtualcam()
            except Exception as e:      # 注册表检查失败不影响主流程
                log.debug("OBS 虚拟摄像头注册检查跳过: %s", e)
        if not self.obs_ok and time.monotonic() < self._obs_retry_at:
            return
        try:
            import pyvirtualcam
        except Exception as e:
            self._obs_failed("启动失败: %s" % e)
            return
        phase = "启动"
        try:
            if self._vcam is not None and (self._vcam.width, self._vcam.height) != (img.width, img.height):
                log.info("摄像头分辨率切换，重开 OBS 虚拟摄像头: %dx%d -> %dx%d",
                         self._vcam.width, self._vcam.height, img.width, img.height)
                self._release_vcam()
                self._obs_retry_at = time.monotonic() + 0.3
                return
            if self._vcam is None:
                self._vcam = pyvirtualcam.Camera(
                    width=img.width, height=img.height, fps=30,
                    backend="obs", print_fps=False)
                log.info("OBS 虚拟摄像头已启用: %dx%d", img.width, img.height)
            # pyvirtualcam 默认像素格式是 RGB（PixelFormat.RGB），必须原样送 RGB，
            # 不能做 RGB→BGR 互换，否则虚拟摄像头输出红蓝通道颠倒（人脸发蓝）。
            phase = "发送"
            arr = np.ascontiguousarray(np.asarray(img, dtype=np.uint8))
            self._vcam.send(arr)
        except Exception as e:
            self._obs_failed(f"{phase}失败: {e}")
            return
        if self._obs_failures:
            log.info("OBS 虚拟摄像头已恢复输出: %dx%d", img.width, img.height)
        self.obs_ok = True
        self._obs_failures = 0
        self._obs_logged_failure = False
        self._obs_retry_at = 0.0

    async def _publish(self, jpeg):
        for q in list(self._subs):
            try:
                q.put_nowait(jpeg)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(jpeg)
                except Exception:
                    pass
