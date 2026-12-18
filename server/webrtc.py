"""WebRTC 会话管理：一台被控设备 = 一个 RTCPeerConnection

- 手机麦克风 -> 电脑播放(虚拟麦克风)：接收音轨 -> AudioPlayer
- 电脑声音 -> 手机扬声器：FrameBroadcaster -> BroadcastAudioTrack
- 手机摄像头 -> 电脑：接收视频轨 -> CamHub

所有 WS 下行消息统一走 send()（单写者队列），避免并发写坏帧。
"""
import array
import asyncio
import audioop
import json
import logging
import time

log = logging.getLogger("deeplink.webrtc")

_OPUS_KBPS_DEFAULT = 256
_OPUS_KBPS_MIN = 16
_OPUS_KBPS_MAX = 510
PC_DISCONNECT_GRACE = 5.0   # WebRTC disconnected 后等待恢复的宽限期（秒）

_MISSING = object()
_RTC_MEDIA = None
_LAZY_MEDIA_NAMES = {
    "MediaStreamTrack", "RTCPeerConnection", "RTCSessionDescription",
    "AudioFrame", "MediaStreamError", "TunableOpusEncoder",
    "make_audio_frame", "frame_to_pcm", "BroadcastAudioTrack",
}


def _rtc_media():
    """首次真正需要 WebRTC 时再加载 aiortc/numpy（设备刚连上时内存更低）。"""
    global _RTC_MEDIA
    if _RTC_MEDIA is None:
        from . import rtc_media
        _RTC_MEDIA = rtc_media
    return _RTC_MEDIA


def _rtc_attr(name):
    """取延迟符号；优先使用模块全局值，便于测试 patch('server.webrtc.X')。"""
    value = globals().get(name, _MISSING)
    if value is not _MISSING:
        return value
    return getattr(_rtc_media(), name)


