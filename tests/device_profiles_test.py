# -*- coding: utf-8 -*-
"""设备监控面板个性化方案记忆（server/device_profiles.py）单元测试。

运行：
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.device_profiles_test -v
    .venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -p device_profiles_test.py
    .venv\\Scripts\\python.exe -X utf8 tests\\device_profiles_test.py

不依赖主服务/网络；全部使用临时目录里的 Settings(path)。
"""
import copy
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import device_profiles
from server.device_profiles import (
    ALLOWED_MONITOR_FIELDS,
    CAMEL_KEYS,
    FPS_KEYS,
    FPS_STYLES,
    FULL_ERROR,
    INVALID_CLIENT_ERROR,
    INVALID_SETTINGS_ERROR,
    MAX_PROFILES,
    MONITOR_KEYS,
    PROFILE_CAMEL,
    PROFILE_DEFAULTS,
    PROFILE_KEYS,
    DeviceProfileStore,
    effective_settings,
    ensure_fps_field,
    get as module_get,
    init,
    is_valid_client_id,
    normalize_settings,
    profile_to_camel,
    reset_store,
    save as module_save,
)
from server.settings import DEFAULTS, Settings


def cid(n):
    """生成测试用合法 clientId（13 位）。"""
    return "client-%06d" % n


class BaseCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="deeplink-profiles-")
        self.tmpdir = Path(self._tmp.name)
        self.path = self.tmpdir / "config.json"
        self.settings = Settings(self.path)
        self.store = DeviceProfileStore(self.settings)

    def tearDown(self):
        reset_store()
        self._tmp.cleanup()

    def save(self, client_id, name="设备", os_name="Android", settings=None):
        return self.store.save(client_id, name=name, os=os_name, settings=settings)

    def save_n(self, n, start=1):
        results = []
        for i in range(start, start + n):
            results.append(self.save(cid(i), "Device %d" % i, "Android %d" % i,
                                     {"monitorFontSize": 20 + i}))
        return results


# ---------------------------------------------------------------------------
# 1. 保存/上限/删除/更新
# ---------------------------------------------------------------------------

class CapacityTest(BaseCase):
    def test_save_1_2_5_devices_success(self):
        r1 = self.save(cid(1), "Phone One", "Android 14", {"monitorFontSize": 30})
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["code"], "ok")
        self.assertEqual(r1["status"], 200)
        self.assertEqual(r1["count"], 1)
        self.assertEqual(r1["max"], MAX_PROFILES)
        self.assertFalse(r1["full"])
        self.assertEqual(r1["profile"]["name"], "Phone One")
        self.assertEqual(r1["profile"]["settings"]["monitorFontSize"], 30)

        r2 = self.save(cid(2), "Phone Two", "iOS 18", {"monitorFontSize": 32})
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["count"], 2)
        self.assertFalse(r2["full"])

        for i in range(3, 6):
            r = self.save(cid(i), "Phone %d" % i, "Android", {"monitorFontSize": 20 + i})
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["count"], i)
        self.assertTrue(r["full"])
        self.assertEqual(r["count"], MAX_PROFILES)
        self.assertEqual(self.store.count(), 5)
        self.assertEqual(self.store.remaining(), 0)
        self.assertEqual(len(self.store.list_profiles()), 5)

    def test_sixth_new_client_rejected_with_full_hint_and_no_change(self):
        self.save_n(5)
        before = self.store.list_profiles(include_settings=True)
        before_count = self.store.count()

        r = self.save(cid(6), "Phone Six", "Android 15", {"monitorFontSize": 88})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "profile_limit")
        self.assertEqual(r["status"], 409)
        self.assertEqual(r["error"], FULL_ERROR)
        self.assertIn("5", r["error"])
        self.assertIn("已达 5 台上限", r["error"])
        self.assertIn("请在电脑端删除一个方案", r["error"])
        self.assertIsNone(r["profile"])
        self.assertEqual(r["count"], 5)
        self.assertEqual(r["max"], 5)
        self.assertTrue(r["full"])

        # 第 6 台未写入、已有 5 台完全未变
        self.assertIsNone(self.store.get(cid(6)))
        self.assertFalse(self.store.has(cid(6)))
        self.assertEqual(self.store.count(), before_count)
        self.assertEqual(self.store.list_profiles(include_settings=True), before)
        self.assertEqual(self.store, self.store)

    def test_existing_device_can_update_when_full(self):
        self.save_n(5)
        before = {cid(i): self.store.get(cid(i)) for i in range(1, 6)}
        updated = self.save(cid(3), "Renamed Three", "Android 15",
                            {"monitorFontSize": 64, "monitorColor": "#ff0000"})
        self.assertTrue(updated["ok"], updated)
        self.assertEqual(updated["count"], 5)
        self.assertTrue(updated["full"])
        self.assertEqual(updated["profile"]["name"], "Renamed Three")
        self.assertEqual(updated["profile"]["os"], "Android 15")
        self.assertEqual(updated["profile"]["settings"]["monitorFontSize"], 64)
        self.assertEqual(updated["profile"]["settings"]["monitorColor"], "#ff0000")
        self.assertGreaterEqual(updated["profile"]["updatedAt"],
                                before[cid(3)]["updatedAt"])

        # 其余 4 台不受影响；仍是 5 台
        for i in (1, 2, 4, 5):
            self.assertEqual(self.store.get(cid(i)), before[cid(i)])
        self.assertEqual(self.store.count(), 5)

        # 5 台都还能继续改
        for i in range(1, 6):
            r = self.save(cid(i), None, None, {"monitorFontSize": 40 + i})
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["count"], 5)
        self.assertEqual(self.store.count(), 5)

    def test_delete_frees_slot_for_sixth(self):
        self.save_n(5)
        target = cid(2)
        self.assertTrue(self.store.delete(target))
        self.assertFalse(self.store.has(target))
        self.assertEqual(self.store.count(), 4)
        self.assertEqual(self.store.remaining(), 1)
        self.assertFalse(self.store.is_full())

        r = self.save(cid(6), "Phone Six", "Android 15", {"monitorFontSize": 48})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["count"], 5)
        self.assertTrue(r["full"])
        self.assertIsNotNone(self.store.get(cid(6)))
        self.assertEqual(self.store.list_profiles()[0]["clientId"], cid(6))

        # 再存第 7 台仍满
        r7 = self.save(cid(7), "Phone Seven", "Android", {})
        self.assertFalse(r7["ok"])
        self.assertEqual(r7["code"], "profile_limit")

    def test_duplicate_save_same_client_does_not_take_new_slot(self):
        self.save_n(4)
        # 重复保存已有设备 3 次
        for i in range(3):
            r = self.save(cid(1), "Device One v%d" % i, "Android", {"monitorFontSize": 30 + i})
            self.assertTrue(r["ok"], r)
        self.assertEqual(self.store.count(), 4)
        self.assertEqual(self.store.remaining(), 1)
        # 还能再存 1 台，之后才满
        r5 = self.save(cid(5), "Device Five", "Android", {})
        self.assertTrue(r5["ok"])
        self.assertEqual(self.store.count(), 5)
        r6 = self.save(cid(6), "Device Six", "Android", {})
        self.assertFalse(r6["ok"])
        self.assertEqual(r6["code"], "profile_limit")

    def test_delete_touch_missing_and_invalid(self):
        self.assertFalse(self.store.delete(cid(1)))
        self.assertFalse(self.store.touch(cid(1)))
        self.assertFalse(self.store.touch("bad id!"))
        self.assertFalse(self.store.delete("bad id!"))
        self.assertEqual(self.store.count(), 0)
        self.assertEqual(self.store.list_profiles(), [])

        self.save(cid(1))
        self.assertTrue(self.store.delete(cid(1)))
        self.assertFalse(self.store.delete(cid(1)))
        self.assertEqual(self.store.count(), 0)
        self.assertEqual(self.store.list_profiles(), [])
        self.assertFalse(self.store.touch(cid(1)))
        self.assertEqual(self.store.count(), 0)

    def test_remaining_has_is_full(self):
        self.assertEqual(self.store.remaining(), 5)
        self.assertFalse(self.store.is_full())
        self.assertFalse(self.store.is_full(cid(1)))
        self.assertEqual(self.store.count(), 0)
        self.save_n(4)
        self.assertEqual(self.store.remaining(), 1)
        self.assertFalse(self.store.is_full())
        self.assertTrue(self.store.has(cid(1)))
        self.assertFalse(self.store.has("bad id!"))
        self.save(cid(5))
        self.assertEqual(self.store.remaining(), 0)
        self.assertTrue(self.store.is_full())
        self.assertTrue(self.store.is_full(cid(6)))      # 新设备：满
        self.assertFalse(self.store.is_full(cid(1)))     # 已存在：还能更新
        self.assertEqual(self.store.remaining(cid(1)), 0)


