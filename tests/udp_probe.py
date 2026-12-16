# -*- coding: utf-8 -*-
"""UDP 回环丢包探测：sender 2000 包 / 1300B / 5ms 间隔 → receiver 计数"""
import socket
import sys
import time

MODE = sys.argv[1]
ADDR = ("127.0.0.1", 49999)
N, SIZE, INTERVAL = 2000, 1300, 0.005

if MODE == "send":
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    payload = bytes([0xAB]) * SIZE
    t0 = time.perf_counter()
    for i in range(N):
        s.sendto(i.to_bytes(4, "little") + payload, ADDR)
        time.sleep(INTERVAL)
    print(f"SENT {N} in {time.perf_counter()-t0:.1f}s")
else:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    s.bind(ADDR)
    s.settimeout(15)
    got = {}
    last_gap = 0
    for _ in range(N + 50):
        try:
            data, _ = s.recvfrom(65535)
        except socket.timeout:
            break
        i = int.from_bytes(data[:4], "little")
        got[i] = got.get(i, 0) + 1
    received = sorted(got)
    missing = [i for i in range(N) if i not in got]
    dupes = sum(1 for v in got.values() if v > 1)
    print(f"RECEIVED {len(got)}/{N}  missing={len(missing)}  dupes={dupes}")
    if missing:
        print("first missing:", missing[:10])
