"""每台设备的监控面板个性化方案记忆（最多 5 台）。

背景
----
1.43 起，监控面板（熄屏/桌面时钟）的全部可调项可以按设备分别记忆：
不同设备（用稳定的 clientId 区分）保存各自的监控设置与字号；最多 5 台；
电脑端可以查看数量并删除；没有方案的设备继续使用全局设置。

存储
----
方案保存在 ``Settings`` 的持久化配置（config.json）里，不进入
``Settings.as_dict()``，也不会随全局设置广播给其他设备：

.. code-block:: json

    {
      "device_profiles": {
        "0b1c...clientId": {
          "clientId": "0b1c...clientId",
          "name": "Pixel 8",
          "os": "Android 14",
          "updatedAt": 1734500000.12,
          "settings": {
            "monitor_color": "#00e5ff",
            "monitor_font_size": 36,
            "monitor_fields": "cpu,gpu,ram,net,fans,clocks,fps",
            "monitor_layout": "grid",
            "monitor_position": "center",
            "monitor_align": "center",
            "monitor_battery_source": "phone",
            "fps_style": "auto",
            "fps_custom_enabled": false,
            "fps_custom_no_game_enabled": false,
            "fps_custom_probing_enabled": false,
            "fps_custom_blocked_enabled": false,
            "fps_custom_no_game": "",
            "fps_custom_probing": "",
            "fps_custom_blocked": "",
            "fps_custom_active": ""
          }
        }
      },
      "device_profile_version": 1
    }

- 存储里的 ``settings`` 统一用 snake_case（与 config.json 的全局设置一致）；
  对外 API / 前端载荷统一转成 camelCase（见 ``PROFILE_CAMEL``）。
- ``device_profiles`` 的键就是 clientId；方案数量由字典长度决定（上限 5，
  不含电脑端自己）。读取时若发现超过 5 条（手工改配置/旧数据），只保留
  ``updatedAt`` 最新的 5 条。
- 设备的 ``clientId`` 是前端生成并持久化（localStorage）的随机 ID，不是每次
  连接随机分配的 peer id；长度 6-64，只允许 ``[A-Za-z0-9_.-]`` 且以字母/数字
  开头。``name`` 最多 40 字，``os`` 最多 30 字。
- 单条方案只允许保存监控面板相关键（``PROFILE_KEYS``），不会覆盖端口、配对码、
  开机自启等全局设置；未知键丢弃，非法值回落默认值，数值 clamp。

公开接口（模块级函数都绑定到默认 store，测试/多实例请直接用 DeviceProfileStore）
------------------------------------------------------------------------------
- ``init(settings)``：把默认 store 绑到应用的 ``Settings`` 实例（``Server.__init__``
  里调用 ``device_profiles.init(self.settings)`` 即可）；返回 store。
- ``get(client_id, camel=True)`` -> 方案 dict 或 None（默认 camelCase，供 API）。
- ``save(client_id, name=None, os=None, settings=None)`` -> 结果 dict:
  ``{"ok", "code", "error", "status", "profile", "count", "max", "full"}``。
  - 成功：``ok=True, code="ok", status=200``；``profile`` 为 camelCase 方案。
  - 满员（新 client 且已有 5 台）：``ok=False, code="profile_limit", status=409``，
    ``error="已达 5 台上限，请在电脑端删除一个方案"``，不修改任何已存方案。
  - 已有 client 即使满员也可更新；重复保存不占新槽。
  - ``settings`` 为 None：新设备用全局监控/FPS 值作基础；已有设备保留原方案。
  - ``settings`` 为 dict：省略的键保留原值/基础值，显式 null 或非法值回落默认；
    同时接受 snake_case / camelCase，未知键丢弃。
- ``delete(client_id)`` -> bool（是否存在并删除）；非法 id/不存在返回 False。
- ``list_profiles(include_settings=False, camel=True)``（也可写 ``list(...)``，
  模块 ``__getattr__`` 兼容）-> 按最近使用（updatedAt 降序）排列的摘要列表。
- ``count()`` -> int；``remaining(client_id=None)``；``is_full(client_id=None)``；
  ``has(client_id)``；``touch(client_id)``（只更新 updatedAt，不新建）。
- ``effective_settings(client_id=None, base=None)`` -> camelCase 的完整生效设置：
  传入应用当前全局设置（camel/snake dict 或 Settings 实例），有方案时把该设备的
  16 个监控/FPS 键叠加到副本上；无方案原样返回（不改全局设置语义）。
- ``normalize_settings(raw, base=None)``、``profile_to_camel(profile)`` 纯函数。

并发
----
配置可能被 WS/HTTP 线程同时读写：store 内部用 ``RLock`` 串行化方案的所有
读-改-写；写回时先 ``settings.set(..., save=False)`` 再 ``settings.save()``。
``Settings`` 自身保存时使用自己的锁，二者配合不会丢失全局设置修改：方案只改
``device_profiles`` / ``device_profile_version`` 两个键，其余键保持原对象。
"""
from __future__ import annotations

