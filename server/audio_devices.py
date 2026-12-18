"""WASAPI 音频设备层 (pyaudiowpatch)

- list_outputs / list_inputs: 设备枚举, id 形如 out-<index> / in-<index>
- FrameBroadcaster: 线程安全的 PCM 广播 (float32, (frames, 2))
- LoopbackCapture: 电脑输出 -> broadcaster (WASAPI 环回采集)
- AudioPlayer: PCM 队列 -> 指定输出设备 (回调模式, 丢旧控延迟)
"""
import array
import asyncio
import ctypes
import logging
import os
import queue as queue_mod
import threading
import time
import uuid
from collections import deque

import pyaudiowpatch as pyaudio

log = logging.getLogger("deeplink.audio")

SR = 48000
CHUNK = 960  # 20ms @ 48kHz

# PyAudio 初始化必须串行，多线程并发创建会触发原生访问冲突。
# pyaudiowpatch 底层是全局 PortAudio：多个 PyAudio 实例共享同一全局状态，
# 每个实例调用 terminate() 都会终止整个 PortAudio，使其他正在使用的流打不开。
# 因此全进程共用一个 PyAudio，只在整个程序退出时 terminate。
_PA_LOCK = threading.Lock()
_PA_SINGLETON = None
_RETIRING_LOCK = threading.Lock()
_RETIRING_PLAYERS = []


def _new_pa():
    global _PA_SINGLETON
    with _PA_LOCK:
        if _PA_SINGLETON is None:
            _PA_SINGLETON = pyaudio.PyAudio()
        return _PA_SINGLETON


def _close_pa(pa):
    # 兼容旧调用点：共享实例由 shutdown_audio() 统一关闭，组件不能 terminate。
    return


def shutdown_audio():
    """终止共享 PortAudio。只在音频线程全部停止后或进程退出时调用。"""
    global _PA_SINGLETON
    with _RETIRING_LOCK:
        retiring, _RETIRING_PLAYERS[:] = list(_RETIRING_PLAYERS), []
    for player in retiring:
        try:
            if player.is_alive():
                player.join(timeout=2.0)
        except Exception:
            pass
    with _PA_LOCK:
        pa, _PA_SINGLETON = _PA_SINGLETON, None
    if pa is not None:
        try:
            pa.terminate()
        except Exception:
            log.debug("关闭 PortAudio 失败", exc_info=True)


# ---------- 设备枚举 ----------

def _wasapi_devices(pa):
    """WASAPI 设备列表（兼容不同 pyaudiowpatch 版本）"""
    try:
        return list(pa.get_wasapi_device_info_generator())
    except AttributeError:
        was = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        idx = was["index"]
        return [d for d in pa.get_device_info_generator() if d.get("hostApi") == idx]


def _strip_loopback(name):
    n = str(name or "")
    if n.endswith(" [Loopback]"):
        return n[: -len(" [Loopback]")]
    return n


# ---------- Core Audio COM：实时读取 Windows 当前默认端点 ----------
# PortAudio 在进程内首次初始化时会缓存各 hostApi 的 defaultOutputDevice，
# 之后用户在 Windows 里切换默认输出/输入，pyaudiowpatch 拿到的仍是旧值（环回自动跟随失效）。
# 这里直接用 Core Audio COM 查询当前默认端点，绕开该缓存。

_COM_LOCK = threading.Lock()
_COM_TLS = threading.local()
_GUID_CLSID_ENUM = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_GUID_IID_ENUM = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_GUID_PKEY_FRIENDLY = "{a45c254e-df1c-4efd-8020-67d146a850e0}"
_PKEY_FRIENDLY_PID = 14


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, text):
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_uint32)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("wReserved1", ctypes.c_ushort),
                ("wReserved2", ctypes.c_ushort), ("wReserved3", ctypes.c_ushort),
                ("value", ctypes.c_void_p)]


def _com_method(ptr, index, restype, *argtypes):
    vt = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    addr = vt[index]
    addr = addr.value if hasattr(addr, "value") else addr
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(addr)


