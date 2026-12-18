# -*- coding: utf-8 -*-
"""1.43 独立验收 E2E（QA 代理编写，不改产品代码）。

隔离环境（默认）：
  服务  http://127.0.0.1:8898  (数据目录 F:\\deeplink\\.test-data-qa143，--no-window --multi，禁用 LHM)
  Edge  CDP 9334              (用户目录 F:\\deeplink\\.test-edge-qa143)

用法：
  # 1) 先启动服务（或加 --start 由脚本拉起）
  $env:DEEPLINK_DATA_DIR='F:\\deeplink\\.test-data-qa143'; $env:DEEPLINK_DISABLE_LHM='1'
  .venv\\Scripts\\python.exe main.py --no-window --multi --port 8898 --host 0.0.0.0
  # 2) 启动 Edge 调试端口（或加 --start）
  & 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe' --headless=new `
      --remote-debugging-port=9334 --user-data-dir='F:\\deeplink\\.test-edge-qa143' `
      --no-first-run --no-default-browser-check --autoplay-policy=no-user-gesture-required about:blank
  # 3) 运行
  .venv\\Scripts\\python.exe tests\\web_143_test.py

覆盖：
  A. 现代页 FPS 监控（auto 默认中文系统显示 STANDBY/PROBING/SHIELDED、running 数值与无值、
     各风格切换持久化、英文界面不强制翻译、自定义词生效且原样显示、任何状态不显示 "--"）
  B. 每设备监控方案（2 台不同 clientId 各存不同字段，刷新/重连互不覆盖；第 6 台被拒且前 5 保留；
     PC 列表/删除；删除后再保存；远程会话只能读写自己的方案）
  C. 能力门禁（?legacy=1 跳转、缺 fetch/RTCPeerConnection 跳转、支持环境不跳、legacy 页可加载）
  D. legacy.html?legacy=1 基本加载（连接、监控 FPS 非 "--"、控件存在、样式加载）

退出码：0 全部通过；1 有失败；2 环境不可用。
"""
import argparse
import asyncio
import http.cookiejar
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import aiohttp  # noqa: E402
from tests.cdp_repro import CdpPage  # noqa: E402

DEFAULT_BASE = "http://127.0.0.1:8898"
DEFAULT_DEBUG = 9334
DEFAULT_DATA = os.path.join(ROOT, ".test-data-qa143")
DEFAULT_PROFILE = os.path.join(ROOT, ".test-edge-qa143")
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")
DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36 Edg/159.0.0.0")

# 与 server/settings.py DEFAULTS 对齐的全局默认（测试开始前重置，保证可重复）
GLOBAL_RESET = {
    "monitorColor": "#00e5ff",
    "monitorFontSize": 36,
    "monitorFields": "cpu,gpu,ram,net,fans,clocks,fps",
    "monitorLayout": "grid",
    "monitorPosition": "center",
    "monitorAlign": "center",
    "monitorBatterySource": "phone",
    "fpsStyle": "auto",
    "fpsCustomEnabled": False,
    "fpsCustomNoGameEnabled": False,
    "fpsCustomProbingEnabled": False,
    "fpsCustomBlockedEnabled": False,
    "fpsCustomNoGame": "",
    "fpsCustomProbing": "",
    "fpsCustomBlocked": "",
    "fpsCustomActive": "",
}

# 在 app.js 之前注入：仅拦截 /api/status 并返回可控 FPS 状态，其余 fetch 透传。
FAKE_STATUS_JS = r"""
(function(){
  window.__qaFps = null;
  window.__qaTick = 0;
  if (window.__qaWrapped) return;
  window.__qaWrapped = true;
  /* 诊断：记录收到的 welcome/settings 帧与 toast 文本（不改变页面行为） */
  window.__qaWelcome = [];
  window.__qaToasts = [];
  try {
    var wp = window.WebSocket && window.WebSocket.prototype;
    if (wp && Object.getOwnPropertyDescriptor(wp, 'onmessage')) {
      var od = Object.getOwnPropertyDescriptor(wp, 'onmessage');
      Object.defineProperty(wp, 'onmessage', {
        configurable: true,
        get: function(){ return od.get.call(this); },
        set: function(fn){
          var self = this;
          od.set.call(this, function(ev){
            try {
              var t = String(ev.data || '');
              if (t.indexOf('"type": "welcome"') >= 0 || t.indexOf('"type":"welcome"') >= 0
                  || t.indexOf('"type": "settings"') >= 0 || t.indexOf('"type":"settings"') >= 0) {
                window.__qaWelcome.push(t.length > 4000 ? t.slice(0, 4000) : t);
              }
            } catch (e) {}
            return fn.call(self, ev);
          });
        }
      });
    }
    try {
      var mo = new MutationObserver(function(ms){
        for (var i = 0; i < ms.length; i++) {
          var added = ms[i].addedNodes || [];
          for (var j = 0; j < added.length; j++) {
            var n = added[j];
            if (n && n.nodeType === 1 && (n.id === 'toast' || (n.querySelector && n.querySelector('#toast')))) {
              (function(el){
                setTimeout(function(){
                  try { window.__qaToasts.push(String(el.textContent || '').trim()); } catch (e) {}
                }, 60);
              })(n.id === 'toast' ? n : n.querySelector('#toast'));
            }
          }
        }
      });
      document.addEventListener('DOMContentLoaded', function(){
        try { mo.observe(document.body, {childList: true, subtree: true}); } catch (e) {}
      });
    } catch (e) {}
  } catch (e) {}
  var of = window.fetch;
  window.fetch = function(input, init){
    var u = (typeof input === 'string') ? input : ((input && input.url) || '');
    try {
      if (window.__qaFps && u.indexOf('/api/status') === 0) {
        var body = JSON.stringify({ok: true, status: window.__qaFps, sensors: {}});
        return Promise.resolve(new Response(body, {status: 200, headers: {'Content-Type': 'application/json'}}));
      }
    } catch (e) {}
    return of.apply(this, arguments);
  };
})();
"""

# 门禁测试：删掉 fetch / RTCPeerConnection（ES5 语法，兼容老引擎）
MISSING_API_JS = r"""
(function(){
  try { Object.defineProperty(window, 'fetch', {value: undefined, configurable: true}); } catch (e) {}
  try { Object.defineProperty(window, 'RTCPeerConnection', {value: undefined, configurable: true}); } catch (e) {}
})();
"""


class Results:
    def __init__(self):
        self.items = []

    def check(self, name, ok, detail=""):
        self.items.append((name, bool(ok), str(detail)[:500]))
        print(("PASS " if ok else "FAIL ") + name + ((" :: " + str(detail)[:320]) if detail else ""), flush=True)
        return bool(ok)

    def note(self, name, detail=""):
        print("INFO " + name + ((" :: " + str(detail)[:320]) if detail else ""), flush=True)

    def summary(self):
        passed = sum(1 for _, ok, _ in self.items if ok)
        failed = [(n, d) for n, ok, d in self.items if not ok]
        print("\n==== SUMMARY: %d passed, %d failed, %d total ====" % (passed, len(failed), len(self.items)), flush=True)
        for n, d in failed:
            print("  FAILED: %s :: %s" % (n, d), flush=True)
        return len(failed)


RES = Results()


# ---------------------------------------------------------------------------
# 纯 HTTP 工具（loopback / 带 cookie 的远程）
# ---------------------------------------------------------------------------

def http_call(method, url, body=None, ctx=None, timeout=8):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            raw = r.read().decode("utf-8", "replace")
            try:
                return r.status, json.loads(raw)
            except Exception:
                return r.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw


