"""CDP 复现：手机端开麦后开"电脑声音"，观察 PC 页五卡状态 + 客户端发出/收到的 WS 消息。

用法:
  1) 先用 PowerShell 启动带调试端口的 Edge（headless + 假媒体设备，见 tests\\start_edge_cdp.ps1）
  2) .venv\\Scripts\\python.exe tests\\cdp_repro.py [--port 8790] [--debug 9333]
说明: 在本环境里，Edge 必须由 PowerShell 启动（Python 子进程拉起的 Edge 页面命令会超时）。
"""
import argparse
import asyncio
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent

INSTRUMENT = r"""
(() => {
  const L = window.__deeplinkLog = [];
  const now = () => Math.round(performance.now());
  window.__snap = () => ({
    conn: (document.getElementById('conn-text') || {}).textContent || '',
    feats: Array.from(document.querySelectorAll('[id^=feature-]'))
      .filter(e => e.type === 'checkbox')
      .map(e => e.id.replace('feature-', '') + '=' + (e.checked ? '1' : '0')).join(' '),
    cards: Array.from(document.querySelectorAll('[id^=card-]'))
      .map(e => e.id.replace('card-', '') + ':' + e.className).join(' | '),
    target: (document.getElementById('pc-target-label') || {}).textContent || '',
    devCount: (document.getElementById('dev-count') || {}).textContent || '',
    devList: ((document.getElementById('dev-list') || {}).innerText || '').replace(/\s+/g, ' ').slice(0, 90)
  });
  window.__dump = () => JSON.stringify(window.__deeplinkLog.slice());
  window.__clear = () => { window.__deeplinkLog.length = 0; };
  const OrigWS = window.WebSocket;
  window.WebSocket = class extends OrigWS {
    constructor(...a) {
      super(...a);
      L.push([now(), 'ws-create', String(a[0]).replace(/^wss?:\/\/[^/]+/, '')]);
      this.addEventListener('open', () => L.push([now(), 'ws-open']));
      this.addEventListener('close', (e) => L.push([now(), 'ws-close', e.code, e.reason || '']));
    }
  };
  const origSend = OrigWS.prototype.send;
  OrigWS.prototype.send = function (d) {
    try {
      const m = JSON.parse(d);
      let info = '';
      if (m.type === 'offer') info = JSON.stringify(m.features);
      else if (m.type === 'features') info = JSON.stringify(m.features);
      else if (m.type === 'hello') info = JSON.stringify({ name: m.name, role: m.role || '' });
      L.push([now(), 'send', m.type, info]);
    } catch (e) { /* ignore */ }
    return origSend.apply(this, arguments);
  };
  const origSet = Storage.prototype.setItem;
  Storage.prototype.setItem = function (k, v) {
    if (k === 'deeplink.features') L.push([now(), 'ls-set', k, String(v)]);
    return origSet.apply(this, arguments);
  };
  const OrigPC = window.RTCPeerConnection;
  window.__pcSeq = 0;
  window.RTCPeerConnection = class extends OrigPC {
    constructor(...a) {
      super(...a);
      this.__id = ++window.__pcSeq;
      L.push([now(), 'pc-new', this.__id]);
      this.addEventListener('connectionstatechange', () => L.push([now(), 'pc-state', this.__id, this.connectionState]));
      this.addEventListener('iceconnectionstatechange', () => L.push([now(), 'ice-state', this.__id, this.iceConnectionState]));
      this.addEventListener('icecandidateerror', (e) => L.push([now(), 'ice-cand-err', this.__id, e.errorCode + ' ' + e.errorText]));
    }
    close() { L.push([now(), 'pc-close', this.__id]); return super.close(); }
    setRemoteDescription(d) {
      return super.setRemoteDescription(d).then(
        r => { L.push([now(), 'pc-srd-ok', this.__id]); return r; },
        e => { L.push([now(), 'pc-srd-err', this.__id, String(e)]); throw e; });
    }
  };
})();
"""