def _com_ensure(ole32):
    """每个线程首次用 Core Audio 前初始化 COM（默认端点与热插拔监听线程都会调用）。"""
    if getattr(_COM_TLS, "ready", False):
        return
    try:
        ole32.CoInitializeEx(None, 0)
    except Exception:
        pass
    _COM_TLS.ready = True


def _default_endpoint(dataflow):
    """当前默认端点 (FriendlyName, 设备ID)；dataflow 0=输出(render) 1=输入(capture)。失败返回 (None, None)。"""
    if os.name != "nt":
        return None, None
    try:
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        _com_ensure(ole32)
        en = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(_GUID.of(_GUID_CLSID_ENUM)), None, 23,
            ctypes.byref(_GUID.of(_GUID_IID_ENUM)), ctypes.byref(en))
        if hr != 0 or not en.value:
            return None, None
        try:
            dev = ctypes.c_void_p()
            hr = _com_method(en.value, 4, ctypes.c_long, ctypes.c_int, ctypes.c_int,
                             ctypes.POINTER(ctypes.c_void_p))(en, dataflow, 0, ctypes.byref(dev))
            if hr != 0 or not dev.value:
                return None, None
            try:
                props = ctypes.c_void_p()
                hr = _com_method(dev.value, 4, ctypes.c_long, ctypes.c_uint,
                                 ctypes.POINTER(ctypes.c_void_p))(dev, 0, ctypes.byref(props))
                if hr != 0 or not props.value:
                    return None, None
                dev_id = None
                try:
                    sid = ctypes.c_void_p()
                    hr2 = _com_method(dev.value, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(dev, ctypes.byref(sid))
                    if hr2 == 0 and sid.value:
                        dev_id = ctypes.wstring_at(sid.value)
                        ole32.CoTaskMemFree(sid)
                except Exception:
                    dev_id = None
                try:
                    pk = _PROPERTYKEY(_GUID.of(_GUID_PKEY_FRIENDLY), _PKEY_FRIENDLY_PID)
                    pv = _PROPVARIANT()
                    hr = _com_method(props.value, 5, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY),
                                     ctypes.POINTER(_PROPVARIANT))(props, ctypes.byref(pk), ctypes.byref(pv))
                    name = None
                    if hr == 0 and pv.vt == 31 and pv.value:  # VT_LPWSTR
                        name = ctypes.wstring_at(pv.value)
                    ole32.PropVariantClear(ctypes.byref(pv))
                    return (str(name).strip() if name else None), dev_id
                finally:
                    _com_method(props.value, 2, ctypes.c_ulong)(props)
            finally:
                _com_method(dev.value, 2, ctypes.c_ulong)(dev)
        finally:
            _com_method(en.value, 2, ctypes.c_ulong)(en)
    except Exception as exc:
        log.debug("Core Audio 默认端点查询失败: %s", exc)
        return None, None


def _endpoint_identity(dev, ole32):
    """IMMDevice -> (FriendlyName, 设备ID)。失败返回 (None, None)。"""
    props = ctypes.c_void_p()
    hr = _com_method(dev.value, 4, ctypes.c_long, ctypes.c_uint,
                     ctypes.POINTER(ctypes.c_void_p))(dev, 0, ctypes.byref(props))
    if hr != 0 or not props.value:
        return None, None
    try:
        dev_id = None
        try:
            sid = ctypes.c_void_p()
            hr2 = _com_method(dev.value, 5, ctypes.c_long,
                              ctypes.POINTER(ctypes.c_void_p))(dev, ctypes.byref(sid))
            if hr2 == 0 and sid.value:
                dev_id = ctypes.wstring_at(sid.value)
                ole32.CoTaskMemFree(sid)
        except Exception:
            dev_id = None
        try:
            pk = _PROPERTYKEY(_GUID.of(_GUID_PKEY_FRIENDLY), _PKEY_FRIENDLY_PID)
            pv = _PROPVARIANT()
            hr = _com_method(props.value, 5, ctypes.c_long,
                             ctypes.POINTER(_PROPERTYKEY),
                             ctypes.POINTER(_PROPVARIANT))(props, ctypes.byref(pk),
                                                          ctypes.byref(pv))
            name = None
            if hr == 0 and pv.vt == 31 and pv.value:
                name = ctypes.wstring_at(pv.value)
            ole32.PropVariantClear(ctypes.byref(pv))
            return (str(name).strip() if name else None), dev_id
        except Exception:
            return None, dev_id
    finally:
        try:
            _com_method(props.value, 2, ctypes.c_ulong)(props)
        except Exception:
            pass