import copy
import math
import re
import threading
import time

from .settings import Settings

# ---------------------------------------------------------------------------
# 常量（主代理/前端按此实现；改动需同步 app.py 与 web/**）
# ---------------------------------------------------------------------------

MAX_PROFILES = 5
MIN_CLIENT_ID_LEN = 6
MAX_CLIENT_ID_LEN = 64
CLIENT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{5,63}")
NAME_MAX = 40
OS_MAX = 30
CUSTOM_WORD_MAX = 24

# 错误消息（直接展示给用户；409 对应“满员”按方案 B 拒绝新方案）
FULL_ERROR = "已达 5 台上限，请在电脑端删除一个方案"
INVALID_CLIENT_ERROR = "clientId 不合法"
INVALID_SETTINGS_ERROR = "设置数据不合法"

# FPS 风格枚举（对应设备端 fps-collector 的状态机；不引入旧版候选名/别名）
FPS_STYLES = ("auto", "cruise", "space", "short", "standby", "custom")
ALLOWED_MONITOR_FIELDS = ("cpu", "gpu", "ram", "net", "fans", "clocks",
                          "battery", "uptime", "fps")
MONITOR_LAYOUTS = ("grid", "list")
MONITOR_POSITIONS = ("top", "center", "bottom")
MONITOR_ALIGNS = ("left", "center", "right")
BATTERY_SOURCES = ("phone", "pc")

MONITOR_KEYS = (
    "monitor_color",
    "monitor_font_size",
    "monitor_fields",
    "monitor_layout",
    "monitor_position",
    "monitor_align",
    "monitor_battery_source",
)
FPS_KEYS = (
    "fps_style",
    "fps_custom_enabled",
    "fps_custom_no_game_enabled",
    "fps_custom_probing_enabled",
    "fps_custom_blocked_enabled",
    "fps_custom_no_game",
    "fps_custom_probing",
    "fps_custom_blocked",
    "fps_custom_active",
)
# 方案里允许保存的全部键（共 16 个）；也是 Settings 全局设置里同名的可调键。
PROFILE_KEYS = MONITOR_KEYS + FPS_KEYS

# snake_case（存储/全局设置） -> camelCase（API/前端）
PROFILE_CAMEL = {
    "monitor_color": "monitorColor",
    "monitor_font_size": "monitorFontSize",
    "monitor_fields": "monitorFields",
    "monitor_layout": "monitorLayout",
    "monitor_position": "monitorPosition",
    "monitor_align": "monitorAlign",
    "monitor_battery_source": "monitorBatterySource",
    "fps_style": "fpsStyle",
    "fps_custom_enabled": "fpsCustomEnabled",
    "fps_custom_no_game_enabled": "fpsCustomNoGameEnabled",
    "fps_custom_probing_enabled": "fpsCustomProbingEnabled",
    "fps_custom_blocked_enabled": "fpsCustomBlockedEnabled",
    "fps_custom_no_game": "fpsCustomNoGame",
    "fps_custom_probing": "fpsCustomProbing",
    "fps_custom_blocked": "fpsCustomBlocked",
    "fps_custom_active": "fpsCustomActive",
}
CAMEL_TO_SNAKE = {camel: snake for snake, camel in PROFILE_CAMEL.items()}
CAMEL_KEYS = tuple(PROFILE_CAMEL[key] for key in PROFILE_KEYS)