# ---------------------------------------------------------------------------
# 2. 列表/最近使用排序/名称
# ---------------------------------------------------------------------------

class ListOrderTest(BaseCase):
    def test_list_sorted_by_recent_use_and_fields(self):
        self.save(cid(1), "Alpha", "Android 13", {"monitorFontSize": 21})
        self.save(cid(2), "Beta", "Android 14", {"monitorFontSize": 22})
        self.save(cid(3), "Gamma", "iOS 18", {"monitorFontSize": 23})

        items = self.store.list_profiles()
        self.assertEqual([x["clientId"] for x in items], [cid(3), cid(2), cid(1)])
        self.assertEqual([x["name"] for x in items], ["Gamma", "Beta", "Alpha"])
        self.assertEqual([x["os"] for x in items], ["iOS 18", "Android 14", "Android 13"])
        for item in items:
            self.assertEqual(set(item), {"clientId", "name", "os", "updatedAt"})
            self.assertGreater(item["updatedAt"], 0)

        # touch 只刷新最近使用时间，不改变设置/数量
        before = self.store.get(cid(1))
        self.assertTrue(self.store.touch(cid(1)))
        after = self.store.get(cid(1))
        self.assertEqual(after["settings"], before["settings"])
        self.assertEqual(after["name"], "Alpha")
        self.assertGreater(after["updatedAt"], before["updatedAt"])
        self.assertEqual([x["clientId"] for x in self.store.list_profiles()],
                         [cid(1), cid(3), cid(2)])

        # 更新已有设备同样排到最前，且不占新槽
        r = self.save(cid(2), None, None, {"monitorFontSize": 52})
        self.assertTrue(r["ok"])
        self.assertEqual([x["clientId"] for x in self.store.list_profiles()],
                         [cid(2), cid(1), cid(3)])
        self.assertEqual(self.store.count(), 3)

        # 连续快速保存也保持稳定先后顺序
        self.save(cid(4), "Delta", "Windows", {})
        self.save(cid(5), "Epsilon", "Linux", {})
        self.assertEqual([x["clientId"] for x in self.store.list_profiles()][:2],
                         [cid(5), cid(4)])

    def test_list_include_settings_camel(self):
        self.save(cid(2), "Beta", "Android", {"monitorFontSize": 42})
        self.save(cid(1), "Alpha", "iOS", {"monitorFontSize": 41})
        full = self.store.list_profiles(include_settings=True)
        self.assertEqual([x["clientId"] for x in full], [cid(1), cid(2)])
        for item in full:
            self.assertEqual(set(item),
                             {"clientId", "name", "os", "updatedAt", "settings"})
            self.assertEqual(set(item["settings"]), set(CAMEL_KEYS))
        self.assertEqual(full[0]["settings"]["monitorFontSize"], 41)
        self.assertEqual(full[1]["settings"]["monitorFontSize"], 42)

        # camel=False 时为存储形（snake settings）
        raw = self.store.list_profiles(include_settings=True, camel=False)
        self.assertEqual(set(raw[0]["settings"]), set(PROFILE_KEYS))
        self.assertEqual(raw[0]["settings"]["monitor_font_size"], 41)

    def test_name_and_os_truncated_and_cleaned(self):
        long_name = "  My\n\tPhone   " + "X" * 100
        long_os = "Android\n14 " + "Y" * 100
        r = self.save(cid(1), long_name, long_os)
        self.assertTrue(r["ok"])
        profile = self.store.get(cid(1))
        self.assertLessEqual(len(profile["name"]), 40)
        self.assertLessEqual(len(profile["os"]), 30)
        self.assertTrue(profile["name"].startswith("My Phone "))
        self.assertNotIn("\n", profile["name"])
        self.assertNotIn("\t", profile["os"])
        # 持久化里也是截断后的值
        reopened = DeviceProfileStore(Settings(self.path))
        again = reopened.get(cid(1))
        self.assertEqual(again["name"], profile["name"])
        self.assertEqual(again["os"], profile["os"])

    def test_empty_name_keeps_existing_or_defaults(self):
        r1 = self.save(cid(1), "", "")
        self.assertEqual(r1["profile"]["name"], "设备")
        self.assertEqual(r1["profile"]["os"], "")
        r2 = self.save(cid(1), "Named Phone", "Android 14")
        self.assertEqual(r2["profile"]["name"], "Named Phone")
        # 更新时 name/os 为空/省略不覆盖已有值
        r3 = self.save(cid(1), "", "", {"monitorFontSize": 33})
        self.assertEqual(r3["profile"]["name"], "Named Phone")
        self.assertEqual(r3["profile"]["os"], "Android 14")
        r4 = self.store.save(cid(1), settings={"monitorFontSize": 34})
        self.assertEqual(r4["profile"]["name"], "Named Phone")
        self.assertEqual(r4["profile"]["os"], "Android 14")


# ---------------------------------------------------------------------------
# 3. 设置键清洗/默认/合并
# ---------------------------------------------------------------------------

