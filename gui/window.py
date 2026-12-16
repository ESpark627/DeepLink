"""PC 图形窗口 + 悬浮窗（pywebview / WebView2）

- 主窗口：http://127.0.0.1:port/ （完整控制台）
- 悬浮窗：/float （时间 + 被控设备电量 + 外设电量 + CPU 温度）
  悬浮窗在 webview.start 前创建并隐藏，通过 js_api 显隐/拖动，避免运行时建窗。
"""
import logging
from pathlib import Path

import webview

from server.instance import window_title

log = logging.getLogger("deeplink.window")

FLOAT_W, FLOAT_H = 380, 224


class WindowApi:
    def __init__(self, mgr):
        # 必须下划线开头: pywebview 注入 JS API 时会用 dir()+getattr 递归遍历
        # 所有公开属性, 一旦走到 WindowManager→Window→native(WinForms 控件)
        # 就会无限递归 (Rectangle.Empty.Empty...)。私有属性会被跳过。
        self._mgr = mgr

    def open_float(self):
        self._mgr.show_float()
        return True

    def close_float(self):
        self._mgr.hide_float()
        return True

    def toggle_float(self):
        return self._mgr.toggle_float()

    def show_main(self):
        self._mgr.show_main()
        return True

    def get_pos(self):
        w = self._mgr.float_window
        if w is not None:
            try:
                return {"x": w.x, "y": w.y}
            except Exception:
                pass
        return {"x": 0, "y": 0}

    def move(self, x, y):
        self._mgr.move_float(x, y)
        return True

    def quit(self):
        self._mgr.quit()
        return True


