"""DeepLink深度连接 —— 启动入口

用法：
    python main.py                # 轻量托盘模式 + 浏览器控制台
    python main.py --window       # 桌面窗口（WebView2，内存占用较高）
    python main.py --no-window    # 仅 HTTP 服务（无窗口/托盘）
"""
import argparse
import asyncio
import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path

# 必须在导入 numpy 之前设置。OpenBLAS 默认按 CPU 核数预留线程池，
# 8 核机器上仅导入 numpy 就会多出约 225MB 私有提交内存。
# DeepLink 的音频/摄像头处理不做 BLAS 矩阵运算，限制为单线程不影响功能。
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

# av 的 libvpx 未使用选项告警（partitions）纯属噪音，静音
warnings.filterwarnings("ignore", message=r".*did not use these options.*")

FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
# PyInstaller 无控制台模式下 stdout/stderr 为 None，print/logging 会崩溃 → 指向空设备
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
log = logging.getLogger("deeplink.main")


def _bootstrap_venv():
    """未在 venv 中运行时自动切到 .venv 解释器（免手动激活）；冻结包不适用"""
    if FROZEN or sys.prefix != sys.base_prefix:
        return
    for exe in ("pythonw.exe", "python.exe"):
        p = Path(__file__).resolve().parent / ".venv" / "Scripts" / exe
        if p.exists():
            import subprocess
            subprocess.Popen(
                [str(p), str(Path(sys.argv[0]).resolve()), *sys.argv[1:]],
                cwd=str(Path(__file__).resolve().parent),
                creationflags=0x00000008)   # DETACHED_PROCESS
            sys.exit(0)


def _alert(msg):
    """无窗口模式下给用户的弹窗（冻结包窗口失败时兜底）"""
    try:
        ctypes.windll.user32.MessageBoxW(0, msg, "DeepLink深度连接", 0x30)
    except Exception:
        pass


_MUTEX = None
MAX_INSTANCES = 16


def _mutex_name(instance):
    return ("Local\\DeepLink_SingleInstance" if instance <= 1
            else "Local\\DeepLink_SingleInstance_%d" % instance)


def _try_acquire_instance(instance):
    """尝试拿到指定实例槽位的互斥锁。

    实例 1 继续使用旧版锁名，升级共存时不会误以为已有实例不存在。
    多开的每个实例使用自己的数据目录和端口，互不共享配置。
    """
    global _MUTEX
    try:
        # use_last_error=True: 让 ctypes 自己保存每次调用后的 GetLastError，
        # 避免中间其他 ctypes 调用把线程的 last-error 冲掉导致误判
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.CreateMutexW(None, False, _mutex_name(instance))
        if ctypes.get_last_error() == 183:   # ERROR_ALREADY_EXISTS
            if h:
                try:
                    k32.CloseHandle(h)
                except Exception:
                    pass
            return False
        _MUTEX = h
        return True
    except Exception:
        return True


def _wait_for_process_exit(pid, timeout=30.0):
    """等待旧 DeepLink 进程退出（用于空闲回收重启时接管端口/实例锁）。"""
    if not pid or pid <= 0:
        return True
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
        handle = k32.OpenProcess(0x00101000, False, int(pid))
        if not handle:
            return True   # 已经退出
        try:
            return k32.WaitForSingleObject(handle, max(0, int(timeout * 1000))) == 0
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False


def _consume_relaunch_env(args):
    """消费空闲回收重启环境；返回本次是否为重启进程。"""
    if os.environ.pop("DEEPLINK_INTERNAL_RESTART", "") != "1":
        return False
    try:
        prev_pid = int(os.environ.pop("DEEPLINK_INTERNAL_PREV_PID", "0") or 0)
    except ValueError:
        prev_pid = 0
    if prev_pid:
        if not _wait_for_process_exit(prev_pid):
            log.warning("等待旧进程 %d 退出超时，仍继续启动", prev_pid)
    for key, attr in (("DEEPLINK_INTERNAL_INSTANCE", "instance"),
                      ("DEEPLINK_INTERNAL_PORT", "port")):
        value = os.environ.pop(key, "")
        if value:
            try:
                setattr(args, attr, int(value))
            except ValueError:
                pass
    host = os.environ.pop("DEEPLINK_INTERNAL_HOST", "")
    if host:
        args.host = host
    if os.environ.pop("DEEPLINK_INTERNAL_MULTI", "") == "1":
        args.multi = True
    return True


