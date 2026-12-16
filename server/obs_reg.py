"""修复 OBS Virtual Camera 的 DirectShow 注册。

背景:
  OBS 30 及更早版本把虚拟摄像头模块放在
    <OBS>\\data\\obs-plugins\\win-dshow\\obs-virtualcam-module64.dll
  OBS 33 起改成了
    <OBS>\\core\\win-dshow\\data\\obs-virtualcam-module64.dll
  如果升级后没有重新注册，HKLM 里 CLSID {A3FCE0F5-...} 仍指向旧路径，
  任何程序（包括 OBS 自己的「视频采集设备」）BindToObject 都会失败:
    - OBS 的设备列表里看不到 OBS Virtual Camera（只报 DecodeDeviceId failed）
    - ffmpeg 等报 "Unable to BindToObject for OBS Virtual Camera"
  DeepLink 的 pyvirtualcam 写入端不依赖这个注册，所以日志仍显示
  「OBS 虚拟摄像头已启用」，但消费端（OBS / 微信 / 会议软件）拿不到画面。

本模块在启动摄像头时检查一次：注册路径失效但磁盘上能找到新布局的模块时，
用当前用户级注册表（HKCU\\Software\\Classes，不需要管理员）把 CLSID 指向真实 DLL。
"""
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("deeplink.obs_reg")

VCAM_CLSID = "{A3FCE0F5-3493-419F-958A-ABA1250EC20B}"
_KEY64 = "CLSID\\" + VCAM_CLSID + "\\InprocServer32"
_KEY32 = "WOW6432Node\\CLSID\\" + VCAM_CLSID + "\\InprocServer32"
_HKCU_KEY64 = "Software\\Classes\\" + _KEY64
_HKCU_KEY32 = "Software\\Classes\\" + _KEY32

_LAYOUTS = (
    os.path.join("core", "win-dshow", "data"),
    os.path.join("data", "obs-plugins", "win-dshow"),
)


def _winreg():
    import winreg
    return winreg


def _read_merged(key):
    """读 HKCR 合并视图（HKCU 优先于 HKLM）里 CLSID 的 InprocServer32 默认值"""
    try:
        wr = _winreg()
        with wr.OpenKey(wr.HKEY_CLASSES_ROOT, key) as k:
            val, _ = wr.QueryValueEx(k, "")
        return str(val)
    except OSError:
        return None


def _reg_value(root, path, name):
    try:
        wr = _winreg()
        with wr.OpenKey(root, path) as k:
            val, _ = wr.QueryValueEx(k, name)
        return str(val)
    except OSError:
        return None


def _file_ok(p):
    try:
        return bool(p) and os.path.isfile(p)
    except OSError:
        return False


def _transform_layouts(cur, bits):
    """按旧/新布局互推候选 DLL 路径"""
    out = []
    if not cur:
        return out
    d = os.path.dirname(cur)
    low = d.lower()
    name = "obs-virtualcam-module%d.dll" % bits
    for old, new in (
        (os.path.join("data", "obs-plugins", "win-dshow"), os.path.join("core", "win-dshow", "data")),
        (os.path.join("core", "win-dshow", "data"), os.path.join("data", "obs-plugins", "win-dshow")),
    ):
        suffix = "\\" + old
        if low.endswith(suffix.lower()):
            root = d[: len(d) - len(suffix)]
            out.append(os.path.join(root, new, name))
    out.append(os.path.join(d, name))
    return out


