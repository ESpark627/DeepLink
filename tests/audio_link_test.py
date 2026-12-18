"""v1.07+ 音频链路联调：环回自动跟随 / 电平 / 本机试听 / fake_phone 双向音频

用法: .venv\\python.exe tests\\_v107_test.py [--port 8790]
"""
import argparse
import json
import math
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
SR = 48000
CH = 2
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))


def http_json(url, method="GET", body=None, timeout=5):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def state(port):
    return http_json(f"http://127.0.0.1:{port}/api/state")


def play_tone(device_index, freq=440.0, seconds=2.6, stop_flag=None):
    """向指定输出设备播放正弦音（模拟电脑在放音乐）"""
    import numpy as np
    import pyaudiowpatch as pyaudio

    pa = pyaudio.PyAudio()
    try:
        stream = pa.open(format=pyaudio.paFloat32, channels=CH, rate=SR, output=True,
                         output_device_index=device_index)
        chunk = 960
        n = 0
        end = time.time() + seconds
        while time.time() < end:
            if stop_flag is not None and stop_flag.is_set():
                break
            t = (np.arange(chunk) + n) / SR
            s = (0.35 * np.sin(2 * math.pi * freq * t)).astype(np.float32)
            frame = np.stack([s, s], axis=1).reshape(-1)
            stream.write(frame.tobytes())
            n += chunk
            time.sleep(chunk / SR)
        stream.stop_stream()
        stream.close()
    finally:
        pa.terminate()


