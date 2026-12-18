"""配置持久化（config.json；源码运行在项目根，冻结后位于 %LOCALAPPDATA%\\DeepLink）"""
import copy
import json
import random
import threading
from pathlib import Path

from server.paths import CONFIG_FILE

DEFAULTS = {
    "host": "0.0.0.0",
    "port": 8555,
    "device_name": "DeepLink PC",
    "pairing_enabled": True,
    "pair_code": None,          # 首次启动随机生成 4 位
    "public_ip": "auto",         # 对外展示/二维码使用的局域网 IP；auto=全部可用地址
    "randomize_on_start": False, # 启动时随机对外 IP、端口、配对码（默认关）
    "autostart": False,          # 登录 Windows 后自动启动
    "minimize_to_tray": True,    # 关闭主窗口时最小化到托盘
    "disconnect_alert": True,    # 设备连接异常断开时闪烁任务栏并播放系统提示音
    "language": "auto",          # auto / zh-CN / en-US ...
    "mic_target": None,         # 虚拟麦克风目标（输出设备 id，如 CABLE Input）
    "loopback": None,           # 环回采集设备 id 或 "auto"（自动跟随系统默认输出）
    "loopback_explicit": False,  # True=用户手选过环回设备；False=自动跟随默认输出
    "mix_enabled": False,       # 电脑声音 -> 虚拟麦克风（Soundpad 式混音）
    "monitor_enabled": False,   # 本机试听（把手机麦克风在本机输出设备播放，测输入是否有效）
    "monitor_target": "auto",   # 试听输出设备（auto=首选真实扬声器/耳机，或输出设备 id）
    "monitor_color": "#00e5ff", # 监控面板（息屏/桌面时钟）文字颜色
    "monitor_font_size": 36,     # 监控面板字号（px，12-96）
    "monitor_fields": "cpu,gpu,ram,net,fans,clocks,fps",  # 监控面板显示的数据项（逗号分隔，按顺序）
    "monitor_layout": "grid",    # grid=网格 / list=单列
    "monitor_position": "center",  # top / center / bottom
    "monitor_align": "center",   # left / center / right
    "monitor_battery_source": "phone",  # 监控面板电量：phone=手机自身 / pc=电脑电池
    # FPS 显示风格与自定义词（随监控面板；设备个性化方案可单独覆盖）
    "fps_style": "auto",         # auto=自动 / cruise=巡航 / space=太空 / short=极简 / standby=待机 / custom=自定义
    "fps_custom_enabled": False,  # 自定义 FPS 文案总开关
    "fps_custom_no_game_enabled": False,   # 未检测到游戏时使用自定义文案
    "fps_custom_probing_enabled": False,   # 探测中（无游戏/切换）使用自定义文案
    "fps_custom_blocked_enabled": False,   # 被系统/权限拦截时使用自定义文案
    "fps_custom_no_game": "",    # 自定义词，原样保存不翻译（≤24 字）
    "fps_custom_probing": "",
    "fps_custom_blocked": "",
    "fps_custom_active": "",     # 有游戏但暂无 FPS 读数时使用
    "mic_aec": False,           # 手机麦克风回声消除(AEC)：默认关（部分安卓设备开 AEC 后麦克风有滋滋杂音）；需要时手动开
    "latency_ms": 60,
    "opus_kbps": 192,
    "speaker_latency_ms": 80,
    "speaker_kbps": 256,
    "cam_width": 1280,
    "cam_height": 720,
    "cam_fps": 30,
    "status_interval": 1,       # 电脑状态等信息的刷新间隔（秒，1-60）
    "float_x": None,
    "float_y": None,
    "device_mode": "multi",     # multi=一对多 / single=一对一（新设备顶掉旧设备）
    "temp_source": "auto",      # 主界面温度读数来源（auto=自动优选，或传感器 id）
    "fan_source": "auto",       # 风扇转速读数来源（auto=全部风扇，或传感器 id）
    # 每台设备的监控面板个性化方案（最多 5 台；由 server/device_profiles.py 读写，
    # 不进入 as_dict()，不会随全局设置广播/泄露给其他设备）
    "device_profiles": {},       # {clientId: {"clientId","name","os","updatedAt","settings":{snake 16 键}}}
    "device_profile_version": 1,  # 方案结构版本；旧配置（无此键）首次加载时迁移 fps 字段
}