# 方案默认值（新设备若未传某键，用全局设置里同名键（若存在）或这里的默认值）
PROFILE_DEFAULTS = {
    "monitor_color": "#00e5ff",
    "monitor_font_size": 36,
    "monitor_fields": "cpu,gpu,ram,net,fans,clocks,fps",
    "monitor_layout": "grid",
    "monitor_position": "center",
    "monitor_align": "center",
    "monitor_battery_source": "phone",
    "fps_style": "auto",
    "fps_custom_enabled": False,
    "fps_custom_no_game_enabled": False,
    "fps_custom_probing_enabled": False,
    "fps_custom_blocked_enabled": False,
    "fps_custom_no_game": "",
    "fps_custom_probing": "",
    "fps_custom_blocked": "",
    "fps_custom_active": "",
}

_STORE_KEY = "device_profiles"
_VERSION_KEY = "device_profile_version"
PROFILE_VERSION = 1
# 绝不能经 effective_settings 泄露到前端的存储键
_PRIVATE_KEYS = (_STORE_KEY, "deviceProfiles", _VERSION_KEY, "deviceProfileVersion")

_MISSING = object()
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_BOOL_KEYS = frozenset((
    "fps_custom_enabled",
    "fps_custom_no_game_enabled",
    "fps_custom_probing_enabled",
    "fps_custom_blocked_enabled",
))
_WORD_KEYS = frozenset((
    "fps_custom_no_game",
    "fps_custom_probing",
    "fps_custom_blocked",
    "fps_custom_active",
))


# ---------------------------------------------------------------------------
# 基础清洗函数
# ---------------------------------------------------------------------------

def is_valid_client_id(client_id):
    """clientId 白名单：6-64 位 [A-Za-z0-9_.-]，首字符为字母或数字。"""
    if not isinstance(client_id, str):
        return False
    return bool(CLIENT_ID_PATTERN.fullmatch(client_id))


def _clean_text(value, max_len, default="", collapse=True):
    """清洗展示文本：去控制字符、首尾空白、折叠连续空白（可选）、截断。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if not isinstance(value, str):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        else:
            return default
    chars = []
    for ch in value:
        code = ord(ch)
        if ch in "\r\n\t":
            chars.append(" ")
        elif code < 32 or code == 127:
            continue
        else:
            chars.append(ch)
    text = "".join(chars).strip()
    if collapse:
        text = re.sub(r"\s+", " ", text)
    return text[:max_len]


def _clean_color(value):
    if isinstance(value, str):
        v = value.strip()
        if _COLOR_RE.match(v):
            return v.lower()
    return PROFILE_DEFAULTS["monitor_color"]


def _clean_font_size(value):
    default = PROFILE_DEFAULTS["monitor_font_size"]
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number):
        return default
    try:
        size = int(round(number))
    except (OverflowError, ValueError):
        return default
    return max(12, min(96, size))


def _clean_fields(value):
    """清洗 monitor_fields，返回去重后的逗号分隔字符串（保留顺序）。"""
    default = PROFILE_DEFAULTS["monitor_fields"]
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, str):
        items = [part.strip().lower() for part in value.split(",")]
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = [str(item).strip().lower() for item in value]
    else:
        return default
    picked = []
    for item in items:
        if item in ALLOWED_MONITOR_FIELDS and item not in picked:
            picked.append(item)
    return ",".join(picked)


def ensure_fps_field(value):
    """在 monitor_fields 里保证含 fps（用于旧全局设置迁移/方案基础值）。"""
    fields = _clean_fields(value)
    items = [item for item in fields.split(",") if item]
    if "fps" not in items:
        items.append("fps")
    return ",".join(items)


def _clean_enum(value, allowed, default):
    if isinstance(value, str):
        v = value.strip().lower()
        if v in allowed:
            return v
    return default


def _clean_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("1", "true", "yes", "on"):
            return True
        if v in ("0", "false", "no", "off", ""):
            return False
    return default


def _clean_word(value, default=""):
    """FPS 自定义词：原样保存（不翻译、不改大小写），仅去控制字符/截断 24 字。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        value = str(value)
    elif not isinstance(value, str):
        return default
    chars = []
    for ch in value:
        code = ord(ch)
        if ch in "\r\n\t":
            chars.append(" ")
        elif code < 32 or code == 127:
            continue
        else:
            chars.append(ch)
    return "".join(chars).strip()[:CUSTOM_WORD_MAX]