class SettingsNormalizationTest(BaseCase):
    def test_new_profile_defaults_and_shape(self):
        r = self.save(cid(1), "Pixel", "Android 14", {})
        self.assertTrue(r["ok"])
        profile = self.store.get(cid(1))
        self.assertEqual(set(profile), {"clientId", "name", "os", "updatedAt", "settings"})
        self.assertEqual(set(profile["settings"]), set(CAMEL_KEYS))
        for camel in CAMEL_KEYS:
            snake = next(k for k, v in PROFILE_CAMEL.items() if v == camel)
            self.assertEqual(profile["settings"][camel], PROFILE_DEFAULTS[snake], camel)
        self.assertEqual(profile["settings"]["monitorFields"],
                         "cpu,gpu,ram,net,fans,clocks,fps")
        self.assertIn("fps", ALLOWED_MONITOR_FIELDS)
        self.assertEqual(profile["settings"]["fpsStyle"], "auto")
        self.assertEqual(profile["settings"]["fpsCustomEnabled"], False)
        self.assertEqual(profile["settings"]["fpsCustomNoGame"], "")
        self.assertEqual(profile["clientId"], cid(1))

    def test_new_profile_inherits_global_monitor_fps_base(self):
        self.settings.update({
            "monitor_color": "#ff0000",
            "monitor_font_size": 44,
            "monitor_fields": "cpu,gpu",             # 旧式缺 fps → 基础值补 fps
            "monitor_layout": "list",
            "monitor_position": "top",
            "monitor_align": "left",
            "monitor_battery_source": "pc",
            "fps_style": "cruise",
            "fps_custom_enabled": True,
            "fps_custom_no_game_enabled": True,
            "fps_custom_no_game": "N/A",
        })
        r = self.save(cid(1), "Inherit", "Android", None)
        self.assertTrue(r["ok"])
        s = r["profile"]["settings"]
        self.assertEqual(s["monitorColor"], "#ff0000")
        self.assertEqual(s["monitorFontSize"], 44)
        self.assertEqual(s["monitorFields"], "cpu,gpu,fps")
        self.assertEqual(s["monitorLayout"], "list")
        self.assertEqual(s["monitorPosition"], "top")
        self.assertEqual(s["monitorAlign"], "left")
        self.assertEqual(s["monitorBatterySource"], "pc")
        self.assertEqual(s["fpsStyle"], "cruise")
        self.assertEqual(s["fpsCustomEnabled"], True)
        self.assertEqual(s["fpsCustomNoGameEnabled"], True)
        self.assertEqual(s["fpsCustomNoGame"], "N/A")
        self.assertEqual(s["fpsCustomProbingEnabled"], False)   # 未设 → 默认
        self.assertEqual(s["fpsCustomBlocked"], "")

        # 显式传入 monitor_fields 时以设备为准，不再自动补 fps
        r2 = self.save(cid(2), "Explicit", "Android", {"monitor_fields": "cpu,gpu"})
        self.assertEqual(r2["profile"]["settings"]["monitorFields"], "cpu,gpu")
        # 显式传入其它键覆盖全局
        r3 = self.save(cid(3), "Override", "Android",
                       {"monitorColor": "#00ff00", "fpsStyle": "space"})
        self.assertEqual(r3["profile"]["settings"]["monitorColor"], "#00ff00")
        self.assertEqual(r3["profile"]["settings"]["fpsStyle"], "space")
        self.assertEqual(r3["profile"]["settings"]["monitorFontSize"], 44)  # 其余继承

        # 设备方案不影响全局设置
        self.assertEqual(self.settings.get("monitor_color"), "#ff0000")
        self.assertEqual(self.settings.get("fps_style"), "cruise")
        self.assertEqual(self.settings.get("monitor_fields"), "cpu,gpu")

    def test_partial_update_keeps_existing_values(self):
        self.save(cid(1), "Pixel", "Android", {
            "monitorColor": "#123456",
            "monitorFontSize": 50,
            "monitorFields": "cpu,fps",
            "monitorLayout": "list",
            "fpsStyle": "custom",
            "fpsCustomEnabled": True,
            "fpsCustomNoGameEnabled": True,
            "fpsCustomNoGame": "  No Game  ",
        })
        r = self.save(cid(1), None, None, {"monitorFontSize": 60})
        self.assertTrue(r["ok"])
        s = r["profile"]["settings"]
        self.assertEqual(s["monitorFontSize"], 60)
        self.assertEqual(s["monitorColor"], "#123456")
        self.assertEqual(s["monitorFields"], "cpu,fps")
        self.assertEqual(s["monitorLayout"], "list")
        self.assertEqual(s["fpsStyle"], "custom")
        self.assertEqual(s["fpsCustomEnabled"], True)
        self.assertEqual(s["fpsCustomNoGameEnabled"], True)
        self.assertEqual(s["fpsCustomNoGame"], "No Game")

        # settings=None 更新：保留全部设置，只改名称
        r2 = self.store.save(cid(1), name="Renamed")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["profile"]["settings"], s)
        self.assertEqual(r2["profile"]["name"], "Renamed")

    def test_null_and_invalid_values_reset_to_default(self):
        self.save(cid(1), "Pixel", "Android", {
            "monitorColor": "#ff0000",
            "monitorFontSize": 70,
            "monitorFields": "cpu,gpu",
            "fpsStyle": "custom",
            "fpsCustomEnabled": True,
            "fpsCustomNoGame": "old",
        })
        r = self.save(cid(1), None, None, {
            "monitorColor": None,
            "monitorFontSize": "not-a-number",
            "monitorFields": None,
            "fpsStyle": "neon",                # 不在最终枚举 → 默认 auto
            "fpsCustomEnabled": "maybe",       # 非法布尔 → 默认 False
            "fpsCustomNoGame": None,
        })
        s = r["profile"]["settings"]
        self.assertEqual(s["monitorColor"], "#00e5ff")
        self.assertEqual(s["monitorFontSize"], 36)
        self.assertEqual(s["monitorFields"], "cpu,gpu,ram,net,fans,clocks,fps")
        self.assertEqual(s["fpsStyle"], "auto")
        self.assertEqual(s["fpsCustomEnabled"], False)
        self.assertEqual(s["fpsCustomNoGame"], "")

    def test_camel_and_snake_input_both_accepted(self):
        r = self.save(cid(1), "Pixel", "Android", {
            "monitorColor": "#00ff00",
            "monitor_font_size": 50,
            "fpsStyle": "standby",
            "fps_custom_no_game": "STANDBY",
        })
        s = r["profile"]["settings"]
        self.assertEqual(s["monitorColor"], "#00ff00")
        self.assertEqual(s["monitorFontSize"], 50)
        self.assertEqual(s["fpsStyle"], "standby")
        self.assertEqual(s["fpsCustomNoGame"], "STANDBY")
        # get(camel=False) 为存储形
        raw = self.store.get(cid(1), camel=False)
        self.assertEqual(set(raw["settings"]), set(PROFILE_KEYS))
        self.assertEqual(raw["settings"]["monitor_color"], "#00ff00")
        self.assertEqual(set(raw), {"clientId", "name", "os", "updatedAt", "settings"})

    def test_font_size_clamp(self):
        cases = [
            (500, 96), (96, 96), (97, 96), (12, 12), (1, 12), (-50, 12), (0, 12),
            (48, 48), ("48", 48), (48.6, 49), (12.2, 12), (36.0, 36),
            ("1e999", 36), ("inf", 36), ("nan", 36), ("abc", 36), (None, 36),
            (True, 36), ({}, 36), ([], 36), (10 ** 400, 36),
        ]
        for value, expected in cases:
            r = self.save(cid(1), None, None, {"monitor_font_size": value})
            self.assertTrue(r["ok"], (value, r))
            self.assertEqual(r["profile"]["settings"]["monitorFontSize"], expected,
                             "monitor_font_size=%r" % (value,))

    def test_color_validation(self):
        self.save(cid(1), "P", "A", {"monitorColor": "#ABCDEF"})
        self.assertEqual(self.store.get(cid(1))["settings"]["monitorColor"], "#abcdef")
        cases = [
            ("#00FF00", "#00ff00"), (" #112233 ", "#112233"), ("#abc", "#00e5ff"),
            ("#1234567", "#00e5ff"), ("red", "#00e5ff"), ("", "#00e5ff"),
            (123456, "#00e5ff"), (None, "#00e5ff"), (True, "#00e5ff"),
        ]
        for value, expected in cases:
            r = self.save(cid(1), None, None, {"monitor_color": value})
            self.assertEqual(r["profile"]["settings"]["monitorColor"], expected,
                             "monitor_color=%r" % (value,))

    def test_monitor_fields_whitelist_dedupe_order_and_list_input(self):
        self.save(cid(1), "P", "A")
        cases = [
            (["CPU", "gpu", "fans", "bogus", "cpu"], "cpu,gpu,fans"),
            ("cpu, battery , uptime", "cpu,battery,uptime"),
            ("FPS,cpu,net", "fps,cpu,net"),
            (["fps", "clocks"], "fps,clocks"),
            ("", ""),
            ([], ""),
            ("bogus,unknown", ""),
            (None, "cpu,gpu,ram,net,fans,clocks,fps"),
            (".", ""),
            (123, "cpu,gpu,ram,net,fans,clocks,fps"),
            (True, "cpu,gpu,ram,net,fans,clocks,fps"),
            ({"cpu": True}, "cpu,gpu,ram,net,fans,clocks,fps"),
            ("cpu,battery,uptime,fps", "cpu,battery,uptime,fps"),
        ]
        for value, expected in cases:
            r = self.save(cid(1), None, None, {"monitor_fields": value})
            self.assertEqual(r["profile"]["settings"]["monitorFields"], expected,
                             "monitor_fields=%r" % (value,))

    def test_enum_fields_fall_back_to_defaults(self):
        self.save(cid(1), "P", "A", {
            "monitorLayout": "list",
            "monitorPosition": "top",
            "monitorAlign": "right",
            "monitorBatterySource": "pc",
            "fpsStyle": "custom",
        })
        bad = {
            "monitor_layout": "grid2", "monitor_position": "middle",
            "monitor_align": "justify", "monitor_battery_source": "tablet",
            "fps_style": "neon",
        }
        r = self.save(cid(1), None, None, bad)
        s = r["profile"]["settings"]
        self.assertEqual(s["monitorLayout"], "grid")
        self.assertEqual(s["monitorPosition"], "center")
        self.assertEqual(s["monitorAlign"], "center")
        self.assertEqual(s["monitorBatterySource"], "phone")
        self.assertEqual(s["fpsStyle"], "auto")

        for style in FPS_STYLES:
            r = self.save(cid(1), None, None, {"fps_style": style.upper()})
            self.assertEqual(r["profile"]["settings"]["fpsStyle"], style)
        # 旧候选风格名/状态别名不应被接受
        for alias in ("minimal", "neon", "retro", "humor", "no_game", "probing",
                      "blocked", "running", "error"):
            r = self.save(cid(1), None, None, {"fps_style": alias})
            self.assertEqual(r["profile"]["settings"]["fpsStyle"], "auto", alias)

    def test_fps_custom_words_verbatim_truncate_and_bool_switches(self):
        r = self.save(cid(1), "P", "A", {
            "fpsCustomNoGame": "  待机中...  ",
            "fpsCustomProbing": "  Looking   for Game  ",
            "fpsCustomBlocked": "N/A",
            "fpsCustomActive": "  FPS --  ",
            "fpsCustomEnabled": "true",
            "fpsCustomNoGameEnabled": 1,
            "fpsCustomProbingEnabled": "on",
            "fpsCustomBlockedEnabled": 0,
        })
        s = r["profile"]["settings"]
        self.assertEqual(s["fpsCustomNoGame"], "待机中...")
        self.assertEqual(s["fpsCustomProbing"], "Looking   for Game")  # 原样保存内部空格
        self.assertEqual(s["fpsCustomBlocked"], "N/A")
        self.assertEqual(s["fpsCustomActive"], "FPS --")
        self.assertEqual(s["fpsCustomEnabled"], True)
        self.assertEqual(s["fpsCustomNoGameEnabled"], True)
        self.assertEqual(s["fpsCustomProbingEnabled"], True)
        self.assertEqual(s["fpsCustomBlockedEnabled"], False)

        # 大小写/英文保持原样，不翻译
        r = self.save(cid(1), None, None, {
            "fpsCustomNoGame": "STANDBY", "fpsCustomProbing": "scanning",
            "fpsCustomBlocked": "Blocked by OS", "fpsCustomActive": "FPS: 0",
        })
        s = r["profile"]["settings"]
        self.assertEqual(s["fpsCustomNoGame"], "STANDBY")
        self.assertEqual(s["fpsCustomProbing"], "scanning")
        self.assertEqual(s["fpsCustomBlocked"], "Blocked by OS")
        self.assertEqual(s["fpsCustomActive"], "FPS: 0")

        # 超长截断 24 字；控制字符清洗；非法类型回默认
        r = self.save(cid(1), None, None, {
            "fpsCustomNoGame": "A" * 50,
            "fpsCustomProbing": "line1\nline2",
            "fpsCustomBlocked": {"x": 1},
            "fpsCustomActive": ["a"],
        })
        s = r["profile"]["settings"]
        self.assertEqual(len(s["fpsCustomNoGame"]), 24)
        self.assertEqual(s["fpsCustomNoGame"], "A" * 24)
        self.assertEqual(s["fpsCustomProbing"], "line1 line2")
        self.assertEqual(s["fpsCustomBlocked"], "")
        self.assertEqual(s["fpsCustomActive"], "")

    def test_unknown_and_non_monitor_keys_dropped(self):
        r = self.save(cid(1), "P", "A", {
            "port": 9999,
            "pair_code": "0000",
            "autostart": True,
            "device_mode": "single",
            "mic_aec": True,
            "language": "en-US",
            "monitor_enabled": True,
            "device_profiles": {"hack": {}},
            "device_profile_version": 99,
            "fps_custom_garbage": "x",
            "fps_custom_error": "err",
            "fps_custom_running": "run",
            "unknown_key": 1,
            "monitorColor": "#123456",   # 唯一合法键
        })
        self.assertTrue(r["ok"])
        s = r["profile"]["settings"]
        self.assertEqual(set(s), set(CAMEL_KEYS))
        self.assertEqual(s["monitorColor"], "#123456")
        self.assertNotIn("port", s)
        self.assertNotIn("pairCode", s)
        self.assertNotIn("autostart", s)
        self.assertNotIn("fpsCustomGarbage", s)
        # 全局设置完全不受影响
        for key in ("port", "autostart", "mic_aec", "language", "monitor_enabled"):
            self.assertEqual(self.settings.get(key), DEFAULTS[key], key)
        self.assertNotIn("hack", self.settings.get("device_profiles"))

    def test_invalid_settings_type_rejected_without_mutation(self):
        self.save(cid(1), "P", "A", {"monitorFontSize": 50})
        before = self.store.list_profiles(include_settings=True)
        file_before = self.path.read_text(encoding="utf-8")
        for bad in ("cpu,gpu", ["cpu", "gpu"], 123):
            r = self.store.save(cid(1), "P", "A", bad)
            self.assertFalse(r["ok"], bad)
            self.assertEqual(r["code"], "invalid_settings")
            self.assertEqual(r["status"], 400)
            self.assertEqual(r["error"], INVALID_SETTINGS_ERROR)
            self.assertIsNone(r["profile"])
            self.assertEqual(self.store.list_profiles(include_settings=True), before)
            self.assertEqual(self.path.read_text(encoding="utf-8"), file_before)
        # 新设备传非法 settings：不创建，不占槽
        for bad in ("x", [1], 5):
            r = self.store.save(cid(2), "New", "A", bad)
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "invalid_settings")
            self.assertIsNone(self.store.get(cid(2)))
            self.assertEqual(self.store.count(), 1)

    def test_invalid_client_id_rejected(self):
        bad_ids = [
            "", "a", "ab", "abcde", " abcdef", "abcdef ", "bad id!", "bad/id",
            "../etc", "..", ".hidden", "-dashfirst", "_underfirst",
            "x" * 65, "中文设备编号", "abc\ndef", "abc\x00def", None, 123, 1.5,
            ["client-000001"], {"id": "client-000001"},
        ]
        for bad in bad_ids:
            self.assertFalse(is_valid_client_id(bad), repr(bad))
            r = self.store.save(bad, "Bad", "OS", {})
            self.assertFalse(r["ok"], repr(bad))
            self.assertEqual(r["code"], "invalid_client", repr(bad))
            self.assertEqual(r["status"], 400)
            self.assertEqual(r["error"], INVALID_CLIENT_ERROR)
            self.assertIsNone(r["profile"])
            self.assertIsNone(self.store.get(bad))
            self.assertFalse(self.store.delete(bad))
            self.assertFalse(self.store.touch(bad))
            self.assertFalse(self.store.has(bad))
        self.assertEqual(self.store.count(), 0)
        self.assertEqual(self.store.list_profiles(), [])

        good_ids = ["abcdef", "client-000001", "0123456789abcdef",
                    "550e8400-e29b-41d4-a716-446655440000", "dev_1.2-3",
                    "A" * 64]
        for good in good_ids:
            self.assertTrue(is_valid_client_id(good), repr(good))
            r = self.store.save(good, "Good", "OS", {})
            self.assertTrue(r["ok"], (good, r))
            self.assertTrue(self.store.delete(good), good)
        self.assertEqual(self.store.count(), 0)

    def test_normalize_settings_pure_function(self):
        norm = normalize_settings({"monitorColor": "#FF0000", "fpsStyle": "space",
                                   "bogus": 1, "fps_custom_no_game": " X "})
        self.assertEqual(norm["monitor_color"], "#ff0000")
        self.assertEqual(norm["fps_style"], "space")
        self.assertEqual(norm["fps_custom_no_game"], "X")
        self.assertEqual(set(norm), set(PROFILE_KEYS))
        base = {"monitor_color": "#0000ff", "monitor_font_size": 60,
                "fps_style": "cruise"}
        merged = normalize_settings({"monitor_color": "#00ff00"}, base=base)
        self.assertEqual(merged["monitor_color"], "#00ff00")
        self.assertEqual(merged["monitor_font_size"], 60)
        self.assertEqual(merged["fps_style"], "cruise")
        self.assertEqual(merged["monitor_fields"], PROFILE_DEFAULTS["monitor_fields"])
        # 不修改入参
        base_copy = copy.deepcopy(base)
        normalize_settings({"monitor_color": "#111111"}, base=base)
        self.assertEqual(base, base_copy)
        self.assertEqual(normalize_settings(None)["monitor_fields"],
                         "cpu,gpu,ram,net,fans,clocks,fps")
        self.assertEqual(ensure_fps_field("cpu,gpu"), "cpu,gpu,fps")
        self.assertEqual(ensure_fps_field("cpu,fps"), "cpu,fps")
        self.assertEqual(ensure_fps_field(""), "fps")

    def test_profile_to_camel(self):
        raw = {"clientId": cid(1), "name": "P", "os": "A", "updatedAt": 12.5,
               "settings": {"monitor_color": "#123456", "monitor_font_size": 40}}
        camel = profile_to_camel(raw)
        self.assertEqual(camel["clientId"], cid(1))
        self.assertEqual(camel["updatedAt"], 12.5)
        self.assertEqual(camel["settings"]["monitorColor"], "#123456")
        self.assertEqual(camel["settings"]["monitorFontSize"], 40)
        self.assertEqual(camel["settings"]["monitorFields"],
                         PROFILE_DEFAULTS["monitor_fields"])
        self.assertEqual(set(camel["settings"]), set(CAMEL_KEYS))
        self.assertIsNone(profile_to_camel(None))