def __getattr__(name):
    if name in _LAZY_MEDIA_NAMES:
        return getattr(_rtc_media(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _opus_kbps(value):
    try:
        return max(_OPUS_KBPS_MIN, min(_OPUS_KBPS_MAX, int(round(float(value)))))
    except Exception:
        return _OPUS_KBPS_DEFAULT


class DevicePeer:
    """一台被控设备（手机/平板/电脑浏览器）的会话"""

    def __init__(self, server, ws, device_id, name, os_name):
        self.server = server
        self.ws = ws
        self.id = device_id
        self.name = name
        self.os = os_name
        self.legacy = False
        self.pc = None
        self.features = {"mic": False, "speaker": False, "cam": False,
                         "monitor": True, "wakelock": False}
        self.cam_facing = "user"
        self.battery = None
        self.battery_note = None
        self.latency_ms = None
        self.last_seen = time.time()
        self.connected_at = time.time()
        self._tasks = set()
        self._broadcast_q = None
        self._send_q = asyncio.Queue(maxsize=256)
        self._send_task = None
        self._pc_down_task = None
        # 音频-only 设备用 WebSocket PCM 直传，避免为音频加载 aiortc/av/numpy；
        # 打开摄像头或浏览器不支持 PCM 时才回到 WebRTC。
        self.pcm_audio = False
        self.audio_rate = 48000
        self._pcm_q = None
        self._pcm_task = None
        self._pc_rcv_state = None
        self._mic_rcv_state = None

    # ---------- 出站（单写者） ----------

    def start_writer(self):
        if self._send_task is None:
            self._send_task = asyncio.ensure_future(self._writer_loop())

    async def _writer_loop(self):
        try:
            while True:
                item = await self._send_q.get()
                if item is None:
                    break
                try:
                    if isinstance(item, (bytes, bytearray, memoryview)):
                        await self.ws.send_bytes(item)
                    else:
                        await self.ws.send_str(item)
                except Exception:
                    break
        except Exception:
            pass

    async def send(self, obj):
        try:
            self._send_q.put_nowait(json.dumps(obj, ensure_ascii=False))
        except Exception:
            pass

    def send_bytes(self, data):
        """发送二进制 PCM；队列挤满时直接丢这一帧，避免把控制消息挤掉。"""
        try:
            self._send_q.put_nowait(bytes(data))
        except Exception:
            pass

    # ---------- WebRTC ----------

    async def handle_offer(self, sdp, features, seq=None):
        """收到 offer：重建 PC（简化重协商），按功能开关加音轨后应答"""
        self.pcm_audio = False
        await self._stop_pcm_speaker()
        mark = getattr(self.server, "mark_heavy_used", None)
        if callable(mark):
            try:
                mark()
            except Exception:
                pass
        await self._close_pc()
        self.features.update(features or {})
        pc = _rtc_attr("RTCPeerConnection")()
        self.pc = pc

        @pc.on("track")
        def _on_track(track):
            task = asyncio.ensure_future(self._handle_track(track, pc))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        @pc.on("icecandidate")
        async def _on_ice(candidate):
            if candidate and candidate.candidate:
                await self.send({"type": "ice",
                                 "candidate": {
                                     "candidate": candidate.candidate,
                                     "sdpMid": candidate.sdpMid,
                                     "sdpMLineIndex": candidate.sdpMLineIndex}})

        @pc.on("connectionstatechange")
        async def _on_csc():
            # 注意：重协商时手机会先关掉旧的 RTCPeerConnection，旧 PC 的 "closed"
            # 事件是正常现象，绝不能因此关闭整个设备会话；只有当前 PC 真正 "failed"
            # 时丢弃该 PC，等待客户端重新协商（设备仍保留在列表里，WS 仍可用）。
            state = pc.connectionState
            if state == "failed" and self.pc is pc:
                log.warning("设备[%s] WebRTC 连接失败，等待手机重新协商", self.name)
                self.server.notify_disconnect(self, "音视频连接中断")
                await self._close_pc()
                sync = getattr(self.server, "sync_media_lifecycle", None)
                if callable(sync):
                    try:
                        sync()
                    except Exception:
                        pass
            elif state == "disconnected" and self.pc is pc:
                # 短暂断开会自行恢复（例如切换网络）；宽限期后仍断开才提醒。
                if self._pc_down_task is None or self._pc_down_task.done():
                    self._pc_down_task = asyncio.ensure_future(
                        self._alert_if_still_down(pc))
            elif state == "connected" and self.pc is pc:
                self._cancel_pc_down_alert()

        await pc.setRemoteDescription(_rtc_attr("RTCSessionDescription")(sdp=sdp, type="offer"))
        if self.features.get("speaker"):
            try:
                speaker_ms = float(self.server.settings.get("speaker_latency_ms", 80))
            except Exception:
                speaker_ms = 80.0
            # 20ms 一帧：队列只保留目标时间内的音频，避免延迟越积越大
            q_frames = max(1, min(15, int(round(speaker_ms / 20.0))))
            self._broadcast_q = self.server.broadcaster.subscribe(
                asyncio.get_running_loop(), maxsize=q_frames)
            track = _rtc_attr("BroadcastAudioTrack")(self._broadcast_q)
            # 客户端（浏览器）开「电脑声音→手机」时会单独开一条 recvonly 音频通道。
            # 手机麦克风也开着时 offer 里有两条音频 m-line（第 1 条是手机→电脑的麦克风），
            # 不能盲目 addTrack：aiortc 会把它挂到第一条音频 transceiver（麦克风那条）上，
            # 导致客户端那条 recvonly 通道在 answer 里变成 inactive → 手机永远收不到电脑声音。
            # 这里挑“客户端 recvonly”的那条（对方 offer 为 recvonly 时，服务端视角的
            # _offerDirection 是 sendonly），挂上广播音轨。
            target = None
            for t in pc.getTransceivers():
                if t.kind == "audio" and t.sender.track is None and not t.stopped:
                    if getattr(t, "_offerDirection", None) in ("sendonly", "sendrecv"):
                        target = t
                        break
            if target is not None:
                target.direction = "sendonly" if getattr(target, "_offerDirection", None) == "sendonly" else "sendrecv"
                target.sender.replaceTrack(track)
                speaker_sender = target.sender
            else:
                speaker_sender = pc.addTrack(track)
            try:
                kbps = self.server.settings.get("speaker_kbps", _OPUS_KBPS_DEFAULT)
                # aiortc 没有公开的 setParameters；在 RTP 发送任务启动前替换私有
                # 编码器，使 createAnswer/setLocalDescription 后的首帧即用新参数。
                speaker_sender._RTCRtpSender__encoder = _rtc_attr("TunableOpusEncoder")(
                    kbps=kbps, application="audio")
                log.debug("设备[%s] 扬声器 Opus 编码器: %s kbps", self.name,
                          speaker_sender._RTCRtpSender__encoder.kbps)
            except Exception as e:
                # 未来 aiortc 改变内部结构时回退默认编码器，不能让通话失败
                log.warning("配置扬声器 Opus 编码器失败，使用默认编码: %s", e)
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        # 无 trickle：等 ICE 候选收集完成，answer 必须携带完整候选
        for _ in range(100):
            if pc.iceGatheringState == "complete":
                break
            await asyncio.sleep(0.05)
        final = pc.localDescription
        answer = {"type": "answer",
                  "sdp": {"type": final.type, "sdp": final.sdp}}
        if seq is not None:
            answer["seq"] = seq
        await self.send(answer)
        log.info("设备[%s] 功能: %s", self.name, self.features)
        # 让电脑端/其他客户端立刻看到最新开关状态，不等 2 秒轮询
        try:
            await self.server._broadcast_devices()
        except Exception:
            pass
        sync = getattr(self.server, "sync_media_lifecycle", None)
        if callable(sync):
            try:
                sync()
            except Exception:
                log.debug("音频生命周期同步失败", exc_info=True)

    async def _alert_if_still_down(self, pc):
        """WebRTC disconnected 持续超过宽限期后才触发异常断开提醒。"""
        try:
            await asyncio.sleep(PC_DISCONNECT_GRACE)
        except asyncio.CancelledError:
            return
        if self.pc is not pc:
            return
        if pc.connectionState in ("disconnected", "failed"):
            log.warning("设备[%s] WebRTC 连接中断，等待手机重新协商", self.name)
            self.server.notify_disconnect(self, "音视频连接中断")

    def _cancel_pc_down_alert(self):
        task, self._pc_down_task = self._pc_down_task, None
        if task is not None and not task.done():
            task.cancel()

    # ---------- WebSocket PCM 音频（无摄像头时使用，不加载 WebRTC/numpy） ----------

    async def _stop_pcm_speaker(self):
        task, self._pcm_task = self._pcm_task, None
        q, self._pcm_q = self._pcm_q, None
        if q is not None:
            try:
                self.server.broadcaster.unsubscribe(q)
            except Exception:
                pass
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        self._pc_rcv_state = None

    async def sync_pcm_audio(self):
        """按当前功能/传输方式启动或停止扬声器 PCM 下发任务。"""
        want = bool(
            self.pcm_audio and not getattr(self, "legacy", False)
            and self.features.get("speaker") and self.pc is None)
        if not want:
            await self._stop_pcm_speaker()
            return
        if self._pcm_q is None:
            try:
                speaker_ms = float(self.server.settings.get("speaker_latency_ms", 80))
            except Exception:
                speaker_ms = 80.0
            q_frames = max(1, min(15, int(round(speaker_ms / 20.0))))
            self._pcm_q = self.server.broadcaster.subscribe(
                asyncio.get_running_loop(), maxsize=q_frames)
        if self._pcm_task is None or self._pcm_task.done():
            self._pcm_task = asyncio.ensure_future(self._pcm_speaker_loop(self._pcm_q))

    @staticmethod
    def _float_to_pcm16(buf):
        """float32 立体声交错帧 -> int16 小端字节。不依赖 numpy。"""
        if hasattr(buf, "reshape"):
            try:
                buf = buf.reshape(-1)
            except Exception:
                pass
        dtype = getattr(buf, "dtype", None)
        if dtype is not None and str(dtype) != "float32":
            try:
                buf = buf.astype("float32")
            except Exception:
                pass
        vals = []
        append = vals.append
        for v in buf:
            x = float(v)
            if x > 1.0:
                x = 1.0
            elif x < -1.0:
                x = -1.0
            append(int(x * 32767.0))
        return array.array("h", vals).tobytes()

    async def _pcm_speaker_loop(self, q):
        try:
            while True:
                buf = await q.get()
                pcm = self._float_to_pcm16(buf)
                rate = int(self.audio_rate or 48000)
                if rate != 48000:
                    pcm, self._pc_rcv_state = audioop.ratecv(
                        pcm, 2, 2, 48000, rate, self._pc_rcv_state)
                self.send_bytes(pcm)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("设备[%s] PCM 扬声器任务结束", self.name, exc_info=True)

    def feed_pcm_audio(self, data):
        """手机经 WebSocket 发来的 int16 单声道 PCM -> 本机播放器/监听。

        在事件循环线程原地转换（约几毫秒/百毫秒音频），不引入额外线程。
        """
        if not data or not self.features.get("mic"):
            return
        try:
            raw = bytes(data)
            rate = int(self.audio_rate or 48000)
            if rate != 48000:
                raw, self._mic_rcv_state = audioop.ratecv(
                    raw, 2, 1, rate, 48000, self._mic_rcv_state)
            if len(raw) % 2:
                raw = raw[:-1]
            samples = array.array("h")
            samples.frombytes(raw)
            out = array.array("f")
            peak = 0.0
            for s in samples:
                v = s / 32768.0
                if v < 0:
                    av = -v
                else:
                    av = v
                if av > peak:
                    peak = av
                out.append(v)
                out.append(v)
            self.server.mic_level = max(
                peak, getattr(self.server, "mic_level", 0.0) * 0.995)
            player = getattr(self.server, "player", None)
            if player is not None:
                player.put(out)
            if self.server.settings.get("monitor_enabled"):
                mon = getattr(self.server, "monitor", None)
                if mon is not None:
                    mon.put(out)
        except Exception:
            log.debug("处理 PCM 麦克风数据失败", exc_info=True)

    async def _handle_track(self, track, pc=None):
        try:
            if track.kind == "audio" and self.features.get("mic"):
                await self._mic_loop(track, pc)
            elif track.kind == "video" and self.features.get("cam"):
                try:
                    await self.server.cam.run_track(track, self.id)
                except Exception as e:
                    log.warning("摄像头管道异常: %s", e)
                    await self._drop_track(track, pc)
                finally:
                    # 摄像头关闭/重协商后，最后一个视频轨道退出时终止摄像头服务。
                    # 延迟一点避开关闭→重新开启之间的短暂空档；测试用假 server
                    # 可能没有这个方法，按可选接口处理。
                    release = getattr(self.server, "release_camera_if_idle", None)
                    if callable(release):
                        try:
                            release(0.5)
                        except Exception:
                            log.debug("释放摄像头服务失败", exc_info=True)
            else:
                # 没被本端消费的远端轨道不能直接不管：aiortc 的接收解码线程
                # 仍会把每一帧放进无界 asyncio.Queue，几秒就能堆到数 GB 内存。
                await self._drop_track(track, pc)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("轨道处理异常(%s): %s", track.kind, e)
            await self._drop_track(track, pc)

    async def _drop_track(self, track, pc=None):
        """丢弃不需要的远端轨道，避免 aiortc 的无界帧队列造成内存泄漏。

        首选停止接收器（不再解码）；找不到接收器时退化为持续读取并丢弃。
        典型场景：第二条视频轨、关闭中的功能轨道、重协商后残留的旧轨道；
        没人读时解码帧会无限堆积直到耗尽系统提交内存。
        """
        target_pc = pc if pc is not None else self.pc
        if target_pc is not None:
            for receiver in target_pc.getReceivers():
                if receiver.track is track:
                    try:
                        await receiver.stop()
                        return
                    except Exception:
                        break
        try:
            while True:
                await track.recv()
        except Exception:
            pass

    async def _mic_loop(self, track, pc=None):
        """手机麦克风 -> 播放到虚拟麦克风目标设备。停止消费时必须 drain/停止轨道。"""
        need_drop = True
        try:
            if self.features.get("mic"):
                while True:
                    frame = await track.recv()
                    if not self.features.get("mic"):
                        break
                    media = _rtc_media()
                    x = media.frame_to_pcm(frame)    # float32 (frames, 2), 归一化到 [-1, 1]
                    if x.size == 0:
                        continue
                    # 峰值电平（UI 的「手机麦克风电平」条用）：快升慢降，方便 2 秒轮询看到
                    try:
                        pk = float(media.numpy.max(media.numpy.abs(x)))
                    except Exception:
                        pk = 0.0
                    self.server.mic_level = max(pk, getattr(self.server, "mic_level", 0.0) * 0.995)
                    player = getattr(self.server, "player", None)
                    if player is not None:
                        player.put(x)
                    # 本机试听：把手机麦克风声音同步送到本机试听播放器
                    if self.server.settings.get("monitor_enabled"):
                        mon = getattr(self.server, "monitor", None)
                        if mon is not None:
                            mon.put(x)
        except asyncio.CancelledError:
            need_drop = False
            raise
        except Exception:
            pass
        finally:
            # 功能关闭但远端仍发 RTP（或客户端不重协商）时，不消费的轨道会在
            # aiortc 内部无界排队造成 GiB 级内存增长；必须停止接收器或持续 drain。
            if need_drop:
                try:
                    await self._drop_track(track, pc)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass

    # ---------- 生命周期 ----------

    async def _close_pc(self):
        self._cancel_pc_down_alert()
        if self._broadcast_q is not None:
            self.server.broadcaster.unsubscribe(self._broadcast_q)
            self._broadcast_q = None
        pc, self.pc = self.pc, None
        if pc is not None:
            for task in list(self._tasks):
                if not task.done():
                    task.cancel()
            self._tasks.clear()
            try:
                await pc.close()
            except Exception:
                pass

    async def close_pc_if_idle(self):
        """关闭没有任何媒体功能的空 PC（所有开关关闭 / 断开后回收）。"""
        features = self.features or {}
        if self.pcm_audio:
            await self.sync_pcm_audio()
            return
        if any(features.get(k) for k in ("mic", "speaker", "cam")):
            return
        if self.pc is not None:
            await self._close_pc()

    async def close(self, close_ws=False, expected=False):
        removed = self.server.devices.pop(self.id, None)
        if removed is not None and not expected:
            self.server.notify_disconnect(self, "连接异常断开")
        self.pcm_audio = False
        await self._stop_pcm_speaker()
        await self._close_pc()
        try:
            await self._send_q.put(None)
        except Exception:
            pass
        if self._send_task is not None:
            # 等待排队的消息写完（例如"被顶替"提示），最多 1 秒
            try:
                await asyncio.wait_for(self._send_task, timeout=1.0)
            except Exception:
                self._send_task.cancel()
        if close_ws:
            try:
                await self.ws.close()
            except Exception:
                pass

    def as_dict(self, master=False):
        return {"id": self.id, "name": self.name, "os": self.os,
                "battery": self.battery, "batteryNote": self.battery_note,
                "latencyMs": self.latency_ms,
                "features": dict(self.features),
                "camFacing": self.cam_facing,
                "master": bool(master),
                "lastSeen": round(time.time() - self.last_seen, 1),
                "connectedAt": round(self.connected_at, 1),
                "legacy": False,
                "caps": {"rtc": True, "wakelock": True}}