def _clean_timestamp(value, fallback=0.0):
    if isinstance(value, bool) or value is None:
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if not math.isfinite(number) or number < 0:
        return fallback
    return number


def _sanitize_value(key, value):
    """按白名单键清洗单个值；非法值一律回落该键默认值。"""
    if key == "monitor_color":
        return _clean_color(value)
    if key == "monitor_font_size":
        return _clean_font_size(value)
    if key == "monitor_fields":
        return _clean_fields(value)
    if key == "monitor_layout":
        return _clean_enum(value, MONITOR_LAYOUTS, PROFILE_DEFAULTS[key])
    if key == "monitor_position":
        return _clean_enum(value, MONITOR_POSITIONS, PROFILE_DEFAULTS[key])
    if key == "monitor_align":
        return _clean_enum(value, MONITOR_ALIGNS, PROFILE_DEFAULTS[key])
    if key == "monitor_battery_source":
        return _clean_enum(value, BATTERY_SOURCES, PROFILE_DEFAULTS[key])
    if key == "fps_style":
        return _clean_enum(value, FPS_STYLES, PROFILE_DEFAULTS[key])
    if key in _BOOL_KEYS:
        return _clean_bool(value, PROFILE_DEFAULTS[key])
    if key in _WORD_KEYS:
        return _clean_word(value, PROFILE_DEFAULTS[key])
    return PROFILE_DEFAULTS.get(key)


# ---------------------------------------------------------------------------
# 方案规范化（纯函数）
# ---------------------------------------------------------------------------

def normalize_settings(raw=None, base=None):
    """把任意输入清洗成完整的 16 键 snake_case 方案设置。

    - ``base``：未在 ``raw`` 里出现的键沿用 base（也接受 camelCase）；base 的值
      会重新清洗，非法值回落默认。
    - ``raw``：只认白名单键（snake 优先于 camel），未知键丢弃；键存在但值为
      None/非法 → 回落默认；键不存在 → 用 base/默认。
    返回新 dict（不修改入参）。
    """
    result = {key: PROFILE_DEFAULTS[key] for key in PROFILE_KEYS}
    if isinstance(base, dict):
        for key in PROFILE_KEYS:
            if key in base:
                result[key] = _sanitize_value(key, base[key])
            elif PROFILE_CAMEL[key] in base:
                result[key] = _sanitize_value(key, base[PROFILE_CAMEL[key]])
    if isinstance(raw, dict):
        for key in PROFILE_KEYS:
            if key in raw:
                result[key] = _sanitize_value(key, raw[key])
            elif PROFILE_CAMEL[key] in raw:
                result[key] = _sanitize_value(key, raw[PROFILE_CAMEL[key]])
    return {key: result[key] for key in PROFILE_KEYS}


def profile_to_camel(profile):
    """把存储形（snake settings）方案转成 API 形（camel settings）；None 透传。"""
    if not isinstance(profile, dict):
        return None
    settings = profile.get("settings")
    if not isinstance(settings, dict):
        settings = {}
    return {
        "clientId": str(profile.get("clientId") or ""),
        "name": str(profile.get("name") or ""),
        "os": str(profile.get("os") or ""),
        "updatedAt": _clean_timestamp(profile.get("updatedAt",
                                                  profile.get("updated_at")), 0.0),
        "settings": {PROFILE_CAMEL[key]: settings.get(key, PROFILE_DEFAULTS[key])
                     for key in PROFILE_KEYS},
    }


def _snake_to_camel(name):
    if not isinstance(name, str) or "_" not in name:
        return name
    parts = name.split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _normalize_stored_profile(client_id, item):
    """把 config 里的一条方案清洗成存储形；损坏字段回落默认。"""
    name = _clean_text(item.get("name"), NAME_MAX, "设备")
    if not name:
        name = "设备"
    os_name = _clean_text(item.get("os"), OS_MAX, "")
    updated_at = _clean_timestamp(
        item.get("updatedAt", item.get("updated_at")), 0.0)
    raw_settings = item.get("settings")
    if not isinstance(raw_settings, dict):
        # 容错：极端损坏/扁平写入时也尝试从顶层收集白名单键
        raw_settings = {key: item[key] for key in PROFILE_KEYS if key in item}
    return {
        "clientId": client_id,
        "name": name,
        "os": os_name,
        "updatedAt": updated_at,
        "settings": normalize_settings(raw_settings),
    }


