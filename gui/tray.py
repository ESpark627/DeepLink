"""轻量系统托盘（纯 Win32/ctypes，不加载 WebView2 / pythonnet / CLR）。

默认模式使用这个托盘：右键打开控制台或退出，左键/双击直接打开控制台。
设备异常断开时发送托盘气泡并播放 Windows 自带提示音。
"""
import ctypes
import logging
import sys
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path

import winsound

from server.paths import APP_DIR

log = logging.getLogger("deeplink.tray")

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_NULL = 0x0000
WM_APP = 0x8000
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_TRAY = WM_APP + 20
NIN_BALLOONUSERCLICK = 0x0405

CMD_OPEN = 1001
CMD_QUIT = 1002

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x0001
NIF_ICON = 0x0002
NIF_TIP = 0x0004
NIF_INFO = 0x0010
NIIF_INFO = 0x0001
NIIF_WARNING = 0x0002
LR_LOADFROMFILE = 0x0010
IMAGE_ICON = 1
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002
IDI_APPLICATION = 32512

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
    wintypes.WPARAM, wintypes.LPARAM)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_byte * 8),
    ]


class _NIDUnion(ctypes.Union):
    _fields_ = [
        ("uTimeout", wintypes.UINT),
        ("uVersion", wintypes.UINT),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _anonymous_ = ("_union",)
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("_union", _NIDUnion),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


# 明确声明 64 位下会截断指针的 API 返回类型
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HANDLE

user32.DefWindowProcW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
user32.UnregisterClassW.restype = wintypes.BOOL
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HANDLE, wintypes.HINSTANCE, ctypes.c_void_p]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.LoadImageW.argtypes = [
    wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
    ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = wintypes.HANDLE
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wintypes.HANDLE
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HANDLE
user32.AppendMenuW.argtypes = [
    wintypes.HANDLE, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.DestroyMenu.argtypes = [wintypes.HANDLE]
user32.DestroyMenu.restype = wintypes.BOOL
user32.TrackPopupMenu.argtypes = [
    wintypes.HANDLE, wintypes.UINT, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
user32.TrackPopupMenu.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG), wintypes.HWND,
    wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t

shell32.Shell_NotifyIconW.argtypes = [
    wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class TrayIcon:
    """隐藏 Win32 窗口 + 通知区图标。必须在主线程 setup/run。"""

    def __init__(self, url, title="DeepLink深度连接", icon_path=None):
        self.url = url.rstrip("/")
        self.title = title or "DeepLink深度连接"
        self.icon_path = Path(icon_path) if icon_path else (
            APP_DIR / "assets" / "deeplink.ico")
        self._hwnd = None
        self._hicon = None
        self._class_name = "DeepLinkTray_%d_%d" % (
            ctypes.windll.kernel32.GetCurrentProcessId(), id(self))
        self._wndproc = WNDPROC(self._on_message)
        self._icon_added = False
        self._closing = False
        self._setup()

    # ---------- 初始化/清理 ----------
    def _load_icon(self):
        hicon = None
        try:
            if self.icon_path.exists():
                hicon = user32.LoadImageW(
                    None, str(self.icon_path), IMAGE_ICON, 0, 0,
                    LR_LOADFROMFILE)
        except Exception:
            hicon = None
        if not hicon:
            hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        if not hicon:
            raise RuntimeError("无法加载托盘图标")
        return hicon

    def _base_nid(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.hIcon = self._hicon
        return nid

    def _setup(self):
        hinst = kernel32.GetModuleHandleW(None)
        self._hicon = self._load_icon()
        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hIcon = self._hicon
        wc.lpszClassName = self._class_name
        if not user32.RegisterClassW(ctypes.byref(wc)):
            raise OSError("RegisterClassW failed: %d" % ctypes.get_last_error())
        hwnd = user32.CreateWindowExW(
            0, self._class_name, self.title, 0x00CF0000,
            0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            err = ctypes.get_last_error()
            try:
                user32.UnregisterClassW(self._class_name, hinst)
            except Exception:
                pass
            raise OSError("CreateWindowExW failed: %d" % err)
        self._hwnd = hwnd
        nid = self._base_nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.szTip = self.title[:127]
        added = False
        for _ in range(20):
            if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                added = True
                break
            time.sleep(0.15)
        if not added:
            err = ctypes.get_last_error()
            self._cleanup_window(unregister=True)
            raise OSError("Shell_NotifyIconW add failed: %d" % err)
        self._icon_added = True
        log.info("轻量托盘已启动: %s", self.title)

    def _cleanup_window(self, unregister=False):
        if self._icon_added and self._hwnd:
            try:
                nid = self._base_nid()
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            except Exception:
                pass
            self._icon_added = False
        if self._hwnd:
            try:
                user32.DestroyWindow(self._hwnd)
            except Exception:
                pass
            self._hwnd = None
        if unregister:
            try:
                hinst = kernel32.GetModuleHandleW(None)
                user32.UnregisterClassW(self._class_name, hinst)
            except Exception:
                pass

    # ---------- 通知 ----------
    def notify(self, title, message, warning=False):
        """显示托盘气泡；可从 HTTP 子线程调用。"""
        if not self._icon_added or not self._hwnd:
            return False
        try:
            nid = self._base_nid()
            nid.uFlags = NIF_INFO
            nid.szInfoTitle = (title or self.title)[:63]
            nid.szInfo = (message or "")[:255]
            nid.dwInfoFlags = NIIF_WARNING if warning else NIIF_INFO
            nid.uTimeout = 10000
            return bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
        except Exception:
            log.debug("托盘气泡失败", exc_info=True)
            return False

    def alert(self, name="", reason=""):
        """Server 的断连提醒回调（HTTP 线程调用）。"""
        log.info("异常断连提醒(托盘): %s%s", name or "设备",
                 ("（%s）" % reason) if reason else "")
        text = "%s 连接异常断开" % (name or "设备")
        if reason:
            text += "（%s）" % reason
        self.notify("DeepLink 异常断连提醒", text, warning=True)
        try:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            log.debug("托盘提示音失败", exc_info=True)

    def request_close(self, reason=""):
        """从 HTTP 子线程请求托盘主循环退出（不直接销毁窗口）。"""
        hwnd = self._hwnd
        if not hwnd or self._closing:
            return False
        try:
            log.info("请求关闭托盘: %s", reason or "正常退出")
            return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
        except Exception:
            log.exception("请求关闭托盘失败")
            return False

    # ---------- 菜单/消息 ----------
    def _show_menu(self):
        hwnd = self._hwnd
        if not hwnd:
            return
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, "打开控制台")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "退出 DeepLink")
            pt = _POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)

    def open_console(self):
        try:
            webbrowser.open(self.url + "/?view=pc", new=2, autoraise=True)
        except Exception:
            log.exception("打开控制台失败")

    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu()
                elif event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, NIN_BALLOONUSERCLICK):
                    self.open_console()
                return 0
            if msg == WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == CMD_OPEN:
                    self.open_console()
                elif cmd == CMD_QUIT:
                    self._remove_and_quit()
                return 0
            if msg == WM_CLOSE:
                self._remove_and_quit()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("处理托盘消息失败: msg=0x%x", msg)
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _remove_and_quit(self):
        if self._closing:
            return
        self._closing = True
        if self._icon_added:
            try:
                nid = self._base_nid()
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            except Exception:
                pass
            self._icon_added = False
        user32.PostQuitMessage(0)

    def run(self):
        """进入消息循环；退出后清理图标和隐藏窗口。"""
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._cleanup_window(unregister=True)