class Api:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def get(self, path):
        return http_call("GET", self.base + path)

    def post(self, path, body=None):
        return http_call("POST", self.base + path, body if body is not None else {})

    def state(self):
        code, data = self.get("/api/state?light=1")
        return data if isinstance(data, dict) else {}

    def devices(self):
        d = self.state().get("devices")
        return d if isinstance(d, list) else []

    def profile(self, cid):
        code, data = self.get("/api/device-profile?clientId=" + cid)
        if code == 200 and isinstance(data, dict) and data.get("ok"):
            return data
        return None


# ---------------------------------------------------------------------------
# 环境检查 / 启动
# ---------------------------------------------------------------------------

def ensure_server(api, args):
    try:
        code, data = api.get("/api/state?light=1")
        if code == 200 and isinstance(data, dict):
            return True, "already-running"
    except Exception:
        pass
    if not args.start:
        return False, "server not reachable at " + api.base + " (start it or pass --start)"
    env = dict(os.environ)
    env["DEEPLINK_DATA_DIR"] = args.data_dir
    env["DEEPLINK_DISABLE_LHM"] = "1"
    log = open(os.path.join(ROOT, ".audit", "qa143-server.log"), "ab")
    subprocess.Popen([sys.executable, "main.py", "--no-window", "--multi",
                      "--port", str(args.port), "--host", "0.0.0.0"],
                     cwd=ROOT, env=env, stdout=log, stderr=log,
                     creationflags=0x00000008 | 0x00000200)
    for _ in range(40):
        time.sleep(0.25)
        try:
            code, data = api.get("/api/state?light=1")
            if code == 200 and isinstance(data, dict):
                return True, "started"
        except Exception:
            pass
    return False, "failed to start server"


