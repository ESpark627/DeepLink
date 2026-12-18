# -*- coding: utf-8 -*-
"""PC 修改监控/FPS 设置时，调整对象跟随当前主控设备（专属方案）。
    .venv\\Scripts\\python.exe -X utf8 tests\\monitor_target_test.py
"""
import asyncio
import json
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="deeplink-monitor-target-")
os.environ["DEEPLINK_DATA_DIR"] = _TMP

from server import device_profiles as dp  # noqa: E402
from server.app import Server, _settings_camel  # noqa: E402
from server.settings import Settings  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


class Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


class Peer:
    def __init__(self, pid, client_id, connected_at):
        self.id = pid
        self.client_id = client_id
        self.connected_at = connected_at
        self.name = pid
        self.last_seen = connected_at
        self.send = self._send
        self.sent = []

    async def _send(self, msg):
        self.sent.append(msg)


async def main():
    cid_a = "device-aaaaaaaa"
    cid_b = "device-bbbbbbbb"
    cid_c = "device-cccccccc"
    srv = Server.__new__(Server)
    srv.settings = Settings(Path(_TMP) / "config.json")
    srv.settings.update({"device_mode": "multi", "monitor_font_size": 36,
                         "monitor_layout": "grid"})
    srv._apply_audio_settings = lambda: None
    srv._configure_status_worker = lambda: None
    srv._explicit_full_until = 0.0
    broadcasts = []

    async def broadcast():
        broadcasts.append(True)

    srv._broadcast_settings = broadcast
    srv.primary_id = "a"
    srv.devices = {"a": Peer("a", cid_a, 1), "b": Peer("b", cid_b, 2)}

    dp.save(cid_a, name="A", os="iOS", settings={"monitorFontSize": 20})
    dp.save(cid_b, name="B", os="iOS", settings={"monitorFontSize": 30})

    resp = await srv._h_settings_post(Req({"monitorFontSize": 48}))
    body = json.loads(resp.text)
    check("PC 修改字号返回成功", resp.status == 200 and body.get("ok"), body)
    check("全局字号更新为 48", srv.settings.get("monitor_font_size") == 48)
    check("当前主控 A 的方案同步为 48",
          dp.get(cid_a)["settings"]["monitorFontSize"] == 48,
          dp.get(cid_a)["settings"]["monitorFontSize"])
    check("非主控 B 的方案保持 30",
          dp.get(cid_b)["settings"]["monitorFontSize"] == 30,
          dp.get(cid_b)["settings"]["monitorFontSize"])
    a_eff = dp.effective_settings(cid_a, base=_settings_camel(srv.settings))
    check("A 的有效字号为 48",
          a_eff.get("monitorFontSize") == 48, a_eff.get("monitorFontSize"))

    srv.primary_id = "b"
    resp = await srv._h_settings_post(Req({"monitorLayout": "list"}))
    body = json.loads(resp.text)
    check("切换主控后修改布局成功", resp.status == 200 and body.get("ok"), body)
    check("新主控 B 的方案同步布局 list",
          dp.get(cid_b)["settings"]["monitorLayout"] == "list",
          dp.get(cid_b)["settings"]["monitorLayout"])
    check("旧主控 A 的方案布局不变",
          dp.get(cid_a)["settings"]["monitorLayout"] == "grid",
          dp.get(cid_a)["settings"]["monitorLayout"])
    check("主控切换后 A 字号仍为 48",
          dp.get(cid_a)["settings"]["monitorFontSize"] == 48)
    check("每次设置 POST 都广播", len(broadcasts) == 2, broadcasts)

    # 主控没有专属方案：不自动新建方案，走全局广播
    srv.devices["c"] = Peer("c", cid_c, 3)
    srv.primary_id = "c"
    before = dp.count()
    resp = await srv._h_settings_post(Req({"monitorFontSize": 60}))
    body = json.loads(resp.text)
    check("无方案主控修改成功", resp.status == 200 and body.get("ok"), body)
    check("不为无方案主控新建方案", dp.count() == before, dp.count())
    eff = dp.effective_settings(cid_c, base={"monitorFontSize": 60,
                                             "monitorColor": "#00e5ff"})
    check("无方案主控回退新全局字号 60",
          eff.get("monitorFontSize") == 60, eff.get("monitorFontSize"))
    check("既有两个方案未被破坏",
          dp.get(cid_a)["settings"]["monitorFontSize"] == 48 and
          dp.get(cid_b)["settings"]["monitorLayout"] == "list")

    # 非监控/FPS 设置不改动方案
    before_a = json.dumps(dp.get(cid_a)["settings"], sort_keys=True)
    srv.primary_id = "a"
    resp = await srv._h_settings_post(Req({"statusInterval": 2}))
    check("状态刷新间隔设置成功", resp.status == 200 and
          json.loads(resp.text).get("ok"))
    check("非监控设置不影响任何方案",
          json.dumps(dp.get(cid_a)["settings"], sort_keys=True) == before_a)

    # 旧设备（无 client_id）不报错
    srv.devices["legacy"] = Peer("legacy", "", 4)
    srv.primary_id = "legacy"
    resp = await srv._h_settings_post(Req({"fpsStyle": "tech"}))
    check("无 clientId 主控修改 FPS 成功", resp.status == 200 and
          json.loads(resp.text).get("ok"))

    print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
