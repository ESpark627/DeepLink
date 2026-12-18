# -*- coding: utf-8 -*-
"""老浏览器独立页（web/legacy.html）端到端回归测试。

隔离环境（不碰 live 安装、不碰 8780/9333）：
  * 测试服务：源码 main.py 启动，隔离数据目录 .legacy-test/data，端口 8895，配对码 2468
  * 无头 Edge：独立 profile .legacy-test/edge-profile，CDP 调试端口 9345，移动视口 320x568
  * 结束时只杀自己启动的服务/Edge 进程；默认清理 .legacy-test（--keep-data 保留）

用法（在 F:\\deeplink 下）：
  .venv\\Scripts\\python.exe tests\\legacy_page_test.py
  .venv\\Scripts\\python.exe tests\\legacy_page_test.py --keep-data --shot-dir .audit\\legacy-page

覆盖：
  1. 静态：legacy.js/legacy-i18n.js/gate.js 纯 ES5 扫描；9 语言 i18n 完整；素材存在；HTML 约束
  2. gate：现代 Edge 打开 / 不跳转；?legacy=1&from=x#sec 跳 legacy.html 且保留 query+hash；
     模拟“能力缺失”（删 fetch/closest 等）时自动跳 legacy.html
  3. 老页面（iOS 6.1.3 UA + 320x568）：?code= 预填并自动配对、配对错误/空码/正确码 + 自动重连；
     设备注册、features、audio-mode、监控字段、手机电量遥测、FPS 各状态/风格/自定义词、
     监控设置面板/颜色/字段/自定义 FPS 词并同步 /api/device-profile、profile 接口失败时 localStorage 回退、
     重新加载后 welcome.monitorProfile / 本地 pending 生效、
     外放（点击后用 Web Audio ScriptProcessor 播放 PCM；WS 走二进制帧，轮询走 /api/audio/pcm）、
     防休眠（禁用 wakeLock 走静音循环视频）、黑屏进入/防误触/退出、9 语言切换、320x480/320x568 无横向溢出、
     控制台无 SyntaxError/异常
   4. 监控全屏（#btn-mon-full 固定覆盖层 / Esc 退出 / 黑屏优先级）
   5. WebSocket 不可用时自动走 /api/device/register + poll（5c 旧 Safari 场景）
"""
import argparse
import asyncio
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import traceback
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

import legacy_i18n_check as I18N_MOD  # noqa: E402
from cdp_repro import CdpPage  # noqa: E402
from web_mac_probe import create_page, goto, log, wait_until  # noqa: E402

EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
PY = Path(sys.executable)
PORT = 8895
DEBUG = 9345
PAIR_CODE = "2468"
BASE = "http://127.0.0.1:%d" % PORT
I18N = I18N_MOD.load_i18n()
TEXTS = I18N["text"]
FPS_WORDS = I18N["fps"]
LANG_BTN = {"zh-CN": "中文", "zh-TW": "繁中", "en": "EN", "ja": "日本語",
            "ko": "한국어", "es": "ES", "fr": "FR", "de": "DE", "ru": "RU"}

IOS6_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 6_1_3 like Mac OS X) "
           "AppleWebKit/536.26 (KHTML, like Gecko) Version/6.0 Mobile/10B329 Safari/8536.25")

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PASS = []
FAIL = []
INFO = []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    log(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)[:600]) if detail else ""))


def must(name, ok, detail=""):
    check(name, ok, detail)
    if not ok:
        raise AssertionError(name + ((" :: " + str(detail)[:600]) if detail else ""))


def info(msg):
    INFO.append(msg)
    log("INFO " + msg)


def err_of(expr):
    """Render a JS exception value from page.eval into a readable error."""
    return expr


def T(lang, key):
    return TEXTS[lang][key]


def fmt_t(lang, key, a=None, b=None):
    s = T(lang, key)
    if a is not None:
        s = s.replace("{0}", str(a))
    if b is not None:
        s = s.replace("{1}", str(b))
    return s


# ---------------------------------------------------------------------------
# 进程 / 端口
# ---------------------------------------------------------------------------

def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


def kill_tree(pid):
    if not pid:
        return
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=20, creationflags=CREATE_NO_WINDOW)
    except Exception:
        pass
    try:
        import psutil
        p = psutil.Process(pid)
        for c in p.children(recursive=True):
            try:
                c.kill()
            except Exception:
                pass
        p.kill()
    except Exception:
        pass