def ensure_edge(args):
    url = "http://127.0.0.1:%d/json/version" % args.debug
    try:
        code, data = http_call("GET", url, timeout=2)
        if code == 200 and isinstance(data, dict):
            return True, "already-running"
    except Exception:
        pass
    if not args.start:
        return False, "Edge CDP not reachable at %s (start it or pass --start)" % url
    if not os.path.exists(EDGE_EXE):
        return False, "Edge exe not found: " + EDGE_EXE
    subprocess.Popen([EDGE_EXE, "--headless=new", "--remote-debugging-port=%d" % args.debug,
                      "--user-data-dir=" + args.profile_dir, "--no-first-run",
                      "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
                      "about:blank"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x00000008 | 0x00000200)
    for _ in range(50):
        time.sleep(0.3)
        try:
            code, data = http_call("GET", url, timeout=2)
            if code == 200 and isinstance(data, dict):
                return True, "started"
        except Exception:
            pass
    return False, "failed to start Edge CDP"


# ---------------------------------------------------------------------------
# CDP 页面工具
# ---------------------------------------------------------------------------

class Browser:
    def __init__(self, session, dbg):
        self.session = session
        self.dbg = dbg
        self.bws = None
        self.seq = 0
        self.tabs = []

    async def connect(self):
        async with self.session.get("http://127.0.0.1:%d/json/version" % self.dbg) as r:
            info = await r.json()
        self.bws = await self.session.ws_connect(info["webSocketDebuggerUrl"], max_msg_size=0)

    async def new_context(self):
        """独立 browser context：隔离 localStorage / cookie，模拟不同手机。"""
        self.seq += 1
        want = 500 + self.seq
        await self.bws.send_json({"id": want, "method": "Target.createBrowserContext",
                                  "params": {"disposeOnDetach": False}})
        cid = None
        for _ in range(40):
            m = await asyncio.wait_for(self.bws.receive(), 6)
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            d = json.loads(m.data)
            if d.get("id") == want:
                cid = (d.get("result") or {}).get("browserContextId")
                if not cid and d.get("error"):
                    raise RuntimeError("createBrowserContext failed: %s" % d.get("error"))
                break
        if not cid:
            raise RuntimeError("Target.createBrowserContext failed")
        return cid

    async def new_page(self, name="tab", context_id=None):
        self.seq += 1
        want = 500 + self.seq
        params = {"url": "about:blank"}
        if context_id:
            params["browserContextId"] = context_id
        await self.bws.send_json({"id": want, "method": "Target.createTarget",
                                  "params": params})
        tid = None
        for _ in range(30):
            m = await asyncio.wait_for(self.bws.receive(), 6)
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            d = json.loads(m.data)
            if d.get("id") == want:
                tid = (d.get("result") or {}).get("targetId")
                break
        if not tid:
            raise RuntimeError("Target.createTarget failed")
        ws_url = None
        for _ in range(80):
            async with self.session.get("http://127.0.0.1:%d/json" % self.dbg) as r:
                ts = await r.json()
            for t in ts:
                if t.get("id") == tid:
                    ws_url = t.get("webSocketDebuggerUrl")
                    break
            if ws_url:
                break
            await asyncio.sleep(0.15)
        if not ws_url:
            raise RuntimeError("target ws not found")
        ws = await self.session.ws_connect(ws_url, max_msg_size=0)
        page = CdpPage(name, ws)
        page.tid = tid
        await page.call("Page.enable", timeout=8)
        await page.call("Runtime.enable", timeout=8)
        try:
            await page.call("Log.enable", timeout=8)
        except Exception:
            pass
        self.tabs.append(page)
        return page

    async def close_page(self, page):
        try:
            await self.bws.send_json({"id": 9000 + self.seq, "method": "Target.closeTarget",
                                      "params": {"targetId": page.tid}})
        except Exception:
            pass
        try:
            await page.ws.close()
        except Exception:
            pass


async def configure(page, mobile=True, lang="zh-CN", init_js=None, w=390, h=844):
    if init_js:
        try:
            await page.call("Page.addScriptToEvaluateOnNewDocument", {"source": init_js})
        except Exception as e:
            RES.note("addScriptToEvaluateOnNewDocument failed", e)
    ua = IPHONE_UA if mobile else DESKTOP_UA
    await page.call("Emulation.setUserAgentOverride",
                    {"userAgent": ua, "acceptLanguage": lang,
                     "platform": "iPhone" if mobile else "Win32"})
    try:
        await page.call("Emulation.setDeviceMetricsOverride",
                        {"width": w, "height": h, "deviceScaleFactor": 2 if mobile else 1,
                         "mobile": bool(mobile)})
    except Exception as e:
        RES.note("setDeviceMetricsOverride failed", e)
    if mobile:
        try:
            await page.call("Emulation.setTouchEmulationEnabled",
                            {"enabled": True, "maxTouchPoints": 5})
        except Exception:
            pass


async def goto(page, url, timeout=25):
    try:
        before = await page.eval("performance.timeOrigin")
    except Exception:
        before = None
    await page.call("Page.navigate", {"url": url})
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        await asyncio.sleep(0.2)
        try:
            href = await page.eval("location.href")
            ready = await page.eval("document.readyState")
            to = await page.eval("performance.timeOrigin")
        except Exception:
            continue
        last = (href, ready)
        if isinstance(href, str) and href.startswith("http") and ready == "complete":
            if isinstance(before, (int, float)) and isinstance(to, (int, float)) and abs(to - before) > 10:
                return href
            if not isinstance(before, (int, float)):
                return href
    return last[0] if last else None


async def js(page, expr):
    v = await page.eval(expr)
    if isinstance(v, str) and v.startswith("EXC:"):
        return None
    return v


async def jget(page, expr):
    """eval 一段返回 JSON 字符串的 JS，安全解析。"""
    v = await page.eval(expr)
    if isinstance(v, (dict, list)):
        return v
    if isinstance(v, str):
        if v.startswith("EXC:"):
            return {"__exc": v}
        try:
            return json.loads(v)
        except Exception:
            return {"__raw": v}
    return v


async def set_local(page, values):
    """在已打开的同源页上写 localStorage（values 为 dict）。"""
    parts = []
    for k, v in values.items():
        if v is None:
            parts.append("localStorage.removeItem(%s);" % json.dumps(k))
        else:
            parts.append("localStorage.setItem(%s, %s);" % (json.dumps(k), json.dumps(v, ensure_ascii=False)))
    return await js(page, "(function(){%s return true;})()" % "".join(parts))


async def open_phone(browser, api, name, cid, lang="zh-CN", features=None, init_js=FAKE_STATUS_JS):
    context_id = await browser.new_context()
    page = await browser.new_page(name, context_id=context_id)
    await configure(page, mobile=True, lang=lang, init_js=init_js)
    # 先到同源静态文件设置 localStorage（cookie 同源），再打开首页
    await goto(page, api.base + "/gate.js")
    feats = {"mic": False, "speaker": False, "cam": False, "monitor": True, "wakelock": False}
    if features:
        feats.update(features)
    await set_local(page, {
        "deeplink.role": "slave",
        "deeplink.name": name,
        "deeplink.clientId": cid,
        "deeplink.features": json.dumps(feats),
        "deeplink.ios": None,
        "deeplink.code": None,
    })
    href = await goto(page, api.base + "/?role=slave")
    return page, href


async def open_pc(browser, api):
    context_id = await browser.new_context()
    page = await browser.new_page("PC", context_id=context_id)
    await configure(page, mobile=False, lang="zh-CN")
    await goto(page, api.base + "/gate.js")
    await set_local(page, {"deeplink.role": "pc"})
    href = await goto(page, api.base + "/?view=pc")
    return page, href


async def wait_until(probe, timeout=8.0, interval=0.2):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            last = await probe()
        except Exception as e:
            last = "EXC: %s" % e
        if last:
            return last
        await asyncio.sleep(interval)
    return last


async def wait_value(page, expr, timeout=8.0):
    async def probe():
        v = await js(page, expr)
        return v if v not in (None, "", False) else None
    return await wait_until(probe, timeout=timeout)


async def wait_device(api, name, timeout=12.0):
    async def probe():
        for d in api.devices():
            if isinstance(d, dict) and d.get("name") == name:
                return d
        return None
    return await wait_until(probe, timeout=timeout, interval=0.3)


async def wait_profile(api, cid, cond, timeout=8.0):
    async def probe():
        data = api.profile(cid)
        if data and cond(data.get("profile") or {}):
            return data
        return None
    return await wait_until(probe, timeout=timeout, interval=0.25)


def psettings(prof):
    p = (prof or {}).get("profile") or {}
    return p.get("settings") or {}


async def mon_snapshot(page):
    raw = await page.eval(
        "(function(){var m=document.getElementById('monitor');var f=document.getElementById('mon-fps');"
        "var s=document.getElementById('mon-fps-sub');"
        "return JSON.stringify({hidden: !!(m&&m.hidden), fps: f?String(f.textContent||'').trim():null,"
        "sub: s?String(s.textContent||'').trim():null});})()")
    if isinstance(raw, str) and not raw.startswith("EXC:"):
        try:
            return json.loads(raw)
        except Exception:
            pass
    return {"raw": raw}


async def set_fps(page, st, fps=None, game=None, detail=None, source="presentmon"):
    patch = {"state": st, "fps": fps, "game": game, "detail": detail, "source": source}
    # ts 取未来值：压过真实 status worker 推来的 WS/轮询状态，保证假状态确定生效
    expr = ("(function(){window.__qaTick=(window.__qaTick||0)+1;"
            "window.__qaFps={ts:Date.now()/1000+100000+window.__qaTick*0.001,fps:%s};return true;})()"
            % json.dumps(patch, ensure_ascii=False))
    return await js(page, expr)


async def wait_fps(page, pred, timeout=7.0):
    last = None

    async def probe():
        s = await mon_snapshot(page)
        last_s = s
        return s if (isinstance(s, dict) and pred(s)) else None

    t0 = time.time()
    while time.time() - t0 < timeout:
        s = await mon_snapshot(page)
        last = s
        if isinstance(s, dict) and pred(s):
            return True, s
        await asyncio.sleep(0.2)
    return False, last


async def page_tr(page, keys):
    """读取当前页面 i18n 对给定中文词的翻译结果（用于断言英文界面下的 FPS 酷词）。"""
    expr = ("(function(){var T=window.DeepLinkI18n&&window.DeepLinkI18n.translate;"
            "var ks=%s;var o={};for(var i=0;i<ks.length;i++){o[ks[i]]=T?T(ks[i]):ks[i];}return JSON.stringify(o);})()"
            % json.dumps(list(keys), ensure_ascii=False))
    return json.loads(await js(page, expr))


async def qa_set(page, id_, value):
    """给 input/select 赋 value 并派发 input+change。"""
    expr = ("(function(){var e=document.getElementById(%s);if(!e)return 'NOEL';e.value=%s;"
            "e.dispatchEvent(new Event('input',{bubbles:true}));"
            "e.dispatchEvent(new Event('change',{bubbles:true}));return String(e.value);})()"
            % (json.dumps(id_), json.dumps(str(value))))
    return await js(page, expr)


async def qa_click(page, selector):
    expr = ("(function(){var e=document.querySelector(%s);if(!e)return 'NOEL';e.click();return true;})()"
            % json.dumps(selector))
    return await js(page, expr)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8898)
    ap.add_argument("--debug", type=int, default=DEFAULT_DEBUG)
    ap.add_argument("--base", default="")
    ap.add_argument("--data-dir", default=DEFAULT_DATA)
    ap.add_argument("--profile-dir", default=DEFAULT_PROFILE)
    ap.add_argument("--lan-ip", default="")
    ap.add_argument("--start", action="store_true", help="服务/Edge 不可达时自动拉起")
    ap.add_argument("--skip-remote", action="store_true")
    args = ap.parse_args()
    api = Api(args.base or ("http://127.0.0.1:%d" % args.port))

    ok, why = ensure_server(api, args)
    if not ok:
        print("ENV-FAIL server:", why)
        return 2
    RES.note("server", why)
    ok, why = ensure_edge(args)
    if not ok:
        print("ENV-FAIL edge:", why)
        return 2
    RES.note("edge", why)

    # ---------- 准备：配对关、全局重置、清空方案 ----------
    code, r = api.post("/api/pairing", {"enabled": False})
    RES.check("setup: pairing disabled", code == 200 and isinstance(r, dict) and r.get("ok") is True,
              "%s %s" % (code, r))
    st0 = api.state()
    old_interval = (st0.get("settings") or {}).get("statusInterval")
    code, r = api.post("/api/settings", GLOBAL_RESET)
    RES.check("setup: reset global monitor/fps defaults", code == 200 and isinstance(r, dict) and r.get("ok") is True,
              "%s %s" % (code, str(r)[:160]))
    code, r = api.post("/api/settings", {"statusInterval": 1})
    RES.check("setup: statusInterval=1 for fast polling", code == 200, "%s" % code)
    lst = api.get("/api/device-profiles")[1]
    for p in (lst.get("profiles") or []) if isinstance(lst, dict) else []:
        api.post("/api/device-profiles/delete", {"clientId": p.get("clientId")})
    RES.note("cleanup: profiles after reset", api.get("/api/device-profiles")[1])

    session = aiohttp.ClientSession()
    browser = Browser(session, args.debug)
    await browser.connect()
    pages = []
    try:
        # =====================================================================
        # A. 现代手机页：默认 FPS 显示 / 状态 / i18n / 不出现 "--"
        # =====================================================================
        D1_CID = "qa-d143-0001"
        D2_CID = "qa-d143-0002"
        p1, href1 = await open_phone(browser, api, "QA-D1", D1_CID, lang="zh-CN")
        pages.append(p1)
        RES.check("gate: supported phone stays on modern page", isinstance(href1, str) and "/legacy.html" not in href1,
                  href1)
        d1 = await wait_device(api, "QA-D1")
        RES.check("D1: device registered via WS", bool(d1), str(d1)[:160])
        await asyncio.sleep(1.2)
        snap = await mon_snapshot(p1)
        RES.note("D1 initial monitor snapshot (real status before fake injection)", snap)
        if snap.get("hidden", True):
            # features.monitor 若未生效，尝试点特性卡开启
            await js(p1, "(function(){var b=document.getElementById('feature-monitor');if(b){b.click();return true;}return false;})()")
            await asyncio.sleep(1.0)
            snap = await mon_snapshot(p1)
            RES.note("D1 after feature-monitor click", snap)
        RES.check("D1: monitor overlay visible with features.monitor=true", snap.get("hidden") is False, snap)
        # 真实状态下也绝不允许出现 '--'（允许 STANDBY/PROBING/SHIELDED 或数值）
        init_fps = str(snap.get("fps") or "")
        RES.check("D1: initial FPS never shows '--' (word or numeric)",
                  "--" not in init_fps and bool(init_fps)
                  and (init_fps in ("STANDBY", "PROBING", "SHIELDED") or init_fps.endswith(" FPS")), snap)
        # 注入确定的 no_game -> 默认 auto 风格中文系统显示 STANDBY
        await set_fps(p1, "no_game")
        okk, s = await wait_fps(p1, lambda x: x.get("fps") == "STANDBY")
        RES.check("D1: default FPS text is STANDBY (zh-CN, not '--')", okk, s)
        snap = s
        zh_tr = await js(p1, "JSON.stringify({s:window.DeepLinkI18n?window.DeepLinkI18n.translate('STANDBY'):null,"
                              "c:window.DeepLinkI18n?window.DeepLinkI18n.translate('巡航待机'):null})")
        RES.note("zh-CN i18n translate", zh_tr)

        seen_texts = [snap.get("fps")]

        # 各状态（auto 风格，中文系统）
        cases = [
            ("probing", dict(st="probing", fps=None, detail="probing"), "PROBING"),
            ("blocked", dict(st="blocked", fps=None, detail="access_denied"), "SHIELDED"),
            ("running numeric", dict(st="running", fps=143.66, game="Game.exe"), "143.7 FPS"),
            ("running no value", dict(st="running", fps=None, game="Game.exe", detail="no_frames"), "PROBING"),
            ("error", dict(st="error", fps=None, detail="presentmon_missing"), "SHIELDED"),
            ("no_game", dict(st="no_game", fps=None), "STANDBY"),
        ]
        for label, kw, expect in cases:
            await set_fps(p1, **kw)
            if expect == "143.7 FPS":
                okk, s = await wait_fps(p1, lambda x: x.get("fps") == "143.7 FPS")
            elif expect:
                okk, s = await wait_fps(p1, lambda x, e=expect: x.get("fps") == e)
            else:
                okk, s = await wait_fps(p1, lambda x: bool(x.get("fps")) and "--" not in (x.get("fps") or ""))
            seen_texts.append(s.get("fps") if isinstance(s, dict) else s)
            if expect:
                RES.check("D1 auto FPS %s -> %s" % (label, expect), okk, s)
            else:
                RES.check("D1 auto FPS %s -> no '--' (word fallback)" % label,
                          okk and (s.get("fps") in ("STANDBY", "PROBING", "SHIELDED")),
                          s)
            if label in ("blocked", "running numeric"):
                exp_sub = "access_denied" if label == "blocked" else "Game.exe"
                RES.check("D1 FPS sub line shows %s" % exp_sub,
                          isinstance(s, dict) and s.get("sub") == exp_sub, s)

        # =====================================================================
        # B. FPS 风格：英文界面不强制翻译；切换并持久化；自定义词
        # =====================================================================
        p2, href2 = await open_phone(browser, api, "QA-D2", D2_CID, lang="en-US")
        pages.append(p2)
        res = await wait_device(api, "QA-D2")
        RES.check("D2: device registered (en-US)", bool(res), str(res)[:160])
        await asyncio.sleep(1.2)
        await set_fps(p2, "no_game")
        okk, _s = await wait_fps(p2, lambda x: x.get("fps") == "STANDBY")
        RES.check("D2 en-US: default auto style shows STANDBY (untranslated)", okk, _s)
        s2 = await mon_snapshot(p2)
        en_tr = await js(p2, "JSON.stringify({c:window.DeepLinkI18n?window.DeepLinkI18n.translate('巡航待机'):null,"
                              "s:window.DeepLinkI18n?window.DeepLinkI18n.translate('深空待机'):null})")
        RES.note("en-US i18n translate", en_tr)

        # D2: 风格切 cruise（保存为 D2 的设备方案 #1）
        v = await qa_set(p2, "fps-style", "cruise")
        RES.check("D2: fps-style select set to cruise", v == "cruise", v)
        r2 = await wait_profile(api, D2_CID, lambda p: psettings({"profile": p}).get("fpsStyle") == "cruise")
        RES.check("D2: profile #1 saved fpsStyle=cruise", bool(r2), str(r2)[:200])
        tr_cruise = await page_tr(p2, ["巡航待机", "巡航探测", "巡航拦截"])
        RES.note("D2 en-US: cruise translations", tr_cruise)
        RES.check("D2 en-US: cruise words are translated (not raw Chinese)",
                  all(tr_cruise[k] != k for k in ("巡航待机", "巡航探测", "巡航拦截"))
                  and "待机" not in tr_cruise["巡航待机"] and "探测" not in tr_cruise["巡航探测"],
                  tr_cruise)
        for label, st, kw in [("no_game", "no_game", "巡航待机"), ("probing", "probing", "巡航探测"),
                              ("blocked", "blocked", "巡航拦截")]:
            exp = tr_cruise[kw]
            await set_fps(p2, st, detail=("permission_denied" if st == "blocked" else None))
            okk, s = await wait_fps(p2, lambda x, e=exp: x.get("fps") == e)
            RES.check("D2 en-US: cruise style %s shows '%s'" % (label, exp), okk, s)

        # D2 再切 space + 颜色/字号（保存为 D2 的设备方案 #2，与 D1 不同）
        await qa_set(p2, "fps-style", "space")
        r2 = await wait_profile(api, D2_CID, lambda p: psettings({"profile": p}).get("fpsStyle") == "space")
        RES.check("D2: profile updated fpsStyle=space", bool(r2), str(r2)[:160])
        tr_space = await page_tr(p2, ["深空待机", "深空探测", "深空静默"])
        RES.note("D2 en-US: space translations", tr_space)
        RES.check("D2 en-US: space words are translated (not raw Chinese)",
                  all(tr_space[k] != k for k in ("深空待机", "深空探测", "深空静默"))
                  and "待机" not in tr_space["深空待机"] and "探测" not in tr_space["深空探测"],
                  tr_space)
        for label, st, kw in [("no_game", "no_game", "深空待机"), ("probing", "probing", "深空探测"),
                              ("blocked", "blocked", "深空静默")]:
            exp = tr_space[kw]
            await set_fps(p2, st, detail=("permission_denied" if st == "blocked" else None))
            okk, s = await wait_fps(p2, lambda x, e=exp: x.get("fps") == e)
            RES.check("D2 en-US: space style %s shows '%s'" % (label, exp), okk, s)
        await set_fps(p2, "no_game")
        await qa_set(p2, "mon-color", "#33ff88")
        await wait_profile(api, D2_CID, lambda p: psettings({"profile": p}).get("monitorColor") == "#33ff88")
        await qa_set(p2, "mon-font-size", "28")
        r2 = await wait_profile(api, D2_CID, lambda p: psettings({"profile": p}).get("monitorFontSize") == 28
                                and psettings({"profile": p}).get("monitorColor") == "#33ff88")
        RES.check("D2: profile saved color=#33ff88 font=28", bool(r2), str(r2)[:200])

        # D1: 全套个性化设置 + 自定义词
        await qa_set(p1, "mon-color", "#ff3366")
        await wait_profile(api, D1_CID, lambda p: psettings({"profile": p}).get("monitorColor") == "#ff3366")
        await qa_set(p1, "mon-font-size", "44")
        await qa_set(p1, "mon-layout", "list")
        await qa_set(p1, "mon-position", "bottom")
        await qa_set(p1, "mon-align", "right")
        await qa_set(p1, "mon-batt-source", "pc")
        await wait_profile(api, D1_CID, lambda p: (
            psettings({"profile": p}).get("monitorFontSize") == 44
            and psettings({"profile": p}).get("monitorLayout") == "list"
            and psettings({"profile": p}).get("monitorPosition") == "bottom"
            and psettings({"profile": p}).get("monitorAlign") == "right"
            and psettings({"profile": p}).get("monitorBatterySource") == "pc"))
        # 字段：取消 net，勾选 battery
        await js(p1, """(function(){
          var out=[];
          var net=document.querySelector('input[data-mon-check="net"]');
          if(net && net.checked){net.click();out.push('net-');}
          var bat=document.querySelector('input[data-mon-check="battery"]');
          if(bat && !bat.checked){bat.click();out.push('battery+');}
          return out.join(',');
        })()""")
        r1 = await wait_profile(api, D1_CID, lambda p: (
            "net" not in (psettings({"profile": p}).get("monitorFields") or "").split(",")
            and "battery" in (psettings({"profile": p}).get("monitorFields") or "").split(",")))
        RES.check("D1: profile fields saved (net off, battery on)", bool(r1), str(r1)[:220])

        # 自定义 FPS 词
        v = await qa_set(p1, "fps-style", "custom")
        await wait_profile(api, D1_CID, lambda p: psettings({"profile": p}).get("fpsStyle") == "custom")
        await js(p1, """(function(){
          var v=function(id,val){var e=document.getElementById(id);if(e)e.value=val;};
          var c=function(id,on){var e=document.getElementById(id);if(e)e.checked=on;};
          v('fps-custom-no-game','QA待机');v('fps-custom-probing','QA探测');
          v('fps-custom-blocked','QA拦截');v('fps-custom-active','战斗');
          c('fps-custom-no-game-enabled',true);c('fps-custom-probing-enabled',true);
          c('fps-custom-blocked-enabled',true);
          var b=document.getElementById('fps-custom-blocked-enabled');
          if(b)b.dispatchEvent(new Event('change',{bubbles:true}));
          return true;
        })()""")
        r1 = await wait_profile(api, D1_CID, lambda p: (
            psettings({"profile": p}).get("fpsCustomNoGame") == "QA待机"
            and psettings({"profile": p}).get("fpsCustomProbing") == "QA探测"
            and psettings({"profile": p}).get("fpsCustomBlocked") == "QA拦截"
            and psettings({"profile": p}).get("fpsCustomActive") == "战斗"
            and psettings({"profile": p}).get("fpsCustomNoGameEnabled") is True
            and psettings({"profile": p}).get("fpsCustomEnabled") is True))
        RES.check("D1: profile custom FPS words saved", bool(r1), str(r1)[:260])

        # D1 自定义词显示（中文界面原样显示）
        for label, kw, expect in [
            ("no_game", dict(st="no_game"), "QA待机"),
            ("probing", dict(st="probing"), "QA探测"),
            ("blocked", dict(st="blocked", detail="access_denied"), "QA拦截"),
            ("running+active", dict(st="running", fps=99.5, game="Game.exe"), "99.5 FPS 战斗"),
            ("running no value -> active word", dict(st="running", fps=None, game="Game.exe"), "战斗"),
        ]:
            await set_fps(p1, **kw)
            okk, s = await wait_fps(p1, lambda x, e=expect: x.get("fps") == e)
            RES.check("D1 custom FPS %s -> %s" % (label, expect), okk, s)
            seen_texts.append(s.get("fps") if isinstance(s, dict) else s)

        seen_bad = [t for t in seen_texts if isinstance(t, str) and "--" in t]
        RES.check("A: FPS text never contains '--' across all observed states", not seen_bad, seen_bad)

        # 刷新 D1：方案仍生效
        await goto(p1, api.base + "/?role=slave")
        await wait_device(api, "QA-D1")
        okk = await wait_until(lambda: js(p1, "document.getElementById('mon-color') && document.getElementById('mon-color').value === '#ff3366'"),
                               timeout=10)
        await asyncio.sleep(0.4)
        try:
            wdiag = await js(p1, "(function(){var w=window.__qaWelcome||[];return JSON.stringify({n:w.length,"
                                  "last:(w[w.length-1]||'').slice(0,700),cid:localStorage.getItem('deeplink.clientId')});})()")
            RES.note("D1 reload diagnostics", wdiag)
        except Exception as e:
            RES.note("D1 reload diagnostics failed", e)
        vals = await jget(p1, """(function(){var g=function(id){var e=document.getElementById(id);return e?e.value:null;};
          var f=document.getElementById('mon-fps');
          return JSON.stringify({color:g('mon-color'),font:g('mon-font-size'),style:g('fps-style'),
            layout:g('mon-layout'),pos:g('mon-position'),align:g('mon-align'),batt:g('mon-batt-source'),
            fps:f?String(f.textContent||'').trim():null,
            layoutCls:document.getElementById('monitor')?document.getElementById('monitor').className:''});})()""")
        RES.note("D1 after reload", vals)
        RES.check("D1 reload: color=#ff3366 persisted", vals.get("color") == "#ff3366", vals)
        RES.check("D1 reload: font=44 persisted", str(vals.get("font")) == "44", vals)
        RES.check("D1 reload: fpsStyle=custom persisted", vals.get("style") == "custom", vals)
        RES.check("D1 reload: layout/position/align/battery persisted",
                  vals.get("layout") == "list" and vals.get("pos") == "bottom"
                  and vals.get("align") == "right" and vals.get("batt") == "pc", vals)
        await set_fps(p1, "no_game")
        okk, s = await wait_fps(p1, lambda x: x.get("fps") == "QA待机", timeout=8)
        RES.check("D1 reload: custom FPS word still shown (QA待机)", okk, s)

        # 刷新 D2：方案仍生效（space + #33ff88 + 28）
        await goto(p2, api.base + "/?role=slave")
        await wait_device(api, "QA-D2")
        await wait_until(lambda: js(p2, "document.getElementById('mon-color') && document.getElementById('mon-color').value === '#33ff88'"),
                         timeout=10)
        await asyncio.sleep(0.4)
        vals2 = await jget(p2, """(function(){var g=function(id){var e=document.getElementById(id);return e?e.value:null;};
          return JSON.stringify({color:g('mon-color'),font:g('mon-font-size'),style:g('fps-style')});})()""")
        RES.note("D2 after reload", vals2)
        RES.check("D2 reload: color=#33ff88 persisted", vals2.get("color") == "#33ff88", vals2)
        RES.check("D2 reload: font=28 persisted", str(vals2.get("font")) == "28", vals2)
        RES.check("D2 reload: fpsStyle=space persisted", vals2.get("style") == "space", vals2)
        await set_fps(p2, "no_game")
        tr_space2 = await page_tr(p2, ["深空待机"])
        exp_space = tr_space2["深空待机"]
        RES.check("D2 reload: en-US still active (space word translated, not raw Chinese)",
                  exp_space != "深空待机" and "待机" not in exp_space, exp_space)
        okk, s = await wait_fps(p2, lambda x, e=exp_space: x.get("fps") == e)
        RES.check("D2 reload: space FPS word still shown in English ('%s')" % exp_space, okk, s)

        # 服务端确认两方案互不覆盖
        r1p = api.profile(D1_CID)
        r2p = api.profile(D2_CID)
        s1p = psettings(r1p)
        s2p = psettings(r2p)
        RES.check("server: 2 profiles, D1/D2 settings independent",
                  bool(r1p) and bool(r2p) and r1p.get("count") == 2
                  and s1p.get("monitorColor") == "#ff3366" and s2p.get("monitorColor") == "#33ff88"
                  and s1p.get("fpsStyle") == "custom" and s2p.get("fpsStyle") == "space",
                  "D1=%s D2=%s" % (s1p.get("monitorColor"), s2p.get("monitorColor")))

        # 需求：手机端显示本设备方案状态/数量（当前实现仅 PC 端显示，手机端 #mon-profiles 被 hidden）
        ph_text = await js(p1, "String(document.body.innerText||'')")
        ph_hits = [k for k in ("已记录", "已记忆", "本设备") if k in ph_text]
        RES.check("phone: 显示本设备方案状态/数量（如 已记录 1 / 5 台设备）",
                  bool(ph_hits) and re.search(r"(已记录|已记忆)\s*\d+\s*/\s*5", ph_text) is not None,
                  "visible markers=%s" % ph_hits)

        # =====================================================================
        # C. PC 端：全局设置与设备方案隔离、列表/删除 UI
        # =====================================================================
        pc, pchref = await open_pc(browser, api)
        pages.append(pc)
        RES.check("PC: ?view=pc stays on modern page", isinstance(pchref, str) and "/legacy.html" not in pchref, pchref)
        stats = await wait_until(lambda: js(pc, "(function(){var e=document.getElementById('device-profile-stats');"
                                                "return e && /2\\s*\\/\\s*5/.test(e.textContent||'') ? e.textContent.trim() : null;})()"),
                                 timeout=10)
        RES.check("PC: profile stats shows 2/5", bool(stats), stats)
        listtxt = await js(pc, "String(document.getElementById('device-profile-list').textContent||'')")
        prof1 = await js(pc, "String(document.getElementById('device-profiles-field').hidden)")
        RES.check("PC: profile list shows both devices QA-D1 & QA-D2",
                  isinstance(listtxt, str) and "QA-D1" in listtxt and "QA-D2" in listtxt, listtxt[:200])
        RES.check("PC: device-profiles-field hidden=false on PC", prof1 == "false", prof1)
        # 实际可见性：打开“高级设置 → 界面与监控”后列表应真实可见（此前仅检查 hidden 属性不足）
        await js(pc, "(function(){var b=document.getElementById('adv-btn');if(b){var p=document.getElementById('adv-panel');"
                     "if(p&&!p.classList.contains('open'))b.click();}var t=document.getElementById('adv-tab-ui');"
                     "if(t)t.click();return true;})()")
        await asyncio.sleep(0.6)
        vis = await jget(pc, """(function(){var e=document.getElementById('device-profiles-field');
          var l=document.getElementById('device-profile-list');var r=e?e.getBoundingClientRect():null;
          var pane=document.getElementById('adv-pane-ui');
          return JSON.stringify({hidden:!!(e&&e.hidden),offset:!!(e&&e.offsetParent),
            w:r?Math.round(r.width):0,h:r?Math.round(r.height):0,paneHidden:!!(pane&&pane.hidden),
            list:l?String(l.textContent||''):''});})()""")
        RES.note("PC profiles field visibility", vis)
        RES.check("PC: 设备方案列表在“高级设置→界面与监控”中真实可见",
                  bool(vis.get("offset")) and not vis.get("hidden") and not vis.get("paneHidden")
                  and vis.get("h", 0) > 0 and vis.get("w", 0) > 0, vis)
        monprof = await js(pc, "(function(){var e=document.getElementById('mon-profiles');return e?JSON.stringify({hidden:!!e.hidden,text:String(e.textContent||'').trim()}):null;})()")
        RES.note("PC mon-profiles", monprof)

        # v1.44: PC 改全局颜色 -> 写入当前控制对象（D1）的方案；另一台设备（D2）方案不变
        await qa_set(pc, "mon-color", "#0000ff")
        okk = await wait_until(lambda: api.state().get("settings", {}).get("monitorColor") == "#0000ff", timeout=6)
        RES.check("PC: global monitorColor changed to #0000ff", bool(okk), api.state().get("settings", {}).get("monitorColor"))
        await asyncio.sleep(1.0)
        r1p = api.profile(D1_CID)
        r2p = api.profile(D2_CID)
        RES.check("PC global change updates current control device profile only (D1=#0000ff, D2=#33ff88)",
                  psettings(r1p).get("monitorColor") == "#0000ff" and psettings(r2p).get("monitorColor") == "#33ff88",
                  "D1=%s D2=%s" % (psettings(r1p).get("monitorColor"), psettings(r2p).get("monitorColor")))
        c1 = await js(p1, "document.getElementById('mon-color')?document.getElementById('mon-color').value:null")
        c2 = await js(p2, "document.getElementById('mon-color')?document.getElementById('mon-color').value:null")
        RES.check("D1 follows control-device change in UI; D2 keeps own color", c1 == "#0000ff" and c2 == "#33ff88",
                  "D1=%s D2=%s" % (c1, c2))
        # 全局 FPS 风格：PC 改 short -> 刷新 PC 保持，再恢复 auto
        await qa_set(pc, "fps-style", "short")
        okk = await wait_until(lambda: api.state().get("settings", {}).get("fpsStyle") == "short", timeout=6)
        RES.check("PC: global fpsStyle=short saved", bool(okk), api.state().get("settings", {}).get("fpsStyle"))
        await goto(pc, api.base + "/?view=pc")
        stats = await wait_until(lambda: js(pc, "(function(){var e=document.getElementById('device-profile-stats');"
                                                "return e && /2\\s*\\/\\s*5/.test(e.textContent||'') ? e.textContent.trim() : null;})()"),
                                 timeout=10)
        pcstyle = await js(pc, "document.getElementById('fps-style')?document.getElementById('fps-style').value:null")
        RES.check("PC reload: global fpsStyle=short kept", pcstyle == "short", pcstyle)
        RES.check("PC reload: profile stats still 2/5", bool(stats), stats)
        await qa_set(pc, "fps-style", "auto")
        await wait_until(lambda: api.state().get("settings", {}).get("fpsStyle") == "auto", timeout=6)

        # PC 删除 D2 方案 -> D2 恢复全局默认（颜色回 #0000ff, style auto）
        await js(pc, "(function(){var b=document.querySelector('.profile-del[data-profile-del=\"%s\"]');"
                     "if(b){b.click();return true;}return false;})()" % D2_CID)
        okk = await wait_until(lambda: api.profile(D2_CID) is None, timeout=8)
        RES.check("PC: delete D2 profile from list -> removed on server", bool(okk), api.get("/api/device-profiles")[1])
        okk = await wait_until(lambda: js(p2, "document.getElementById('mon-color') && document.getElementById('mon-color').value === '#0000ff'"), timeout=6)
        RES.check("D2: after profile deleted, color resets to global #0000ff", bool(okk),
                  await js(p2, "document.getElementById('mon-color')?document.getElementById('mon-color').value:null"))

        # 填满 5 台：0001 已存在，API 再建 0003/0004/0005/0006 -> 5 个（0002 已删）
        for n in ("0003", "0004", "0005", "0006"):
            cid = "qa-d143-" + n
            code, r = api.post("/api/device-profile", {"clientId": cid, "name": "QA-" + n[-1], "os": "ios",
                                                       "settings": {"monitorColor": "#11223%d" % int(n[-1])}})
            if code != 200:
                RES.check("fill: save %s ok" % cid, False, "%s %s" % (code, r))
        cur = api.get("/api/device-profiles")[1]
        RES.check("fill: count==5 and full==True", isinstance(cur, dict) and cur.get("count") == 5 and cur.get("full") is True, cur)

        # 第 6 台（API）：409 拒绝；前 5 保留
        code, r6 = api.post("/api/device-profile", {"clientId": "qa-d143-0007", "name": "QA-6", "os": "ios",
                                                    "settings": {"monitorColor": "#abcdef"}})
        RES.check("limit: 6th client save rejected with 409", code == 409 and isinstance(r6, dict) and r6.get("ok") is False,
                  "%s %s" % (code, r6))
        RES.note("limit: rejection code/error from server", "code=%r error=%r (期望 profile_limit)" % (
            (r6 or {}).get("code"), (r6 or {}).get("error")))
        RES.check("limit: rejection error mentions 上限/电脑端删除",
                  isinstance(r6, dict) and "上限" in str(r6.get("error")) and "电脑端" in str(r6.get("error")),
                  (r6 or {}).get("error"))
        cur = api.get("/api/device-profiles")[1]
        ids = [p.get("clientId") for p in (cur.get("profiles") or [])]
        RES.check("limit: first 5 profiles preserved after 6th rejected",
                  cur.get("count") == 5 and "qa-d143-0001" in ids and "qa-d143-0006" in ids and "qa-d143-0007" not in ids,
                  ids)

        # 满员时，已连接但无方案的 D2 从 UI 改颜色 -> 被拒（toast），不创建新方案、不改全局/别的方案
        await qa_set(p2, "mon-color", "#ff00aa")
        await asyncio.sleep(0.6)
        try:
            td = await js(p2, "JSON.stringify({toasts:window.__qaToasts||[],"
                              "w:(window.__qaWelcome||[]).slice(-2).map(function(s){return s.slice(0,260);})})")
            RES.note("limit: toast diagnostics", td)
        except Exception as e:
            RES.note("limit: toast diagnostics failed", e)
        toast = await wait_until(lambda: js(p2, "(function(){var e=document.getElementById('toast');"
                                              "return e && /上限|删除|失败|failed|limit/i.test(e.textContent||'') ? e.textContent.trim() : null;})()"), timeout=6)
        RES.note("limit: phone toast text on rejected save", toast)
        RES.check("limit: existing device UI save rejected with a failure toast", bool(toast), toast)
        tlow = str(toast or "").lower()
        RES.check("limit: phone toast hints 上限/到电脑端删除 (specific server message preserved)",
                  bool(toast) and ("上限" in str(toast) or "电脑端" in str(toast)
                                   or "limit" in tlow or "computer" in tlow), toast)
        cur = api.get("/api/device-profiles")[1]
        RES.check("limit: D2 rejected save did not add profile (still 5, no 0002)",
                  cur.get("count") == 5 and "qa-d143-0002" not in [p.get("clientId") for p in cur.get("profiles") or []], cur)

        # 删除一台后可再保存：删除 0006（API，loopback），然后 D2 从 UI 保存成功
        code, r = api.post("/api/device-profiles/delete", {"clientId": "qa-d143-0006"})
        RES.check("delete: remove 0006 via API -> count 4", code == 200 and isinstance(r, dict) and r.get("count") == 4, "%s %s" % (code, r))
        await asyncio.sleep(0.6)
        await qa_set(p2, "mon-color", "#33ff88")
        r2 = await wait_profile(api, D2_CID, lambda p: psettings({"profile": p}).get("monitorColor") == "#33ff88")
        RES.check("delete frees slot: D2 UI save succeeds after deletion", bool(r2), str(r2)[:200])
        RES.check("delete frees slot: D2 profile recreated (count 5)",
                  (api.profile(D2_CID) or {}).get("count") == 5, api.get("/api/device-profiles")[1])

        # =====================================================================
        # D. 远程会话权限（LAN HTTPS + 配对 + 轮询 legacy 设备）
        # =====================================================================
        if not args.skip_remote:
            st = api.state()
            lan_ip = args.lan_ip or ((st.get("server") or {}).get("ips") or [None])[0]
            https_port = (st.get("server") or {}).get("httpsPort") or 8899
            RES.note("remote: LAN target", "https://%s:%s" % (lan_ip, https_port))
            if not lan_ip:
                RES.check("remote: LAN IP available", False, "no advertised IP in /api/state server.ips")
            else:
                rbase = "https://%s:%s" % (lan_ip, https_port)
                ctx = ssl._create_unverified_context()
                # 开配对
                code, r = api.post("/api/pairing", {"enabled": True})
                RES.check("remote: pairing enabled", code == 200 and r.get("pairing") is True, r)
                pair_code = str(r.get("pairCode") or st.get("server", {}).get("pairCode") or "")
                # 匿名访问
                code, data = http_call("GET", rbase + "/api/state?light=1", ctx=ctx)
                RES.check("remote: anonymous request rejected 401 pairRequired",
                          code == 401 and isinstance(data, dict) and data.get("pairRequired") is True, "%s %s" % (code, data))
                # 配对
                cj = http.cookiejar.CookieJar()
                opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj),
                                                     urllib.request.HTTPSHandler(context=ctx))

                def rcall(method, path, body=None):
                    data_b = json.dumps(body).encode("utf-8") if body is not None else None
                    req = urllib.request.Request(rbase + path, data=data_b, method=method)
                    if data_b is not None:
                        req.add_header("Content-Type", "application/json")
                    try:
                        with opener.open(req, timeout=8) as resp:
                            txt = resp.read().decode("utf-8", "replace")
                            try:
                                return resp.status, json.loads(txt)
                            except Exception:
                                return resp.status, txt
                    except urllib.error.HTTPError as e:
                        txt = e.read().decode("utf-8", "replace")
                        try:
                            return e.code, json.loads(txt)
                        except Exception:
                            return e.code, txt

                ssl._create_default_https_context = ssl._create_unverified_context
                code, r = rcall("POST", "/api/pair", {"code": pair_code})
                RES.check("remote: pair with code -> 200 + session cookie",
                          code == 200 and isinstance(r, dict) and r.get("ok") is True and len(cj) > 0,
                          "%s %s cookies=%d" % (code, str(r)[:120], len(cj)))
                RCID = "qa-d143-remote"
                code, r = rcall("POST", "/api/device/register",
                                {"name": "QA-Remote", "os": "ios", "facing": "user", "clientId": RCID})
                rwelcome = ((r.get("messages") or [{}])[0] if isinstance(r, dict) else {})
                RES.check("remote: legacy polling register ok (clientId bound)",
                          code == 200 and isinstance(r, dict) and r.get("ok") is True
                          and rwelcome.get("type") == "welcome" and rwelcome.get("clientId") == RCID,
                          "%s %s" % (code, str(r)[:200]))
                code, r = rcall("GET", "/api/device-profile?clientId=" + RCID)
                RES.check("remote: read own profile allowed", code == 200 and isinstance(r, dict) and r.get("ok") is True,
                          "%s %s" % (code, str(r)[:160]))
                code, r = rcall("GET", "/api/device-profile?clientId=" + D1_CID)
                RES.check("remote: read other device profile forbidden 403", code == 403, "%s %s" % (code, r))
                # 腾出一个名额（当前 5 满，远程设备还没有方案），验证远程可写自己的方案
                code, r = api.post("/api/device-profiles/delete", {"clientId": "qa-d143-0005"})
                RES.check("remote: freed one slot on PC side (count 4)",
                          code == 200 and isinstance(r, dict) and r.get("count") == 4, "%s %s" % (code, r))
                code, r = rcall("POST", "/api/device-profile",
                                {"clientId": RCID, "name": "QA-Remote", "os": "ios",
                                 "settings": {"monitorColor": "#123456", "fpsStyle": "standby"}})
                RES.check("remote: write own profile allowed (creates within limit)",
                          code == 200 and isinstance(r, dict) and r.get("ok") is True
                          and psettings(r).get("monitorColor") == "#123456",
                          "%s %s" % (code, str(r)[:220]))
                code, r = rcall("POST", "/api/device-profile",
                                {"clientId": D1_CID, "name": "HACK", "os": "ios", "settings": {"monitorColor": "#000000"}})
                RES.check("remote: write other device profile forbidden 403", code == 403, "%s %s" % (code, r))
                RES.check("remote: D1 profile untouched by forbidden write",
                          (psettings(api.profile(D1_CID))).get("monitorColor") == "#0000ff",
                          psettings(api.profile(D1_CID)).get("monitorColor"))
                code, r = rcall("GET", "/api/device-profiles")
                RES.check("remote: list profiles forbidden 403", code == 403, "%s %s" % (code, r))
                code, r = rcall("POST", "/api/device-profiles/delete", {"clientId": D1_CID})
                RES.check("remote: delete profile forbidden 403", code == 403, "%s %s" % (code, r))
                RES.check("remote: D1 profile still exists after forbidden delete", api.profile(D1_CID) is not None, "")
                # 清理 remote 方案 + 恢复配对关闭
                api.post("/api/device-profiles/delete", {"clientId": RCID})
                api.post("/api/pairing", {"enabled": False})

        # =====================================================================
        # E. legacy.html?legacy=1 基本加载
        # =====================================================================
        lp = await browser.new_page("LEGACY")
        pages.append(lp)
        await configure(lp, mobile=True, lang="zh-CN", init_js=None, w=390, h=844)
        lhref = await goto(lp, api.base + "/legacy.html?legacy=1")
        RES.check("legacy: page loads at legacy.html?legacy=1", isinstance(lhref, str) and "/legacy.html" in lhref, lhref)
        conn = await wait_until(lambda: js(lp, "(function(){var e=document.getElementById('conn-text');"
                                               "var t=e?String(e.textContent||'').trim():'';"
                                               "return (t && t.indexOf('未连接')<0 && t.indexOf('连接中')<0) ? t : null;})()"),
                                timeout=14)
        RES.check("legacy: connects to server (conn-text)", bool(conn), conn)
        main_active = await js(lp, "(function(){var m=document.getElementById('view-main');return m?String(m.className):null;})()")
        RES.note("legacy: view-main class", main_active)
        lfps = await wait_until(lambda: js(lp, "(function(){var e=document.getElementById('mon-fps');"
                                               "var t=e?String(e.textContent||'').trim():'';"
                                               "return (t && t!=='--') ? t : null;})()"), timeout=10)
        RES.check("legacy: #mon-fps shows a word/number (not '--')", bool(lfps), lfps)
        lsnap = await jget(lp, """(function(){
          var q=function(id){var e=document.getElementById(id);return e?true:false;};
          return JSON.stringify({speaker:q('btn-speaker'),wake:q('btn-wake'),blackout:q('btn-blackout'),
            video:q('wake-video'),sheet:q('sheet'),fps:q('mon-fps'),
            lang:document.getElementById('btn-lang')?document.getElementById('btn-lang').textContent:null,
            bg:getComputedStyle(document.body).backgroundColor,
            color:getComputedStyle(document.body).color,
            cssLink:!!document.querySelector('link[href*="legacy.css"]'),
            legacyScript:!!document.querySelector('script[src*="legacy.js"]'),
            sheets:(function(){try{return document.styleSheets.length;}catch(e){return -1;}})(),
            exps:(window.__qaConsole||[]).length});})()""")
        RES.note("legacy snapshot", lsnap)
        RES.check("legacy: controls present (speaker/wake/blackout/wake-video/sheet/mon-fps)",
                  all(lsnap.get(k) is True for k in ("speaker", "wake", "blackout", "video", "sheet", "fps")), lsnap)
        lcolor = str(lsnap.get("color") or "")
        RES.check("legacy: legacy.css applied (dark theme text color / stylesheet loaded)",
                  (lsnap.get("cssLink") is True and lsnap.get("sheets", 0) >= 1
                   and lcolor not in ("", "rgb(0, 0, 0)", "rgba(0, 0, 0, 0)"))
                  or (lsnap.get("sheets", 0) >= 1 and "232" in lcolor),
                  "color=%s bg=%s sheets=%s cssLink=%s" % (lcolor, lsnap.get("bg"), lsnap.get("sheets"), lsnap.get("cssLink")))
        lerr = [c for c in lp.console if c and (c[0] == "exception" or c[0] in ("log:error",))]
        RES.note("legacy: page exceptions/errors", lerr[:6])
        RES.check("legacy: no uncaught exceptions on load", len([c for c in lp.console if c[0] == "exception"]) == 0,
                  [c for c in lp.console if c[0] == "exception"][:4])

        # =====================================================================
        # F. 门禁：现代页 ?legacy=1 跳转；缺 API 跳转；legacy 可加载已测
        # =====================================================================
        g1 = await browser.new_page("GATE-query")
        pages.append(g1)
        await configure(g1, mobile=False, lang="zh-CN")
        ghref = await goto(g1, api.base + "/?legacy=1")
        RES.check("gate: ?legacy=1 redirects modern page -> legacy.html?legacy=1",
                  isinstance(ghref, str) and ghref.endswith("/legacy.html?legacy=1"), ghref)

        g2 = await browser.new_page("GATE-missing-api")
        pages.append(g2)
        await configure(g2, mobile=True, lang="zh-CN", init_js=MISSING_API_JS)
        ghref2 = await goto(g2, api.base + "/")
        RES.check("gate: missing fetch/RTCPeerConnection redirects -> legacy.html",
                  isinstance(ghref2, str) and "/legacy.html" in ghref2, ghref2)

        g3 = await browser.new_page("GATE-no-redirect")
        pages.append(g3)
        await configure(g3, mobile=True, lang="zh-CN", init_js=None)
        ghref3 = await goto(g3, api.base + "/?role=slave")
        RES.check("gate: supported modern phone does NOT redirect to legacy",
                  isinstance(ghref3, str) and "/legacy.html" not in ghref3, ghref3)

        # 旧页面不应包含 / 跳回：?legacy=1 打开 legacy 页后仍停在该页
        RES.check("legacy: no redirect loop (still on legacy.html after settle)",
                  isinstance(await js(lp, "location.pathname"), str) and (await js(lp, "location.pathname")) == "/legacy.html",
                  await js(lp, "location.href"))

    finally:
        try:
            await browser.bws.close()
        except Exception:
            pass
        for p in pages:
            try:
                await p.ws.close()
            except Exception:
                pass
        await session.close()

    # 恢复全局 statusInterval（若原本不同）
    try:
        if old_interval is not None and old_interval != 1:
            api.post("/api/settings", {"statusInterval": old_interval})
        api.post("/api/pairing", {"enabled": False})
    except Exception:
        pass

    fails = RES.summary()
    return 1 if fails else 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(130)