class WindowManager:
    def __init__(self, url, settings):
        self.url = url.rstrip("/")
        self.settings = settings
        self.api = WindowApi(self)
        self.main_window = None
        self.float_window = None
        self._quitting = False
        self._tray_icon = None
        self._tray_menu = None
        self._tray_items = []
        self._balloon_shown = False
        self._main_hwnd = None

    # ---------- 启动 ----------

    def start(self):
        main_url = f"{self.url}/?view=pc"
        title = window_title()
        try:
            self.main_window = webview.create_window(
                title, main_url, js_api=self.api,
                width=1200, height=780, min_size=(980, 640),
                background_color="#05070f")
        except TypeError:
            self.main_window = webview.create_window(
                title, main_url, js_api=self.api,
                width=1200, height=780, min_size=(980, 640))
        x, y = self._float_pos()
        kwargs = dict(width=FLOAT_W, height=FLOAT_H, frameless=True, on_top=True,
                      hidden=True, x=x, y=y, js_api=self.api,
                      background_color="#05070f")
        try:
            self.float_window = webview.create_window(
                title + " 悬浮窗", f"{self.url}/float", easy_drag=True, **kwargs)
        except TypeError:
            kwargs.pop("easy_drag", None)
            self.float_window = webview.create_window(
                title + " 悬浮窗", f"{self.url}/float", **kwargs)
        # 关闭主窗口：minimize_to_tray 开时隐藏到系统托盘；关时按旧行为退出。
        # 用原生 FormClosing 事件而不是 pywebview 的 events.closing，
        # 这样能区分用户点 X 和 Windows 关机/注销，避免阻止系统关机。
        try:
            self.main_window.events.closed += self._on_main_closed
            self.main_window.events.before_show += self._bind_native_close
        except Exception:
            pass
        webview.start(gui="edgechromium", debug=False)

    def _bind_native_close(self):
        """在 WinForms 窗体创建后挂接 FormClosing（UI 线程）。"""
        try:
            native = self.main_window.native
            if native is not None:
                native.FormClosing += self._on_form_closing
                try:
                    hwnd = native.Handle
                    self._main_hwnd = int(hwnd.ToInt64()) if hwnd is not None else None
                except Exception:
                    self._main_hwnd = None
        except Exception:
            log.debug("无法挂接系统关闭事件", exc_info=True)

    def alert_disconnect(self, name="", reason=""):
        """设备/功能连接异常断开：闪烁任务栏并播放 Windows 系统提示音。"""
        if self._quitting:
            return False
        try:
            if not self.settings.get("disconnect_alert", True):
                return False
        except Exception:
            pass
        label = str(name or "设备")
        log.info("异常断连提醒: %s%s", label, ("（%s）" % reason) if reason else "")
        self._flash_taskbar()
        self._play_alert_sound()
        return True

    def _flash_taskbar(self):
        hwnd = self._main_hwnd
        if not hwnd:
            log.warning("主窗口句柄尚未就绪，无法闪烁任务栏")
            return
        try:
            import ctypes
            from ctypes import wintypes

            class FLASHWINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("hwnd", wintypes.HWND),
                    ("dwFlags", wintypes.UINT),
                    ("uCount", wintypes.UINT),
                    ("dwTimeout", wintypes.UINT),
                ]

            info = FLASHWINFO()
            info.cbSize = ctypes.sizeof(FLASHWINFO)
            info.hwnd = wintypes.HWND(hwnd)
            # FLASHW_ALL | FLASHW_TIMERNOFG：闪烁窗口和任务栏，直到窗口切到前台
            info.dwFlags = 0x00000003 | 0x0000000C
            info.uCount = 0
            info.dwTimeout = 0
            if not ctypes.windll.user32.FlashWindowEx(ctypes.byref(info)):
                log.warning("FlashWindowEx 未生效")
        except Exception:
            log.warning("任务栏闪烁失败", exc_info=True)

    def _play_alert_sound(self):
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            log.warning("异常断连提示音播放失败", exc_info=True)

    def _on_form_closing(self, sender, args):
        if self._quitting or getattr(args, "Cancel", False):
            return
        try:
            from System.Windows.Forms import CloseReason
            if args.CloseReason != CloseReason.UserClosing:
                return
        except Exception:
            pass
        if not self.settings.get("minimize_to_tray", True):
            return
        try:
            self._ensure_tray()
        except Exception as e:
            log.exception("系统托盘初始化失败，按普通关闭处理: %s", e)
            return
        try:
            self.main_window.hide()
        except Exception:
            log.exception("主窗口隐藏失败")
            return
        args.Cancel = True
        log.info("主窗口已最小化到系统托盘")
        self._show_tray_hint()

    def _ensure_tray(self):
        """懒创建 WinForms 通知区图标（只在第一次最小化/需要时创建）。"""
        if self._tray_icon is not None:
            return
        import clr  # noqa: F401  (pythonnet 已由 main 初始化)
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import (
            ContextMenuStrip, NotifyIcon, ToolStripMenuItem)

        icon = None
        try:
            from server.paths import APP_DIR
            icon_path = Path(APP_DIR) / "assets" / "deeplink.ico"
            if icon_path.exists():
                icon = Icon(str(icon_path))
        except Exception:
            icon = None
        if icon is None:
            try:
                icon = self.main_window.native.Icon
            except Exception:
                icon = SystemIcons.Application

        tray = NotifyIcon()
        tray.Icon = icon
        tray.Text = window_title()
        menu = ContextMenuStrip()
        show_item = ToolStripMenuItem("打开主窗口")
        show_item.Click += lambda sender, args: self.show_main()
        exit_item = ToolStripMenuItem("退出 DeepLink")
        exit_item.Click += lambda sender, args: self.quit()
        menu.Items.Add(show_item)
        menu.Items.Add(exit_item)
        tray.ContextMenuStrip = menu
        tray.DoubleClick += lambda sender, args: self.show_main()
        tray.Visible = True
        self._tray_icon = tray
        self._tray_menu = menu
        self._tray_items = [show_item, exit_item]

    def _show_tray_hint(self):
        if self._balloon_shown or self._tray_icon is None:
            return
        try:
            from System.Windows.Forms import ToolTipIcon
            self._tray_icon.ShowBalloonTip(
                3000, window_title(),
                "DeepLink 正在后台运行，可从右下角托盘图标重新打开。",
                ToolTipIcon.Info)
            self._balloon_shown = True
        except Exception:
            pass

    def _dispose_tray(self):
        tray = self._tray_icon
        self._tray_icon = None
        self._tray_menu = None
        self._tray_items = []
        if tray is not None:
            try:
                tray.Visible = False
                tray.Dispose()
            except Exception:
                pass

    def _on_main_closed(self):
        """主窗口关闭后销毁悬浮窗，让 webview 事件循环退出"""
        if self._quitting:
            return
        self._quitting = True
        self._dispose_tray()
        log.info("主窗口已关闭，退出程序")
        w = self.float_window
        self.float_window = None
        if w is not None:
            try:
                w.destroy()
            except Exception:
                pass

    def _float_pos(self):
        x, y = self.settings.get("float_x"), self.settings.get("float_y")
        if x is None or y is None:
            return None, None
        return int(x), int(y)

    # ---------- 悬浮窗 ----------

    def show_float(self):
        w = self.float_window
        if w is None:
            return
        try:
            x, y = self._float_pos()
            if x is not None:
                w.move(int(x), int(y))
            w.show()
        except Exception as e:
            log.debug("悬浮窗显示失败: %s", e)

    def hide_float(self):
        w = self.float_window
        if w is None:
            return
        try:
            w.hide()
        except Exception:
            pass

    def toggle_float(self):
        w = self.float_window
        if w is None:
            return False
        try:
            if w.hidden:
                self.show_float()
                return True
            self.hide_float()
            return False
        except Exception:
            return False

    def move_float(self, x, y):
        w = self.float_window
        if w is None:
            return
        try:
            w.move(int(x), int(y))
            self.settings.set("float_x", int(x))
            self.settings.set("float_y", int(y))
        except Exception:
            pass

    # ---------- 主窗口 ----------

    def show_main(self):
        w = self.main_window
        if w is None:
            return
        try:
            w.show()
        except Exception:
            pass
        try:
            w.restore()
        except Exception:
            pass
        try:
            w.native.Activate()
        except Exception:
            pass

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        self._dispose_tray()
        self.hide_float()
        # 先销毁悬浮窗（隐藏窗口也是 webview 的实例），再销毁主窗 → 事件循环退出
        f = self.float_window
        self.float_window = None
        if f is not None:
            try:
                f.destroy()
            except Exception:
                pass
        w = self.main_window
        if w is not None:
            try:
                w.destroy()
            except Exception:
                pass