class CdpPage:
    def __init__(self, name, ws):
        self.name = name
        self.ws = ws
        self._id = 0
        self._pending = {}
        self.console = []
        self._task = asyncio.ensure_future(self._recv())

    async def _recv(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                if "id" in data and data["id"] in self._pending:
                    fut = self._pending.pop(data["id"])
                    if not fut.done():
                        fut.set_result(data)
                    continue
                m = data.get("method")
                p = data.get("params") or {}
                if m == "Runtime.consoleAPICalled":
                    txt = " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))
                    self.console.append(["console:" + p.get("type", ""), txt[:240]])
                elif m == "Runtime.exceptionThrown":
                    d = p.get("exceptionDetails", {})
                    self.console.append(["exception",
                                         (str(d.get("text", "")) + " " + str((d.get("exception") or {}).get("description", "")))[:300]])
                elif m == "Log.entryAdded":
                    e = p.get("entry", {})
                    t = e.get("text", "") or ""
                    if e.get("level") in ("error", "warning"):
                        self.console.append(["log:" + str(e.get("level")), t[:240]])
        except Exception:
            pass

    async def call(self, method, params=None, timeout=15):
        self._id += 1
        i = self._id
        fut = asyncio.get_running_loop().create_future()
        self._pending[i] = fut
        await self.ws.send_json({"id": i, "method": method, "params": params or {}})
        r = await asyncio.wait_for(fut, timeout)
        return r.get("result", r)

    async def eval(self, expr):
        r = await self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in r:
            return "EXC: " + str(r["exceptionDetails"].get("text"))
        return (r.get("result") or {}).get("value")

    async def snap(self):
        v = await self.eval("__snap()")
        return v if isinstance(v, dict) else {"raw": v}

    async def dump(self):
        raw = await self.eval("__dump()")
        try:
            return json.loads(raw) if raw else []
        except Exception:
            return [["dump-err", str(raw)[:120]]]


async def new_tab(session, browser_ws, dbg_http, url):
    """通过浏览器级 WS 新建标签页 -> 页面级 WS -> 注入脚本 -> 打开 URL"""
    await browser_ws.send_json({"id": 1000 + new_tab.seq, "method": "Target.createTarget",
                                "params": {"url": "about:blank"}})
    want = 1000 + new_tab.seq
    new_tab.seq += 1
    tid = None
    t0 = time.time()
    while time.time() - t0 < 10:
        m = await asyncio.wait_for(browser_ws.receive(), 5)
        if m.type != aiohttp.WSMsgType.TEXT:
            break
        d = json.loads(m.data)
        if d.get("id") == want:
            tid = (d.get("result") or {}).get("targetId")
            break
    assert tid, "createTarget failed"
    # 等 /json 里出现该 target
    ws_url = None
    for _ in range(40):
        async with session.get("http://127.0.0.1:%d/json" % new_tab.debug) as r:
            ts = await r.json()
        for t in ts:
            if t.get("id") == tid:
                ws_url = t.get("webSocketDebuggerUrl")
                break
        if ws_url:
            break
        await asyncio.sleep(0.2)
    assert ws_url, "target ws not found"
    ws = await session.ws_connect(ws_url, max_msg_size=0)
    page = CdpPage("tab", ws)
    try:
        await page.call("Runtime.enable", timeout=8)
        await page.call("Log.enable", timeout=8)
    except Exception:
        pass  # 仅用于抓控制台；拿不到也能继续
    await page.call("Page.navigate", {"url": url})
    # 等页面加载完，再把探针注入当前文档（addScriptToEvaluateOnNewDocument 在本 Edge 上不生效）
    for _ in range(60):
        try:
            href = await page.eval("location.href")
            ready = await page.eval("document.readyState")
            if isinstance(href, str) and href.startswith("http") and ready in ("interactive", "complete"):
                break
        except Exception:
            pass
        await asyncio.sleep(0.2)
    r = await page.eval(INSTRUMENT)
    print("inject ->", str(r)[:80], "snap:", str(await page.eval("typeof __snap")), flush=True)
    return page


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--debug", type=int, default=9333)
    ap.add_argument("--delay", type=float, default=2.5)
    args = ap.parse_args()
    base = "http://127.0.0.1:%d" % args.port
    dbg = "http://127.0.0.1:%d" % args.debug
    new_tab.seq = 0
    new_tab.debug = args.debug
    result = {"events": [], "consolePhone": [], "consolePc": [], "error": None}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(dbg + "/json/version") as r:
                ver = await r.json()
            bws = await session.ws_connect(ver["webSocketDebuggerUrl"], max_msg_size=0)
            phone = await new_tab(session, bws, dbg, base + "/")
            print("phone tab opened", flush=True)
            pc = await new_tab(session, bws, dbg, base + "/?view=pc")
            print("pc tab opened", flush=True)

            async def wait_for(pg, expr, timeout=25, desc=""):
                t0 = time.time()
                while time.time() - t0 < timeout:
                    try:
                        v = await pg.eval(expr)
                        if v and not (isinstance(v, str) and v.startswith("EXC:")):
                            return v
                    except Exception:
                        pass
                    await asyncio.sleep(0.3)
                raise RuntimeError("wait_for timeout: " + (desc or expr))

            await wait_for(phone, "(__snap().conn === '已连接')", 25, "phone connected")
            await wait_for(pc, "(__snap().conn === '已连接')", 25, "pc connected")
            await asyncio.sleep(1.5)
            await phone.eval("__clear()")
            await pc.eval("__clear()")
            t_start = time.time()

            def log(step, **kw):
                item = {"t": round(time.time() - t_start, 2), "step": step}
                item.update(kw)
                result["events"].append(item)
                print(json.dumps(item, ensure_ascii=False)[:900], flush=True)

            log("t0", phone=await phone.snap(), pc=await pc.snap())

            # 1) 手机端开麦克风
            await phone.eval("document.getElementById('feature-mic').click(); 1")
            await asyncio.sleep(args.delay)
            log("after-mic", phone=await phone.snap(), pc=await pc.snap(),
                plog=await phone.dump(), clog=await pc.dump())

            # 2) 手机端开"电脑声音"
            await phone.eval("__clear()")
            await pc.eval("__clear()")
            await phone.eval("document.getElementById('feature-speaker').click(); 1")
            for i in range(18):
                await asyncio.sleep(0.5)
                log("sample", phone=await phone.snap(), pc=await pc.snap())

            log("final", plog=await phone.dump(), clog=await pc.dump())
            result["consolePhone"] = phone.console[-40:]
            result["consolePc"] = pc.console[-40:]
            await bws.close()
    except Exception as e:
        import traceback
        result["error"] = traceback.format_exc()[-800:]
        print("ERROR:", repr(e), flush=True)
    finally:
        out = ROOT / "logs" / "cdp_repro.json"
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        print("written:", out, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