def _launch_restarted(server, instance, host, port, multi):
    """启动接管用的新 DeepLink 进程；旧进程随后退出，新进程等待其 PID。"""
    if FROZEN:
        cmd = [sys.executable]
        cwd = str(Path(sys.executable).resolve().parent)
    else:
        script = Path(sys.argv[0]).resolve()
        cmd = [sys.executable, str(script)]
        cwd = str(script.parent)
    env = os.environ.copy()
    env["DEEPLINK_INTERNAL_RESTART"] = "1"
    env["DEEPLINK_INTERNAL_PREV_PID"] = str(os.getpid())
    env["DEEPLINK_INTERNAL_INSTANCE"] = str(instance)
    env["DEEPLINK_INTERNAL_HOST"] = str(host or "")
    env["DEEPLINK_INTERNAL_PORT"] = str(int(port))
    if multi:
        env["DEEPLINK_INTERNAL_MULTI"] = "1"
    else:
        env.pop("DEEPLINK_INTERNAL_MULTI", None)
    env["DEEPLINK_SESSION_HANDOFF"] = server.export_session_handoff()
    log.info("空闲回收：启动新进程接管 (实例 #%s)", instance)
    return subprocess.Popen(cmd, cwd=cwd, env=env,
                            creationflags=0x00000008)   # DETACHED_PROCESS


def _pick_instance(explicit, multi):
    """选择实例槽位。默认只保留一个实例；多开必须显式指定编号或 --multi。"""
    if explicit is not None:
        if explicit < 1 or explicit > MAX_INSTANCES:
            return None
        if multi or _try_acquire_instance(explicit):
            return explicit
        return None
    if multi:
        return 1
    if any(_instance_running(i) for i in range(1, MAX_INSTANCES + 1)):
        return None
    return 1 if _try_acquire_instance(1) else None


def _instance_running(instance):
    """检查指定实例的互斥锁是否已被其他进程持有（不取得锁）。"""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenMutexW.restype = ctypes.c_void_p
        k32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenMutexW(0x00100000, False, _mutex_name(instance))
        if h:
            try:
                k32.CloseHandle(h)
            except Exception:
                pass
            return True
    except Exception:
        pass
    return False


def _prepare_instance_env(instance):
    """在导入 server 模块之前设置实例编号和独立数据目录。"""
    os.environ["DEEPLINK_INSTANCE"] = str(instance)
    if instance <= 1 or (os.environ.get("DEEPLINK_DATA_DIR") or "").strip():
        return
    la = os.environ.get("LOCALAPPDATA") or ""
    if la:
        data_dir = Path(la) / ("DeepLink-%d" % instance)
    else:
        data_dir = Path(__file__).resolve().parent / (".deeplink-instance-%d" % instance)
    os.environ["DEEPLINK_DATA_DIR"] = str(data_dir)


def _run_server(server, host, port):
    """在独立线程跑 HTTP 服务（多站点热绑定，支持运行中改端口）"""
    try:
        import asyncio
        asyncio.run(server.run_web(host, port))
    except Exception as e:
        log.exception("HTTP 服务异常: %s", e)


def _print_banner(server, host, port):
    from server.app import advertised_ips
    from server.instance import current_id
    s = server.settings
    inst = current_id()
    print("=" * 56)
    print("  DeepLink深度连接  v" + __import__("server").__version__ +
          ("" if inst <= 1 else "  实例 #%d" % inst))
    print("  配对码: " + str(s.get("pair_code")))
    print("  本机页面: http://127.0.0.1:%d/" % port)
    for ip in advertised_ips(s):
        print("  手机访问: https://%s:%d/   (首次打开需点\"继续前往\")" % (ip, port + 1))
        print("             http://%s:%d/    (会自动跳到 HTTPS)" % (ip, port))
    print("=" * 56)