def _normalize_store(raw, max_profiles=MAX_PROFILES):
    """清洗整个 device_profiles 映射：丢坏条目、只留最近使用的 max_profiles 条。"""
    if not isinstance(raw, dict):
        return {}
    profiles = {}
    for client_id, item in raw.items():
        if not is_valid_client_id(client_id) or not isinstance(item, dict):
            continue
        try:
            profiles[client_id] = _normalize_stored_profile(client_id, item)
        except Exception:
            continue
    if len(profiles) > max_profiles:
        ordered = sorted(profiles.items(),
                         key=lambda pair: (-pair[1]["updatedAt"], pair[0]))
        profiles = dict(ordered[:max_profiles])
    return profiles


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class DeviceProfileStore:
    """设备监控方案存储；线程安全；持久化到给定的 Settings 实例。"""

    def __init__(self, settings, max_profiles=MAX_PROFILES):
        self.settings = settings
        try:
            limit = int(max_profiles)
        except (TypeError, ValueError):
            limit = MAX_PROFILES
        self.max_profiles = max(1, limit)
        self._lock = threading.RLock()
        self._last_ts = 0.0

    # ---- 内部工具 ---------------------------------------------------------

    def _load_locked(self):
        raw = self.settings.get(_STORE_KEY, None)
        profiles = _normalize_store(raw, self.max_profiles)
        latest = max((item["updatedAt"] for item in profiles.values()), default=0.0)
        if latest > self._last_ts:
            self._last_ts = latest
        return profiles

    def _now_locked(self):
        """单调递增时间戳：同一进程/同一 store 内最近使用排序稳定。"""
        now = time.time()
        if now <= self._last_ts:
            now = self._last_ts + 0.000001
        self._last_ts = now
        return now

    def _persist_locked(self, profiles):
        self.settings.set(_STORE_KEY, profiles, save=False)
        self.settings.set(_VERSION_KEY, PROFILE_VERSION, save=False)
        self.settings.save()

    def _global_base_locked(self):
        """新方案的默认基础：全局设置里的 16 个监控/FPS 键（缺省用默认值）。"""
        raw = {}
        for key in PROFILE_KEYS:
            value = self.settings.get(key, _MISSING)
            if value is not _MISSING:
                raw[key] = value
        base = normalize_settings(raw)
        # 旧全局配置的 monitor_fields 可能还没有 fps；新方案默认显示 FPS。
        base["monitor_fields"] = ensure_fps_field(base.get("monitor_fields"))
        return base

    def _error_result(self, code, message, status):
        count = self.count()
        return {
            "ok": False,
            "code": code,
            "error": message,
            "status": status,
            "profile": None,
            "count": count,
            "max": self.max_profiles,
            "full": count >= self.max_profiles,
        }

    def _base_camel_locked(self, base):
        """把 base（None/dict/Settings）转成 camelCase 副本，并剔除存储私有键。"""
        if base is None:
            raw = None
            as_dict = getattr(self.settings, "as_dict", None)
            if callable(as_dict):
                try:
                    raw = as_dict()
                except Exception:
                    raw = None
            base_map = {}
            if isinstance(raw, dict):
                for key, value in raw.items():
                    base_map[_snake_to_camel(key)] = copy.deepcopy(value)
        elif isinstance(base, dict):
            base_map = {}
            for key, value in base.items():
                camel = PROFILE_CAMEL.get(key, _snake_to_camel(key))
                base_map[camel] = copy.deepcopy(value)
        else:
            base_map = {}
            as_dict = getattr(base, "as_dict", None)
            if callable(as_dict):
                try:
                    raw = as_dict()
                except Exception:
                    raw = None
                if isinstance(raw, dict):
                    for key, value in raw.items():
                        base_map[_snake_to_camel(key)] = copy.deepcopy(value)
        for key in _PRIVATE_KEYS:
            base_map.pop(key, None)
        return base_map

    # ---- 查询 -------------------------------------------------------------

    def get(self, client_id, camel=True):
        """读取单个方案；不存在/非法 id 返回 None。默认返回 API 形（camel）。"""
        if not is_valid_client_id(client_id):
            return None
        with self._lock:
            profiles = self._load_locked()
            profile = profiles.get(client_id)
            snapshot = copy.deepcopy(profile) if profile is not None else None
        if snapshot is None:
            return None
        return profile_to_camel(snapshot) if camel else snapshot

    def has(self, client_id):
        if not is_valid_client_id(client_id):
            return False
        with self._lock:
            return client_id in self._load_locked()

    def count(self):
        with self._lock:
            return len(self._load_locked())

    def remaining(self, client_id=None):
        """还可以新增几台（已有方案占用槽位；已存在的 client 更新不占新槽）。"""
        with self._lock:
            return max(0, self.max_profiles - len(self._load_locked()))

    def is_full(self, client_id=None):
        """是否已满 5 台；传入已存在的 client 时返回 False（它仍可更新）。"""
        with self._lock:
            profiles = self._load_locked()
            if (isinstance(client_id, str) and is_valid_client_id(client_id)
                    and client_id in profiles):
                return False
            return len(profiles) >= self.max_profiles

    def list_profiles(self, include_settings=False, camel=True):
        """按最近使用（updatedAt 降序）返回摘要/完整方案列表（camel 默认）。"""
        with self._lock:
            profiles = self._load_locked()
        ordered = sorted(profiles.values(),
                         key=lambda item: (-item["updatedAt"], item["clientId"]))
        result = []
        for profile in ordered:
            if include_settings:
                result.append(profile_to_camel(profile) if camel
                              else copy.deepcopy(profile))
            else:
                result.append({
                    "clientId": profile["clientId"],
                    "name": profile["name"],
                    "os": profile["os"],
                    "updatedAt": profile["updatedAt"],
                })
        return result

    # ---- 写入 -------------------------------------------------------------

    def save(self, client_id, name=None, os=None, settings=None):
        """新增/更新一台设备的方案；返回结果 dict（见模块文档）。"""
        if not is_valid_client_id(client_id):
            return self._error_result("invalid_client", INVALID_CLIENT_ERROR, 400)
        if settings is not None and not isinstance(settings, dict):
            return self._error_result("invalid_settings", INVALID_SETTINGS_ERROR, 400)

        with self._lock:
            profiles = self._load_locked()
            existing = profiles.get(client_id)
            if existing is None and len(profiles) >= self.max_profiles:
                return {
                    "ok": False,
                    "code": "profile_limit",
                    "error": FULL_ERROR,
                    "status": 409,
                    "profile": None,
                    "count": len(profiles),
                    "max": self.max_profiles,
                    "full": True,
                }

            cleaned_name = _clean_text(name, NAME_MAX, "") if name is not None else ""
            cleaned_os = _clean_text(os, OS_MAX, "") if os is not None else ""
            if existing is not None:
                base_settings = existing["settings"]
                final_name = cleaned_name or existing["name"] or "设备"
                final_os = cleaned_os or existing["os"]
                if settings is None:
                    final_settings = dict(existing["settings"])
                else:
                    final_settings = normalize_settings(settings, base=base_settings)
            else:
                base_settings = self._global_base_locked()
                final_name = cleaned_name or "设备"
                final_os = cleaned_os
                if settings is None:
                    final_settings = dict(base_settings)
                else:
                    final_settings = normalize_settings(settings, base=base_settings)

            profile = {
                "clientId": client_id,
                "name": final_name,
                "os": final_os,
                "updatedAt": self._now_locked(),
                "settings": final_settings,
            }
            profiles[client_id] = profile
            if len(profiles) > self.max_profiles:
                ordered = sorted(profiles.items(),
                                 key=lambda pair: (-pair[1]["updatedAt"], pair[0]))
                profiles = dict(ordered[:self.max_profiles])
            self._persist_locked(profiles)
            count = len(profiles)
            result_profile = profile_to_camel(profile)

        return {
            "ok": True,
            "code": "ok",
            "error": "",
            "status": 200,
            "profile": result_profile,
            "count": count,
            "max": self.max_profiles,
            "full": count >= self.max_profiles,
        }

    def touch(self, client_id):
        """只刷新该方案的最近使用时间；不存在/非法 id 返回 False（不新建）。"""
        if not is_valid_client_id(client_id):
            return False
        with self._lock:
            profiles = self._load_locked()
            profile = profiles.get(client_id)
            if profile is None:
                return False
            profile["updatedAt"] = self._now_locked()
            self._persist_locked(profiles)
            return True

    def delete(self, client_id):
        """删除一个方案；返回是否确实删除了已存在的方案。"""
        if not is_valid_client_id(client_id):
            return False
        with self._lock:
            profiles = self._load_locked()
            if client_id not in profiles:
                return False
            del profiles[client_id]
            self._persist_locked(profiles)
            return True

    # ---- 生效设置 ---------------------------------------------------------

    def effective_settings(self, client_id=None, base=None):
        """返回某设备最终生效的监控/FPS 设置（camelCase），不修改 base。

        - 有方案：以 base 的完整副本为基础，叠加该方案 16 个键（camel）。
        - 无方案/非法 clientId：返回 base 的完整副本（不改全局语义）。
        - base 可为 None、camel/snake dict 或 Settings 实例；None 时用
          ``settings.as_dict()`` 转 camel（仅 as_dict 白名单键；welcome 建议
          显式传 ``_settings_camel(self.settings)`` 以保留全部全局字段）。
        - base 里的存储私有键（device_profiles/device_profile_version）始终剔除。
        """
        with self._lock:
            profile = None
            if client_id is not None and is_valid_client_id(client_id):
                profiles = self._load_locked()
                profile = profiles.get(client_id)
            base_map = self._base_camel_locked(base)
            snapshot = copy.deepcopy(profile) if profile is not None else None
        if client_id is not None and not is_valid_client_id(client_id):
            # 非法 clientId 不能匹配任何方案，按无方案处理
            snapshot = None
        result = dict(base_map)
        # base 里若带 snake_case 的监控键，统一成 camel，避免同一键出现两份
        for key in PROFILE_KEYS:
            camel = PROFILE_CAMEL[key]
            if key in result:
                value = result.pop(key)
                if camel not in result:
                    result[camel] = value
        if snapshot is not None:
            for key in PROFILE_KEYS:
                result[PROFILE_CAMEL[key]] = snapshot["settings"][key]
        return result