def wait_for(fn, timeout=8.0, interval=0.2):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as e:
            last = e
        time.sleep(interval)
    return last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--skip-monitor", action="store_true")
    args = ap.parse_args()
    port = args.port
    base = f"http://127.0.0.1:{port}"
    results = []

    def check(name, cond, detail=""):
        results.append((name, bool(cond), detail))
        print(("PASS  " if cond else "FAIL  ") + name + (("  " + str(detail)) if detail and not cond else ""))

    # ---- 1. 初始状态 ----
    st = state(port)
    a = st["audio"]
    print("initial audio:", json.dumps({k: a.get(k) for k in (
        "loopback", "loopbackExplicit", "loopbackDevice", "captureDevice", "micTarget",
        "monitorEnabled", "monitorTarget", "monitorDevice", "micLevel", "captureLevel")}, ensure_ascii=False))
    ver_src = (ROOT / "server" / "__init__.py").read_text(encoding="utf-8")
    import re as _re
    expected_ver = _re.search(r'__version__\s*=\s*"([^"]+)"', ver_src).group(1)
    check(f"版本 {expected_ver}", st["server"]["version"] == expected_ver, st["server"]["version"])
    check("环回为自动跟随", a.get("loopback") == "auto" and a.get("loopbackExplicit") is False,
          f"{a.get('loopback')}/{a.get('loopbackExplicit')}")
    cap_dev = a.get("captureDevice")
    check("采集已启动且无错误", bool(cap_dev) and not a.get("captureError"),
          f"{cap_dev}/{a.get('captureError')}")
    echo0 = a.get("echoRisk")
    check("回声风险字段已提供", echo0 is not None and "echoLoopName" in a and "echoMicName" in a,
          f"echoRisk={echo0} loop={a.get('echoLoopName')} mic={a.get('echoMicName')}")
    outs = a.get("outputs") or []
    out_idx = {o["id"]: None for o in outs}

    # ---- 2. 电脑声音采集电平：临时把 Windows 默认输出切到 CABLE Input（对用户静音），
    #        验证环回自动跟随 in-35 → 向默认输出播 440Hz → 电平跳动 → 停止后回落 → 恢复默认输出 ----
    from server import audio_devices as ad
    import probe_switch_default as psw

    # 首次创建 PyAudio/PortAudio 在本机可能耗时数秒；提前预热，避免冷启动延迟
    # 落进下面的音频电平采样窗口，被误报为采集没有声音。
    try:
        ad.list_outputs()
    except Exception as e:
        print("PyAudio 预热失败:", e)

    orig_name, orig_id = ad._default_endpoint(0)
    eps = psw.enum_endpoints(0, 1)
    cable_ep = next((d for n, d in eps if n and "cable" in n.lower()), None)
    cable_out = next((o for o in outs if "cable" in (o.get("name") or "").lower()), None)
    cable_cap = None
    if cable_out is not None and (a.get("inputs") or []):
        base_name = (cable_out.get("name") or "").replace(" [Loopback]", "")
        cable_cap = next((i["id"] for i in a["inputs"] if i.get("loopback")
                          and (i.get("name") or "").startswith(base_name)), None)
    try:
        if cable_ep and cable_out and cable_cap:
            psw.set_default_render(cable_ep)
            print(f"已把默认输出临时切到 {cable_out['name']}（验证自动跟随）")
            st2 = wait_for(lambda: (lambda x: x if x["audio"].get("captureDevice") == cable_cap else None)(state(port)), 10.0)
            a2 = (st2 or state(port))["audio"]
            check("切换系统默认输出后环回自动跟随到 CABLE 环回",
                  a2.get("captureDevice") == cable_cap, f"{a2.get('captureDevice')} != {cable_cap}")
            idx = int(cable_out["id"].split("-")[-1])
            print(f"tone -> {cable_out['id']} {cable_out['name']} (capture on {a2.get('captureDevice')})")
            t = threading.Thread(target=play_tone, args=(idx,), daemon=True)
            t.start()
            peak = 0.0
            for _ in range(12):
                time.sleep(0.3)
                lv = state(port)["audio"].get("captureLevel") or 0.0
                peak = max(peak, lv)
            t.join(timeout=6)
            check("电脑声音采集电平有跳动(向默认输出播 440Hz)", peak > 0.02, f"peak={peak}")
            time.sleep(3.0)
            lv2 = state(port)["audio"].get("captureLevel") or 0.0
            check("停止播放后电平回落", lv2 < max(0.03, peak * 0.5), f"after={lv2} peak={peak}")
        else:
            check("电脑声音采集电平有跳动(向默认输出播 440Hz)", False,
                  f"cable_out={cable_out} cable_cap={cable_cap} ep_ok={bool(cable_ep)}")
    finally:
        psw.set_default_render(orig_id)
        print("已恢复默认输出:", repr(orig_name))
        st3 = wait_for(lambda: (lambda x: x if x["audio"].get("captureDevice") == cap_dev else None)(state(port)), 10.0)
        a3 = (st3 or state(port))["audio"]
        check("恢复默认输出后环回自动跟回", a3.get("captureDevice") == cap_dev,
              f"{a3.get('captureDevice')} != {cap_dev}")
        check("恢复后回声风险解除", a3.get("echoRisk") is False,
              f"echoRisk={a3.get('echoRisk')} loop={a3.get('echoLoopName')} mic={a3.get('echoMicName')}")

    # ---- 3. 本机试听开关 + 试听输出自动选择 ----
    r = http_json(base + "/api/monitor", "POST", {"enabled": True})
    check("POST /api/monitor 返回 ok", r.get("ok") is True and r.get("enabled") is True, r)
    a = wait_for(lambda: (lambda x: x if x.get("monitorDevice") else None)(state(port)["audio"]), 4.0) or state(port)["audio"]
    st = state(port)
    print("monitor enabled:", json.dumps({k: a.get(k) for k in (
        "monitorEnabled", "monitorTarget", "monitorDevice", "monitorError")}, ensure_ascii=False))
    check("试听已开启", a.get("monitorEnabled") is True, a.get("monitorEnabled"))
    mdev = a.get("monitorDevice")
    check("试听输出已自动选择(非虚拟/非CABLE)", bool(mdev) and mdev not in ("out-22", "out-25", "out-26"),
          f"monitorDevice={mdev}")

    # ---- 4. fake_phone 双向音频：手机麦(440Hz) -> 电脑(out-26) -> 环回采集 + 本机试听；电脑声音 -> 手机 ----
    fp = ROOT / "tests" / "fake_phone.py"
    log = open(ROOT / "logs" / "v107_fake_phone.txt", "w", encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([PY, str(fp), "--url", f"ws://127.0.0.1:{port}/ws", "--mic",
                             "--speaker", "--seconds", "12"], stdout=log, stderr=subprocess.STDOUT,
                            cwd=str(ROOT), env=env)
    dev_seen = 0
    mic_peak = 0.0
    cap_peak = 0.0
    mon_on = None
    end = time.time() + 13
    while time.time() < end and proc.poll() is None:
        time.sleep(0.4)
        try:
            s = state(port)
        except Exception:
            continue
        a = s["audio"]
        dev_seen = max(dev_seen, len(s.get("devices") or []))
        mic_peak = max(mic_peak, a.get("micLevel") or 0.0)
        cap_peak = max(cap_peak, a.get("captureLevel") or 0.0)
        if a.get("monitorEnabled"):
            mon_on = a.get("monitorDevice")
    try:
        proc.wait(timeout=15)
    except Exception:
        proc.kill()
    log.close()
    text = (ROOT / "logs" / "v107_fake_phone.txt").read_text(encoding="utf-8", errors="replace")
    print("--- fake_phone output ---")
    print("\n".join([ln for ln in text.splitlines() if "status#" not in ln][-14:]))
    check("fake_phone 设备接入", dev_seen >= 1, f"dev_seen={dev_seen}")
    check("手机麦克风电平有跳动(0~1 归一化)", 0.01 < mic_peak <= 1.01, f"mic_peak={mic_peak}")
    check("手机麦克风声音经本机试听被环回采集到", cap_peak > 0.02, f"cap_peak={cap_peak}")
    got_audio = 0
    for ln in text.splitlines():
        if "远端音频帧" in ln:
            try:
                got_audio = int(ln.split("远端音频帧")[1].split("帧")[0].strip())
            except Exception:
                pass
    check("手机端收到电脑声音(远端音频帧>0)", got_audio > 10, f"frames={got_audio}")
    time.sleep(2.2)
    mic_after = state(port)["audio"].get("micLevel") or 0.0
    check("手机断开后麦克风电平回落", mic_after < 0.05, f"mic_after={mic_after}")

    # ---- 5. 试听关闭 ----
    r = http_json(base + "/api/monitor", "POST", {"enabled": False})
    st = state(port)
    check("试听已关闭", st["audio"].get("monitorEnabled") is False, st["audio"].get("monitorEnabled"))

    # ---- 6. 环回切手动 in-33 再切回自动 ----
    if cap_dev:
        r = http_json(base + "/api/audio/select", "POST", {"loopback": "in-33"})
        s = state(port)
        a = s["audio"]
        check("切到手动环回 in-33", r.get("ok") is True and a.get("loopback") == "in-33"
              and a.get("loopbackExplicit") is True, f"{r} / {a.get('loopback')}/{a.get('loopbackExplicit')}")
        time.sleep(0.6)
        a33 = state(port)["audio"]
        check("手动换到非同一设备后回声风险解除", a33.get("echoRisk") is False,
              f"echoRisk={a33.get('echoRisk')} loop={a33.get('echoLoopName')}")
        r = http_json(base + "/api/audio/select", "POST", {"loopback": "auto"})
        deadline = time.time() + 8
        a2 = {}
        while time.time() < deadline:
            time.sleep(0.4)
            a2 = state(port)["audio"]
            if a2.get("loopback") == "auto" and a2.get("captureDevice") == cap_dev:
                break
        check("切回自动环回并恢复默认采集", a2.get("loopback") == "auto" and a2.get("captureDevice") == cap_dev
              and not a2.get("captureError"), f"{a2.get('loopback')}/{a2.get('captureDevice')}/{a2.get('captureError')}")
        if echo0:
            check("恢复自动环回后回声风险重新检测到", a2.get("echoRisk") is True,
                  f"echoRisk={a2.get('echoRisk')}")
    # 试听输出手动指定
    r = http_json(base + "/api/audio/select", "POST", {"monitorTarget": "out-24"})
    check("试听输出手动指定 out-24", r.get("ok") is True, r)
    r = http_json(base + "/api/audio/select", "POST", {"monitorTarget": "auto"})
    check("试听输出恢复自动", r.get("ok") is True, r)

    print("\n===== SUMMARY =====")
    fails = [x for x in results if not x[1]]
    for name, ok, detail in results:
        if not ok:
            print(f"FAIL: {name}  {detail}")
    print(f"total={len(results)} passed={len(results) - len(fails)} failed={len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
