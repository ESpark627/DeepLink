# -*- coding: utf-8 -*-
"""探测：用 Core Audio COM 直接读「当前 Windows 默认输出/输入设备」。
对比 pyaudiowpatch（PortAudio 缓存）看到的结果，验证默认设备切换检测方案。
"""
import ctypes
import sys
import uuid
from pathlib import Path
from ctypes import POINTER, Structure, byref, c_int, c_long, c_ubyte, c_uint, c_uint16, c_uint32, c_ulong, c_ushort, c_void_p

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ole32 = ctypes.WinDLL("ole32", use_last_error=True)

CLSID_MMDeviceEnumerator = uuid.UUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDeviceEnumerator = uuid.UUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
PKEY_Device_FriendlyName = (uuid.UUID("{a45c254e-df1c-4efd-8020-67d146a850e0}"), 14)

CLSCTX_ALL = 23
COINIT_MULTITHREADED = 0


class GUID(Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_uint16), ("Data3", c_uint16), ("Data4", c_ubyte * 8)]

    @classmethod
    def of(cls, u):
        return cls.from_buffer_copy(u.bytes_le)


class PROPERTYKEY(Structure):
    _fields_ = [("fmtid", GUID), ("pid", c_uint32)]


class PROPVARIANT(Structure):
    _fields_ = [
        ("vt", c_ushort),
        ("wReserved1", c_ushort),
        ("wReserved2", c_ushort),
        ("wReserved3", c_ushort),
        ("value", c_void_p),
    ]


def _method(ptr, index, restype, *argtypes):
    vt = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
    addr = vt[index]
    addr = addr.value if hasattr(addr, "value") else addr
    return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(addr)


def default_endpoint(dataflow, role=0):
    """dataflow: 0=render(输出) 1=capture(输入)。返回 (friendly_name, device_id) 或 (None, None)。"""
    en = c_void_p()
    hr = ole32.CoCreateInstance(
        byref(GUID.of(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
        byref(GUID.of(IID_IMMDeviceEnumerator)), byref(en),
    )
    if hr != 0:
        raise OSError(f"CoCreateInstance failed hr=0x{hr & 0xffffffff:08x}")
    try:
        dev = c_void_p()
        hr = _method(en.value, 4, c_long, c_int, c_int, POINTER(c_void_p))(en, dataflow, role, byref(dev))
        if hr != 0:
            return None, None
        name = None
        did = None
        try:
            # IMMDevice::GetId -> LPWSTR*
            sid = c_void_p()
            hr = _method(dev.value, 5, c_long, POINTER(c_void_p))(dev, byref(sid))
            if hr == 0 and sid.value:
                did = ctypes.wstring_at(sid.value)
                ole32.CoTaskMemFree(sid)
            # IMMDevice::OpenPropertyStore
            props = c_void_p()
            hr = _method(dev.value, 4, c_long, c_uint, POINTER(c_void_p))(dev, 0, byref(props))
            if hr == 0 and props.value:
                try:
                    pk = PROPERTYKEY(GUID.of(PKEY_Device_FriendlyName[0]), PKEY_Device_FriendlyName[1])
                    pv = PROPVARIANT()
                    hr = _method(props.value, 5, c_long, POINTER(PROPERTYKEY), POINTER(PROPVARIANT))(props, byref(pk), byref(pv))
                    if hr == 0 and pv.vt == 31 and pv.value:
                        name = ctypes.wstring_at(pv.value)
                    ole32.PropVariantClear(byref(pv))
                finally:
                    _method(props.value, 2, c_ulong)(props)
        finally:
            _method(dev.value, 2, c_ulong)(dev)
        return name, did
    finally:
        _method(en.value, 2, c_ulong)(en)


def main():
    ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    print("== Core Audio COM ==")
    for label, flow in (("默认输出(render)", 0), ("默认输入(capture)", 1)):
        name, did = default_endpoint(flow)
        print(f"  {label}: name={name!r} id={did!r}")
    print("== pyaudiowpatch (PortAudio) ==")
    from server import audio_devices as ad
    print("  default_output_id() ->", ad.default_output_id())
    print("  default_loopback_id() ->", ad.default_loopback_id())
    print("  get_default_wasapi_loopback() ->", ad._new_pa().get_default_wasapi_loopback().get("name"))
    print("  outputs:", [(o["id"], o["name"]) for o in ad.list_outputs()])
    print("  loopbacks:", [(i["id"], i["name"]) for i in ad.list_inputs() if i.get("loopback")])


if __name__ == "__main__":
    main()