# ---------------------------------------------------------------------------
# 模块级默认 store（供 app.py 直接 import device_profiles 调用）
# ---------------------------------------------------------------------------

_default_store = None
_default_lock = threading.Lock()


def init(settings):
    """把默认 store 绑定到应用的 Settings 实例，返回 store。

    主代理应在 ``Server.__init__`` 里调用一次：
    ``self.device_profiles = device_profiles.init(self.settings)``，
    这样方案读写与全局设置共用同一个 Settings 实例，避免陈旧缓存覆盖。
    """
    global _default_store
    with _default_lock:
        _default_store = DeviceProfileStore(settings)
        return _default_store


def get_store():
    """返回默认 store；未 init 时按默认配置路径懒创建（仅兜底）。"""
    global _default_store
    if _default_store is None:
        with _default_lock:
            if _default_store is None:
                _default_store = DeviceProfileStore(Settings())
    return _default_store


def reset_store(settings=None):
    """重置默认 store（测试/重建服务用）；传 settings 则绑定新实例。"""
    global _default_store
    with _default_lock:
        _default_store = DeviceProfileStore(settings) if settings is not None else None
    return _default_store


def get(client_id, camel=True):
    return get_store().get(client_id, camel=camel)


def save(client_id, name=None, os=None, settings=None):
    return get_store().save(client_id, name=name, os=os, settings=settings)


def delete(client_id):
    return get_store().delete(client_id)


def list_profiles(include_settings=False, camel=True):
    return get_store().list_profiles(include_settings=include_settings, camel=camel)


def count():
    return get_store().count()


def remaining(client_id=None):
    return get_store().remaining(client_id)


def is_full(client_id=None):
    return get_store().is_full(client_id)


def has(client_id):
    return get_store().has(client_id)


def touch(client_id):
    return get_store().touch(client_id)


def effective_settings(client_id=None, base=None):
    return get_store().effective_settings(client_id, base=base)


def __getattr__(name):
    # 兼容 ``device_profiles.list(...)`` 写法；模块内部仍可用内置 list。
    if name == "list":
        return list_profiles
    raise AttributeError("module %r has no attribute %r" % (__name__, name))