def _obs_install_dirs():
    """从卸载信息与 Steam 配置里找 OBS 安装目录"""
    dirs = []
    wr = _winreg()
    roots = (
        (wr.HKEY_LOCAL_MACHINE, "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall"),
        (wr.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall"),
        (wr.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall"),
    )
    for root, sub in roots:
        try:
            with wr.OpenKey(root, sub) as k:
                for i in range(wr.QueryInfoKey(k)[0]):
                    try:
                        n = wr.EnumKey(k, i)
                        with wr.OpenKey(k, n) as sk:
                            disp = _q(sk, "DisplayName") or ""
                            low = disp.lower()
                            if "obs" not in low:
                                continue
                            loc = _q(sk, "InstallLocation")
                            if loc:
                                dirs.append(loc.strip("\" "))
                            icon = _q(sk, "DisplayIcon")
                            if icon:
                                d = os.path.dirname(icon.split(",")[0].strip("\" "))
                                if d:
                                    dirs.append(d)
                    except OSError:
                        continue
        except OSError:
            continue
    # Steam
    steam_roots = []
    for root, sub, name in (
        (wr.HKEY_CURRENT_USER, "Software\\Valve\\Steam", "SteamPath"),
        (wr.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\Valve\\Steam", "InstallPath"),
        (wr.HKEY_LOCAL_MACHINE, "SOFTWARE\\Valve\\Steam", "InstallPath"),
    ):
        v = _reg_value(root, sub, name)
        if v:
            steam_roots.append(v.replace("/", "\\"))
    for st in steam_roots:
        dirs.append(os.path.join(st, "steamapps", "common", "OBS Studio"))
        try:
            vdf = Path(st) / "steamapps" / "libraryfolders.vdf"
            if vdf.is_file():
                txt = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    lib = m.group(1).replace("\\\\", "\\")
                    dirs.append(os.path.join(lib, "steamapps", "common", "OBS Studio"))
        except OSError:
            pass
    dirs += [r"C:\Program Files\obs-studio", r"C:\Program Files (x86)\obs-studio"]
    seen, out = set(), []
    for d in dirs:
        key = d.lower().rstrip("\\")
        if key and key not in seen:
            seen.add(key)
            out.append(d)
    return out


def _q(sk, name):
    try:
        return _winreg().QueryValueEx(sk, name)[0]
    except OSError:
        return None


def find_obs_module(cur, bits):
    """找真实存在的虚拟摄像头模块 DLL（先按原注册路径推布局，再搜 OBS 安装目录）"""
    name = "obs-virtualcam-module%d.dll" % bits
    for p in _transform_layouts(cur, bits):
        if _file_ok(p):
            return p
    for d in _obs_install_dirs():
        for sub in _LAYOUTS:
            p = os.path.join(d, sub, name)
            if _file_ok(p):
                return p
    return None


def _write_hkcu(path, dll):
    wr = _winreg()
    with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, path, 0, wr.KEY_SET_VALUE) as k:
        wr.SetValueEx(k, "", 0, wr.REG_SZ, dll)
        wr.SetValueEx(k, "ThreadingModel", 0, wr.REG_SZ, "Both")


def ensure_obs_virtualcam():
    """检查并（必要时）用当前用户级注册表修复 OBS Virtual Camera 注册。

    返回修复说明字符串（做了修复）或 None（无需修复 / 找不到 OBS）。
    只读 HKLM 判断，写入 HKCU 覆盖，不需要管理员权限。
    """
    cur64 = _read_merged(_KEY64)
    cur32 = _read_merged(_KEY32)
    ok64 = _file_ok(cur64)
    ok32 = _file_ok(cur32)
    if ok64 and ok32:
        return None
    found64 = cur64 if ok64 else find_obs_module(cur64, 64)
    found32 = cur32 if ok32 else find_obs_module(cur32, 32)
    if not (found64 or found32):
        return None
    fixed = []
    try:
        if found64 and not ok64:
            _write_hkcu(_HKCU_KEY64, found64)
            fixed.append(found64)
        if found32 and not ok32:
            _write_hkcu(_HKCU_KEY32, found32)
            fixed.append(found32)
    except OSError as e:
        log.warning("修复 OBS Virtual Camera 注册失败: %s", e)
        return None
    if not fixed:
        return None
    msg = "OBS Virtual Camera 注册已自动修复（旧注册路径失效 → %s）" % fixed[0]
    log.info("%s", msg)
    return msg