# ---------------------------------------------------------------------------
# 4. 生效设置合并（不改全局语义 / 不泄露非监控设置）
# ---------------------------------------------------------------------------

class EffectiveSettingsTest(BaseCase):
    def _base(self):
        base = {camel: PROFILE_DEFAULTS[snake]
                for snake, camel in PROFILE_CAMEL.items()}
        base.update({
            "port": 8555, "pairCode": "1234", "autostart": True,
            "language": "zh-CN", "latencyMs": 60, "deviceMode": "multi",
            "tempSource": "auto", "deviceProfiles": {"fake": {}},
            "deviceProfileVersion": 1,
        })
        return base

    def test_profile_overlay_keeps_non_monitor_settings_and_base(self):
        base = self._base()
        base_copy = copy.deepcopy(base)
        self.save(cid(1), "Pixel", "Android", {
            "monitorColor": "#ff0000",
            "monitorFontSize": 52,
            "monitorFields": "cpu,fps",
            "monitorLayout": "list",
            "fpsStyle": "custom",
            "fpsCustomEnabled": True,
            "fpsCustomNoGame": "待机中",
        })
        merged = self.store.effective_settings(cid(1), base)
        self.assertEqual(base, base_copy)                 # 不修改 base
        self.assertEqual(merged["monitorColor"], "#ff0000")
        self.assertEqual(merged["monitorFontSize"], 52)
        self.assertEqual(merged["monitorFields"], "cpu,fps")
        self.assertEqual(merged["monitorLayout"], "list")
        self.assertEqual(merged["fpsStyle"], "custom")
        self.assertEqual(merged["fpsCustomEnabled"], True)
        self.assertEqual(merged["fpsCustomNoGame"], "待机中")
        # 非监控设置保持全局值
        self.assertEqual(merged["port"], 8555)
        self.assertEqual(merged["pairCode"], "1234")
        self.assertEqual(merged["autostart"], True)
        self.assertEqual(merged["language"], "zh-CN")
        self.assertEqual(merged["latencyMs"], 60)
        self.assertEqual(merged["deviceMode"], "multi")
        # 私有存储键不泄露
        self.assertNotIn("deviceProfiles", merged)
        self.assertNotIn("deviceProfileVersion", merged)
        self.assertNotIn("device_profiles", merged)
        self.assertNotIn("device_profile_version", merged)
        self.assertNotIn("monitor_color", merged)          # 不出现 snake 重复键

    def test_no_profile_returns_global_unchanged(self):
        base = self._base()
        merged = self.store.effective_settings(cid(99), base)
        expected = copy.deepcopy(base)
        expected.pop("deviceProfiles")
        expected.pop("deviceProfileVersion")
        self.assertEqual(merged, expected)
        # 非法/None clientId 同样按无方案处理
        self.assertEqual(self.store.effective_settings("bad id!", base), expected)
        self.assertEqual(self.store.effective_settings(None, base), expected)
        # 其他设备的方案不会串到这台
        self.save(cid(1), "Pixel", "Android", {"monitorColor": "#ff0000"})
        self.assertEqual(self.store.effective_settings(cid(2), base), expected)

    def test_snake_base_is_camelized_and_merged(self):
        snake_base = {
            "port": 8555, "pair_code": "1234", "autostart": True,
            "latency_ms": 60, "monitor_color": "#111111",
            "monitor_font_size": 30, "monitor_fields": "cpu,gpu",
            "monitor_layout": "grid", "monitor_position": "center",
            "monitor_align": "center", "monitor_battery_source": "phone",
            "fps_style": "auto", "fps_custom_enabled": False,
            "fps_custom_no_game_enabled": False,
            "fps_custom_probing_enabled": False,
            "fps_custom_blocked_enabled": False,
            "fps_custom_no_game": "", "fps_custom_probing": "",
            "fps_custom_blocked": "", "fps_custom_active": "",
            "device_profiles": {"leak": {}}, "device_profile_version": 1,
        }
        self.save(cid(1), "P", "A", {"monitorColor": "#00ff00",
                                     "monitorFontSize": 28})
        merged = self.store.effective_settings(cid(1), snake_base)
        self.assertEqual(merged["monitorColor"], "#00ff00")
        self.assertEqual(merged["monitorFontSize"], 28)     # 方案完整覆盖 16 键
        self.assertEqual(merged["monitorFields"],
                         PROFILE_DEFAULTS["monitor_fields"])
        self.assertEqual(merged["fpsStyle"], "auto")
        self.assertEqual(merged["port"], 8555)
        self.assertEqual(merged["latencyMs"], 60)
        self.assertNotIn("device_profiles", merged)
        self.assertNotIn("device_profile_version", merged)
        self.assertNotIn("monitor_color", merged)
        self.assertNotIn("monitor_font_size", merged)

        # 无方案设备：snake base 被转成 camel，监控值保持全局原值
        plain = self.store.effective_settings(cid(99), snake_base)
        self.assertEqual(plain["monitorColor"], "#111111")
        self.assertEqual(plain["monitorFontSize"], 30)
        self.assertEqual(plain["monitorFields"], "cpu,gpu")
        self.assertEqual(plain["fpsStyle"], "auto")
        self.assertEqual(plain["port"], 8555)
        self.assertEqual(plain["latencyMs"], 60)
        self.assertNotIn("monitor_color", plain)
        self.assertNotIn("device_profiles", plain)
        self.assertNotIn("device_profile_version", plain)

    def test_base_none_and_settings_instance(self):
        self.settings.update({"monitor_color": "#abcdef", "fps_style": "short"})
        self.save(cid(1), "P", "A", {"monitorColor": "#ff0000"})
        merged = self.store.effective_settings(cid(1))
        self.assertEqual(merged["monitorColor"], "#ff0000")
        self.assertEqual(merged["fpsStyle"], "short")       # 未覆盖键取全局
        self.assertEqual(merged["monitorFontSize"], 36)
        self.assertNotIn("device_profiles", merged)
        self.assertNotIn("deviceProfileVersion", merged)

        merged2 = self.store.effective_settings(cid(1), self.settings)
        self.assertEqual(merged2["monitorColor"], "#ff0000")
        self.assertEqual(merged2["port"], self.settings.get("port"))
        self.assertNotIn("device_profiles", merged2)
        self.assertEqual(self.settings.get("monitor_color"), "#abcdef")


