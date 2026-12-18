# -*- coding: utf-8 -*-
"""v1.40 性能/安全契约回归测试（无界面；隔离临时数据目录）。

    .venv\\Scripts\\python.exe -X utf8 tests\\server_140_test.py

覆盖：
- 轻量 /api/state?light=1：不触发状态子进程、不枚举音频；
- /api/status?live=1 启动独立状态子进程并返回真实快照；
- 无 full 租约时停止状态采集不阻塞事件循环；
- Origin 校验：跨站 POST 拒绝、同源/无 Origin 放行；
- 监控自定义设置的校验与持久化；
- 音频设备枚举缓存；
- 端口切换后延迟关闭旧监听；
- 监控自定义默认值与旧配置补齐。
"""
import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="deeplink-server140-")
os.environ["DEEPLINK_DATA_DIR"] = _TMP
os.environ["DEEPLINK_DISABLE_LHM"] = "1"
os.environ["DEEPLINK_SENSOR_HELPER_FILE"] = os.path.join(_TMP, "no-sensor-helper.json")

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

from server.app import Server  # noqa: E402
import server.audio_devices as audio_devices  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def main():
    port = free_port()
    server = Server()
    server.settings.update({"port": port, "pairing_enabled": False})
    app = server.build_app()
    runner = web.AppRunner(app, handle_signals=False)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    base = "http://127.0.0.1:%d" % port
    try:
        async with aiohttp.ClientSession() as session:
            # 1. 轻量状态
            print("== 1. 轻量状态接口 ==")
            async with session.get(base + "/api/state?light=1") as r:
                data = await r.json()
            check("light 返回 200", r.status == 200, r.status)
            check("light.status 为 null", data.get("status") is None)
            check("light.audio 为 null", data.get("audio") is None)
            settings = data.get("settings") or {}
            check("监控字号默认 36", settings.get("monitorFontSize") == 36,
                  settings.get("monitorFontSize"))
            check("监控字段默认", settings.get("monitorFields") ==
                  "cpu,gpu,ram,net,fans,clocks,fps", settings.get("monitorFields"))
            check("监控布局默认 grid", settings.get("monitorLayout") == "grid")
            check("监控位置默认 center", settings.get("monitorPosition") == "center")
            check("监控对齐默认 center", settings.get("monitorAlign") == "center")
            check("监控电量来源默认手机", settings.get("monitorBatterySource") == "phone",
                  settings.get("monitorBatterySource"))
            check("light 不创建状态子进程", server._status_client is None)
            check("light 不标记重型组件", server._heavy_used is False)
            check("light 不创建运行时", server._runtime is None)

            # 2. 传感器/状态按需子进程
            print("== 2. 按需状态子进程与快照 ==")
            status = None
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                async with session.get(base + "/api/status?live=1") as r:
                    body = await r.json()
                if r.status == 200 and body.get("status"):
                    status = body["status"]
                    break
                await asyncio.sleep(0.25)
            check("live 状态返回真实快照", isinstance(status, dict) and bool(status),
                  list(status or {}))
            client = server._status_client
            check("状态客户端已创建", client is not None)
            check("主进程未导入 LHM", "clr" not in sys.modules)
            proc = getattr(client, "_proc", None) if client is not None else None
            check("状态子进程运行中", proc is not None and proc.poll() is None)
            data2 = server._state_payload(full=True)
            check("full 状态附带当前快照", isinstance(data2.get("status"), dict))

            print("== 3. 非阻塞停止状态采集 ==")
            server._explicit_full_until = 0.0
            t0 = time.monotonic()
            server.sync_media_lifecycle()
            dt = time.monotonic() - t0
            check("sync_media_lifecycle 不被子进程停止阻塞", dt < 0.5, round(dt, 3))
            check("状态客户端已摘除", server._status_client is None)
            end = time.monotonic() + 10.0
            while proc is not None and proc.poll() is None and time.monotonic() < end:
                await asyncio.sleep(0.1)
            check("状态子进程在后台退出", proc is None or proc.poll() is not None,
                  proc.poll() if proc is not None else None)

            # 4. Origin 校验
            print("== 4. Origin / CSRF 校验 ==")
            async with session.post(base + "/api/settings",
                                    json={"monitorLayout": "list"},
                                    headers={"Origin": "http://evil.example"}) as r:
                evil_status = r.status
                evil_body = await r.json()
            check("跨站 Origin POST 返回 403", evil_status == 403, evil_body)
            async with session.post(base + "/api/settings",
                                    json={"monitorLayout": "list"},
                                    headers={"Origin": base}) as r:
                same_status = r.status
            check("同源 Origin POST 放行", same_status == 200, same_status)
            async with session.post(base + "/api/settings",
                                    json={"monitorLayout": "grid"}) as r:
                no_status = r.status
            check("无 Origin POST 放行", no_status == 200, no_status)

            # 5. 监控/刷新设置校验与持久化
            print("== 5. 监控自定义与刷新频率设置 ==")
            body = {
                "monitor_font_size": 500,
                "monitor_fields": ["cpu", "gpu", "fans", "bogus", "cpu"],
                "monitorLayout": "LIST",
                "monitorPosition": "bottom",
                "monitorAlign": "right",
                "monitorBatterySource": "PC",
                "statusInterval": 5,
            }
            async with session.post(base + "/api/settings", json=body) as r:
                saved = await r.json()
            st = saved.get("settings") or {}
            check("字号越界收敛到 96", st.get("monitorFontSize") == 96,
                  st.get("monitorFontSize"))
            check("字段去重白名单过滤",
                  st.get("monitorFields") == "cpu,gpu,fans", st.get("monitorFields"))
            check("布局小写化", st.get("monitorLayout") == "list",
                  st.get("monitorLayout"))
            check("位置 bottom", st.get("monitorPosition") == "bottom")
            check("对齐 right", st.get("monitorAlign") == "right")
            check("电量来源小写化 pc", st.get("monitorBatterySource") == "pc",
                  st.get("monitorBatterySource"))
            check("刷新间隔 5 秒", st.get("statusInterval") == 5,
                  st.get("statusInterval"))
            async with session.post(base + "/api/settings",
                                    json={"statusInterval": 999}) as r:
                over = await r.json()
            check("刷新间隔上限 60", (over.get("settings") or {}).get("statusInterval") == 60,
                  (over.get("settings") or {}).get("statusInterval"))
            cfg = json.loads((Path(_TMP) / "config.json").read_text(encoding="utf-8"))
            check("设置已写盘",
                  cfg.get("monitor_font_size") == 96 and
                  cfg.get("monitor_fields") == "cpu,gpu,fans" and
                  cfg.get("monitor_layout") == "list" and
                  cfg.get("monitor_position") == "bottom" and
                  cfg.get("monitor_align") == "right" and
                  cfg.get("monitor_battery_source") == "pc")
            async with session.post(base + "/api/settings",
                                    json={"monitorBatterySource": "bogus"}) as r:
                bad = await r.json()
            check("电量来源非法值回 phone",
                  (bad.get("settings") or {}).get("monitorBatterySource") == "phone",
                  (bad.get("settings") or {}).get("monitorBatterySource"))
            async with session.post(base + "/api/settings",
                                    json={"statusInterval": 1}) as r:
                await r.json()

        # 6. 音频枚举缓存
        print("== 6. 音频设备枚举缓存 ==")
        fake_outs = [{"id": "out-1", "name": "F24G30F (AMD High Definition Audio Device)"},
                     {"id": "out-2", "name": "Realtek High Definition Audio"}]
        server.settings.set("monitor_target", "out-1")
        warn = server._audio_payload(outs=fake_outs, ins=[]).get("monitorWarning")
        check("显示器音频给出试听提示", bool(warn) and "显示器" in warn, warn)
        server.settings.set("monitor_target", "out-2")
        warn2 = server._audio_payload(outs=fake_outs, ins=[]).get("monitorWarning")
        check("普通扬声器无试听提示", not warn2, warn2)
        server.settings.set("monitor_target", "auto")
        calls = {"out": 0, "in": 0}
        out_fn, in_fn = audio_devices.list_outputs, audio_devices.list_inputs
        try:
            def fake_out():
                calls["out"] += 1
                return [{"id": "out-1"}]

            def fake_in():
                calls["in"] += 1
                return [{"id": "in-1"}]
            audio_devices.list_outputs, audio_devices.list_inputs = fake_out, fake_in
            server._audio_enum_cache = None
            server._enum_audio()
            server._enum_audio()
            check("TTL 内只枚举一次",
                  calls == {"out": 1, "in": 1}, calls)
            server._audio_enum_cache = (time.monotonic() - 10.0, [], [])
            server._enum_audio()
            check("缓存过期后重新枚举",
                  calls == {"out": 2, "in": 2}, calls)
        finally:
            audio_devices.list_outputs, audio_devices.list_inputs = out_fn, in_fn
            server._audio_enum_cache = None

        # 7. 旧监听延迟关闭
        print("== 7. 端口切换后旧监听关闭 ==")

        class FakeSite:
            stopped = False

            async def stop(self):
                self.stopped = True
        fake = FakeSite()
        old_key = (port + 50, False)
        server._sites[old_key] = fake
        server.settings.update({"port": port + 2})
        server.https_port = None
        server._schedule_close_stale_sites({old_key}, delay=0.3)
        check("旧监听在延迟前保留", not fake.stopped)
        await asyncio.sleep(0.7)
        check("旧监听在延迟后关闭", fake.stopped)
        check("旧监听从登记表移除", old_key not in server._sites)

        # 8. 空闲回收只在真的没人用时发生（否则页面重连会形成重启循环）
        print("== 8. 空闲回收保护 ==")
        server.set_reclaim_handler(lambda: None)
        server._heavy_used = True
        server._explicit_full_until = 0.0
        server._status_client = None
        server._runtime = None
        server._cam = None
        server.devices.clear()
        server._observers.clear()
        check("完全空闲时允许回收", server._idle_reclaim_allowed() is True)
        observer = object()
        server._observers[id(observer)] = observer
        check("PC 控制台页面在线时不回收", server._idle_reclaim_allowed() is False)
        server._observers.clear()

        class _Peer:
            legacy = False
            features = {"monitor": True}

        server.devices["dev"] = _Peer()
        check("任何设备仍在线时不回收", server._idle_reclaim_allowed() is False)
        server.devices.clear()
        server.set_reclaim_handler(None)
    finally:
        await runner.cleanup()
        leftovers = [t for t in asyncio.all_tasks()
                     if t is not asyncio.current_task() and not t.done()]
        for t in leftovers:
            t.cancel()
        if leftovers:
            await asyncio.gather(*leftovers, return_exceptions=True)

    print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    code = 1
    try:
        code = asyncio.run(main())
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
