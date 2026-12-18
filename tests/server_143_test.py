# -*- coding: utf-8 -*-
"""1.43 服务端契约回归：设备方案会话归属与 legacy 注册绑定。

    .venv\\\\Scripts\\\\python.exe -X utf8 tests\\\\server_143_test.py
"""
import os
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="deeplink-server143-")
os.environ["DEEPLINK_DATA_DIR"] = _TMP
os.environ["DEEPLINK_DISABLE_LHM"] = "1"
os.environ["DEEPLINK_SENSOR_HELPER_FILE"] = os.path.join(_TMP, "no-helper.json")

from server.app import Server  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


def fake_request(server, remote, token=None):
    cookies = {server._session_cookie_name(): token} if token else {}
    return types.SimpleNamespace(remote=remote, cookies=cookies)


def main():
    server = Server()
    server.settings.update({"pairing_enabled": True})
    cid = "device-aaaaaaaa"
    other = "device-bbbbbbbb"
    token = "session-143-token"
    now = time.time()
    server._sessions[token] = {"created": now, "last_seen": now, "client_id": ""}
    req = fake_request(server, "192.168.1.50", token)

    peer = types.SimpleNamespace(client_id="")
    bound = server._bind_device_client(peer, cid, req)
    check("bind 返回合法 clientId", bound == cid, bound)
    check("peer.client_id 绑定", peer.client_id == cid)
    check("会话绑定 client_id", server._sessions[token].get("client_id") == cid)
    check("远程会话可读写自己的方案", server._profile_owner_ok(req, cid))
    check("远程会话不能读写他人方案",
          not server._profile_owner_ok(req, other))
    check("本机任意方案可读写",
          server._profile_owner_ok(fake_request(server, "127.0.0.1"), other))
    check("无会话远程拒绝",
          not server._profile_owner_ok(fake_request(server, "192.168.1.50"), cid))

    server.settings.update({"pairing_enabled": False})
    check("关闭配对后远程可保存自己的方案",
          server._profile_owner_ok(fake_request(server, "192.168.1.50"), cid))
    server.settings.update({"pairing_enabled": True})

    peer2 = types.SimpleNamespace(client_id="keep")
    bound2 = server._bind_device_client(peer2, "bad id", req)
    check("非法 clientId 被拒绝并清空", bound2 == "" and peer2.client_id == "")
    check("非法 clientId 不污染会话绑定",
          server._sessions[token].get("client_id") == cid)

    # 欢迎/方案下发字段：本设备方案覆盖全局，未知设备回退全局
    base = {"monitorColor": "#00e5ff", "monitorFontSize": 36,
            "fpsStyle": "auto", "language": "auto"}
    res = server._welcome_profile_fields(cid, base)
    check("welcome 含 settings/monitorProfile/数量/上限",
          isinstance(res.get("settings"), dict) and
          "monitorProfile" in res and
          isinstance(res.get("deviceProfileCount"), int) and
          res.get("deviceProfilesMax") == 5, list(res.keys()))

    print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