# ---------------------------------------------------------------------------
# 5. 持久化 / 损坏容错 / 迁移
# ---------------------------------------------------------------------------

class PersistenceAndResilienceTest(BaseCase):
    def test_persistence_across_reopen(self):
        self.save(cid(1), "Alpha", "Android 14", {
            "monitorColor": "#112233", "monitorFontSize": 55,
            "monitorFields": "cpu,fps", "fpsStyle": "cruise",
            "fpsCustomNoGame": "no game",
        })
        self.save(cid(2), "Beta", "iOS 18", {"monitorFontSize": 40})
        before = self.store.list_profiles(include_settings=True)

        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw.get("device_profile_version"), 1)
        self.assertIn(cid(1), raw.get("device_profiles", {}))
        stored = raw["device_profiles"][cid(1)]
        self.assertEqual(stored["clientId"], cid(1))
        self.assertEqual(stored["name"], "Alpha")
        self.assertEqual(stored["os"], "Android 14")
        self.assertIn("updatedAt", stored)
        self.assertEqual(stored["settings"]["monitor_color"], "#112233")
        self.assertEqual(stored["settings"]["fps_style"], "cruise")

        # 重新打开 Settings + 新 store：数据仍在、顺序/设置一致
        reopened_settings = Settings(self.path)
        reopened = DeviceProfileStore(reopened_settings)
        self.assertEqual(reopened.count(), 2)
        self.assertEqual(reopened.list_profiles(include_settings=True), before)
        again = reopened.get(cid(1))
        self.assertEqual(again["name"], "Alpha")
        self.assertEqual(again["settings"]["monitorFontSize"], 55)
        self.assertEqual(again["settings"]["fpsCustomNoGame"], "no game")
        # 重开后可继续正常更新/删除/新增
        self.assertTrue(reopened.save(cid(3), "Gamma", "Win", {})["ok"])
        self.assertTrue(reopened.delete(cid(2)))
        self.assertEqual(reopened.count(), 2)

        # 全局设置与方案共存、互不覆盖
        reopened_settings.update({"language": "en-US"})
        final = Settings(self.path)
        self.assertEqual(final.get("language"), "en-US")
        self.assertEqual(DeviceProfileStore(final).count(), 2)

    def test_device_profiles_not_in_as_dict(self):
        self.save(cid(1), "Alpha", "Android", {"monitorFontSize": 50})
        exposed = self.settings.as_dict()
        self.assertNotIn("device_profiles", exposed)
        self.assertNotIn("device_profile_version", exposed)
        for key in FPS_KEYS:
            self.assertIn(key, exposed)
        for key in MONITOR_KEYS:
            self.assertIn(key, exposed)
        # 方案不改变全局设置
        self.assertEqual(exposed["monitor_color"], "#00e5ff")
        self.assertEqual(exposed["monitor_font_size"], 36)
        self.assertEqual(exposed["fps_style"], "auto")
        # 重新构造的 Settings.as_dict 同样不含方案
        self.assertNotIn("device_profiles", Settings(self.path).as_dict())

    def test_settings_defaults_include_fps_and_storage_keys(self):
        fresh_path = self.tmpdir / "fresh.json"
        st = Settings(fresh_path)
        self.assertEqual(st.get("monitor_fields"), "cpu,gpu,ram,net,fans,clocks,fps")
        self.assertEqual(st.get("fps_style"), "auto")
        for key in ("fps_custom_enabled", "fps_custom_no_game_enabled",
                    "fps_custom_probing_enabled", "fps_custom_blocked_enabled"):
            self.assertIs(st.get(key), False, key)
        for key in ("fps_custom_no_game", "fps_custom_probing",
                    "fps_custom_blocked", "fps_custom_active"):
            self.assertEqual(st.get(key), "", key)
        self.assertEqual(st.get("device_profiles"), {})
        self.assertEqual(st.get("device_profile_version"), 1)
        for key in FPS_KEYS + ("device_profiles", "device_profile_version"):
            self.assertIn(key, DEFAULTS, key)
        # 未保存方案的 fresh 配置不污染 DEFAULTS 里的共享 dict
        self.assertEqual(DEFAULTS["device_profiles"], {})
        self.assertEqual(st.data["device_profiles"], {})
        self.assertIsNot(st.data["device_profiles"], DEFAULTS["device_profiles"])

    def test_legacy_config_migration_adds_fps_once(self):
        old_path = self.tmpdir / "old.json"
        old_path.write_text(json.dumps({
            "pair_code": "1234",
            "monitor_fields": "cpu,gpu,ram",
            "mic_aec_ver": 2,
        }), encoding="utf-8")
        st = Settings(old_path)
        self.assertEqual(st.get("monitor_fields"), "cpu,gpu,ram,fps")
        self.assertEqual(st.get("device_profile_version"), 1)
        raw = json.loads(old_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["monitor_fields"], "cpu,gpu,ram,fps")
        self.assertEqual(raw["device_profile_version"], 1)

        # 已有 version=1 后，用户主动取消 fps 不应被重新加回
        st2 = Settings(old_path)
        st2.set("monitor_fields", "cpu,gpu")
        st3 = Settings(old_path)
        self.assertEqual(st3.get("monitor_fields"), "cpu,gpu")

        # 旧配置里空 monitor_fields 也会补 fps
        old2 = self.tmpdir / "old2.json"
        old2.write_text(json.dumps({"pair_code": "1234", "monitor_fields": "",
                                    "mic_aec_ver": 2}), encoding="utf-8")
        self.assertEqual(Settings(old2).get("monitor_fields"), "fps")

        # 旧配置缺 monitor_fields 时用新默认（含 fps）
        old3 = self.tmpdir / "old3.json"
        old3.write_text(json.dumps({"pair_code": "1234", "mic_aec_ver": 2}),
                        encoding="utf-8")
        self.assertEqual(Settings(old3).get("monitor_fields"),
                         "cpu,gpu,ram,net,fans,clocks,fps")

    def test_store_corrupt_top_level_types_tolerated(self):
        for bad in (["x"], "text", 123, None, {"bad id!": {"a": 1},
                                              cid(1): "not-a-dict"}):
            path = self.tmpdir / ("bad-%s.json" % abs(hash(repr(bad))))
            cfg = {"pair_code": "1234", "mic_aec_ver": 2,
                   "device_profiles": bad, "device_profile_version": 1}
            path.write_text(json.dumps(cfg), encoding="utf-8")
            st = Settings(path)
            store = DeviceProfileStore(st)
            self.assertEqual(store.count(), 0, repr(bad))
            self.assertEqual(store.list_profiles(), [])
            self.assertIsNone(store.get(cid(1)))
            self.assertFalse(store.is_full())
            r = store.save(cid(1), "Recovered", "Android", {"monitorFontSize": 40})
            self.assertTrue(r["ok"], repr(bad))
            self.assertEqual(r["count"], 1)
            # 写回后配置结构恢复为合法 dict
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(raw["device_profiles"], dict)
            self.assertIn(cid(1), raw["device_profiles"])

    def test_store_mixed_corrupt_entries_normalized(self):
        cfg = {
            "pair_code": "1234", "mic_aec_ver": 2, "device_profile_version": 1,
            "device_profiles": {
                "bad id!": {"name": "x", "settings": {}},
                "short": {"name": "x", "settings": {}},
                "x" * 70: {"name": "x", "settings": {}},
                "not-a-dict-entry": "whatever",
                cid(1): {
                    "clientId": "spoofed-id",          # 以 key 为准
                    "name": "  My\n\tPhone  ",
                    "os": "Android\n14",
                    "updatedAt": "123.5",
                    "settings": {
                        "monitor_color": "#FF0000",
                        "monitor_font_size": "999",
                        "monitor_fields": ["CPU", "gpu", "fps", "bogus"],
                        "fps_style": "cruise",
                        "fps_custom_no_game": "待机中",
                        "fps_custom_garbage": "x",
                        "port": 9999,
                        "autostart": True,
                    },
                },
                cid(2): {
                    "name": "",
                    "updated_at": 55,
                    "settings": "broken",               # 非 dict → 默认值
                },
                cid(3): {"name": 123, "os": ["x"], "updatedAt": "nan",
                         "settings": None},
            },
        }
        self.path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        store = DeviceProfileStore(Settings(self.path))
        self.assertEqual(store.count(), 3)
        p1 = store.get(cid(1))
        self.assertEqual(p1["clientId"], cid(1))         # key 为准，不信任内嵌 clientId
        self.assertEqual(p1["name"], "My Phone")
        self.assertEqual(p1["os"], "Android 14")
        self.assertEqual(p1["updatedAt"], 123.5)
        self.assertEqual(p1["settings"]["monitorColor"], "#ff0000")
        self.assertEqual(p1["settings"]["monitorFontSize"], 96)
        self.assertEqual(p1["settings"]["monitorFields"], "cpu,gpu,fps")
        self.assertEqual(p1["settings"]["fpsStyle"], "cruise")
        self.assertEqual(p1["settings"]["fpsCustomNoGame"], "待机中")
        self.assertNotIn("fpsCustomGarbage", p1["settings"])
        self.assertNotIn("port", p1["settings"])
        self.assertNotIn("autostart", p1["settings"])
        self.assertEqual(set(p1["settings"]), set(CAMEL_KEYS))

        p2 = store.get(cid(2))
        self.assertEqual(p2["name"], "设备")
        self.assertEqual(p2["updatedAt"], 55)
        self.assertEqual(p2["settings"], {
            PROFILE_CAMEL[k]: PROFILE_DEFAULTS[k] for k in PROFILE_KEYS})
        p3 = store.get(cid(3))
        self.assertEqual(p3["name"], "123")
        self.assertEqual(p3["os"], "")
        self.assertEqual(p3["updatedAt"], 0)
        self.assertIsNone(store.get("bad id!"))
        self.assertIsNone(store.get("short"))
        self.assertEqual([x["clientId"] for x in store.list_profiles()],
                         [cid(1), cid(2), cid(3)])

    def test_over_limit_config_keeps_latest_five(self):
        profiles = {}
        for i in range(1, 8):
            profiles["extra-client-%d" % i] = {
                "clientId": "extra-client-%d" % i,
                "name": "Extra %d" % i,
                "os": "OS",
                "updatedAt": i * 10.0,
                "settings": {"monitor_font_size": 30 + i},
            }
        cfg = {"pair_code": "1234", "mic_aec_ver": 2,
               "device_profile_version": 1, "device_profiles": profiles}
        self.path.write_text(json.dumps(cfg), encoding="utf-8")
        store = DeviceProfileStore(Settings(self.path))
        self.assertEqual(store.count(), 5)
        listed = store.list_profiles()
        self.assertEqual([x["name"] for x in listed],
                         ["Extra 7", "Extra 6", "Extra 5", "Extra 4", "Extra 3"])
        self.assertIsNone(store.get("extra-client-1"))
        self.assertIsNone(store.get("extra-client-2"))
        self.assertTrue(store.is_full())
        # 第 6 台新设备被拒绝（即使文件里原本有 7 台）
        r = store.save("extra-client-8", "Extra 8", "OS", {})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "profile_limit")
        self.assertEqual(r["count"], 5)
        # 删除一台后持久化的是“最近 5 台”的裁剪结果
        self.assertTrue(store.delete("extra-client-3"))
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(raw["device_profiles"]), 4)
        self.assertNotIn("extra-client-1", raw["device_profiles"])
        self.assertIn("extra-client-7", raw["device_profiles"])

    def test_corrupt_json_file_does_not_crash(self):
        self.path.write_text("{not valid json", encoding="utf-8")
        st = Settings(self.path)
        store = DeviceProfileStore(st)
        self.assertEqual(store.count(), 0)
        r = store.save(cid(1), "Recovered", "Android", {"monitorFontSize": 45})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["count"], 1)
        reopened = DeviceProfileStore(Settings(self.path))
        self.assertEqual(reopened.count(), 1)
        self.assertEqual(reopened.get(cid(1))["settings"]["monitorFontSize"], 45)

    def test_corrupt_individual_settings_values_do_not_crash_save(self):
        r = self.save(cid(1), "P", "A", {
            "monitor_font_size": "NaN",
            "monitor_color": ["#fff"],
            "monitor_fields": {"x": 1},
            "monitor_layout": 5,
            "fps_style": {"a": "b"},
            "fps_custom_enabled": None,
            "fps_custom_no_game": {"x": 1},
            "fps_custom_probing": 12.5,
        })
        self.assertTrue(r["ok"], r)
        s = r["profile"]["settings"]
        self.assertEqual(s["monitorFontSize"], 36)
        self.assertEqual(s["monitorColor"], "#00e5ff")
        self.assertEqual(s["monitorFields"], PROFILE_DEFAULTS["monitor_fields"])
        self.assertEqual(s["monitorLayout"], "grid")
        self.assertEqual(s["fpsStyle"], "auto")
        self.assertEqual(s["fpsCustomEnabled"], False)
        self.assertEqual(s["fpsCustomNoGame"], "")
        self.assertEqual(s["fpsCustomProbing"], "12.5")