def main():
    parser = argparse.ArgumentParser(description="DeepLink深度连接")
    parser.add_argument("--window", action="store_true",
                        help="使用桌面窗口（WebView2，占用较高内存）")
    parser.add_argument("--no-window", action="store_true",
                        help="仅运行 HTTP 服务，不打开托盘或窗口")
    parser.add_argument("--multi", action="store_true", help="允许多开（测试用）")
    parser.add_argument("--instance", type=int,
                        help="指定实例编号（1-16；默认只运行一个实例，需要多开时手动指定）")
    parser.add_argument("--host", help="绑定地址(默认 0.0.0.0)")
    parser.add_argument("--port", type=int, help="端口(默认 8555)")
    parser.add_argument("--sensor-helper", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--status-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--cert-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    _bootstrap_venv()
    if args.sensor_helper:
        from server.sensor_helper import run_sensor_helper
        sys.exit(run_sensor_helper())
    if args.status_worker:
        from server.status_worker import run_status_worker
        sys.exit(run_status_worker())
    if args.cert_worker:
        from server.certs import run_cert_worker
        sys.exit(run_cert_worker())
    relaunched = _consume_relaunch_env(args)

    instance = _pick_instance(args.instance, args.multi)
    if instance is None:
        if args.instance is not None:
            log.warning("实例 #%s 已在运行，本次退出", args.instance)
            _alert("DeepLink深度连接 实例 #%s 已在运行中。\n\n"
                   "请先关闭该实例，或改用其他 --instance 编号。" % args.instance)
        else:
            log.warning("已有 DeepLink 实例在运行，本次退出")
            _alert("DeepLink深度连接 已在运行中。\n\n"
                   "请从右下角系统托盘打开已有控制台；如需多开，"
                   "请使用 --instance 2 等参数指定实例编号。")
        return
    _prepare_instance_env(instance)
    if instance > 1:
        log.info("启动 DeepLink 实例 #%d（独立配置目录）", instance)

    from server.log import setup_logging
    setup_logging()
    from server.app import Server, randomize_startup_settings

    server = Server()
    if args.host:
        server.settings.set("host", args.host)
    if not relaunched and server.settings.get("randomize_on_start"):
        randomize_startup_settings(server.settings, skip_port=args.port is not None)
    if args.port:
        server.settings.set("port", args.port)

    host = str(server.settings.get("host") or "0.0.0.0")
    port = int(server.settings.get("port") or 8555)
    # 端口自检：浏览器会屏蔽部分端口（ERR_UNSAFE_PORT），被别的程序占用也自动避让
    from server.ports import pick_free_port, port_problem, safe_port
    stored = port
    why = port_problem(port)
    if why:
        port = safe_port(port)
        log.warning("%s；已自动改用端口 %d", why, port)
    free = pick_free_port(host, port)
    if free != port:
        log.warning("端口 %d 已被占用，已自动改用端口 %d", port, free)
        port = free
    if port != stored:
        server.settings.set("port", port)
    _print_banner(server, host, port)

    if args.no_window:
        try:
            _run_server(server, host, port)
        except KeyboardInterrupt:
            print("\n已退出")
        return

    # 默认轻量托盘模式：不加载 WebView2、.NET/传感器和音频线程，等首次使用时再启动。
    if not args.window:
        try:
            from server.instance import window_title
            from gui.tray import TrayIcon
            tray = TrayIcon(f"http://127.0.0.1:{port}", window_title())
        except Exception as e:
            log.exception("托盘模式初始化失败，回退桌面窗口: %s", e)
        else:
            server.set_alert_handler(tray.alert)

            def _on_idle_reclaim():
                proc = _launch_restarted(server, instance, host, port, args.multi)
                if tray.request_close("空闲内存回收重启"):
                    return
                try:
                    proc.terminate()
                except Exception:
                    pass
                raise RuntimeError("托盘关闭请求失败，已取消空闲回收重启")

            server.set_reclaim_handler(_on_idle_reclaim)
            http_thread = threading.Thread(target=_run_server, args=(server, host, port),
                                           daemon=True, name="http-server")
            http_thread.start()
            try:
                if not relaunched:
                    tray.notify("DeepLink深度连接",
                                "已在系统托盘运行，点击此处打开控制台", warning=False)
                tray.run()
            finally:
                server.set_reclaim_handler(None)
                server.set_alert_handler(None)
                server.stop_threads()
            return

    # 窗口模式：webview 占用主线程，HTTP 服务跑子线程。
    # pythonnet 必须先于任何 CLR 导入初始化（pywebview/传感器都依赖 CLR）；
    # 现在 server.app 已延迟导入重型组件，因此窗口模式下在启动线程前初始化即可。
    from server.dotnet import init_clr
    init_clr()
    server.start_threads()
    from gui.window import WindowManager
    mgr = WindowManager(f"http://127.0.0.1:{port}", server.settings)
    server.set_alert_handler(mgr.alert_disconnect)
    http_thread = threading.Thread(target=_run_server, args=(server, host, port),
                                   daemon=True, name="http-server")
    http_thread.start()
    try:
        mgr.start()
    except BaseException as e:
        server.set_alert_handler(None)
        log.exception("窗口模式失败，退回后台模式: %s", e)
        _alert("窗口初始化失败（可能缺少 WebView2 运行时）。\n服务已在后台运行，详情见日志：\n%LOCALAPPDATA%\\DeepLink\\logs\\app.log")
    else:
        server.set_alert_handler(None)
        server.stop_threads()
        return
    # 窗口失败回退：同一份 HTTP 服务继续跑，进程常驻
    try:
        http_thread.join()
    except KeyboardInterrupt:
        print("\n已退出")


if __name__ == "__main__":
    main()
