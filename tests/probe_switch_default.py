# -*- coding: utf-8 -*-
"""验证：切换 Windows 默认输出后，DeepLink 的环回采集能否自动跟随（Core Audio COM 检测）。
做法：用未公开的 IPolicyConfig::SetDefaultEndpoint 临时把默认输出切到 CABLE Input，
观察 LoopbackCapture 的 running_device 是否从 in-33 切到 in-35，再切回原设备。
注意：脚本会在 finally 里恢复原来的默认输出设备。
"""
import ctypes
import logging
import sys
import time
from pathlib import Path
from ctypes import POINTER, byref, c_int, c_long, c_uint, c_ulong, c_void_p, c_wchar_p

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import audio_devices as ad  # noqa: E402

CLSID_POLICY = "{870af99c-171d-4f9e-af0d-e63df40c2bc9}"   # IPolicyConfig (Windows 10)
IID_POLICY = "{f8679f50-850a-41cf-9c72-430f290290c8}"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)


def _policy():
    ole32.CoInitializeEx(None, 0)
    pc = c_void_p()
    hr = ole32.CoCreateInstance(
        byref(ad._GUID.of(CLSID_POLICY)), None, 23,
        byref(ad._GUID.of(IID_POLICY)), byref(pc))
    if hr != 0 or not pc.value:
        raise OSError("IPolicyConfig 创建失败 hr=0x%08x" % (hr & 0xFFFFFFFF))
    return pc


def set_default_render(device_id):
    """把默认输出(控制台/多媒体/通信三个角色)切到指定端点 ID"""
    pc = _policy()
    try:
        out = []
        for role in (0, 1, 2):
            hr = ad._com_method(pc.value, 13, c_long, c_wchar_p, c_int)(pc, device_id, role)
            out.append(hr & 0xFFFFFFFF)
        return out
    finally:
        ad._com_method(pc.value, 2, c_ulong)(pc)


def enum_endpoints(dataflow=0, state=1):
    """枚举端点的 (名称, 设备ID)"""
    en = c_void_p()
    hr = ole32.CoCreateInstance(
        byref(ad._GUID.of(ad._GUID_CLSID_ENUM)), None, 23,
        byref(ad._GUID.of(ad._GUID_IID_ENUM)), byref(en))
    if hr != 0 or not en.value:
        raise OSError("IMMDeviceEnumerator 创建失败")
    res = []
    try:
        coll = c_void_p()
        hr = ad._com_method(en.value, 3, c_long, c_int, c_uint, POINTER(c_void_p))(en, dataflow, state, byref(coll))
        if hr != 0 or not coll.value:
            return res
        try:
            cnt = c_uint()
            ad._com_method(coll.value, 3, c_long, POINTER(c_uint))(coll, byref(cnt))
            for i in range(cnt.value):
                dev = c_void_p()
                hr = ad._com_method(coll.value, 4, c_long, c_uint, POINTER(c_void_p))(coll, i, byref(dev))
                if hr != 0 or not dev.value:
                    continue
                try:
                    sid = c_void_p()
                    did = None
                    if ad._com_method(dev.value, 5, c_long, POINTER(c_void_p))(dev, byref(sid)) == 0 and sid.value:
                        did = ctypes.wstring_at(sid.value)
                        ole32.CoTaskMemFree(sid)
                    props = c_void_p()
                    name = None
                    if ad._com_method(dev.value, 4, c_long, c_uint, POINTER(c_void_p))(dev, 0, byref(props)) == 0 and props.value:
                        try:
                            pk = ad._PROPERTYKEY(ad._GUID.of(ad._GUID_PKEY_FRIENDLY), ad._PKEY_FRIENDLY_PID)
                            pv = ad._PROPVARIANT()
                            if ad._com_method(props.value, 5, c_long, POINTER(ad._PROPERTYKEY), POINTER(ad._PROPVARIANT))(props, byref(pk), byref(pv)) == 0 and pv.vt == 31 and pv.value:
                                name = ctypes.wstring_at(pv.value)
                            ole32.PropVariantClear(byref(pv))
                        finally:
                            ad._com_method(props.value, 2, c_ulong)(props)
                    res.append((str(name).strip() if name else None, did))
                finally:
                    ad._com_method(dev.value, 2, c_ulong)(dev)
        finally:
            ad._com_method(coll.value, 2, c_ulong)(coll)
    finally:
        ad._com_method(en.value, 2, c_ulong)(en)
    return res


def main():
    orig_name, orig_id = ad._default_endpoint(0)
    print("当前默认输出:", repr(orig_name), orig_id)
    endpoints = enum_endpoints(0, 1)
    print("活动输出端点:")
    for n, d in endpoints:
        print("   ", repr(n), d)
    target = None
    for n, d in endpoints:
        if n and "cable" in n.lower():
            target = (n, d)
            break
    if not target:
        print("没找到 CABLE Input 端点")
        return
    print("目标端点:", target)

    # ---- 端到端验证 LoopbackCapture 自动跟随 ----
    bc = ad.FrameBroadcaster()
    cap = ad.LoopbackCapture(bc, lambda: None)  # 等价 app.py 自动模式(_loopback_target 返回 None)
    cap.start()
    try:
        time.sleep(2.0)
        print("[1] 启动后 running_device =", cap.running_device)
        hr = set_default_render(target[1])
        print("[2] 切默认输出 -> CABLE:", [hex(x) for x in hr])
        deadline = time.time() + 6
        while time.time() < deadline and cap.running_device != "in-35":
            time.sleep(0.3)
        print("[3] 切换后 running_device =", cap.running_device,
              "| COM 默认 =", repr(ad.default_render_name()), "| default_loopback_id =", ad.default_loopback_id())
        time.sleep(0.5)
        hr = set_default_render(orig_id)
        print("[4] 恢复默认输出 ->", repr(orig_name), [hex(x) for x in hr])
        deadline = time.time() + 6
        while time.time() < deadline and cap.running_device != "in-33":
            time.sleep(0.3)
        print("[5] 恢复后 running_device =", cap.running_device,
              "| COM 默认 =", repr(ad.default_render_name()), "| default_loopback_id =", ad.default_loopback_id())
    finally:
        cap.stop()
        time.sleep(0.3)
        # 确保恢复
        cur_name, cur_id = ad._default_endpoint(0)
        if cur_id != orig_id and orig_id:
            print("finally: 恢复原默认输出", repr(cur_name), "->", repr(orig_name))
            set_default_render(orig_id)
        print("最终默认输出:", repr(ad._default_endpoint(0)[0]))


if __name__ == "__main__":
    main()