# ---------------------------------------------------------------------------
# 6. 并发
# ---------------------------------------------------------------------------

class ConcurrencyTest(BaseCase):
    def test_concurrent_saves_never_exceed_five(self):
        writers = 12

        def worker(i):
            barrier.wait()
            return self.store.save("race-client-%02d" % i, "Race %d" % i,
                                   "Android", {"monitorFontSize": 20 + i})

        barrier = threading.Barrier(writers)
        with ThreadPoolExecutor(max_workers=writers) as pool:
            results = list(pool.map(worker, range(writers)))

        ok = [r for r in results if r["ok"]]
        full = [r for r in results if not r["ok"] and r["code"] == "profile_limit"]
        self.assertEqual(len(ok), 5, results)
        self.assertEqual(len(full), 7, results)
        for r in full:
            self.assertEqual(r["status"], 409)
            self.assertEqual(r["error"], FULL_ERROR)
            self.assertIn("5", r["error"])
        self.assertEqual(self.store.count(), 5)
        self.assertEqual(len(self.store.list_profiles()), 5)
        stored_ids = {x["clientId"] for x in self.store.list_profiles()}
        ok_ids = {r["profile"]["clientId"] for r in ok}
        self.assertEqual(stored_ids, ok_ids)

        # 重开配置：仍只有 5 台，且就是成功的 5 台
        reopened = DeviceProfileStore(Settings(self.path))
        self.assertEqual(reopened.count(), 5)
        self.assertEqual({x["clientId"] for x in reopened.list_profiles()}, ok_ids)

        # 满员后并发更新已有 5 台全部成功且不增槽
        stored_ids = sorted(stored_ids)

        def updater(i):
            barrier2.wait()
            return self.store.save(stored_ids[i], "Upd %d" % i, "OS",
                                   {"monitorFontSize": 60 + i})

        barrier2 = threading.Barrier(5)
        with ThreadPoolExecutor(max_workers=5) as pool:
            updates = list(pool.map(updater, range(5)))
        self.assertTrue(all(r["ok"] for r in updates), updates)
        self.assertEqual({r["profile"]["clientId"] for r in updates}, set(stored_ids))
        self.assertEqual(self.store.count(), 5)

    def test_concurrent_readers_and_writers(self):
        errors = []
        stop = threading.Event()

        def reader():
            try:
                while not stop.is_set():
                    c = self.store.count()
                    items = self.store.list_profiles()
                    if c > 5 or len(items) > 5:
                        errors.append((c, len(items)))
            except Exception as exc:     # pragma: no cover - 失败时记录
                errors.append(repr(exc))

        readers = [threading.Thread(target=reader) for _ in range(3)]
        for t in readers:
            t.start()
        try:
            def writer(i):
                return self.store.save("conc-writer-%02d" % i, "W%d" % i, "OS",
                                       {"monitorFontSize": 30 + i})
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(writer, range(14)))
        finally:
            stop.set()
            for t in readers:
                t.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for r in results if r["ok"]), 5)
        self.assertEqual(self.store.count(), 5)

    def test_concurrent_duplicate_saves_same_client(self):
        barrier = threading.Barrier(6)

        def worker(i):
            barrier.wait()
            return self.store.save(cid(1), "Same %d" % i, "OS",
                                   {"monitorFontSize": 30 + i})

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(worker, range(6)))
        self.assertTrue(all(r["ok"] for r in results), results)
        self.assertEqual(self.store.count(), 1)
        self.assertEqual(len(self.store.list_profiles()), 1)
        self.assertEqual(self.store.get(cid(1))["clientId"], cid(1))


