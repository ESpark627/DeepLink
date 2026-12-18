# -*- coding: utf-8 -*-
"""局域网 IP 候选与随机化回归测试。

不需要启动服务或连接网络：
    .venv\\Scripts\\python.exe -X utf8 tests\\lan_ip_test.py

覆盖：
- 有默认路由时只返回默认路由网卡的地址，虚拟网卡不进入候选；
- 无默认路由时回退到主机名解析出的非回环 IPv4；
- 主机名解析结果排除回环并去重；
- 对外展示 IP 与启动随机化只使用过滤后的地址。
"""
import socket
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import app  # noqa: E402

PASS = []
FAIL = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(("  [PASS] " if ok else "  [FAIL] ") + name +
          ((" :: " + str(detail)) if detail else ""))


class FakeSettings:
    def __init__(self, data):
        self.data = dict(data)

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class FakeRouteSocket:
    def __init__(self, ip):
        self.ip = ip
        self.closed = False

    def connect(self, _address):
        pass

    def getsockname(self):
        return self.ip, 0

    def close(self):
        self.closed = True


def test_default_route():
    print("== 1. 默认路由地址读取 ==")
    fake = FakeRouteSocket("192.168.31.250")
    with patch.object(app.socket, "socket", return_value=fake):
        check("默认路由 helper 返回默认路由 IPv4",
              app._default_route_ipv4() == "192.168.31.250",
              app._default_route_ipv4())
        check("读取后关闭临时 UDP socket", fake.closed)

    with patch.object(app.socket, "socket", return_value=FakeRouteSocket("127.0.0.1")):
        check("默认路由 helper 排除回环地址", app._default_route_ipv4() == "")
    with patch.object(app.socket, "socket", side_effect=OSError("no route")):
        check("读取默认路由失败时返回空串", app._default_route_ipv4() == "")


def test_hostname_ips():
    print("== 2. 主机名地址回退 ==")
    infos = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.31.250", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.31.250", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.17.1", 0)),
    ]
    with patch.object(app.socket, "getaddrinfo", return_value=infos):
        check("主机名地址排除回环并去重",
              app._hostname_ipv4s() == {"192.168.31.250", "192.168.17.1"},
              app._hostname_ipv4s())


def test_lan_ips_filtering():
    print("== 3. 候选地址过滤 ==")
    with patch.object(app, "_default_route_ipv4", return_value="192.168.31.250"), \
            patch.object(app, "_hostname_ipv4s",
                         return_value={"192.168.137.1", "192.168.17.1", "192.168.31.250"}):
        check("有默认路由时只返回默认路由网卡地址",
              app.lan_ips() == ["192.168.31.250"], app.lan_ips())

    with patch.object(app, "_default_route_ipv4", return_value=""), \
            patch.object(app, "_hostname_ipv4s",
                         return_value={"192.168.17.1", "192.168.31.250"}):
        check("无默认路由时回退到主机名地址并排序",
              app.lan_ips() == ["192.168.17.1", "192.168.31.250"],
              app.lan_ips())


def test_advertised_ips():
    print("== 4. 对外展示 IP ==")
    with patch.object(app, "lan_ips", return_value=["192.168.31.250"]):
        check("自动模式使用过滤后的地址列表",
              app.advertised_ips(FakeSettings({"public_ip": "auto"})) ==
              ["192.168.31.250"])
        check("手动选择当前地址时只展示该地址",
              app.advertised_ips(FakeSettings({"public_ip": "192.168.31.250"})) ==
              ["192.168.31.250"])
        check("手动保存的虚拟网卡地址自动回退到当前地址",
              app.advertised_ips(FakeSettings({"public_ip": "192.168.17.1"})) ==
              ["192.168.31.250"])


def test_randomize_startup():
    print("== 5. 启动随机化 ==")
    seen = []

    def choose(seq):
        seen.append(list(seq))
        return seq[0]

    settings = FakeSettings({
        "randomize_on_start": True, "public_ip": "auto",
        "port": 8555, "host": "0.0.0.0", "pair_code": "1111",
    })
    with patch.object(app, "_default_route_ipv4", return_value="192.168.31.250"), \
            patch.object(app, "_hostname_ipv4s",
                         return_value={"192.168.137.1", "192.168.17.1"}):
        with patch.object(app, "random_free_port", return_value=23456), \
                patch.object(app, "new_pair_code", return_value="4321"), \
                patch.object(app.random, "choice", side_effect=choose):
            changed = app.randomize_startup_settings(settings)
    check("启动随机化的 IP 候选只有默认路由地址",
          seen == [["192.168.31.250"]], seen)
    check("启动随机化写入默认路由 IP",
          changed and settings.get("public_ip") == "192.168.31.250",
          settings.get("public_ip"))
    check("启动随机化仍会更换配对码",
          settings.get("pair_code") == "4321", settings.get("pair_code"))


def main():
    test_default_route()
    test_hostname_ips()
    test_lan_ips_filtering()
    test_advertised_ips()
    test_randomize_startup()
    print("\nPASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED: " + ", ".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