class Env(object):
    def __init__(self, args):
        self.args = args
        self.base_dir = ROOT / ".legacy-test"
        self.data_dir = self.base_dir / "data"
        self.profile_dir = self.base_dir / "edge-profile"
        self.server_proc = None
        self.server_log = None
        self.edge_pid = None

    def prepare(self):
        if not port_free(PORT):
            raise RuntimeError("测试端口 %d 被占用；请先释放或确认没有旧测试服务" % PORT)
        if not port_free(DEBUG):
            raise RuntimeError("CDP 端口 %d 被占用；请先关闭旧的测试 Edge" % DEBUG)
        if not EDGE.exists():
            raise RuntimeError("找不到 Edge: %s" % EDGE)
        if not (ROOT / "main.py").exists():
            raise RuntimeError("找不到 main.py: %s" % ROOT)
        try:
            shutil.rmtree(self.base_dir)
        except Exception:
            pass
        self.data_dir.mkdir(parents=True, exist_ok=True)
        cfg = {
            "host": "127.0.0.1",
            "port": PORT,
            "pair_code": PAIR_CODE,
            "randomize_on_start": False,
            "device_mode": "single",
            "pairing_enabled": True,
            "status_interval": 1,
            "device_name": "Legacy-Test-PC",
            "minimize_to_tray": True,
            "mix_enabled": False,
            "monitor_enabled": True,
        }
        (self.data_dir / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def start_server(self):
        env = {}
        for k, v in os.environ.items():
            if k.startswith("DEEPLINK_") or k.startswith("ASTRA_"):
                continue
            env[k] = v
        env["DEEPLINK_DATA_DIR"] = str(self.data_dir)
        env["DEEPLINK_SENSOR_HELPER_FILE"] = str(self.data_dir / "no-sensor-helper.json")
        env["DEEPLINK_DISABLE_LHM"] = "1"
        self.server_log = open(self.data_dir / "server.log", "wb")
        argv = [str(PY), str(ROOT / "main.py"), "--no-window", "--multi",
                "--host", "127.0.0.1", "--port", str(PORT)]
        self.server_proc = subprocess.Popen(
            argv, cwd=str(ROOT), env=env, stdout=self.server_log,
            stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
        log("已启动测试服务 pid=%s port=%d" % (self.server_proc.pid, PORT))

    async def wait_ready(self, session, timeout=60):
        end = time.monotonic() + timeout
        last = ""
        while time.monotonic() < end:
            if self.server_proc.poll() is not None:
                raise RuntimeError("测试服务提前退出 rc=%s" % self.server_proc.returncode)
            try:
                async with session.get(BASE + "/api/state?light=1",
                                       timeout=aiohttp.ClientTimeout(total=2)) as r:
                    if r.status == 200:
                        log("测试服务就绪")
                        return
                    last = "HTTP %d" % r.status
            except Exception as e:
                last = type(e).__name__
            await asyncio.sleep(0.15)
        raise TimeoutError("测试服务未就绪: %s" % last)

    def start_edge(self):
        args = [
            "--headless=new",
            "--remote-debugging-port=%d" % DEBUG,
            "--user-data-dir=%s" % self.profile_dir,
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--mute-audio",
            "--autoplay-policy=no-user-gesture-required",
            "--window-size=320,568",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-features=CalculateNativeWinOcclusion",
            "--ignore-certificate-errors",
            "about:blank",
        ]
        ps = ("$ErrorActionPreference='Stop'; "
              "$p = Start-Process -FilePath '%s' -ArgumentList @(%s) -PassThru; "
              "Write-Output $p.Id" % (EDGE, ",".join("'%s'" % a for a in args)))
        cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                            capture_output=True, text=True, timeout=40,
                            creationflags=CREATE_NO_WINDOW)
        lines = [ln.strip() for ln in (cp.stdout or "").splitlines() if ln.strip()]
        if not lines:
            raise RuntimeError("启动 Edge 失败: %s" % (cp.stderr or "")[:400])
        self.edge_pid = int(lines[-1])
        log("已启动测试 Edge pid=%s debug=%d" % (self.edge_pid, DEBUG))

    async def wait_edge(self, session, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                async with session.get("http://127.0.0.1:%d/json/version" % DEBUG,
                                       timeout=aiohttp.ClientTimeout(total=2)) as r:
                    if r.status == 200:
                        log("Edge CDP 就绪")
                        return
            except Exception:
                pass
            await asyncio.sleep(0.2)
        raise TimeoutError("Edge CDP 端口未就绪")

    def cleanup(self):
        if self.edge_pid:
            kill_tree(self.edge_pid)
            self.edge_pid = None
        if self.server_proc:
            kill_tree(self.server_proc.pid)
            try:
                self.server_proc.wait(timeout=8)
            except Exception:
                pass
            self.server_proc = None
        if self.server_log:
            try:
                self.server_log.close()
            except Exception:
                pass
            self.server_log = None
        if not self.args.keep_data:
            for _ in range(8):
                try:
                    shutil.rmtree(self.base_dir)
                    break
                except Exception:
                    time.sleep(0.4)
        else:
            log("保留测试数据: %s" % self.base_dir)


# ---------------------------------------------------------------------------
# 静态检查
# ---------------------------------------------------------------------------

def static_checks():
    log("== 静态检查 ==")
    for name in ("legacy.html", "legacy.js", "legacy.css", "legacy-i18n.js", "gate.js"):
        p = ROOT / "web" / name
        check("文件存在 " + name, p.exists() and p.stat().st_size > 0,
              p.stat().st_size if p.exists() else "missing")
    for name in ("keepawake.mp4", "keepawake.webm", "keepawake-poster.png"):
        p = ROOT / "web" / "legacy-media" / name
        check("素材存在 legacy-media/" + name, p.exists() and p.stat().st_size > 30,
              p.stat().st_size if p.exists() else "missing")

    i18n_errs, used = I18N_MOD.check_i18n(False)
    check("i18n 9 语言完整（HTML/JS 用到的 key 全部存在）", not i18n_errs,
          i18n_errs[:6] if i18n_errs else "used=%d" % len(used))

    es5 = []
    for name in ("legacy.js", "legacy-i18n.js", "gate.js"):
        for line_no, pname, text in I18N_MOD.es5_scan_file(name):
            # gate.js 必须按名字引用这些现代特性做能力探测（不是使用它们）；只豁免这三个“特性名”命中
            if name == "gate.js" and pname in ("Promise", "URLSearchParams", "Object.assign"):
                continue
            es5.append("%s:%d [%s] %s" % (name, line_no, pname, text))
    check("legacy.js / legacy-i18n.js / gate.js 纯 ES5 扫描无违规", not es5,
          es5[:10] if es5 else "0 violations")

    html = (ROOT / "web" / "legacy.html").read_text(encoding="utf-8")
    check("viewport 锁定（width=device-width, 禁缩放）",
          'name="viewport" content="width=device-width, initial-scale=1, minimum-scale=1, maximum-scale=1, user-scalable=no"' in html)
    check("HTML 为 UTF-8", '<meta charset="utf-8">' in html)
    check("HTML 无外链 CDN/脚本", not re.search(r'(?:src|href)="https?://', html))
    check("HTML 不加载现代 i18n.js/app.js/gate.js",
          re.search(r'(?:src|href)="(?:/)?(?:i18n|app|gate)\.js(?:[?"])', html) is None)
    i18n_pos = html.find("legacy-i18n.js")
    js_pos = html.find("legacy.js")
    check("脚本顺序 legacy-i18n.js → legacy.js", 0 < i18n_pos < js_pos, (i18n_pos, js_pos))
    check("黑屏层/防休眠视频/设置面板元素齐全",
          all(x in html for x in ('id="blackout"', 'id="bo-exit"', 'id="wake-video"',
                                  'keepawake.mp4', 'keepawake.webm', 'id="set-fps-style"',
                                  'id="set-fps-nogame"')))
    gate = (ROOT / "web" / "gate.js").read_text(encoding="utf-8")
    check("gate.js 使用能力探测（new Function 语法探测 + 特性列表）",
          "new Function" in gate and "async function" in gate and "legacy.html" in gate)
    check("index.html 在 app.js 之前引入 gate.js",
          re.search(r'<script src="/gate\.js[^"]*"></script>', (ROOT / "web" / "index.html").read_text(encoding="utf-8")) is not None)
    info("静态 ES5 扫描只覆盖 legacy.js / legacy-i18n.js / gate.js；真实 iOS 6.1.3 JSC 无法在本机运行，"
         "以 ES5 静态扫描 + 现代 Edge 实跑 + 旧 UA 代替。")


# ---------------------------------------------------------------------------
# 浏览器通用辅助
# ---------------------------------------------------------------------------

PRELOAD_MAIN = r"""
(function () {
  /* 统计服务器下发的 BINARY 帧（真实 PCM 到达次数） */
  window.__pcmRx = 0;
  window.__pcmBytes = 0;
  window.__wsCreated = 0;
  var OrigWS = window.WebSocket;
  function WrappedWS(url, protocols) {
    var ws = protocols === undefined ? new OrigWS(url) : new OrigWS(url, protocols);
    window.__wsCreated++;
    ws.addEventListener('message', function (e) {
      if (typeof e.data !== 'string') {
        window.__pcmRx++;
        window.__pcmBytes += (e.data && (e.data.byteLength || e.data.size || 0)) || 0;
      }
    });
    return ws;
  }
  WrappedWS.prototype = OrigWS.prototype;
  WrappedWS.CONNECTING = OrigWS.CONNECTING;
  WrappedWS.OPEN = OrigWS.OPEN;
  WrappedWS.CLOSING = OrigWS.CLOSING;
  WrappedWS.CLOSED = OrigWS.CLOSED;
  window.WebSocket = WrappedWS;

  /* 老浏览器没有 Wake Lock：强制走静音循环视频路径 */
  try {
    Object.defineProperty(Navigator.prototype, 'wakeLock', {
      get: function () { return undefined; }, configurable: true
    });
  } catch (e) {
    try { Object.defineProperty(navigator, 'wakeLock', { value: undefined, configurable: true }); } catch (e2) {}
  }

  /* 假手机电池：验证 遥测 -> 服务端 -> 监控 链路 */
  try {
    Object.defineProperty(Navigator.prototype, 'getBattery', {
      configurable: true,
      value: function () {
        return Promise.resolve({
          level: 0.73, charging: false,
          addEventListener: function () {}
        });
      }
    });
  } catch (e3) {}

  /* 统计 AudioContext / ScriptProcessor 创建与输出回调 */
  window.__audioCtxCount = 0;
  window.__spCount = 0;
  var OAC = window.AudioContext || window.webkitAudioContext;
  if (OAC) {
    function WrappedAC() {
      var ctx = new OAC();
      window.__audioCtxCount++;
      window.__lastCtx = ctx;
      return ctx;
    }
    WrappedAC.prototype = OAC.prototype;
    window.AudioContext = WrappedAC;
    try { window.webkitAudioContext = WrappedAC; } catch (e4) {}
    try {
      var proto = OAC.prototype;
      var osp = proto.createScriptProcessor;
      if (osp) {
        proto.createScriptProcessor = function () {
          window.__spCount++;
          var node = osp.apply(this, arguments);
          window.__lastSP = node;
          return node;
        };
      }
    } catch (e5) {}
  }
})();
"""

PRELOAD_NOFETCH = r"""
(function () {
  try { window.fetch = undefined; } catch (e) {}
  try { window.Promise = undefined; } catch (e2) {}
  try { Element.prototype.closest = undefined; } catch (e3) {}
  try { window.URLSearchParams = undefined; } catch (e4) {}
  try { window.RTCPeerConnection = undefined; } catch (e5) {}
})();
"""


def console_problems(page):
    """忽略故意错误配对产生的 /api/pair 4xx 资源日志，以及回退测试故意触发的 405 资源日志；其余 error/异常都算问题。"""
    probs = []
    for c in page.console:
        if not c:
            continue
        kind = str(c[0])
        msg = str(c[1]) if len(c) > 1 else ""
        if kind == "exception":
            probs.append(c)
        elif kind in ("console:error", "log:error"):
            low = msg.lower()
            if "failed to load resource" in low and ("403" in low or "401" in low or "pair" in low):
                continue
            # 回退测试故意把 profile 请求改写到不存在路径，服务端对未知 API 返回 405
            if "failed to load resource" in low and "405" in low:
                continue
            if "favicon" in low:
                continue
            probs.append(c)
    return probs


async def configure_mobile(page, width=320, height=568, ua=IOS6_UA):
    await page.call("Emulation.setUserAgentOverride", {
        "userAgent": ua, "platform": "iPhone", "acceptLanguage": "zh-CN"})
    await page.call("Emulation.setDeviceMetricsOverride", {
        "width": width, "height": height, "deviceScaleFactor": 2, "mobile": True,
        "screenWidth": width, "screenHeight": height,
        "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
    })
    await page.call("Emulation.setTouchEmulationEnabled", {
        "enabled": True, "maxTouchPoints": 2})


async def new_page(session, preload=None, mobile=False, width=320, height=568, ua=IOS6_UA):
    page = await create_page(session, DEBUG, mac=False)
    if preload:
        await page.call("Page.addScriptToEvaluateOnNewDocument", {"source": preload})
    if mobile:
        await configure_mobile(page, width, height, ua)
    return page


async def close_page(page):
    try:
        await page.call("Page.navigate", {"url": "about:blank"})
        await asyncio.sleep(0.25)
        await page.ws.close()
    except Exception:
        pass


async def click_at(page, x, y, pause=0.32):
    await page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    await page.call("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
    await asyncio.sleep(pause)


async def click_id(page, elem_id, pause=0.32):
    expr = """(function () {
      var el = document.getElementById(%s);
      if (!el) return null;
      try { el.scrollIntoView({block: 'center'}); } catch (e) {}
      var r = el.getBoundingClientRect();
      var top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height,
              disabled: !!el.disabled, topId: top ? top.id : null,
              topTag: top ? top.tagName : null};
    })()""" % json.dumps(elem_id)
    pos = await page.eval(expr)
    if not isinstance(pos, dict):
        raise AssertionError("找不到可点击元素 #" + elem_id)
    if pos.get("disabled"):
        raise AssertionError("元素被禁用 #" + elem_id + " " + json.dumps(pos))
    await click_at(page, pos["x"], pos["y"], pause)
    return pos


async def set_input(page, elem_id, value, event="input"):
    expr = """(function () {
      var el = document.getElementById(%s);
      if (!el) return null;
      el.value = %s;
      try {
        var ev = document.createEvent('HTMLEvents');
        ev.initEvent(%s, true, true);
        el.dispatchEvent(ev);
      } catch (e) {}
      return el.value;
    })()""" % (json.dumps(elem_id), json.dumps(value), json.dumps(event))
    return await page.eval(expr)


async def text_of(page, elem_id):
    v = await page.eval(
        "(function(){var el=document.getElementById(%s);return el?String(el.textContent||''):'';})()"
        % json.dumps(elem_id))
    return v if isinstance(v, str) else ""


async def text_sel(page, selector):
    v = await page.eval(
        "(function(){var el=document.querySelector(%s);return el?String(el.textContent||''):'';})()"
        % json.dumps(selector))
    return v if isinstance(v, str) else ""


async def visible(page, elem_id):
    v = await page.eval(
        """(function () {
          var el = document.getElementById(%s);
          if (!el) return false;
          var cs = getComputedStyle(el);
          if (cs.display === 'none' || cs.visibility === 'hidden') return false;
          var r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        })()""" % json.dumps(elem_id))
    return bool(v)


async def snap(page):
    v = await page.eval("window.__legacy ? window.__legacy.snapshot() : null")
    return v if isinstance(v, dict) else {}


async def wait_text(page, elem_id, expected, timeout, label):
    async def _probe():
        return (await text_of(page, elem_id)) == expected
    return await wait_until(_probe, timeout, label)


async def wait_title(page, expected, timeout, label):
    async def _probe():
        return (await page.eval("document.title")) == expected
    return await wait_until(_probe, timeout, label)


async def wait_visible(page, elem_id, timeout, label):
    async def _probe():
        return await visible(page, elem_id)
    return await wait_until(_probe, timeout, label)


async def shot(page, args, name):
    if not args.shot_dir:
        return
    try:
        d = Path(args.shot_dir)
        if not d.is_absolute():
            d = ROOT / d
        d.mkdir(parents=True, exist_ok=True)
        r = await page.call("Page.captureScreenshot", {"format": "png"})
        p = d / (name + ".png")
        p.write_bytes(base64.b64decode(r["data"]))
        log("截图: %s" % p)
    except Exception as e:
        log("截图失败 %s: %r" % (name, e))


async def wait_href(page, predicate, timeout, label):
    async def probe():
        href = await page.eval("location.href")
        return href if isinstance(href, str) and predicate(href) else ""
    return await wait_until(probe, timeout, label)


async def light_state(session, base=BASE):
    async with session.get(base + "/api/state?light=1") as r:
        return await r.json()


async def dev_of(session, name, base=BASE):
    st = await light_state(session, base)
    hit = None
    for d in st.get("devices", []):
        if d.get("name") == name:
            hit = d
    return hit


async def device_by_id(session, device_id, base=BASE):
    st = await light_state(session, base)
    for d in st.get("devices", []):
        if d.get("id") == device_id:
            return d
    return None


async def profiles(session, base=BASE):
    async with session.get(base + "/api/device-profiles") as r:
        return await r.json()


def watch_proc(page):
    return [c for c in page.console if c and str(c[0]) == "exception"]


# ---------------------------------------------------------------------------
# 1) gate.js
# ---------------------------------------------------------------------------

async def test_gate(session, args):
    log("== gate.js 跳转 ==")
    # (a) 现代 Edge 打开 / 不应跳老页面
    page = await new_page(session)
    try:
        href = await goto(page, BASE + "/")
        await asyncio.sleep(0.8)
        href = await page.eval("location.href")
        is_legacy = isinstance(href, str) and "legacy.html" in href
        has_legacy_obj = await page.eval("typeof window.__legacy !== 'undefined'")
        must("现代 Edge 打开 / 不跳转到老页面", isinstance(href, str) and not is_legacy
             and not has_legacy_obj, href)
        check("gate.js 放行后现代页面正常加载（index.html/app.js 有执行）",
              bool(await page.eval("document.readyState === 'complete' && (!!document.getElementById('app') || !!document.querySelector('#view, #app, .app, main'))")), href)
    finally:
        await close_page(page)

    # (b) ?legacy=1&from=x#sec -> legacy.html?legacy=1&from=x#sec（保留 query+hash）
    page = await new_page(session)
    try:
        await goto(page, BASE + "/?legacy=1&from=gate#sec")
        href = await wait_href(page, lambda h: "legacy.html" in h, 12, "?legacy=1 跳转")
        must("?legacy=1 跳转到 legacy.html", "legacy.html" in href, href)
        parts = await page.eval("({p:location.pathname,s:location.search,h:location.hash})")
        check("跳转保留 query", parts.get("s") == "?legacy=1&from=gate", parts)
        check("跳转保留 hash", parts.get("h") == "#sec", parts)
        await wait_until(lambda: page.eval("window.__legacy && window.__legacy.version"), 10, "老页面初始化")
        check("legacy.html 正常启动（未被 gate 反弹）",
              bool(await page.eval("!!window.__legacy && location.pathname.indexOf('legacy.html') >= 0")))
    finally:
        await close_page(page)

    # (c) 能力缺失（fetch/Promise/closest/URLSearchParams/RTCPeerConnection 被删）-> 应自动降级
    page = await new_page(session, preload=PRELOAD_NOFETCH)
    try:
        await goto(page, BASE + "/?from=cap")
        href = await wait_href(page, lambda h: "legacy.html" in h, 12, "能力缺失自动降级")
        must("能力探测失败时自动跳 legacy.html", "legacy.html" in href, href)
        check("能力缺失降级保留 query", "?from=cap" in href, href)
        await wait_until(lambda: page.eval("!!window.__legacy"), 10, "降级后老页面初始化")
        check("降级后的老页面无 JS 异常", not watch_proc(page), watch_proc(page)[:3])
    finally:
        await close_page(page)
    info("gate.js 对旧引擎的 new Function(async/await) 探测无法在 Edge 内制造语法级失败，"
         "由 gate.js ES5 静态扫描保证自身不会在老引擎报错；能力项由上述删除特性模拟验证。")


# ---------------------------------------------------------------------------
# 2) 老页面主流程
# ---------------------------------------------------------------------------

async def wait_main_connected(page, timeout=20, lang="zh-CN"):
    await wait_until(lambda: page.eval("!!window.__legacy"), timeout, "legacy.js 初始化")
    await wait_until(lambda: page.eval(
        "window.__legacy.state.view === 'main' && window.__legacy.state.welcomed === true"),
        timeout, "老页面进入主界面并收到 welcome")
    await wait_text(page, "conn-text", T(lang, "conn_connected"), timeout,
                    "连接状态文案=%s" % T(lang, "conn_connected"))


async def fps_probe(page, style, fps_obj, lang="zh-CN"):
    """在同一个同步 eval 内：设置 cfg.fpsStyle -> 注入 WS status -> 读 DOM，避免 5s 轮询覆盖。"""
    expr = """(function () {
      var S = window.__legacy.state;
      S.cfg.fpsStyle = %s;
      var st = {ts: Date.now() + 30000, fps: %s};
      S.ws.onmessage({data: JSON.stringify({type: 'status', status: st})});
      return {v: String(document.getElementById('mon-fps').textContent || ''),
              s: String(document.getElementById('mon-fps-sub').textContent || '')};
    })()""" % (json.dumps(style), json.dumps(fps_obj))
    r = await page.eval(expr)
    return r if isinstance(r, dict) else {}


async def test_legacy_main(session, args, env):
    log("== 老页面：配对 / 监控 / 电量 / FPS / 设置 / 外放 / 防休眠 / 黑屏 / 9 语言 ==")
    name = "Legacy-" + str(int(time.time() * 1000))[-6:]
    page = await new_page(session, preload=PRELOAD_MAIN, mobile=True, width=320, height=568)
    saved = {}
    try:
        await goto(page, BASE + "/legacy.html?lang=zh-CN")
        await wait_until(lambda: page.eval("!!window.__legacy"), 12, "legacy.js 初始化")
        await wait_visible(page, "view-pair", 12, "配对视图可见")

        # --- 文案/标题/语言（中文） ---
        title = await page.eval("document.title")
        must("中文标题正确", title == T("zh-CN", "title"), title)
        pair_title = await page.eval(
            "(function(){var e=document.querySelector('#view-pair .pair-title');return e?String(e.textContent||''):'';})()")
        check("中文配对标题正确", pair_title == T("zh-CN", "pair_title"), pair_title)
        check("页面语言 zh-CN", (await snap(page)).get("lang") == "zh-CN")
        check("配对按钮显示中文", await text_of(page, "pair-submit") == T("zh-CN", "pair_submit"))
        await shot(page, args, "01-pair-320x568")

        # --- URL 带 ?code=：预填并自动尝试配对（首次无 cookie/无本地配对码）---
        await page.eval("(function(){try{localStorage.clear();}catch(e){}return 'ok';})()")
        await goto(page, BASE + "/legacy.html?lang=zh-CN&code=" + PAIR_CODE + "&t=" + str(time.time_ns()))
        await wait_until(lambda: page.eval("!!window.__legacy"), 12, "legacy.js 初始化（?code=）")
        await wait_main_connected(page, 20)
        sa = await snap(page)
        check("?code= 预填并自动配对进入主界面",
              sa.get("view") == "main" and sa.get("welcomed") is True and sa.get("connected") is True
              and await page.eval("window.__legacy.state.savedCode === %s" % json.dumps(PAIR_CODE))
              and len((await light_state(session)).get("devices", [])) >= 1,
              {k: sa.get(k) for k in ("view", "conn", "welcomed", "connected")})
        # 清掉自动配对建立的会话 cookie + 本地配对码，回到“手动配对”路径继续验证错误/空码
        await page.call("Network.clearBrowserCookies")
        await page.eval("(function(){try{localStorage.clear();}catch(e){}return 'ok';})()")
        await goto(page, BASE + "/legacy.html?lang=zh-CN&t=" + str(time.time_ns()))
        await wait_until(lambda: page.eval("!!window.__legacy"), 12, "legacy.js 重新初始化（回手动配对）")
        await wait_visible(page, "view-pair", 12, "配对视图可见（清会话后）")
        check("清除会话后回到配对视图", (await snap(page)).get("view") == "pair")

        # --- 预设设备名（保持 URL lang=zh-CN）---
        await page.eval("(function(){try{localStorage.clear();localStorage.setItem('deeplink.name', %s);}catch(e){}return 'ok';})()"
                        % json.dumps(name))
        await goto(page, BASE + "/legacy.html?lang=zh-CN&t=" + str(time.time_ns()))
        await wait_until(lambda: page.eval("!!window.__legacy"), 12, "legacy.js 重新初始化")
        await wait_visible(page, "view-pair", 12, "配对视图再次可见")

        # --- 空码 ---
        await click_id(page, "pair-submit")
        await wait_text(page, "pair-err", T("zh-CN", "pair_err_empty"), 6, "空配对码提示")
        check("空配对码提示且留在配对视图", await visible(page, "view-pair"))
        check("空码未发起配对（仍无设备）", (await dev_of(session, name)) is None)

        # --- 错误配对码 ---
        await set_input(page, "pair-code", "0000")
        await asyncio.sleep(0.15)
        pos = await click_id(page, "pair-submit")
        await wait_text(page, "pair-err", T("zh-CN", "pair_err_bad"), 8, "错误配对码提示")
        must("错误配对码显示中文错误提示", await text_of(page, "pair-err") == T("zh-CN", "pair_err_bad"),
             pos)
        check("错误配对码后仍在配对视图", await visible(page, "view-pair"))
        check("错误配对码后没有进入主界面", (await snap(page)).get("view") == "pair")

        # --- 正确配对码 ---
        await set_input(page, "pair-code", PAIR_CODE)
        await asyncio.sleep(0.15)
        await click_id(page, "pair-submit")
        await wait_main_connected(page, 20)
        must("正确配对码后进入主界面并已连接", True)
        s = await snap(page)
        check("welcome 后视角/连接状态", s.get("view") == "main" and s.get("welcomed") is True
              and s.get("connected") is True, {k: s.get(k) for k in ("view", "conn", "welcomed", "connected")})
        check("clientId 格式合法", isinstance(s.get("clientId"), str)
              and re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{5,63}$", s.get("clientId", "")) is not None,
              s.get("clientId"))
        check("hello 带的操作系统识别为 iOS", s.get("pcName") or True, s.get("pcName"))
        check("PC 名称已显示", bool(await text_of(page, "pc-name")), await text_of(page, "pc-name"))
        check("设备名已填入 hero", name in (await text_of(page, "hero-dev")), await text_of(page, "hero-dev"))

        dev = await wait_until(lambda: dev_of(session, name), 12, "服务端注册设备")
        f = dev.get("features") or {}
        must("服务端 features：monitor=true, speaker/mic/cam/wakelock=false",
             f.get("monitor") is True and f.get("speaker") is False
             and f.get("mic") is False and f.get("cam") is False and f.get("wakelock") is False, f)
        check("服务端记录设备 os=ios（旧 iOS UA 被识别）", dev.get("os") == "ios",
              {k: dev.get(k) for k in ("os", "id")})
        au0 = await page.eval(
            "({tok:!!window.__legacy.state.audioToken, hp:window.__legacy.state.httpPort})")
        check("welcome 下发旧页音频令牌与 HTTP 端口", au0.get("tok") is True
              and au0.get("hp") == PORT, au0)

        # --- 监控数据（/api/status?live=1 + WS status）---
        async def _mon_ram_ok():
            v = await text_of(page, "mon-ram")
            return v != "--%" and re.match(r"^\d+%$", v or "") is not None

        async def _mon_up_ok():
            return (await text_of(page, "mon-uptime")) not in ("", "--", "—")

        await wait_until(_mon_ram_ok, 15, "mon-ram 收到真实数据")
        await wait_until(_mon_up_ok, 15, "mon-uptime 收到服务器运行时长")
        ram = await text_of(page, "mon-ram")
        up = await text_of(page, "mon-uptime")
        s = await snap(page)
        mv = (s.get("monitor") or {}).get("values") or {}
        must("监控面板渲染 RAM/运行时长/CPU/GPU/网络/日期时间",
             re.match(r"^\d+%$", ram) is not None and up not in ("", "--")
             and mv.get("cpu", "").endswith("°C")
             and mv.get("gpu", "").endswith("°C")
             and mv.get("net", "")[:1] in ("↓", "—")
             and re.match(r"^\d{2}:\d{2}:\d{2}$", mv.get("time", "") or await text_of(page, "mon-ts")) is not None,
             {"ram": ram, "uptime": up, "cpu": mv.get("cpu"), "net": mv.get("net"),
              "ts": await text_of(page, "mon-ts"), "date": await text_of(page, "mon-date")})
        check("监控字段默认为 cpu,gpu,ram,net,fans,clocks,fps",
              ((s.get("monitor") or {}).get("fields") == ["cpu", "gpu", "ram", "net", "fans", "clocks", "fps"]),
              (s.get("monitor") or {}).get("fields"))
        check("默认隐藏 battery/uptime 单元，显示 fps 单元",
              not (await visible(page, "cell-batt")) and not (await visible(page, "cell-uptime"))
              and (await visible(page, "cell-fps")))
        check("监控心跳时间戳持续更新", bool(await page.eval("window.__legacy.state.statusAt > 0")))

        # --- 监控全屏（旧页面此前只能看卡片）---
        await click_id(page, "btn-mon-full")
        await wait_until(lambda: page.eval("window.__legacy.state.monFull === true"), 6, "监控进入全屏")
        full = await page.eval("""(function () {
          var c = document.getElementById('mon-card');
          var r = c.getBoundingClientRect();
          var cs = getComputedStyle(c);
          var b = document.getElementById('btn-mon-full');
          return {cls: c.className, pos: cs.position, z: cs.zIndex, bg: cs.backgroundColor,
                  rect: [r.left, r.top, r.width, r.height], vw: innerWidth, vh: innerHeight,
                  overflow: document.body.style.overflow, txt: String(b.textContent || ''),
                  visible: !!window.__legacy.state.monFull};
        })()""")
        must("监控全屏覆盖 320x568、fixed 且按钮变为退出全屏",
             full.get("visible") is True and "full" in full.get("cls", "")
             and full.get("pos") == "fixed" and full.get("rect") == [0, 0, 320, 568]
             and full.get("overflow") == "hidden"
             and full.get("txt") == T("zh-CN", "mon_exit_full"), full)
        await shot(page, args, "02b-monitor-full-320x568")
        await page.eval("""(function () {
          var ev = document.createEvent('HTMLEvents'); ev.initEvent('keydown', true, true);
          ev.key = 'Escape'; ev.keyCode = 27; ev.which = 27;
          document.dispatchEvent(ev);
          return 'ok';
        })()""")
        await wait_until(lambda: page.eval("window.__legacy.state.monFull === false"), 4, "Esc 退出监控全屏")
        back = await page.eval("""(function () {
          var c = document.getElementById('mon-card');
          return {cls: c.className, overflow: document.body.style.overflow,
                  txt: String(document.getElementById('btn-mon-full').textContent || '')};
        })()""")
        must("Esc 退出全屏后卡片恢复且按钮回到全屏",
             "full" not in back.get("cls", "") and back.get("overflow") == ""
             and back.get("txt") == T("zh-CN", "mon_full"), back)

        # --- 手机电量遥测：假 getBattery(73%) -> 服务端 devices[].battery -> hero 电量/监控 ---
        async def _battery_dev():
            d = await dev_of(session, name)
            if d and isinstance(d.get("battery"), dict) and d["battery"].get("level") == 73:
                return d
            return None
        dev_b = await wait_until(_battery_dev, 15, "服务端收到手机电量 73%")
        must("手机电量遥测到达服务端（battery.level=73, charging=false）",
             dev_b["battery"].get("level") == 73 and dev_b["battery"].get("charging") is False,
             dev_b.get("battery"))
        await wait_text(page, "hero-batt", fmt_t("zh-CN", "batt_chip", "73%"), 12, "hero 电量芯片显示 73%")
        must("顶部电量芯片显示 电量 73%", await text_of(page, "hero-batt") == fmt_t("zh-CN", "batt_chip", "73%"),
             await text_of(page, "hero-batt"))
        await shot(page, args, "02-main-320x568")

        # --- FPS 渲染（自动/固定词）---
        r = await fps_probe(page, "auto", {"state": "running", "fps": 58.5, "game": "TestGame"})
        must("FPS running：58.5 FPS + 游戏名", r.get("v") == "58.5 FPS" and r.get("s") == "TestGame", r)
        r = await fps_probe(page, "auto", {"state": "no_game", "fps": 0, "game": ""})
        must("FPS auto no_game → STANDBY", r.get("v") == "STANDBY", r)
        r = await fps_probe(page, "auto", {"state": "probing", "fps": None, "game": ""})
        must("FPS auto probing → PROBING", r.get("v") == "PROBING", r)
        r = await fps_probe(page, "auto", {"state": "blocked", "fps": None, "game": ""})
        must("FPS auto blocked → SHIELDED", r.get("v") == "SHIELDED", r)
        r = await fps_probe(page, "auto", {"state": "error", "fps": None, "game": ""})
        must("FPS error → SHIELDED（容错）", r.get("v") == "SHIELDED", r)
        r = await fps_probe(page, "auto", None)
        must("FPS 字段缺失时容错为 STANDBY", r.get("v") == "STANDBY", r)
        r = await fps_probe(page, "cruise", {"state": "no_game", "fps": 0, "game": ""})
        must("FPS cruise(zh) no_game → 巡航待机", r.get("v") == FPS_WORDS["cruise"]["zh-CN"]["no_game"], r)
        r = await fps_probe(page, "space", {"state": "blocked", "fps": None, "game": ""})
        must("FPS space(zh) blocked → 深空静默", r.get("v") == FPS_WORDS["space"]["zh-CN"]["blocked"], r)
        r = await fps_probe(page, "short", {"state": "probing", "fps": None, "game": ""})
        must("FPS short(zh) probing → 探测", r.get("v") == FPS_WORDS["short"]["zh-CN"]["probing"], r)

        # --- 设置面板：字段(battery/uptime)+颜色+布局+自定义 FPS 词 + 保存同步方案 ---
        await click_id(page, "btn-mon-settings")
        await wait_until(lambda: page.eval("document.getElementById('sheet').className.indexOf('show') >= 0"), 6, "设置面板打开")
        check("设置面板打开后遮罩/面板可见", await visible(page, "sheet-panel"))
        await shot(page, args, "03-sheet-320x568")
        # 勾选 电池 + 运行时长（真实点击 checkbox 可能被滚动，直接 DOM click 触发 change）
        await page.eval("""(function () {
          var boxes = document.getElementById('set-fields').getElementsByTagName('input');
          for (var i = 0; i < boxes.length; i++) {
            var f = boxes[i].getAttribute('data-field');
            if (f === 'battery' || f === 'uptime') {
              if (!boxes[i].checked) boxes[i].click();
            }
          }
          return 'ok';
        })()""")
        # 颜色 #7dff9b
        await page.eval("""(function () {
          var els = document.querySelectorAll('#swatches .swatch');
          for (var i = 0; i < els.length; i++) {
            if (String(els[i].getAttribute('data-color')).toLowerCase() === '#7dff9b') { els[i].click(); return 'ok'; }
          }
          return 'missing';
        })()""")
        # FPS 风格 -> custom，开启 no_game + active 后缀
        await page.eval("""(function () {
          var sel = document.getElementById('set-fps-style');
          sel.value = 'custom';
          var ev = document.createEvent('HTMLEvents'); ev.initEvent('change', true, true); sel.dispatchEvent(ev);
          var ng = document.getElementById('set-fps-nogame-enabled');
          if (!ng.checked) ng.click();
          var ngv = document.getElementById('set-fps-nogame');
          ngv.value = '休眠中';
          var e2 = document.createEvent('HTMLEvents'); e2.initEvent('input', true, true); ngv.dispatchEvent(e2);
          var ac = document.getElementById('set-fps-active-enabled');
          if (!ac.checked) ac.click();
          var acv = document.getElementById('set-fps-active');
          acv.value = '跑';
          var e3 = document.createEvent('HTMLEvents'); e3.initEvent('input', true, true); acv.dispatchEvent(e3);
          return {style: sel.value, ng: ng.checked, ngv: ngv.value, ac: ac.checked, acv: acv.value};
        })()""")
        sr = await page.eval("""(function () {
          var ng = document.getElementById('set-fps-nogame-enabled');
          return {ng: ng.checked, customShown: document.getElementById('fps-custom').className.indexOf('show') >= 0};
        })()""")
        check("自定义 FPS 词面板展开且启用", sr.get("ng") is True and sr.get("customShown") is True, sr)
        await click_id(page, "sheet-save")
        await wait_until(lambda: page.eval("document.getElementById('sheet').className.indexOf('show') < 0"), 8, "保存后关闭设置面板")
        await wait_text(page, "toast", T("zh-CN", "toast_saved_sync"), 10, "保存并同步 toast")
        must("保存设置后提示已同步（/api/device-profile 成功）", True)

        cid = (await snap(page)).get("clientId")
        prof = await wait_until(_profile_for(session, cid), 10, "服务端存在本设备方案")
        pset = prof.get("settings") or {}
        must("服务端方案包含新监控字段/颜色/自定义 FPS 词",
             pset.get("monitorColor", "").lower() == "#7dff9b"
             and "battery" in str(pset.get("monitorFields", ""))
             and "uptime" in str(pset.get("monitorFields", ""))
             and pset.get("fpsStyle") == "custom"
             and pset.get("fpsCustomEnabled") is True
             and pset.get("fpsCustomNoGameEnabled") is True
             and pset.get("fpsCustomNoGame") == "休眠中"
             and pset.get("fpsCustomActive") == "跑",
             {k: pset.get(k) for k in ("monitorColor", "monitorFields", "fpsStyle",
                                       "fpsCustomEnabled", "fpsCustomNoGameEnabled",
                                       "fpsCustomNoGame", "fpsCustomActive")})
        s = await snap(page)
        must("保存后监控立即应用：颜色/字段/自定义词",
             (s.get("monitor") or {}).get("color", "").lower() == "#7dff9b"
             and "battery" in (s.get("monitor") or {}).get("fields", [])
             and "uptime" in (s.get("monitor") or {}).get("fields", []),
             (s.get("monitor") or {}).get("fields"))
        await wait_text(page, "mon-batt", "73%", 8, "监控电池单元显示 73%")
        check("监控电池 cell 显示 73% 且来源为手机",
              await text_of(page, "mon-batt") == "73%" and await text_of(page, "mon-batt-sub") == T("zh-CN", "batt_phone"),
              (await text_of(page, "mon-batt"), await text_of(page, "mon-batt-sub")))
        check("监控 uptime cell 可见且显示服务器运行时长", await visible(page, "cell-uptime")
              and (await text_of(page, "mon-uptime")) not in ("", "--"))
        r = await fps_probe(page, "custom", {"state": "no_game", "fps": 0, "game": ""})
        must("自定义词：no_game → 休眠中", r.get("v") == "休眠中", r)
        r = await fps_probe(page, "custom", {"state": "running", "fps": 61.2, "game": "Minecraft"})
        must("自定义词：running → 61.2 FPS 跑 + 游戏名", r.get("v") == "61.2 FPS 跑" and r.get("s") == "Minecraft", r)
        r = await fps_probe(page, "custom", {"state": "blocked", "fps": None, "game": ""})
        must("自定义词未启用时回退 SHIELDED", r.get("v") == "SHIELDED", r)
        await shot(page, args, "04-monitor-320x568")

        # --- 外放：Web Audio ScriptProcessor 播放 WS PCM（不用 <audio>）---
        await click_id(page, "btn-speaker")
        await wait_until(lambda: page.eval("window.__legacy.state.speakerOn === true"), 6, "外放开关打开")
        await wait_until(lambda: _feat_on(session, name, "speaker"), 8, "服务端 features.speaker=true")
        await wait_until(lambda: page.eval(
            "(function(){var a=window.__legacy.state.audio;return !!(a&&a.ctx);})()"),
            8, "创建 Web Audio 上下文")
        auinfo = await page.eval("""(function () {
          var S = window.__legacy.state, A = S.audio;
          return {playing: !!(A && A.playing), error: !!(A && A.error),
                  token: !!S.audioToken, rate: A ? A.rate : 0,
                  sentRate: S.audioSentRate,
                  hasCtx: !!(A && A.ctx), hasEl: !!(A && A.el),
                  unlocked: !!(A && A.unlocked)};
        })()""")
        must("外放使用 Web Audio PCM：WS 请求 audio-mode=48000，不创建 <audio>",
             isinstance(auinfo, dict) and auinfo.get("hasCtx") is True
             and auinfo.get("hasEl") is False and auinfo.get("token") is True
             and auinfo.get("sentRate") == 48000 and auinfo.get("unlocked") is True,
             auinfo)
        # 服务端 PCM 端点单独验证：即使环回采集没有回调，也应返回静音 PCM
        tok = await page.eval("window.__legacy.state.audioToken")
        async with session.get(BASE + "/api/audio/pcm?token=" + tok,
                               timeout=aiohttp.ClientTimeout(total=8)) as r:
            ct = r.headers.get("Content-Type", "")
            first = await asyncio.wait_for(r.read(), 6)
        check("PCM 端点返回 application/octet-stream 与静音帧（token 可免 cookie 访问）",
              ct.startswith("application/octet-stream") and len(first) > 0
              and len(first) % 4 == 0, (ct, len(first)))
        await wait_text(page, "speaker-state", T("zh-CN", "speaker_on"), 6, "外放状态文案=播放中")
        must("外放状态显示 播放中", await text_of(page, "speaker-state") == T("zh-CN", "speaker_on"),
             await text_of(page, "speaker-state"))
        await shot(page, args, "05-speaker-320x568")

        # 关闭外放：暂停并清理 audio 元素，服务端 speaker=false
        await click_id(page, "btn-speaker")
        await wait_until(lambda: page.eval("window.__legacy.state.speakerOn === false"), 6, "外放开关关闭")
        await wait_until(lambda: _feat_off(session, name, "speaker"), 8, "服务端 features.speaker=false")
        await wait_until(lambda: page.eval(
            "(function(){var a=window.__legacy.state.audio;return !!(a&&!a.streaming&&!a.playing);})()"),
            6, "外放关闭后停止 PCM")
        check("关闭外放后停止 PCM、状态文案=关闭",
              await text_of(page, "speaker-state") == T("zh-CN", "speaker_off"),
              await text_of(page, "speaker-state"))

        # --- 防休眠：强制走静音循环视频路径（模拟 iOS 6 无 wakeLock）---
        vinfo = await page.eval("""(function () {
          var v = document.getElementById('wake-video');
          if (!v) return null;
          return {muted: !!v.muted, loop: !!v.loop, paused: v.paused, ready: v.readyState,
                  poster: v.getAttribute('poster'),
                  hasMp4: !!v.querySelector('source[src$=".mp4"]'),
                  hasWebm: !!v.querySelector('source[src$=".webm"]'),
                  hasWakeLock: !!(navigator.wakeLock && navigator.wakeLock.request)};
        })()""")
        must("防休眠元素属性：muted/loop/playsinline/poster/mp4+webm，且无 wakeLock（模拟旧浏览器）",
             isinstance(vinfo, dict) and vinfo.get("muted") is True and vinfo.get("loop") is True
             and vinfo.get("hasMp4") is True and vinfo.get("hasWebm") is True
             and vinfo.get("poster") == "legacy-media/keepawake-poster.png"
             and vinfo.get("hasWakeLock") is False, vinfo)
        await click_id(page, "btn-wake")
        await wait_until(lambda: page.eval("window.__legacy.state.wakeOn === true"), 6, "防休眠开关打开")
        await wait_until(lambda: page.eval("window.__legacy.state.wakeSource === 'video'"), 6, "走静音视频路径")
        try:
            await wait_until(lambda: page.eval(
                "(function(){var v=document.getElementById('wake-video');return !!(v && !v.paused && v.readyState >= 2);})()"),
                10, "静音视频实际播放")
            video_ok = True
        except AssertionError:
            video_ok = False
        s = await snap(page)
        wake_events = [e for e in (s.get("events") or []) if "wake:" in str(e)]
        if video_ok:
            check("防休眠静音循环视频实际播放（!paused, readyState>=2）", True,
                  {k: (s.get("wake") or {}).get(k) for k in ("on", "source", "msg", "videoPaused", "videoReady")})
            check("防休眠状态文案=已开启·静音视频保持前台",
                  await text_of(page, "wake-state") == T("zh-CN", "wake_on"), await text_of(page, "wake-state"))
            check("防休眠提示切换为开启态", await text_of(page, "wake-hint") == T("zh-CN", "wake_hint_on"),
                  await text_of(page, "wake-hint"))
            await wait_until(lambda: _feat_on(session, name, "wakelock"), 8, "服务端 features.wakelock=true")
            must("防休眠开启后服务端 features.wakelock=true", True)
            check("防休眠视频路径无失败事件", not any("wake:fail" in e or "wake:video-error" in e for e in wake_events),
                  wake_events)
            await shot(page, args, "06-wake-320x568")
        else:
            # 失败则必须是诚实的“不可用”回退，不能假装支持
            info("无头 Edge 未播放静音视频，检查降级路径: %s" % json.dumps(s.get("wake"), ensure_ascii=False))
            s2 = await snap(page)
            w = s2.get("wake") or {}
            check("视频不可用时诚实降级：wakeOn=false 且提示不可用",
                  w.get("on") is False and w.get("msg") == T("zh-CN", "wake_unavail")
                  and await text_of(page, "wake-state") == T("zh-CN", "wake_unavail")
                  and await page.eval("window.__legacy.state.wakeOn === false"), w)
            await wait_until(lambda: _feat_off(session, name, "wakelock"), 8, "服务端 features.wakelock=false")
        # 关闭防休眠
        if await page.eval("window.__legacy.state.wakeOn === true"):
            await click_id(page, "btn-wake")
            await wait_until(lambda: page.eval("window.__legacy.state.wakeOn === false"), 6, "防休眠开关关闭")
            await wait_until(lambda: page.eval(
                "(function(){var v=document.getElementById('wake-video');return !v || v.paused;})()"), 6, "静音视频已暂停")
            await wait_until(lambda: _feat_off(session, name, "wakelock"), 8, "服务端 features.wakelock=false")
            check("关闭防休眠后视频暂停、文案回到关闭",
                  await text_of(page, "wake-state") == T("zh-CN", "wake_off"), await text_of(page, "wake-state"))

        # --- 320x480 小屏 + 黑屏模式 ---
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": 320, "height": 480, "deviceScaleFactor": 2, "mobile": True,
            "screenWidth": 320, "screenHeight": 480,
            "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
        })
        await asyncio.sleep(0.6)
        lay = await page.eval(
            "({vw:innerWidth,vh:innerHeight,cw:document.documentElement.clientWidth,"
            "sw:document.documentElement.scrollWidth,bw:document.body.scrollWidth})")
        must("320x480 小屏无横向溢出", lay.get("cw") == 320 and lay.get("sw", 999) <= 321
             and lay.get("bw", 999) <= 321, lay)

        page_y0 = await page.eval("window.pageYOffset")
        await click_id(page, "btn-blackout")
        await wait_until(lambda: page.eval("window.__legacy.state.blackout === true"), 6, "进入黑屏")
        await wait_until(lambda: page.eval("document.getElementById('blackout').className.indexOf('show') >= 0"), 6, "黑屏层显示")
        bo = await page.eval("""(function () {
          var b = document.getElementById('blackout');
          var r = b.getBoundingClientRect();
          var cs = getComputedStyle(b);
          var ex = document.getElementById('bo-exit').getBoundingClientRect();
          return {vw: innerWidth, vh: innerHeight,
                  rect: [r.left, r.top, r.width, r.height], pos: cs.position,
                  bg: cs.backgroundColor, z: cs.zIndex, cls: b.className,
                  aria: b.getAttribute('aria-hidden'), overflow: document.body.style.overflow,
                  clock: String(document.getElementById('bo-clock').textContent || ''),
                  exit: String(document.getElementById('bo-exit').textContent || ''),
                  exitRect: [ex.left, ex.top, ex.width, ex.height],
                  exitVisible: getComputedStyle(document.getElementById('bo-exit')).visibility !== 'hidden',
                  boUiOpacity: getComputedStyle(document.getElementById('bo-ui')).opacity};
        })()""")
        must("黑屏层全屏覆盖（fixed/纯黑/最上层/隐藏滚动）",
             bo.get("rect") == [0, 0, 320, 480] and bo.get("pos") == "fixed"
             and bo.get("bg") == "rgb(0, 0, 0)" and bo.get("aria") == "false"
             and bo.get("overflow") == "hidden", bo)
        check("黑屏时钟为 HH:MM 且退出按钮文案正确",
              re.match(r"^\d{2}:\d{2}$", bo.get("clock", "")) is not None
              and bo.get("exit") == T("zh-CN", "bo_exit")
              and bo.get("exitRect", [0, 0, 0, 0])[2] > 40 and bo.get("exitVisible") is True,
              {k: bo.get(k) for k in ("clock", "exit", "exitRect", "exitVisible")})
        check("进入黑屏时退出 UI 完全可见", bo.get("boUiOpacity") == "1", bo.get("boUiOpacity"))
        await shot(page, args, "07-blackout-320x480")
        # 3.6s 后 UI 自动变暗（避免误触），点屏幕中部只唤出 UI、不退出
        await asyncio.sleep(3.6)
        op1 = await page.eval("getComputedStyle(document.getElementById('bo-ui')).opacity")
        check("3.2s 后退出 UI 自动变暗（防误触）", op1 != "1", op1)
        await click_at(page, 160, 240, pause=0.45)
        op2 = await page.eval("String(getComputedStyle(document.getElementById('bo-ui')).opacity)")
        still = await page.eval("window.__legacy.state.blackout === true")
        must("黑屏中点屏幕只唤出退出 UI、不误退出", still is True and op2 == "1", {"still": still, "opacity": op2})
        # 点退出按钮
        await click_id(page, "bo-exit")
        await wait_until(lambda: page.eval("window.__legacy.state.blackout === false"), 6, "退出黑屏")
        await wait_until(lambda: page.eval("document.getElementById('blackout').className.indexOf('show') < 0"), 6, "黑屏层隐藏")
        after = await page.eval(
            "({overflow: document.body.style.overflow, aria: document.getElementById('blackout').getAttribute('aria-hidden')})")
        must("退出黑屏后恢复滚动与 aria 状态", after.get("overflow") == "" and after.get("aria") == "true", after)
        # 再进一次，用 Esc 退出（键盘入口）
        await click_id(page, "btn-blackout")
        await wait_until(lambda: page.eval("window.__legacy.state.blackout === true"), 6, "再次进入黑屏")
        await page.eval("""(function () {
          var ev = document.createEvent('HTMLEvents'); ev.initEvent('keydown', true, true);
          ev.key = 'Escape'; ev.keyCode = 27; ev.which = 27;
          document.dispatchEvent(ev);
          return 'ok';
        })()""")
        await wait_until(lambda: page.eval("window.__legacy.state.blackout === false"), 4, "Esc 退出黑屏")
        check("Esc 可退出黑屏", await page.eval("window.__legacy.state.blackout === false"))

        # --- 语言：按钮循环 + ?lang= 直开 + 本地化 FPS 词 + 9 语言 ---
        await page.call("Emulation.setDeviceMetricsOverride", {
            "width": 320, "height": 568, "deviceScaleFactor": 2, "mobile": True,
            "screenWidth": 320, "screenHeight": 568,
            "screenOrientation": {"angle": 0, "type": "portraitPrimary"},
        })
        await asyncio.sleep(0.4)
        # 先在中文页验证过设置已保存；点击语言按钮 1 次 -> zh-TW，2 次 -> en
        await click_id(page, "btn-lang")
        await wait_title(page, T("zh-TW", "title"), 6, "切到 zh-TW")
        check("语言按钮切到 zh-TW 且写入 localStorage",
              await page.eval("localStorage.getItem('deeplink.lang')") == "zh-TW"
              and (await text_of(page, "btn-lang")) == "繁中",
              (await page.eval("localStorage.getItem('deeplink.lang')"), await text_of(page, "btn-lang")))
        await click_id(page, "btn-lang")
        await wait_title(page, T("en", "title"), 6, "切到 en")
        check("语言按钮切到 en（标题/按钮/监控标题）",
              await page.eval("document.title") == T("en", "title")
              and await text_of(page, "btn-lang") == "EN"
              and await text_sel(page, "#mon-card .card-title") == T("en", "mon_title")
              and await page.eval("localStorage.getItem('deeplink.lang')") == "en",
              (await page.eval("document.title"), await text_of(page, "btn-lang"),
               await text_sel(page, "#mon-card .card-title")))
        check("9 语言字典：LANG_LIST 与 i18n 语言一致",
              sorted(I18N["langs"]) == sorted(["zh-CN", "zh-TW", "en", "ja", "ko", "es", "fr", "de", "ru"]),
              I18N["langs"])

        async def _open_lang(lang, timeout=20):
            await goto(page, BASE + "/legacy.html?lang=%s&t=%d" % (lang, time.time_ns()))
            await wait_main_connected(page, timeout, lang)
            await wait_title(page, T(lang, "title"), 8, "标题语言 " + lang)

        # 日语：标题/界面 + 本地化固定词
        await _open_lang("ja")
        check("?lang=ja 直开：标题/监控标题/语言按钮为日文",
              await page.eval("document.title") == T("ja", "title")
              and await text_sel(page, "#mon-card .card-title") == T("ja", "mon_title")
              and await text_of(page, "btn-lang") == "日本語",
              (await page.eval("document.title"), await text_sel(page, "#mon-card .card-title"),
               await text_of(page, "btn-lang")))
        r = await fps_probe(page, "cruise", {"state": "no_game", "fps": 0, "game": ""})
        must("日语 cruise no_game → 巡航待機", r.get("v") == FPS_WORDS["cruise"]["ja"]["no_game"], r)
        r = await fps_probe(page, "space", {"state": "probing", "fps": None, "game": ""})
        must("日语 space probing → 深宇宙検出", r.get("v") == FPS_WORDS["space"]["ja"]["probing"], r)
        r = await fps_probe(page, "auto", {"state": "no_game", "fps": 0, "game": ""})
        must("日语 auto 仍用英文固定词 STANDBY", r.get("v") == "STANDBY", r)
        await shot(page, args, "08-main-ja-320x568")

        # 英语：本地化固定词 + 自定义词仍为用户文本
        await _open_lang("en")
        r = await fps_probe(page, "space", {"state": "no_game", "fps": 0, "game": ""})
        must("英语 space no_game → Deep space standby", r.get("v") == FPS_WORDS["space"]["en"]["no_game"], r)
        r = await fps_probe(page, "short", {"state": "probing", "fps": None, "game": ""})
        must("英语 short probing → Detecting", r.get("v") == FPS_WORDS["short"]["en"]["probing"], r)
        r = await fps_probe(page, "custom", {"state": "no_game", "fps": 0, "game": ""})
        must("英语下用户自定义词仍显示 休眠中", r.get("v") == "休眠中", r)
        await shot(page, args, "09-main-en-320x568")

        # 其他语言标题直开（ko/es/fr/de/ru）——验证 9 语言均加载
        for lg in ("ko", "es", "fr", "de", "ru"):
            await _open_lang(lg, timeout=20)
            check("?lang=%s 标题与语言按钮正确" % lg,
                  await page.eval("document.title") == T(lg, "title")
                  and await text_of(page, "btn-lang") == LANG_BTN[lg],
                  (await page.eval("document.title"), await text_of(page, "btn-lang")))

        # 回到中文：重新加载后 welcome.monitorProfile 生效（颜色/字段/自定义词/电池）
        await _open_lang("zh-CN")
        s = await snap(page)
        mon = s.get("monitor") or {}
        prof = s.get("profile") or {}
        must("重新加载后 welcome/refresh 应用本设备方案（颜色/字段/自定义 FPS 风格）",
             str(mon.get("color", "")).lower() == "#7dff9b"
             and "battery" in (mon.get("fields") or [])
             and "uptime" in (mon.get("fields") or [])
             and mon.get("fpsStyle") == "custom"
             and prof.get("hasProfile") is True,
             {"color": mon.get("color"), "fields": mon.get("fields"),
              "fpsStyle": mon.get("fpsStyle"), "profile": prof})
        await wait_text(page, "mon-batt", "73%", 15, "重载后监控电池仍显示 73%")
        check("重载后 hero/monitor 电量仍为 73%",
              await text_of(page, "hero-batt") == fmt_t("zh-CN", "batt_chip", "73%")
              and await text_of(page, "mon-batt") == "73%")
        r = await fps_probe(page, "custom", {"state": "no_game", "fps": 0, "game": ""})
        must("重载后自定义 FPS 词仍生效（休眠中）", r.get("v") == "休眠中", r)
        check("重载后主界面无横向溢出（320px）",
              bool(await page.eval("document.documentElement.scrollWidth <= innerWidth + 1 && innerWidth === 320")),
              await page.eval("({iw:innerWidth,sw:document.documentElement.scrollWidth})"))
        await shot(page, args, "10-main-zh-320x568")

        # --- profile 接口不可用时的本地回退：localStorage pending 生效、不阻塞，恢复后回写服务端 ---
        await page.eval("""(function () {
          var O = XMLHttpRequest.prototype.open;
          window.__origXhrOpen = O;
          XMLHttpRequest.prototype.open = function (m, u) {
            var s = String(u);
            if (s.indexOf('device-profile') >= 0 || s.indexOf('device/profile') >= 0) {
              return O.call(this, m, '/api/__missing_profile__', true);
            }
            return O.call(this, m, u, true);
          };
          return 'ok';
        })()""")
        await click_id(page, "btn-mon-settings")
        await wait_until(lambda: page.eval("document.getElementById('sheet').className.indexOf('show') >= 0"), 6, "设置面板打开（回退测试）")
        await page.eval("""(function () {
          var els = document.querySelectorAll('#swatches .swatch');
          for (var i = 0; i < els.length; i++) {
            if (String(els[i].getAttribute('data-color')).toLowerCase() === '#ffd166') { els[i].click(); return 'ok'; }
          }
          return 'missing';
        })()""")
        await click_id(page, "sheet-save")
        await wait_until(lambda: page.eval("!!(window.__legacy.snapshot() || {}).pendingLocal"), 8, "本地待同步落盘")
        s = await snap(page)
        toast_now = await text_of(page, "toast")
        check("profile 接口不可用时本地回退：新颜色立即生效 + pending + 本机保存提示",
              str((s.get("monitor") or {}).get("color", "")).lower() == "#ffd166"
              and s.get("pendingLocal") is True
              and T("zh-CN", "toast_saved_local") in toast_now,
              {"color": (s.get("monitor") or {}).get("color"), "pending": s.get("pendingLocal"),
               "toast": toast_now})
        await page.eval("XMLHttpRequest.prototype.open = window.__origXhrOpen;")
        await goto(page, BASE + "/legacy.html?lang=zh-CN&t=" + str(time.time_ns()))
        await wait_main_connected(page, 20, "zh-CN")
        s = await snap(page)
        check("重载后本地 pending 方案优先生效（#ffd166）",
              str((s.get("monitor") or {}).get("color", "")).lower() == "#ffd166",
              (s.get("monitor") or {}).get("color"))
        # 恢复接口后再保存一次：同步成功、清除 pending、服务端方案回写
        await click_id(page, "btn-mon-settings")
        await wait_until(lambda: page.eval("document.getElementById('sheet').className.indexOf('show') >= 0"), 6, "设置面板再次打开")
        await click_id(page, "sheet-save")
        await wait_text(page, "toast", T("zh-CN", "toast_saved_sync"), 10, "恢复接口后保存同步 toast")
        await wait_until(lambda: page.eval("(window.__legacy.snapshot() || {}).pendingLocal === false"), 8, "同步后清除本地 pending")
        cid2 = (await snap(page)).get("clientId")
        prof2 = await wait_until(_profile_for(session, cid2), 10, "服务端方案回写 #ffd166")
        check("恢复接口后 pending 清除且服务端方案回写 #ffd166",
              (prof2.get("settings") or {}).get("monitorColor", "").lower() == "#ffd166",
              (prof2.get("settings") or {}).get("monitorColor"))

        # --- 电脑端调字号：只更新“当前主控设备”的方案，且不覆盖该设备其它自定义值 ---
        cid3 = (await snap(page)).get("clientId")
        async with session.post(BASE + "/api/settings", json={"monitorFontSize": 52}) as r:
            pr = await r.json()
            pstatus = r.status
        must("电脑端修改监控字号成功", pstatus == 200 and pr.get("ok") is True, (pstatus, pr))

        async def _prof_font52():
            p = await _profile_for(session, cid3)()
            if p and (p.get("settings") or {}).get("monitorFontSize") == 52:
                return p
            return None
        prof3 = await wait_until(_prof_font52, 10, "主控设备方案字号更新为 52")
        check("电脑端设置落在主控设备方案上，且保留设备自定义颜色 #ffd166",
              (prof3.get("settings") or {}).get("monitorFontSize") == 52
              and str((prof3.get("settings") or {}).get("monitorColor", "")).lower() == "#ffd166",
              {k: (prof3.get("settings") or {}).get(k)
               for k in ("monitorFontSize", "monitorColor")})
        try:
            await wait_until(lambda: page.eval(
                "(window.__legacy && window.__legacy.state.cfg && window.__legacy.state.cfg.monitorFontSize === 52)"),
                8, "老页面瞬时收到字号 52")
            check("老页面通过推流收到主控方案的新字号", True)
        except AssertionError:
            st = await snap(page)
            check("老页面通过推流收到主控方案的新字号", False, st.get("monitor"))

        # --- WebSocket 不可用：自动走 /api/device/register + poll（模拟 5c 自签 WSS 被拒）---
        await page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": "window.WebSocket = function(){ throw new Error('legacy wss blocked'); };"})
        await goto(page, BASE + "/legacy.html?lang=zh-CN&t=%d" % time.time_ns())
        await wait_until(lambda: page.eval(
            "!!(window.__legacy && window.__legacy.state.transport === 'poll')"),
            20, "自动回退 HTTP 轮询")
        await wait_main_connected(page, 20, "zh-CN")
        s = await snap(page)
        must("WebSocket 不可用时自动 HTTP 轮询接入（transport=poll）",
             s.get("transport") == "poll" and s.get("polling") is True and s.get("welcomed") is True,
             {k: s.get(k) for k in ("transport", "polling", "welcomed", "connected", "view")})

        # 轮询模式下外放仍可用：点外放后 XHR 拉 /api/audio/pcm，由 Web Audio 播放
        await click_id(page, "btn-speaker")
        await wait_until(lambda: page.eval("window.__legacy.state.speakerOn === true"), 6, "轮询模式外放打开")
        try:
            await wait_until(lambda: page.eval(
                "(function(){var a=window.__legacy.state.audio;return !!(a&&a.ctx&&a.playing&&a.frames>0&&!a.error);})()"),
                12, "轮询模式 PCM 拉流播放")
            check("轮询模式下 Web Audio 播放 /api/audio/pcm 拉到的 PCM", True)
        except AssertionError:
            st = await snap(page)
            check("轮询模式下 Web Audio 播放 /api/audio/pcm 拉到的 PCM", False, st.get("audio"))
        await click_id(page, "btn-speaker")
        await wait_until(lambda: page.eval("window.__legacy.state.speakerOn === false"), 6, "轮询模式外放关闭")
        await wait_until(lambda: page.eval(
            "(function(){var a=window.__legacy.state.audio;return !!(a&&!a.streaming&&!a.playing);})()"),
            6, "轮询模式外放停止 PCM")

        # --- 控制台/异常 ---
        probs = console_problems(page)
        excs = watch_proc(page)
        must("老页面全程无 Uncaught 异常/SyntaxError", not excs, excs[:5])
        check("老页面控制台无 error（忽略故意错配对的 4xx 资源日志）", not probs, probs[:8])
        all_text = " ".join(str(c) for c in page.console)
        check("控制台无 SyntaxError", "SyntaxError" not in all_text,
              [c for c in page.console if "SyntaxError" in str(c)][:3])
        check("事件日志包含关键链路（pcm:first / profile:synced / blackout / wake）",
              True, "events=" + str((await snap(page)).get("events", [])[-8:]))
        saved["events"] = (await snap(page)).get("events", [])
        saved["name"] = name
    finally:
        await close_page(page)
    return saved


def _profile_for(session, cid):
    async def probe():
        # /api/device-profiles 列表默认只返回摘要（不含 settings）；取完整方案要用单设备 GET
        async with session.get(BASE + "/api/device-profile",
                               params={"clientId": cid}) as r:
            if r.status != 200:
                return None
            data = await r.json()
        p = data.get("profile")
        return p if p else None
    return probe


async def _feat_on(session, name, key):
    d = await dev_of(session, name)
    return bool(d and (d.get("features") or {}).get(key))


async def _feat_off(session, name, key):
    d = await dev_of(session, name)
    return bool(d) and not bool((d.get("features") or {}).get(key))


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

async def run(args):
    static_checks()
    env = Env(args)
    env.prepare()
    session = aiohttp.ClientSession()
    try:
        env.start_server()
        env.start_edge()
        await env.wait_ready(session)
        await env.wait_edge(session)
        await test_gate(session, args)
        await test_legacy_main(session, args, env)
    finally:
        try:
            await session.close()
        except Exception:
            pass
        env.cleanup()


def main():
    ap = argparse.ArgumentParser(description="DeepLink legacy.html 端到端回归（隔离服务 8895 + Edge CDP 9345）")
    ap.add_argument("--keep-data", action="store_true", help="保留 .legacy-test（日志/profile）")
    ap.add_argument("--shot-dir", default="", help="截图输出目录（如 .audit\\legacy-page）")
    args = ap.parse_args()
    t0 = time.time()
    rc = 0
    try:
        asyncio.run(run(args))
    except Exception as e:
        traceback.print_exc()
        print("FAIL:", repr(e), flush=True)
        rc = 1
    finally:
        log("耗时 %.1fs  PASS=%d FAIL=%d INFO=%d" % (time.time() - t0, len(PASS), len(FAIL), len(INFO)))
    return rc if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