# ---------------------------------------------------------------------------
# 7. 模块级默认 store（app.py 的调用方式）
# ---------------------------------------------------------------------------

class ModuleLevelApiTest(BaseCase):
    def test_init_save_get_list_delete_effective(self):
        store = init(self.settings)
        self.assertIs(store, device_profiles.get_store())

        r = module_save(cid(1), "Module One", "Android 14",
                        {"monitorColor": "#00ff00", "monitorFontSize": 50})
        self.assertTrue(r["ok"], r)
        self.assertEqual(module_get(cid(1))["name"], "Module One")
        self.assertTrue(device_profiles.touch(cid(1)))
        self.assertEqual(device_profiles.count(), 1)
        self.assertTrue(device_profiles.has(cid(1)))
        self.assertFalse(device_profiles.is_full())
        self.assertEqual(device_profiles.remaining(), 4)
        self.assertEqual(device_profiles.list_profiles()[0]["clientId"], cid(1))
        self.assertEqual(device_profiles.list()[0]["clientId"], cid(1))   # __getattr__ 兼容
        self.assertEqual(device_profiles.list(include_settings=True)[0]
                         ["settings"]["monitorFontSize"], 50)

        merged = effective_settings(cid(1), {"port": 8555, "monitorColor": "#111111"})
        self.assertEqual(merged["monitorColor"], "#00ff00")
        self.assertEqual(merged["port"], 8555)

        # 保存进同一个 Settings 实例（不是另一份缓存）
        self.assertEqual(self.settings.get("device_profile_version"), 1)
        self.assertEqual(self.settings.get("device_profiles")[cid(1)]["name"],
                         "Module One")
        self.assertTrue(module_get(cid(1), camel=False)["settings"]["monitor_color"],
                        "#00ff00")

        self.assertTrue(device_profiles.delete(cid(1)))
        self.assertEqual(device_profiles.count(), 0)
        self.assertIsNone(module_get(cid(1)))

    def test_reset_store_clears_binding(self):
        init(self.settings)
        module_save(cid(1), "A", "OS", {})
        self.assertEqual(device_profiles.count(), 1)
        reset_store()
        # reset 后再调模块函数会按默认路径懒创建；此处仅验证 reset 本身不报错
        # 并重新 init 到临时配置仍可用（避免测试触碰真实 config.json 的进一步读写）
        init(self.settings)
        self.assertEqual(device_profiles.count(), 1)
        with self.assertRaises(AttributeError):
            device_profiles.no_such_attribute