def _enumerate_active_endpoints():
    """枚举 Windows 当前处于 Active 状态的端点：((flow, Name, id), ...)。

    PortAudio 只在进程内首次初始化时枚举一次设备，之后插入/拔出/唤醒都看不到。
    这里用 Core Audio 实时列出活动端点，供过滤旧设备与检测热插拔。
    """
    if os.name != "nt":
        return None
    try:
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        _com_ensure(ole32)
        en = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(_GUID.of(_GUID_CLSID_ENUM)), None, 23,
            ctypes.byref(_GUID.of(_GUID_IID_ENUM)), ctypes.byref(en))
        if hr != 0 or not en.value:
            return None
        result = []
        try:
            for flow in (0, 1):
                col = ctypes.c_void_p()
                # IMMDeviceEnumerator::EnumAudioEndpoints(dataFlow, stateMask=ACTIVE, &col)
                hr = _com_method(en.value, 3, ctypes.c_long, ctypes.c_int,
                                 ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(
                    en, flow, 1, ctypes.byref(col))
                if hr != 0 or not col.value:
                    continue
                try:
                    count = ctypes.c_uint()
                    hr = _com_method(col.value, 3, ctypes.c_long,
                                     ctypes.POINTER(ctypes.c_uint))(col, ctypes.byref(count))
                    if hr != 0:
                        continue
                    for i in range(int(count.value)):
                        dev = ctypes.c_void_p()
                        hr = _com_method(col.value, 4, ctypes.c_long, ctypes.c_uint,
                                         ctypes.POINTER(ctypes.c_void_p))(
                            col, i, ctypes.byref(dev))
                        if hr != 0 or not dev.value:
                            continue
                        try:
                            name, dev_id = _endpoint_identity(dev, ole32)
                            if name:
                                result.append((flow, name, dev_id or ""))
                        finally:
                            try:
                                _com_method(dev.value, 2, ctypes.c_ulong)(dev)
                            except Exception:
                                pass
                finally:
                    try:
                        _com_method(col.value, 2, ctypes.c_ulong)(col)
                    except Exception:
                        pass
        finally:
            try:
                _com_method(en.value, 2, ctypes.c_ulong)(en)
            except Exception:
                pass
        return tuple(sorted(result))
    except Exception as exc:
        log.debug("Core Audio 活动端点枚举失败: %s", exc)
        return None


_ACTIVE_SNAPSHOT_LOCK = threading.Lock()
_ACTIVE_SNAPSHOT = (0.0, None)
_ACTIVE_SNAPSHOT_TTL = 0.5


def active_endpoint_snapshot(force=False):
    """当前活动端点快照（带短缓存）；非 Windows 或 COM 失败返回 None。"""
    global _ACTIVE_SNAPSHOT
    if os.name != "nt":
        return None
    now = time.monotonic()
    if not force:
        with _ACTIVE_SNAPSHOT_LOCK:
            ts, cached = _ACTIVE_SNAPSHOT
            if cached is not None and now - ts < _ACTIVE_SNAPSHOT_TTL:
                return cached
    snap = _enumerate_active_endpoints()
    if snap is not None:
        with _ACTIVE_SNAPSHOT_LOCK:
            _ACTIVE_SNAPSHOT = (time.monotonic(), snap)
        return snap
    return None


def _active_endpoint_names(dataflow):
    snap = active_endpoint_snapshot()
    if snap is None:
        return None
    return {name for flow, name, _ in snap if flow == dataflow}


def _name_in_active(name, active):
    if active is None:
        return True
    n = str(name or "").strip()
    if n in active:
        return True
    low = n.lower()
    return any(str(a).strip().lower() == low for a in active)


def _default_endpoint_name(dataflow):
    return _default_endpoint(dataflow)[0]


def default_render_name():
    """当前 Windows 默认输出设备名（实时，如 '扬声器 (NICEHCK HiFi Audio)'）"""
    return _default_endpoint_name(0)


def default_capture_name():
    """当前 Windows 默认输入设备名（实时）"""
    return _default_endpoint_name(1)


def default_render_id():
    """当前 Windows 默认输出端点 ID（实时）"""
    return _default_endpoint(0)[1]


def list_outputs():
    """可播放的输出设备（WASAPI 非环回，≥2 声道）"""
    out = []
    pa = _new_pa()
    try:
        for d in _wasapi_devices(pa):
            try:
                if d.get("isLoopbackDevice") or (d.get("maxOutputChannels") or 0) < 2:
                    continue
                out.append({"id": f"out-{int(d['index'])}", "index": int(d["index"]),
                            "name": str(d["name"]), "loopback": False})
            except Exception:
                continue
    finally:
        _close_pa(pa)
    active = _active_endpoint_names(0)
    if active is None:
        return out
    return [o for o in out if _name_in_active(o.get("name"), active)]


def list_inputs():
    """输入设备：普通麦克风 + WASAPI 环回（电脑声音）"""
    out = []
    pa = _new_pa()
    try:
        for d in _wasapi_devices(pa):
            try:
                mc = int(d.get("maxInputChannels") or 0)
                if d.get("isLoopbackDevice") and mc >= 2:
                    out.append({"id": f"in-{int(d['index'])}", "index": int(d["index"]),
                                "name": _strip_loopback(d.get("name")), "loopback": True})
                elif mc >= 1 and not d.get("isLoopbackDevice"):
                    out.append({"id": f"in-{int(d['index'])}", "index": int(d["index"]),
                                "name": str(d["name"]), "loopback": False})
            except Exception:
                continue
    finally:
        _close_pa(pa)
    snap = active_endpoint_snapshot()
    if snap is None:
        return out
    active_cap = {name for flow, name, _ in snap if flow == 1}
    active_render = {name for flow, name, _ in snap if flow == 0}
    return [i for i in out
            if _name_in_active(i.get("name"),
                               active_render if i.get("loopback") else active_cap)]


def _is_virtual(name):
    n = str(name or "").lower()
    return ("steam streaming" in n) or ("wo mic" in n)


def output_ids():
    """当前所有播放设备 id（用于校验保存的播放目标是否还有效）"""
    try:
        return {o["id"] for o in list_outputs()}
    except Exception:
        return set()


def loopback_ids():
    """当前所有环回设备 id（用于校验保存的环回目标是否还有效）"""
    try:
        return {i["id"] for i in list_inputs() if i.get("loopback")}
    except Exception:
        return set()


def default_output_id():
    """默认播放设备：优先用 Core Audio 实时默认输出名匹配；失败再退回 PortAudio 默认环回名"""
    try:
        outs = [o for o in list_outputs() if not _is_virtual(o["name"])]
        base = default_render_name()
        hit = _match_name(outs, base)
        if hit:
            return hit
        # 回退：旧逻辑（PortAudio 默认环回名；可能被进程启动时的默认设备缓存影响）
        pa = _new_pa()
        try:
            try:
                base2 = _strip_loopback(pa.get_default_wasapi_loopback().get("name"))
            except Exception:
                base2 = None
        finally:
            _close_pa(pa)
        hit = _match_name(outs, base2)
        if hit:
            return hit
        return outs[0]["id"] if outs else None
    except Exception:
        return None


def default_loopback_id():
    """默认环回设备：优先按 Core Audio 当前默认输出名匹配环回设备；失败再退回 PortAudio"""
    try:
        loops = [i for i in list_inputs() if i.get("loopback")]
        base = default_render_name()
        hit = _match_name(loops, base)
        if hit:
            return hit
        pa = _new_pa()
        try:
            d = pa.get_default_wasapi_loopback()
            return f"in-{int(d['index'])}"
        finally:
            _close_pa(pa)
    except Exception:
        return None


def _match_name(devices, name):
    """在设备列表里按名称匹配（先精确，后包含；避免前后缀差异）"""
    if not name:
        return None
    low = str(name).lower()
    for d in devices:
        if (d.get("name") or "") == name:
            return d["id"]
    for d in devices:
        dn = (d.get("name") or "").lower()
        if dn and (dn in low or low in dn):
            return d["id"]
    return None


def guess_mic_target(outputs):
    """优先虚拟声卡 (VB-CABLE)，否则默认输出设备"""
    for o in outputs or list_outputs():
        n = (o.get("name") or "").lower()
        if "cable" in n or "vb-audio" in n:
            return o["id"]
    return default_output_id()


def _is_cable(name):
    n = str(name or "").lower()
    return ("cable" in n) or ("vb-audio" in n)


def ensure_output_unmuted(name):
    """CABLE Input 是“发给语音软件的播放设备”；它被静音时录音软件读到全静音。

    只处理名称完全匹配的 CABLE 输出端点。返回本次是否真的取消了静音。
    """
    if not _is_cable(name):
        return False
    target = str(name or "").strip()
    if not target:
        return False
    try:
        from pycaw.pycaw import AudioUtilities
    except Exception as e:
        log.debug("pycaw 不可用，跳过 CABLE 静音检查: %s", e)
        return False
    try:
        for dev in AudioUtilities.GetAllDevices():
            try:
                dev_name = str(getattr(dev, "FriendlyName", "") or "").strip()
            except Exception:
                continue
            if dev_name != target:
                continue
            # pycaw 的 EndpointVolume 会用 QueryInterface 取得接口并正确持有引用。
            # 不要用 ctypes.cast 复用 Activate 返回的 IUnknown 指针：二者会重复
            # Release，在垃圾回收时可能触发 comtypes 的访问冲突（0xC0000005）。
            volume = dev.EndpointVolume
            if volume.GetMute():
                volume.SetMute(False, None)
                log.warning("CABLE 播放端点被静音，已自动取消静音: %s", target)
                return True
            return False
    except Exception as e:
        log.debug("检查 CABLE 静音状态失败 %s: %s", target, e)
    return False


def _is_hdmi_audio(name):
    n = str(name or "").lower()
    # 注意：几乎每块集成声卡都叫 "High Definition Audio"，不能整串匹配；
    # 只把真正走显卡/显示器的端点当作显示器音频。
    return any(k in n for k in ("hdmi", "display audio", "amd high definition",
                                "nvidia high definition", "ati high definition"))


def monitor_output_id(outputs=None):
    """本机试听的默认输出：首选真实扬声器/耳机，避开虚拟声卡、CABLE（防回声）与 HDMI 显示器音频"""
    outs = outputs or list_outputs()
    cands = [o for o in outs if not _is_virtual(o.get("name")) and not _is_cable(o.get("name"))]
    try:
        d = default_output_id()
    except Exception:
        d = None
    # 默认输出若也是真实非 HDMI 设备，优先用它；默认是 HDMI 时优先另外的
    # 扬声器/耳机，避免显示器休眠导致试听无声或端点消失。
    if d:
        for o in cands:
            if o["id"] == d and not _is_hdmi_audio(o.get("name")):
                return d
    for o in cands:
        if not _is_hdmi_audio(o.get("name")):
            return o["id"]
    if d and any(o["id"] == d for o in cands):
        return d
    if cands:
        return cands[0]["id"]
    return None


def is_display_audio(name):
    """是否为显示器/HDMI 音频（这类输出未必带扬声器，自动试听选中时给出提示）。"""
    return _is_hdmi_audio(name)


def _index_of(device_id):
    try:
        return int(str(device_id).split("-")[-1])
    except Exception:
        return None


# ---------- PCM 广播 ----------

class FrameBroadcaster:
    """把 PCM 帧发给多个订阅者（asyncio.Queue 或 queue.Queue），丢最旧帧"""

    def __init__(self):
        self._subs = []
        self._lock = threading.Lock()
        self.latest = None
        self.version = 0
        # 最近的 PCM 帧历史（(序号, 帧)），供旧浏览器 HTTP 拉流补发请求间隙的帧
        self._history = deque(maxlen=300)

    def subscribe(self, loop=None, maxsize=6):
        if loop is not None:
            q = asyncio.Queue(maxsize=maxsize)
        else:
            q = queue_mod.Queue(maxsize=maxsize)
        with self._lock:
            self._subs.append((q, loop))
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs = [s for s in self._subs if s[0] is not q]

    def publish(self, frame):
        self.latest = frame
        self.version += 1
        with self._lock:
            self._history.append((self.version, frame))
            subs = list(self._subs)
        for q, loop in subs:
            try:
                if loop is not None:
                    loop.call_soon_threadsafe(self._offer, q, frame)
                else:
                    self._offer(q, frame)
            except Exception:
                pass

    def history_snapshot(self):
        with self._lock:
            return list(self._history)

    def _offer(self, q, frame):
        try:
            if q.full():
                try:
                    q.get_nowait()
                except Exception:
                    pass
            q.put_nowait(frame)
        except Exception:
            pass


# ---------- 环回采集 ----------

class LoopbackCapture(threading.Thread):
    """电脑输出 -> broadcaster。target 为设备 id 或返回设备 id 的可调用对象。"""

    def __init__(self, broadcaster, target=None):
        super().__init__(daemon=True, name="loopback")
        self.broadcaster = broadcaster
        self._target = target
        self._pa = None
        self._stream = None
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self._restart_req = False
        self.last_error = None
        self.running_device = None
        self.level = 0.0

    def _resolve_target(self):
        t = self._target
        try:
            if callable(t):
                t = t()
        except Exception:
            t = None
        if not t:
            t = default_loopback_id()
        return t

    def _open(self):
        self._close()
        t = self._resolve_target()
        # 设备重排/热插拔后旧 id 可能指向别的设备（如麦克风），直接开会报
        # "Invalid number of channels" 并每 2 秒刷屏 → 校验失效后回退默认环回
        try:
            loops = loopback_ids()
        except Exception:
            loops = set()
        if loops and t not in loops:
            fb = default_loopback_id()
            if fb in loops:
                log.info("环回设备 %s 已不可用，回退默认环回 %s", t, fb)
                t = fb
                if not callable(self._target):
                    self._target = t
        idx = _index_of(t)
        if idx is None:
            return
        if self._pa is None:
            self._pa = _new_pa()
        self._stream = self._pa.open(format=pyaudio.paFloat32, channels=2,
                                     rate=SR, frames_per_buffer=CHUNK,
                                     input=True, input_device_index=idx,
                                     stream_callback=self._cb)
        self.running_device = t

    def _cb(self, in_data, frame_count, time_info, status):
        if in_data:
            try:
                x = array.array("f")
                x.frombytes(in_data[: frame_count * 2 * 4])
                if len(x) >= frame_count * 2:
                    try:
                        # 用 C 层 max/min 求峰值，避免为音质无关联引入 numpy。
                        pk = max(max(x), -min(x))
                    except Exception:
                        pk = 0.0
                    # 峰值电平（UI 用）：快速上升、缓慢衰减，避免 2 秒轮询时正好读到 0
                    self.level = max(pk, self.level * 0.995)
                    self.broadcaster.publish(x)
            except Exception:
                pass
        return (None, pyaudio.paContinue)

    def restart(self, target=None):
        if target is not None:
            self._target = target
        # 只置重启标记，让 run 循环自己关流重开（直接 _close 的话循环不会重开）
        self._restart_req = True
        self._wake.set()

    def run(self):
        # WASAPI loopback 会在 pa.start_stream() 里使用当前线程的 COM 套间；
        # 在线程里打开 loopback 前必须 CoInitialize，否则 PortAudio 报 -9999。
        com_ready = False
        if os.name == "nt":
            try:
                com_ready = ctypes.windll.ole32.CoInitialize(None) in (0, 1)
            except Exception:
                pass
        try:
            while not self._stop_event.is_set():
                self._restart_req = False
                try:
                    self._open()
                    self.last_error = None
                    while not self._stop_event.is_set():
                        if self._restart_req:
                            break
                        self._wake.wait(0.5)
                        self._wake.clear()
                        if self._restart_req:
                            break
                        # 自动模式（target 为可调用对象）：跟随系统默认输出设备的变化
                        if callable(self._target):
                            try:
                                t = self._resolve_target()
                            except Exception:
                                t = None
                            if t and t != self.running_device:
                                log.info("系统默认输出变化，环回采集跟随切换 %s → %s",
                                         self.running_device, t)
                                break
                except Exception as e:
                    self.last_error = str(e)
                    log.warning("环回采集异常: %s", e)
                finally:
                    self._close()
                # 出错时慢点重试（避免刷屏）；正常换设备/跟随切换时快速重开
                if not self._stop_event.is_set():
                    self._wake.wait(2.0 if self.last_error else 0.5)
                    self._wake.clear()
        finally:
            if com_ready:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass

    def _close(self):
        try:
            if self._stream is not None:
                self._stream.stop_stream()
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        self.running_device = None

    def stop(self):
        self._stop_event.set()
        self._wake.set()
        try:
            if self.is_alive() and threading.current_thread() is not self:
                self.join(timeout=3.0)
        except Exception:
            pass


# ---------- 播放 ----------

class AudioPlayer(threading.Thread):
    """PCM 队列 -> 指定输出设备（回调模式，字节缓冲丢旧控延迟）"""

    def __init__(self, target=None, label="play", fallback=None, buffer_ms=120,
                 guess_fallback=True, reprime_on_underrun=True):
        super().__init__(daemon=True, name=f"player-{label}")
        self.label = label
        self.target = target
        self.fallback = fallback
        self.guess_fallback = bool(guess_fallback)
        # 主播放链路保持严格预缓冲；本机试听为“听内容”，欠载时直接补静音继续放，
        # 不要每次欠载都清空预缓冲、再等一个整缓冲的静音，否则听起来会一阵阵断。
        self.reprime_on_underrun = bool(reprime_on_underrun)
        self._pa = None
        self._stream = None
        self._lock = threading.Lock()
        self._buf = b""
        self.buffer_ms = 120
        self._maxlen = 6 * CHUNK * 2 * 4
        # 抖动缓冲：先攒够 buffer_ms 再开始出声/送流，避免生产与消费同速时
        # 缓冲常年贴近 0、任何调度抖动都直接欠载成爆音/断续。
        self._primed = False
        self.underruns = 0
        self.set_buffer_ms(buffer_ms)
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self.last_error = None
        self.running_target = None

    def set_buffer_ms(self, ms):
        """设置播放缓冲目标（20–300ms，按 20ms 帧向上取整）"""
        try:
            ms = int(round(float(ms)))
        except Exception:
            ms = 120
        ms = max(20, min(300, ms))
        maxlen = max(1, int(round(ms / 20.0))) * CHUNK * 2 * 4
        with self._lock:
            old_maxlen = self._maxlen
            self.buffer_ms = ms
            self._maxlen = maxlen
            if len(self._buf) > maxlen:
                self._buf = self._buf[-maxlen:]
            if maxlen > old_maxlen and self._primed:
                self._primed = False

    def put(self, frame):
        """frame: float32 (samples, 2)"""
        dtype = getattr(frame, "dtype", None)
        if dtype is not None and str(dtype) != "float32":
            frame = frame.astype("float32")
        if hasattr(frame, "tobytes"):
            data = frame.tobytes()
        else:
            data = array.array("f", frame).tobytes()
        with self._lock:
            self._buf += data
            maxlen = self._maxlen
            if len(self._buf) > maxlen:
                self._buf = self._buf[-maxlen:]

    def set_target(self, target_id):
        self.target = target_id
        self._wake.set()

    def _open(self):
        self._close()
        t = self.target
        if not t and callable(self.fallback):
            try:
                t = self.fallback()
            except Exception:
                t = None
        try:
            out_list = list_outputs()
        except Exception:
            out_list = []
        outs = {o["id"] for o in out_list}
        if outs and t not in outs:
            fb = None
            if callable(self.fallback):
                try:
                    fb = self.fallback()
                except Exception:
                    fb = None
            if not fb or fb not in outs:
                fb = guess_mic_target(out_list) if self.guess_fallback else None
            if fb and fb in outs:
                log.info("播放设备 %s 已不可用，回退 %s", t, fb)
                t = fb
                self.target = t
            else:
                self.target = None
                raise RuntimeError("没有可用的播放设备")
        if not outs:
            self.target = None
            raise RuntimeError("没有可用的播放设备")
        idx = _index_of(t)
        if idx is None:
            raise RuntimeError("没有可用的播放设备")
        out_name = next((o.get("name") or "" for o in out_list if o["id"] == t), "")
        if out_name and _is_cable(out_name):
            ensure_output_unmuted(out_name)
        self._pa = _new_pa()
        self._stream = self._pa.open(format=pyaudio.paFloat32, channels=2,
                                     rate=SR, frames_per_buffer=CHUNK,
                                     output=True, output_device_index=idx,
                                     stream_callback=self._cb)
        self.running_target = t

    def _cb(self, in_data, frame_count, time_info, status):
        need = frame_count * 2 * 4
        with self._lock:
            if not self._primed:
                if len(self._buf) >= self._maxlen:
                    self._primed = True
                else:
                    return (b"\x00" * need, pyaudio.paContinue)
            if len(self._buf) >= need:
                data = self._buf[:need]
                self._buf = self._buf[need:]
            else:
                data = self._buf + b"\x00" * (need - len(self._buf))
                self._buf = b""
                self.underruns += 1
                if self.reprime_on_underrun:
                    self._primed = False
            return (data, pyaudio.paContinue)

    def run(self):
        # 与 loopback 一样：共享 PyAudio 在别的线程创建时，本线程打开
        # WASAPI 播放流前需要先初始化 COM，否则 PortAudio 会报 -9999。
        com_ready = False
        if os.name == "nt":
            try:
                com_ready = ctypes.windll.ole32.CoInitialize(None) in (0, 1)
            except Exception:
                pass
        last_attempt = 0.0
        last_failed = None
        try:
            while not self._stop_event.is_set():
                desired = self.target
                if self._stream is not None and not self._stream.is_active():
                    self._close()
                if desired and (self._stream is None or self.running_target != desired):
                    now = time.monotonic()
                    if now - last_attempt >= 1.0:
                        last_attempt = now
                        try:
                            self._open()
                            self.last_error = None
                            last_failed = None
                            log.info("播放设备已切换: %s", self.running_target)
                        except Exception as e:
                            self.last_error = str(e)
                            key = (desired, self.last_error)
                            if key != last_failed:
                                log.warning("播放设备打开失败 %s: %s", desired, e)
                                last_failed = key
                            # 设备目标仍在设备表里但打开失败（驱动休眠/端点卡死）：
                            # 优先切到 fallback（本机试听→另一块真实扬声器），避免永远重试死设备。
                            try:
                                fb = self.fallback() if callable(self.fallback) else None
                                if (not fb or fb == self.target) and self.guess_fallback:
                                    fb = guess_mic_target(list_outputs())
                                if fb and fb != self.target:
                                    log.warning("播放设备 %s 打开失败，改用 %s", self.target, fb)
                                    self.target = fb
                            except Exception:
                                pass
                elif not desired and self._stream is not None:
                    self._close()
                self._wake.wait(0.25)
                self._wake.clear()
        finally:
            self._close()
            if com_ready:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass

    def _close(self):
        try:
            if self._stream is not None:
                self._stream.stop_stream()
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        _close_pa(self._pa)
        self._pa = None
        self.running_target = None

    def stop(self, wait=True):
        self._stop_event.set()
        self._wake.set()
        if not wait:
            if self.is_alive():
                with _RETIRING_LOCK:
                    _RETIRING_PLAYERS.append(self)
            return
        try:
            if self.is_alive() and threading.current_thread() is not self:
                self.join(timeout=3.0)
        except Exception:
            pass