def _migrate_legacy_config(path: Path):
    """安装器完成旧版数据复制后会留下一次性标记；在加载前清理其中的旧名称。"""
    marker = path.parent / "legacy-import.txt"
    if not marker.exists():
        return
    try:
        legacy_name = marker.read_text(encoding="utf-8-sig").strip()
        if legacy_name and path.exists():
            data = json.loads(path.read_text(encoding="utf-8-sig"))

            def rewrite(value):
                if isinstance(value, str):
                    return value.replace(legacy_name, "DeepLink")
                if isinstance(value, list):
                    return [rewrite(item) for item in value]
                if isinstance(value, dict):
                    return {key: rewrite(item) for key, item in value.items()}
                return value

            data = rewrite(data)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
    except Exception:
        pass
    finally:
        try:
            marker.unlink()
        except OSError:
            pass


class Settings:
    def __init__(self, path: Path = None):
        self.path = Path(path) if path is not None else CONFIG_FILE
        self._lock = threading.RLock()
        # 逐键复制默认值：避免多个 Settings 实例共享 DEFAULTS 里的可变对象
        # （如 device_profiles 的空 dict），也保证测试/多实例互不污染。
        self.data = {k: copy.deepcopy(v) for k, v in DEFAULTS.items()}
        self.load()

    def load(self):
        _migrate_legacy_config(self.path)
        migrated_profiles = False
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
                for k in DEFAULTS:
                    if k in raw:
                        self.data[k] = raw[k]
                if "mic_aec_ver" in raw:
                    self.data["mic_aec_ver"] = int(raw.get("mic_aec_ver") or 1)
                # v1.43 迁移：监控面板新增 fps 数据项。旧配置没有 device_profile_version，
                # 首次加载时给 monitor_fields 补上 fps（监控面板默认显示 FPS），只迁移一次。
                try:
                    profile_ver = int(raw.get("device_profile_version") or 0)
                except Exception:
                    profile_ver = 0
                if profile_ver < 1:
                    fields = self.data.get("monitor_fields")
                    if isinstance(fields, (list, tuple)):
                        items = [str(x).strip() for x in fields if str(x).strip()]
                    else:
                        items = [x.strip() for x in str(fields or "").split(",") if x.strip()]
                    if not any(x.lower() == "fps" for x in items):
                        items.append("fps")
                    self.data["monitor_fields"] = ",".join(items)
                    self.data["device_profile_version"] = 1
                    migrated_profiles = True
        except Exception:
            # 配置损坏/编码异常时保留一份副本，避免用户设置被静默覆盖
            try:
                if self.path.exists():
                    self.path.with_suffix(".json.bad").write_bytes(self.path.read_bytes())
            except Exception:
                pass
        if not self.data.get("pair_code"):
            self.data["pair_code"] = "".join(random.choices("0123456789", k=4))
            self.save()
        # v1.11 迁移：1.10 曾把 AEC 默认设为开，但部分安卓设备在 AEC（语音通话采集通道）
        # 下麦克风会出现滋滋杂音/电平拉满；改为默认关，老配置只迁移一次。
        if int(self.data.get("mic_aec_ver") or 1) < 2:
            self.data["mic_aec"] = False
            self.data["mic_aec_ver"] = 2
            self.save()
        if migrated_profiles:
            self.save()

    def save(self):
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self.path)
        except Exception:
            pass

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, save=True):
        with self._lock:
            self.data[key] = value
        if save:
            self.save()

    def update(self, mapping):
        with self._lock:
            for k, v in mapping.items():
                if k in DEFAULTS:
                    self.data[k] = v
        self.save()

    def as_dict(self):
        """暴露给前端的可调参数"""
        return {k: self.data.get(k) for k in
                ("latency_ms", "opus_kbps", "speaker_latency_ms", "speaker_kbps",
                 "cam_width", "cam_height", "cam_fps",
                 "port", "device_mode", "temp_source", "fan_source", "monitor_color",
                 "monitor_font_size", "monitor_fields", "monitor_layout",
                 "monitor_position", "monitor_align", "monitor_battery_source",
                 "fps_style", "fps_custom_enabled",
                 "fps_custom_no_game_enabled", "fps_custom_probing_enabled",
                 "fps_custom_blocked_enabled",
                 "fps_custom_no_game", "fps_custom_probing",
                 "fps_custom_blocked", "fps_custom_active",
                 "public_ip", "pair_code", "randomize_on_start",
                 "autostart", "minimize_to_tray", "disconnect_alert", "language",
                 "status_interval")}