# ---------------------------------------------------------------------------
# 8. Settings 存储默认键 / 旧配置迁移 / 配置损坏容错（settings.py 的最小改动）
# ---------------------------------------------------------------------------

class SettingsStorageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="deeplink-profiles-settings-")
        self.tmpdir = Path(self._tmp.name)
        reset_store()

    def tearDown(self):
        reset_store()
        self._tmp.cleanup()

    def test_defaults_and_as_dict_whitelist(self):
        # 存储键与 16 个方案可调键都在 DEFAULTS 里，且默认值正确
        self.assertEqual(DEFAULTS["device_profiles"], {})
        self.assertEqual(DEFAULTS["device_profile_version"], 1)
        self.assertEqual(DEFAULTS["monitor_fields"],
                         "cpu,gpu,ram,net,fans,clocks,fps")
        for key in PROFILE_KEYS:
            self.assertIn(key, DEFAULTS, key)
        self.assertEqual(set(FPS_KEYS), {
            "fps_style", "fps_custom_enabled", "fps_custom_no_game_enabled",
            "fps_custom_probing_enabled", "fps_custom_blocked_enabled",
            "fps_custom_no_game", "fps_custom_probing", "fps_custom_blocked",
            "fps_custom_active"})
        # as_dict 暴露 16 个监控/FPS 键（snake），但不泄露存储键
        exposed = Settings(self.tmpdir / "expose.json").as_dict()
        for key in PROFILE_KEYS:
            self.assertIn(key, exposed, key)
        self.assertNotIn("device_profiles", exposed)
        self.assertNotIn("device_profile_version", exposed)
        # DEFAULTS 里的可变默认值不会被 Settings 实例或模块写入污染
        self.assertEqual(DEFAULTS["device_profiles"], {})
        self.assertEqual(Settings(self.tmpdir / "a.json").get("device_profiles"), {})

    def test_legacy_config_migrates_monitor_fields_once(self):
        path = self.tmpdir / "legacy.json"
        path.write_text(json.dumps({
            "pair_code": "1234",
            "monitor_fields": "cpu,gpu,ram,net,fans,clocks",
            "monitor_font_size": 42,
            "fps_style": "space",
        }), encoding="utf-8")
        s = Settings(path)
        self.assertEqual(s.get("monitor_fields"), "cpu,gpu,ram,net,fans,clocks,fps")
        self.assertEqual(s.get("monitor_font_size"), 42)
        self.assertEqual(s.get("fps_style"), "space")
        self.assertEqual(s.get("device_profile_version"), 1)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["monitor_fields"], "cpu,gpu,ram,net,fans,clocks,fps")
        self.assertEqual(raw["device_profile_version"], 1)

        # 迁移只发生一次：之后用户主动去掉 fps 不会在下次启动被加回来
        raw["monitor_fields"] = "cpu,gpu"
        path.write_text(json.dumps(raw), encoding="utf-8")
        s2 = Settings(path)
        self.assertEqual(s2.get("monitor_fields"), "cpu,gpu")

    def test_legacy_config_with_fps_list_untouched(self):
        path = self.tmpdir / "hasfps.json"
        path.write_text(json.dumps({
            "pair_code": "1234",
            "monitor_fields": ["cpu", "fps", "gpu"],
        }), encoding="utf-8")
        s = Settings(path)
        self.assertEqual(s.get("monitor_fields"), "cpu,fps,gpu")
        self.assertEqual(s.get("device_profile_version"), 1)

    def test_corrupt_config_tolerated_and_profiles_still_work(self):
        path = self.tmpdir / "bad.json"
        path.write_text("{ this is not json", encoding="utf-8")
        s = Settings(path)                      # 不抛异常
        self.assertEqual(s.get("device_profiles"), {})
        self.assertTrue((self.tmpdir / "bad.json.bad").exists())
        store = DeviceProfileStore(s)
        r = store.save(cid(1), "Phone", "Android", {"monitorFontSize": 44})
        self.assertTrue(r["ok"], r)
        self.assertEqual(store.count(), 1)
        reopened = Settings(path)
        self.assertEqual(DeviceProfileStore(reopened).count(), 1)

    def test_profile_roundtrip_reload_and_delete_persist(self):
        path = self.tmpdir / "profiles.json"
        s = Settings(path)
        store = DeviceProfileStore(s)
        store.save(cid(1), "One", "Android 14",
                   {"monitorColor": "#112233", "monitorFontSize": 60,
                    "fpsStyle": "custom", "fpsCustomNoGame": "等我"})
        store.save(cid(2), "Two", "iOS 18", {"monitorFontSize": 28})
        # 存储键不进 as_dict
        exposed = s.as_dict()
        self.assertNotIn("device_profiles", exposed)
        self.assertNotIn("device_profile_version", exposed)
        # 重开 Settings（模拟重启），方案仍在且值完整
        reopened = Settings(path)
        store2 = DeviceProfileStore(reopened)
        self.assertEqual(store2.count(), 2)
        p1 = store2.get(cid(1))
        self.assertEqual(p1["name"], "One")
        self.assertEqual(p1["settings"]["monitorFontSize"], 60)
        self.assertEqual(p1["settings"]["fpsStyle"], "custom")
        self.assertEqual(p1["settings"]["fpsCustomNoGame"], "等我")
        self.assertTrue(store2.delete(cid(2)))
        # 删除也持久化，重开仍是 1 台
        store3 = DeviceProfileStore(Settings(path))
        self.assertEqual(store3.count(), 1)
        self.assertIsNone(store3.get(cid(2)))
        self.assertIsNotNone(store3.get(cid(1)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
