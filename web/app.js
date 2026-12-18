/* ================================================================
   DeepLink深度连接 · 主界面逻辑（index.html）
   - WebSocket /ws：hello / offer / ice / features / telemetry
   - WebRTC：麦克风→电脑、摄像头→电脑、电脑声音→手机
   - 轮询 /api/state 兜底 + 渲染所有面板
   - 服务端未运行时优雅降级（file:// 预览也不报错）
   ================================================================ */
'use strict';

(() => {

  /* ============ 工具 ============ */
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clamp = (v, a, b) => Math.min(b, Math.max(a, Number(v) || 0));

  function setText(id, text) {
    const el = $(id);
    if (el && el.textContent !== text) el.textContent = text;
  }
  function setClass(id, cls) {
    const el = $(id);
    if (el && el.className !== cls) el.className = cls;
  }
  function setBar(id, pct) {
    const el = $(id);
    const w = clamp(pct, 0, 100).toFixed(1) + '%';
    if (el && el.style.width !== w) el.style.width = w;
  }
  /* 签名相同的 HTML 不重复重绘（避免轮询时打断用户操作） */
  function renderBySig(id, html) {
    const el = $(id);
    if (!el) return;
    if (el.dataset.sig === html) return;
    el.dataset.sig = html;
    el.innerHTML = html;
  }

  /* 错误提示：console.warn 限频，避免刷屏 */
  const _warnAt = {};
  function warnOnce(key, msg) {
    const now = Date.now();
    if (now - (_warnAt[key] || 0) < 5000) return;
    _warnAt[key] = now;
    console.warn('[DeepLink]', msg);
  }
  let toastTimer = null;
  function toast(msg) {
    let el = $('toast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'toast';
      document.body.appendChild(el);
    }
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  /* 远端音频（电脑声音→手机）自动播放兜底：
     iOS/iPadOS Safari 可能拦截非手势触发的播放 → 提示一次，并在下一次触摸屏幕时重试 */
  let audioUnlockArmed = false;
  let audioUnlockHandler = null;
  let lastMicAec = null; /* 上次看到的 AEC 设置；变化时手机端自动重新采集麦克风 */
  let lastAudioCfg = null; /* 上次生效的音频参数；用于检测设置变化并即时应用 */
  function tryPlayRemote() {
    const a = $('remote-audio');
    if (!a || !a.srcObject) return;
    const p = a.play();
    if (p && p.catch) {
      p.catch(() => {
        if (!a.srcObject || audioUnlockArmed) return;
        audioUnlockArmed = true;
        toast('已收到电脑声音，点一下屏幕开始播放');
        const retry = () => {
          audioUnlockArmed = false;
          document.removeEventListener('pointerdown', retry, true);
          if (audioUnlockHandler === retry) audioUnlockHandler = null;
          const el = $('remote-audio');
          if (el && el.srcObject) {
            const q = el.play();
            if (q && q.catch) q.catch(() => {});
          }
        };
        audioUnlockHandler = retry;
        document.addEventListener('pointerdown', retry, true);
      });
    }
  }
  /* 释放电脑声音播放器：停止播放、解绑自动播放降级监听、清空旧 MediaStream */
  function releaseRemoteAudio() {
    if (audioUnlockHandler) {
      document.removeEventListener('pointerdown', audioUnlockHandler, true);
      audioUnlockHandler = null;
    }
    audioUnlockArmed = false;
    const a = $('remote-audio');
    if (!a) return;
    try { a.pause(); } catch (e) { /* 忽略 */ }
    try { a.srcObject = null; } catch (e) { /* 忽略 */ }
  }

  /* ============ WebSocket PCM 音频（无摄像头时的轻量通道） ============
     手机麦克风 -> int16 单声道二进制帧；电脑声音 -> int16 立体声二进制帧。
     不经过 WebRTC：电脑端可少加载 aiortc/av/numpy，只保留音频设备层。
     摄像头仍走 WebRTC（画面无法用 PCM 传）。 */
  function pcmSupported() {
    const C = window.AudioContext || window.webkitAudioContext;
    return !!C && !!C.prototype && typeof C.prototype.createScriptProcessor === 'function';
  }
  function ensurePcmContext() {
    if (state.pcmCtx) return state.pcmCtx;
    const C = window.AudioContext || window.webkitAudioContext;
    if (!C) return null;
    let ctx = null;
    try { ctx = new C({ sampleRate: 48000 }); } catch (e) {
      try { ctx = new C(); } catch (e2) { return null; }
    }
    state.pcmCtx = ctx;
    return ctx;
  }
  function resumePcmContext(ctx) {
    if (!ctx || ctx.state !== 'suspended' || !ctx.resume) return;
    try {
      const p = ctx.resume();
      if (p && p.catch) p.catch(() => { /* 下次触摸再试 */ });
    } catch (e) { /* 忽略 */ }
  }
  function stopPcmAudio() {
    const p = state.pcm;
    if (!p) return;
    state.pcm = null;
    try {
      if (p.micProc) { p.micProc.onaudioprocess = null; p.micProc.disconnect(); }
      if (p.micSource) p.micSource.disconnect();
      if (p.micSink) p.micSink.disconnect();
    } catch (e) { /* 忽略 */ }
    try {
      if (p.playProc) { p.playProc.onaudioprocess = null; p.playProc.disconnect(); }
    } catch (e) { /* 忽略 */ }
    if (p.unlock) { document.removeEventListener('pointerdown', p.unlock, true); p.unlock = null; }
  }
  function playPcmFrame(buf) {
    const p = state.pcm;
    if (!p || !p.ring) return;
    if (!(buf instanceof ArrayBuffer)) {
      /* 个别浏览器给 Blob：异步转 ArrayBuffer（binaryType 已尽量设 arraybuffer） */
      if (buf && typeof buf.arrayBuffer === 'function') {
        buf.arrayBuffer().then((ab) => { if (state.pcm === p) playPcmFrame(ab); }).catch(() => {});
      }
      return;
    }
    const frames = Math.floor(buf.byteLength / 4);
    if (!frames) return;
    const i16 = new Int16Array(buf, 0, frames * 2);
    const ring = p.ring, len = ring.length, cap = p.ringCap;
    let rd = p.ringRead, wr = p.ringWrite, cnt = p.ringCount;
    for (let i = 0; i < frames; i++) {
      if (cnt >= cap) { rd = (rd + 2) % len; cnt -= 1; }
      ring[wr] = i16[i * 2] / 32768;
      wr = (wr + 1) % len;
      ring[wr] = i16[i * 2 + 1] / 32768;
      wr = (wr + 1) % len;
      cnt += 1;
    }
    if (cnt > p.maxFrames) {
      /* 网络抖动/积压：只保留目标延迟附近的数据，避免越听越延迟 */
      const drop = Math.max(1, cnt - p.targetFrames);
      rd = (rd + drop * 2) % len;
      cnt -= drop;
    }
    p.ringRead = rd; p.ringWrite = wr; p.ringCount = cnt;
  }
  async function startPcmAudio(f, version) {
    if (!state.welcomed || !state.ws || state.ws.readyState !== WebSocket.OPEN) return;
    if (f.mic && (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)) {
      toast('当前环境不支持音视频采集（需 HTTPS 或 localhost）');
      if (f.mic) { state.features.mic = false; updateFeatureUI('mic'); }
      savePrefs();
      sendFeatures();
      if (!hasActiveMedia()) stopMediaSession();
      return;
    }
    const ctx = ensurePcmContext();
    if (!ctx) throw new Error('AudioContext 不可用');
    resumePcmContext(ctx);
    const rate = Math.round(ctx.sampleRate || 48000);
    const p = {
      ctx, rate, micProc: null, micSource: null, micSink: null, playProc: null,
      ring: null, ringCap: 0, ringRead: 0, ringWrite: 0, ringCount: 0,
      targetFrames: 0, maxFrames: 0, playing: false, unlock: null
    };
    state.pcm = p;
    const cfg = audioConfigFrom(currentSettings());
    send({ type: 'audio-mode', mode: 'pcm', rate: rate });
    send({ type: 'features', features: Object.assign({}, f) });
    try {
      if (f.mic) {
        const s = await acquireMic();
        if (version !== state.syncVersion || state.pcm !== p) throw staleSyncError();
        const source = ctx.createMediaStreamSource(s);
        const proc = ctx.createScriptProcessor(1024, 2, 1);
        p.micSource = source; p.micProc = proc;
        proc.onaudioprocess = (ev) => {
          if (state.pcm !== p) return;
          const ws = state.ws;
          if (!ws || ws.readyState !== WebSocket.OPEN) return;
          const ib = ev.inputBuffer, n = ib.length;
          const ch0 = ib.getChannelData(0);
          let ch1 = null;
          try { if (ib.numberOfChannels > 1) ch1 = ib.getChannelData(1); } catch (e) { ch1 = null; }
          const out = new Int16Array(n);
          for (let i = 0; i < n; i++) {
            let v = ch1 ? (ch0[i] + ch1[i]) * 0.5 : ch0[i];
            if (v > 1) v = 1; else if (v < -1) v = -1;
            out[i] = Math.round(v * 32767);
          }
          try { ws.send(out.buffer); } catch (e) { /* 断线时放弃这一帧 */ }
        };
        const sink = ctx.createGain ? ctx.createGain() : null;
        if (sink) { sink.gain.value = 0; p.micSink = sink; }
        source.connect(proc);
        if (sink) { proc.connect(sink); sink.connect(ctx.destination); }
      } else {
        stopMic();
      }
      if (f.speaker) {
        const targetFrames = Math.max(1, Math.round(rate * (cfg.speakerLatencyMs || 80) / 1000));
        const capFrames = Math.max(targetFrames * 4, Math.round(rate * 0.6));
        p.ring = new Float32Array(capFrames * 2);
        p.ringCap = capFrames;
        p.targetFrames = targetFrames;
        p.maxFrames = Math.max(targetFrames * 3, Math.round(rate * 0.25));
        const proc2 = ctx.createScriptProcessor(1024, 1, 2);
        p.playProc = proc2;
        proc2.onaudioprocess = (ev) => {
          const out = ev.outputBuffer, n = out.length;
          const L = out.getChannelData(0);
          const R = out.numberOfChannels > 1 ? out.getChannelData(1) : null;
          if (state.pcm !== p || !p.ring) {
            L.fill(0); if (R) R.fill(0);
            return;
          }
          if (!p.playing && p.ringCount >= p.targetFrames) p.playing = true;
          const ring = p.ring, len = ring.length;
          let rd = p.ringRead, cnt = p.ringCount;
          for (let i = 0; i < n; i++) {
            if (p.playing && cnt > 0) {
              L[i] = ring[rd];
              if (R) R[i] = ring[(rd + 1) % len];
              rd = (rd + 2) % len;
              cnt -= 1;
            } else {
              L[i] = 0;
              if (R) R[i] = 0;
            }
          }
          p.ringRead = rd; p.ringCount = cnt;
          if (p.playing && cnt === 0) p.playing = false;
        };
        proc2.connect(ctx.destination);
        if (ctx.state === 'suspended') {
          const unlock = () => { resumePcmContext(ctx); };
          p.unlock = unlock;
          document.addEventListener('pointerdown', unlock, true);
        }
      }
      if (version !== state.syncVersion || state.pcm !== p) throw staleSyncError();
    } catch (err) {
      if (state.pcm === p) stopPcmAudio();
      throw err;
    }
  }

  /* ============ 常量 ============ */
  /* 手机/平板永远是数据采集端：即使 URL 带 ?view=pc 或 localStorage 曾经选过主控端，也不能进入主控界面 */
  const isPC = !isMobileDevice() && new URLSearchParams(location.search).get('view') === 'pc';
  /* 服务端只把 loopback 访问标为本机；旧浏览器没有 WebRTC 时改用 HTTPS 轮询 */
  const IS_LOCAL = window.__DEEPLINK_LOCAL__ === true;
  const LEGACY = !isPC && (new URLSearchParams(location.search).get('legacy') === '1'
    || typeof RTCPeerConnection !== 'function');
  const LS = { name: 'deeplink.name', features: 'deeplink.features', ios: 'deeplink.ios', code: 'deeplink.code', role: 'deeplink.role', camFacing: 'deeplink.camFacing', blackout: 'deeplink.blackout', clientId: 'deeplink.clientId' };
  /* 旧版使用的 localStorage 前缀已更换；只按后缀迁移并清掉旧键，不保留旧品牌字面量 */
  function migrateLegacyPrefs() {
    try {
      const byLeaf = {
        name: LS.name, features: LS.features, ios: LS.ios, code: LS.code,
        role: LS.role, camFacing: LS.camFacing, blackout: LS.blackout
      };
      const pending = [];
      for (let i = 0; i < localStorage.length; i++) {
        const key = localStorage.key(i);
        if (!key || key.startsWith('deeplink.')) continue;
        const dot = key.lastIndexOf('.');
        if (dot < 0) continue;
        const leaf = key.slice(dot + 1);
        const target = byLeaf[leaf];
        if (!target) continue;
        const value = localStorage.getItem(key);
        if (value !== null) pending.push([key, target, value]);
      }
      for (const [key, target, value] of pending) {
        if (localStorage.getItem(target) === null) localStorage.setItem(target, value);
        localStorage.removeItem(key);
      }
    } catch (e) { /* 忽略 */ }
  }
  const DEFAULT_NAME = (isIPadOS() ? 'iPad-' : '手机-') + Math.random().toString(16).slice(2, 6).toUpperCase();

  /* 功能卡片配置（图标为内联 SVG，无外部资源） */
  const ICO = {
    mic: '<svg viewBox="0 0 24 24"><rect x="9" y="2.5" width="6" height="11" rx="3"/><path d="M5.2 11a6.8 6.8 0 0 0 13.6 0M12 18v3.2"/></svg>',
    speaker: '<svg viewBox="0 0 24 24"><path d="M4 9.5v5h3.8L13 19V5L7.8 9.5z"/><path d="M16.2 9a4.2 4.2 0 0 1 0 6M18.6 6.8a7.5 7.5 0 0 1 0 10.4"/></svg>',
    cam: '<svg viewBox="0 0 24 24"><rect x="2.5" y="6.5" width="13" height="11" rx="2.2"/><path d="M15.5 10.6 21.5 7.2v9.6l-6-3.4"/><circle cx="8.8" cy="12" r="2.6"/></svg>',
    monitor: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12.5" r="8.5"/><path d="M12 12.5 15.8 8.4M12 4.5v2.7"/><circle cx="12" cy="12.5" r="1.1" fill="currentColor" stroke="none"/></svg>',
    wakelock: '<svg viewBox="0 0 24 24"><path d="M20.2 13.2A8.2 8.2 0 1 1 10.8 3.8a6.6 6.6 0 0 0 9.4 9.4z"/></svg>'
  };
  const FEATURES = [
    { key: 'mic', title: '麦克风 → 电脑', desc: '手机麦克风成为电脑的虚拟麦克风' },
    { key: 'speaker', title: '电脑声音 → 手机', desc: '电脑的声音实时传到手机扬声器播放' },
    { key: 'cam', title: '摄像头 → 电脑', desc: '手机摄像头作为电脑摄像头使用' },
    { key: 'monitor', title: '监控面板', desc: '全屏 OLED 仪表显示电脑状态', sub: '全黑模式', subId: 'blackout-switch', subAlways: true },
    { key: 'wakelock', title: '防睡眠', desc: '保持手机屏幕常亮', sub: 'iOS 兼容模式', subId: 'ios-switch' }
  ];
  /* PC 端每台设备远程开关的 5 个功能 */
  const DEV_FEATURES = [
    { key: 'mic', label: '麦克风' }, { key: 'speaker', label: '声音' },
    { key: 'cam', label: '摄像头' }, { key: 'monitor', label: '监控' },
    { key: 'wakelock', label: '防眠' }
  ];

  /* 浏览器屏蔽端口（Chromium/Edge/Safari 等拒绝访问，含端口与端口+1 被屏蔽的情况） */
  const BLOCKED_PORTS = new Set([1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
    6665, 6666, 6667, 6668, 6669, 6697, 10080]);
  function portProblem(p) {
    if (!Number.isInteger(p) || p < 1024 || p > 65534) return '端口需在 1024–65534 之间（主端口 +1 用作安全端口）';
    if (BLOCKED_PORTS.has(p) || BLOCKED_PORTS.has(p + 1)) {
      return '端口 ' + p + '（或其 +1 安全端口 ' + (p + 1) + '）会被浏览器屏蔽，请换一个（推荐 8000–8999）';
    }
    return null;
  }

  /* ============ 本机角色（v1.13）：浏览器访问的电脑第一次进入选一次 ============ */
  /* 网页端（主控页）通过 /api/* 控制电脑端与已接入设备；若未来不支持网页主控，浏览器电脑直接按被控端接入不再询问 */
  const WEB_MASTER_SUPPORTED = true;
  function roleFromQuery() {
    const q = new URLSearchParams(location.search).get('role');
    return (q === 'master' || q === 'slave') ? q : null;
  }
  function storedRole() {
    try { return localStorage.getItem(LS.role) || null; } catch (e) { return null; }
  }
  function storeRole(r) {
    try { localStorage.setItem(LS.role, r); } catch (e) { /* 忽略 */ }
  }
  function isIPadOS() {
    const ua = navigator.userAgent || '';
    if (/ipad/i.test(ua)) return true;
    /* iPadOS 13+ 的 Safari 默认用桌面 UA（Macintosh），用触点数区分 */
    return /macintosh/i.test(ua) && (navigator.maxTouchPoints || 0) > 1;
  }
  function isMobileDevice() {
    const ua = navigator.userAgent || '';
    if (/android|iphone|ipod/i.test(ua)) return true;
    return isIPadOS();
  }
  /* 返回 'master' | 'slave' | 'ask'（ask＝首次进入的其他电脑，需要弹角色选择层） */
  function decideRole() {
    /* 手机/平板固定为被控端，忽略 URL 或历史缓存里的主控设置 */
    if (isMobileDevice()) { storeRole('slave'); return 'slave'; }
    if (isPC) return 'master';                         /* 程序窗口 / ?view=pc 主控网页：不询问 */
    if (!WEB_MASTER_SUPPORTED) { storeRole('slave'); return 'slave'; }
    const q = roleFromQuery();
    if (q) { storeRole(q); return q; }
    const st = storedRole();
    if (st === 'master' || st === 'slave') return st;
    if (window.__DEEPLINK_LOCAL__ === true) { storeRole('master'); return 'master'; }  /* 本机浏览器＝主控网页 */
    return 'ask';
  }
  function showRoleModal() {
    const m = $('role-modal');
    if (!m) return;
    m.hidden = false;
    try { ($('role-slave') || m).focus(); } catch (e) { /* 忽略 */ }
  }
  let activeRole = null;   /* 当前页面实际生效的角色（'ask' 阶段为 null） */
  function applyRoleChoice(role) {
    if (role !== 'master' && role !== 'slave') return;
    if (role === 'master' && isMobileDevice()) { toast('手机/平板固定为被控端，不能切为主控端'); return; }
    if (role === activeRole) { toast(role === 'master' ? '当前已是主控端' : '当前已是被控端'); return; }
    storeRole(role);
    const p = new URLSearchParams(location.search);
    p.delete('role');
    if (role === 'master') {
      p.set('view', 'pc');
      location.replace(location.pathname + '?' + p.toString());
      return;
    }
    p.delete('view');
    if (isPC) {
      /* 主控页切回被控端：重新加载页面，按被控端脚本启动 */
      location.replace(location.pathname + (p.toString() ? '?' + p.toString() : ''));
      return;
    }
    const m = $('role-modal');
    if (m) m.hidden = true;
    try { history.replaceState(null, '', location.pathname + (p.toString() ? '?' + p.toString() : '')); } catch (e) { /* 忽略 */ }
    activeRole = 'slave';
    startApp();
  }
  function bindRoleModal() {
    const s = $('role-slave'), m = $('role-master');
    if (s) s.addEventListener('click', () => applyRoleChoice('slave'));
    if (m) m.addEventListener('click', () => applyRoleChoice('master'));
    /* 对话框语义：Tab 在两项间循环，Esc 采用安全默认（被控端），焦点始终留在弹层内 */
    const modal = $('role-modal');
    if (modal) {
      modal.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); applyRoleChoice('slave'); return; }
        if (e.key !== 'Tab') return;
        const items = [];
        if (s && !s.disabled) items.push(s);
        if (m && !m.disabled) items.push(m);
        if (!items.length) return;
        const idx = items.indexOf(document.activeElement);
        let next;
        if (e.shiftKey) next = idx <= 0 ? items.length - 1 : idx - 1;
        else next = idx < 0 || idx === items.length - 1 ? 0 : idx + 1;
        e.preventDefault();
        items[next].focus();
      });
    }
  }
  function updateRoleUI() {
    const chip = $('role-chip');
    if (chip) {
      chip.textContent = isPC ? '主控端' : '被控端';
      chip.classList.toggle('master', isPC);
      chip.classList.toggle('slave', !isPC);
    }
    const sel = $('role-sel');
    if (sel && document.activeElement !== sel) {
      const want = isPC ? 'master' : 'slave';
      if (sel.value !== want) sel.value = want;
    }
  }

  /* ============ 监控面板颜色 + 桌面时钟 ============ */
  function hexRgb(hex) {
    const m = /^#([0-9a-f]{6})$/i.exec(String(hex || ''));
    if (!m) return null;
    const n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  function applyMonitorColor(hex) {
    const el = $('monitor');
    const rgb = hexRgb(hex) || [0, 229, 255];
    if (el) {
      el.style.setProperty('--mon-fg', '#' + rgb.map((x) => x.toString(16).padStart(2, '0')).join(''));
      el.style.setProperty('--mon-fg-rgb', rgb.join(', '));
    }
    const inp = $('mon-color');
    if (inp && document.activeElement !== inp) {
      const v = hexRgb(hex) ? String(hex).toLowerCase() : '#00e5ff';
      if (inp.value !== v) inp.value = v;
    }
  }
  /* ============ 监控面板自定义（字号/显示项/布局/位置/对齐） ============ */
  const MON_FIELDS = ['cpu', 'gpu', 'ram', 'net', 'fans', 'clocks', 'fps', 'battery', 'uptime'];
  const MON_FIELD_DEFAULT = 'cpu,gpu,ram,net,fans,clocks,fps';
  const FPS_STYLES = ['auto', 'cruise', 'space', 'short', 'standby', 'custom'];
  const FPS_FIXED_WORDS = {
    auto: { no_game: 'STANDBY', probing: 'PROBING', blocked: 'SHIELDED' },
    standby: { no_game: 'STANDBY', probing: 'PROBING', blocked: 'SHIELDED' },
    cruise: { no_game: '巡航待机', probing: '巡航探测', blocked: '巡航拦截' },
    space: { no_game: '深空待机', probing: '深空探测', blocked: '深空静默' },
    short: { no_game: '待机', probing: '探测', blocked: '静默' }
  };
  const PROFILE_KEYS_CAMEL = ['monitorColor', 'monitorFontSize', 'monitorFields', 'monitorLayout', 'monitorPosition', 'monitorAlign', 'monitorBatterySource',
    'fpsStyle', 'fpsCustomEnabled', 'fpsCustomNoGameEnabled', 'fpsCustomProbingEnabled', 'fpsCustomBlockedEnabled',
    'fpsCustomNoGame', 'fpsCustomProbing', 'fpsCustomBlocked', 'fpsCustomActive'];
  function parseMonitorFields(v) {
    const raw = Array.isArray(v) ? v.join(',') : String(v == null ? '' : v);
    const out = [];
    raw.split(',').forEach((x) => {
      const k = String(x || '').trim();
      if (MON_FIELDS.indexOf(k) >= 0 && out.indexOf(k) < 0) out.push(k);
    });
    return out;
  }
  function monitorCfgFrom(s) {
    s = s || {};
    return {
      fontSize: settingInt(s.monitorFontSize, 36, 12, 96),
      fields: parseMonitorFields(s.monitorFields != null ? s.monitorFields : MON_FIELD_DEFAULT),
      layout: s.monitorLayout === 'list' ? 'list' : 'grid',
      position: (s.monitorPosition === 'top' || s.monitorPosition === 'bottom') ? s.monitorPosition : 'center',
      align: (s.monitorAlign === 'left' || s.monitorAlign === 'right') ? s.monitorAlign : 'center',
      batterySource: s.monitorBatterySource === 'pc' ? 'pc' : 'phone'
    };
  }
  function monitorSettingsNow() {
    if (isPC) return (state.full && state.full.settings) || state.welcomeSettings || {};
    return state.welcomeSettings || (state.full && state.full.settings) || {};
  }
  function monitorConfigFrom() { return monitorCfgFrom(monitorSettingsNow()); }
  function fpsCfgFrom(s) {
    s = s || {};
    const style = FPS_STYLES.indexOf(s.fpsStyle) >= 0 ? s.fpsStyle : 'auto';
    return {
      style: style,
      enabled: s.fpsCustomEnabled === true,
      noGameEnabled: s.fpsCustomNoGameEnabled === true,
      probingEnabled: s.fpsCustomProbingEnabled === true,
      blockedEnabled: s.fpsCustomBlockedEnabled === true,
      noGame: String(s.fpsCustomNoGame == null ? '' : s.fpsCustomNoGame),
      probing: String(s.fpsCustomProbing == null ? '' : s.fpsCustomProbing),
      blocked: String(s.fpsCustomBlocked == null ? '' : s.fpsCustomBlocked),
      active: String(s.fpsCustomActive == null ? '' : s.fpsCustomActive)
    };
  }
  function i18nText(src) {
    const i18n = window.DeepLinkI18n;
    return (i18n && typeof i18n.translate === 'function') ? i18n.translate(src) : src;
  }
  function fpsWordFor(cfg, stateName) {
    const fixed = FPS_FIXED_WORDS[cfg.style] || FPS_FIXED_WORDS.auto;
    if (cfg.style === 'custom') {
      const custom = stateName === 'no_game' ? (cfg.noGameEnabled ? cfg.noGame : '')
        : stateName === 'probing' ? (cfg.probingEnabled ? cfg.probing : '')
          : (cfg.blockedEnabled ? cfg.blocked : '');
      if (custom && custom.trim()) return custom.trim();
      return fixed[stateName] || '';
    }
    const w = fixed[stateName] || '';
    return cfg.style === 'auto' || cfg.style === 'standby' ? w : i18nText(w);
  }
  function ensureClientId() {
    if (state.clientId && /^[A-Za-z0-9][A-Za-z0-9_.-]{5,63}$/.test(state.clientId)) return state.clientId;
    let id = '';
    try { id = localStorage.getItem(LS.clientId) || ''; } catch (e) { /* 忽略 */ }
    if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{5,63}$/.test(id)) {
      let rand = '';
      try {
        const a = new Uint8Array(12);
        crypto.getRandomValues(a);
        for (let i = 0; i < a.length; i++) rand += ('0' + a[i].toString(16)).slice(-2);
      } catch (e) {
        rand = Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
      }
      id = 'dl-' + rand;
    }
    state.clientId = id;
    try { localStorage.setItem(LS.clientId, id); } catch (e) { /* 忽略 */ }
    return id;
  }
  function syncFpsControls(cfg) {
    const style = $('fps-style');
    if (style && document.activeElement !== style) style.value = cfg.style;
    const rows = $('fps-custom-rows');
    if (rows) rows.hidden = cfg.style !== 'custom';
    const setCb = (id, v) => { const el = $(id); if (el) el.checked = !!v; };
    setCb('fps-custom-no-game-enabled', cfg.noGameEnabled);
    setCb('fps-custom-probing-enabled', cfg.probingEnabled);
    setCb('fps-custom-blocked-enabled', cfg.blockedEnabled);
    const setVal = (id, v) => { const el = $(id); if (el && document.activeElement !== el && el.value !== v) el.value = v; };
    setVal('fps-custom-no-game', cfg.noGame);
    setVal('fps-custom-probing', cfg.probing);
    setVal('fps-custom-blocked', cfg.blocked);
    setVal('fps-custom-active', cfg.active);
  }
  function readFpsPatchFromUi() {
    const style = FPS_STYLES.indexOf($('fps-style') && $('fps-style').value) >= 0 ? $('fps-style').value : 'auto';
    const checked = (id) => !!($(id) && $(id).checked);
    const val = (id) => ($(id) ? String($(id).value || '').slice(0, 24) : '');
    return {
      fpsStyle: style,
      fpsCustomEnabled: style === 'custom',
      fpsCustomNoGameEnabled: checked('fps-custom-no-game-enabled'),
      fpsCustomProbingEnabled: checked('fps-custom-probing-enabled'),
      fpsCustomBlockedEnabled: checked('fps-custom-blocked-enabled'),
      fpsCustomNoGame: val('fps-custom-no-game'),
      fpsCustomProbing: val('fps-custom-probing'),
      fpsCustomBlocked: val('fps-custom-blocked'),
      fpsCustomActive: val('fps-custom-active')
    };
  }
  function renderFps(st) {
    const fps = (st && st.fps) || {};
    const cfg = fpsCfgFrom(monitorSettingsNow());
    const stateName = fps.state || 'no_game';
    let text;
    if (stateName === 'running' && fps.fps != null && Number.isFinite(Number(fps.fps))) {
      text = Number(fps.fps).toFixed(1) + ' FPS';
      if (cfg.style === 'custom' && cfg.enabled && cfg.active.trim()) text += ' ' + cfg.active.trim();
    } else if (stateName === 'running') {
      /* 已有游戏但这一帧还没算出数值：不出 --，按探测中/自定义词兜底 */
      text = (cfg.style === 'custom' && cfg.enabled && cfg.active.trim())
        ? cfg.active.trim() : (fpsWordFor(cfg, 'probing') || 'STANDBY');
    } else if (stateName === 'error') {
      /* 采集器缺失/异常：同样不用 N/A，显示遮蔽类酷词 */
      text = fpsWordFor(cfg, 'blocked') || 'SHIELDED';
    } else {
      text = fpsWordFor(cfg, stateName);
      if (!text) text = 'STANDBY';
    }
    setText('mon-fps', text);
    const sub = fps.game || fps.detail || '—';
    setText('mon-fps-sub', sub);
  }
  /* 小屏按比例缩小，避免 36px+ 大字号在 320px 手机横向溢出；用户设置值本身不变 */
  function monitorEffectiveFontSize(base) {
    const w = window.innerWidth || 1024;
    const factor = w < 360 ? 0.6 : w < 480 ? 0.72 : w < 720 ? 0.86 : 1;
    /* 大字号的时钟约为 1.6×基础字号，按视口宽度封顶，避免窄屏横向溢出（不改用户设置值） */
    const cap = Math.max(12, Math.floor(w * 0.117));
    return Math.max(12, Math.min(Math.round(base * factor), cap));
  }
  function applyMonitorSettings(s) {
    const el = $('monitor');
    if (!el) return;
    const c = monitorCfgFrom(s || monitorSettingsNow());
    const fs = monitorEffectiveFontSize(c.fontSize);
    el.style.setProperty('--mon-fs', fs + 'px');
    el.style.setProperty('--mon-fs-label', Math.max(11, Math.round(fs * 0.25)) + 'px');
    el.style.setProperty('--mon-fs-sub', Math.max(12, Math.round(fs * 0.42)) + 'px');
    el.style.setProperty('--mon-fs-clock', Math.round(fs * 1.6) + 'px');
    el.classList.toggle('mon-list', c.layout === 'list');
    el.classList.toggle('mon-pos-top', c.position === 'top');
    el.classList.toggle('mon-pos-center', c.position === 'center');
    el.classList.toggle('mon-pos-bottom', c.position === 'bottom');
    el.classList.toggle('mon-align-left', c.align === 'left');
    el.classList.toggle('mon-align-center', c.align === 'center');
    el.classList.toggle('mon-align-right', c.align === 'right');
    const items = el.querySelectorAll('[data-mon]');
    for (let i = 0; i < items.length; i++) {
      const idx = c.fields.indexOf(items[i].getAttribute('data-mon'));
      items[i].hidden = idx < 0;
      items[i].style.order = idx < 0 ? '' : String(idx);
    }
    syncMonitorControls(c);
    syncFpsControls(fpsCfgFrom(s || monitorSettingsNow()));
    renderMonitor(statusNow());
  }
  function syncMonitorControls(c) {
    const fs = c.fontSize;
    const range = $('mon-font-size'), num = $('mon-font-size-num');
    if (range && document.activeElement !== range && range.value !== String(fs)) range.value = String(fs);
    if (num && document.activeElement !== num && num.value !== String(fs)) num.value = String(fs);
    setText('mon-font-size-val', fs + 'px');
    setSelectValue('mon-layout', c.layout);
    setSelectValue('mon-position', c.position);
    setSelectValue('mon-align', c.align);
    setSelectValue('mon-batt-source', c.batterySource);
    const list = $('mon-fields');
    if (!list) return;
    const rows = [];
    for (let i = 0; i < list.children.length; i++) {
      const r = list.children[i];
      if (r.getAttribute && r.getAttribute('data-mon-row')) rows.push(r);
    }
    rows.forEach((r) => {
      const k = r.getAttribute('data-mon-row');
      const cb = r.querySelector('input[type="checkbox"]');
      if (cb) cb.checked = c.fields.indexOf(k) >= 0;
    });
    /* 显示项顺序按配置排列：已启用项在前（按配置顺序），未启用项保持在后的相对顺序 */
    const desired = [];
    c.fields.forEach((k) => {
      for (let i = 0; i < rows.length; i++) {
        if (rows[i].getAttribute('data-mon-row') === k && desired.indexOf(rows[i]) < 0) { desired.push(rows[i]); break; }
      }
    });
    rows.forEach((r) => { if (desired.indexOf(r) < 0) desired.push(r); });
    desired.forEach((r) => list.appendChild(r));
  }
  function readMonitorFields() {
    const out = [];
    const list = $('mon-fields');
    if (!list) return out;
    const rows = list.querySelectorAll('[data-mon-row]');
    for (let i = 0; i < rows.length; i++) {
      const k = rows[i].getAttribute('data-mon-row');
      const cb = rows[i].querySelector('input[type="checkbox"]');
      if (cb && cb.checked && out.indexOf(k) < 0) out.push(k);
    }
    return out;
  }
  /* 监控设置乐观应用 + 保存；失败/成功后都以服务端配置为准回填 */
  function saveMonitorSettings(patch) {
    applyMonitorSettings(Object.assign({}, monitorSettingsNow(), patch));
    if (!isPC) return saveDeviceProfile(patch);
    return postSettings(patch).then((ok) => {
      applyMonitorSettings();
      if (ok) refreshDeviceProfiles(true);
      return ok;
    });
  }
  function saveDeviceProfile(patch) {
    const epoch = state.authEpoch;
    const seq = ++state.profileSaveSeq;
    const run = async () => {
      try {
        const res = await fetch('/api/device-profile', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ clientId: ensureClientId(), name: deviceName(), os: detectOS(), settings: patch || {} }),
          cache: 'no-store',
          credentials: 'same-origin'
        });
        if (res.status === 401) { onAuthRequired(epoch); return false; }
        const data = await res.json().catch(() => null);
        if (!res.ok || !data || !data.ok) {
          toast((data && data.error) ? data.error : '方案保存失败');
          if (seq === state.profileSaveSeq) applyMonitorSettings();
          return false;
        }
        const prev = state.deviceProfiles || {};
        const countInfo = {
          count: data.count != null ? data.count : (prev.count != null ? prev.count : 0),
          max: data.max != null ? data.max : (prev.max != null ? prev.max : 5),
          full: data.full != null ? !!data.full : false
        };
        /* 连续修改时只让最新请求回填界面，旧响应不能覆盖用户刚做的选择 */
        if (seq === state.profileSaveSeq) {
          state.monitorProfile = data.profile || null;
          if (data.profile && data.profile.settings) {
            state.welcomeSettings = Object.assign({}, state.welcomeSettings || {}, data.profile.settings);
          }
          state.deviceProfiles = Object.assign({}, prev, countInfo);
          renderDeviceProfiles();
          applyMonitorSettings();
        } else {
          state.deviceProfiles = Object.assign({}, prev, countInfo);
        }
        return true;
      } catch (e) {
        toast('方案保存失败');
        if (seq === state.profileSaveSeq) applyMonitorSettings();
        return false;
      }
    };
    /* 串行提交，保证服务端方案与界面顺序一致，且避免旧响应回滚新设置 */
    const p = (state.profileSaveQueue || Promise.resolve()).then(run, run);
    state.profileSaveQueue = p.catch(() => false);
    return p;
  }
  function profileTimeText(ts) {
    const d = new Date(Number(ts) * 1000);
    if (!Number.isFinite(d.getTime())) return '—';
    const p = (n) => (n < 10 ? '0' : '') + n;
    return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function renderDeviceProfiles() {
    const field = $('device-profiles-field');
    if (field) field.hidden = !isPC;
    const data = state.deviceProfiles || {};
    const list = Array.isArray(data.profiles) ? data.profiles : [];
    const count = data.count != null ? Number(data.count) : list.length;
    const max = data.max != null ? Number(data.max) : 5;
    const full = data.full != null ? !!data.full : count >= max;
    setText('device-profile-stats', full
      ? ('已记忆 ' + count + ' / ' + max + ' 台设备 · 已满员')
      : ('已记忆 ' + count + ' / ' + max + ' 台设备'));
    const mon = $('mon-profiles');
    if (mon) {
      if (isPC) {
        mon.hidden = false;
        mon.textContent = full
          ? ('已记录 ' + count + ' / ' + max + ' 台设备 · 已满员')
          : ('已记录 ' + count + ' / ' + max + ' 台设备');
      } else {
        /* 手机/平板：显示本设备方案是否已保存，以及已记录的方案数量 */
        const saved = !!(state.monitorProfile && state.monitorProfile.settings);
        mon.hidden = false;
        if (saved) {
          mon.textContent = '本设备方案 · 已记录 ' + count + ' / ' + max + ' 台设备' + (full ? ' · 已满员' : '');
        } else if (count > 0) {
          mon.textContent = '本设备方案未保存 · 已记录 ' + count + ' / ' + max + ' 台设备';
        } else {
          mon.textContent = '本设备方案未保存';
        }
      }
    }
    const box = $('device-profile-list');
    if (!box || !isPC) return;
    const sig = JSON.stringify([list.map((p) => [p.clientId, p.name, p.os, p.updatedAt]), count, max, full]);
    if (sig === state.profileSig) return;
    state.profileSig = sig;
    box.innerHTML = list.length ? list.map((p) => {
      const name = p.name || '设备';
      const os = osLabel(p.os || '');
      return '<div class="profile-row"><div class="profile-meta"><span class="profile-name">' + esc(name)
        + '</span> · ' + esc(os) + ' · ' + esc(profileTimeText(p.updatedAt))
        + '</div><button type="button" class="profile-del" data-profile-del="' + esc(p.clientId || '') + '">删除</button></div>';
    }).join('') : '<span class="field-hint">暂无记忆的设备方案</span>';
  }
  async function refreshDeviceProfiles(force) {
    if (!isPC) return;
    if (!force && Date.now() - state.profilesAt < 8000) return;
    state.profilesAt = Date.now();
    try {
      const res = await fetchTimeout('/api/device-profiles', 3000);
      if (!res.ok) return;
      const data = await res.json();
      if (!data || !data.ok) return;
      state.deviceProfiles = {
        profiles: Array.isArray(data.profiles) ? data.profiles : [],
        count: data.count != null ? data.count : (data.profiles ? data.profiles.length : 0),
        max: data.max != null ? data.max : 5,
        full: !!data.full
      };
      renderDeviceProfiles();
    } catch (e) { /* 离线/未实现：静默 */ }
  }
  async function deleteDeviceProfile(clientId) {
    if (!clientId) return;
    try {
      const res = await fetch('/api/device-profiles/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ clientId: clientId }),
        cache: 'no-store',
        credentials: 'same-origin'
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || !data.ok) { toast((data && data.error) ? data.error : '删除方案失败'); return; }
      toast('已删除该设备的监控方案');
      refreshDeviceProfiles(true);
    } catch (e) { toast('删除方案失败'); }
  }
  function formatUptime(sec) {
    const n = Number(sec);
    if (!Number.isFinite(n) || n < 0) return '—';
    const t = Math.floor(n);
    const d = Math.floor(t / 86400), h = Math.floor((t % 86400) / 3600),
      m = Math.floor((t % 3600) / 60), s = t % 60;
    let src;
    if (d > 0) src = d + '天' + h + '小时';
    else if (h > 0) src = h + '小时' + m + '分';
    else if (m > 0) src = m + '分' + s + '秒';
    else src = s + '秒';
    const i18n = window.DeepLinkI18n;
    return (i18n && typeof i18n.translate === 'function') ? i18n.translate(src) : src;
  }
  let resizeTimer = null;
  function onWindowResize() {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      resizeTimer = null;
      if (state.features.monitor) applyMonitorSettings();
    }, 150);
  }
  let monClockTimer = null;
  function updateMonitorClock() {
    const d = new Date();
    const p2 = (n) => String(n).padStart(2, '0');
    setText('mon-ts', p2(d.getHours()) + ':' + p2(d.getMinutes()) + ':' + p2(d.getSeconds()));
    let dateText;
    if (window.DeepLinkI18n && typeof window.DeepLinkI18n.formatDate === 'function') {
      dateText = window.DeepLinkI18n.formatDate(d);
    } else {
      const wk = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][d.getDay()];
      dateText = d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + wk;
    }
    setText('mon-date', dateText);
  }

  /* ============ 全局状态 ============ */
  const state = {
    ws: null, pc: null,
    welcomed: false, pairRequired: false, deviceId: null, kicked: false,
    features: { mic: false, speaker: false, cam: false, monitor: false, wakelock: false },
    iosCompat: false, blackout: false,
    camFacing: 'user',
    cachedCode: '', pairLock: false,
    full: null, welcomeSettings: null, monitorProfile: null,
    deviceProfiles: null, profilesAt: 0, profileSaveTimer: null, profileSig: '',
    profileSaveSeq: 0, profileSaveQueue: null,
    clientId: null,
    wsStatus: null, wsStatusAt: 0,
    liveStatus: null, liveStatusAt: 0, lastStatusTs: -1, statusAttempts: 0,
    statusOnline: true, statusInFlight: false, statusTimer: null, telemetryTimer: null, sensorTimer: null,
    audioInFlight: false,
    sensors: null,
    lastFetchMs: 0, online: false,
    micStream: null, micSender: null, camStream: null, wakeLock: null, iosVid: null, wakeEpoch: 0,
    pcm: null, pcmCtx: null,
    negotiating: false, pendingSync: false, syncTimer: null,
    syncVersion: 0, offerSeq: null,
    pcRetryCount: 0, pcRetryTimer: null, camPreviewTimer: null,
    wsWarned: false,
    authRequired: false, hasSession: false, pairingInFlight: false, authEpoch: 0,
    autoPairAttempted: false, languageSaving: false,
    advOpen: false, advTab: 'common', fullLoading: null, fullRetryAt: 0, fullLoadedAt: 0, camFailCount: 0,
    pollTimer: null, pollIntervalMs: 0,
    loadingCount: 0, loadingShown: false, loadingTimer: null,
    legacyTimer: null, legacyStarting: false, legacyPolling: false, legacyGen: 0
  };

  /* ============ 电池图标（内联 SVG，≤20% 橙 / ≤10% 红） ============ */
  function batterySvg(pct, charging) {
    const col = pct == null ? 'var(--text-faint)'
      : pct <= 10 ? 'var(--danger)'
      : pct <= 20 ? 'var(--warn)' : 'var(--ok)';
    const fw = pct == null ? 0 : Math.max(0, Math.min(1, pct / 100)) * 19;
    return '<svg class="batt" viewBox="0 0 26 13" aria-hidden="true">'
      + '<rect x="0.5" y="0.5" width="21" height="12" rx="2.5" fill="none" stroke="' + col + '" stroke-opacity=".75"/>'
      + '<rect x="23" y="4.2" width="2.6" height="4.6" rx="1" fill="' + col + '" stroke="none"/>'
      + (pct == null ? '' : '<rect x="2.2" y="2.2" width="' + fw.toFixed(1) + '" height="8.6" rx="1" fill="' + col + '"/>')
      + (charging ? '<path d="M12.2 1.8 8.6 7h2.9l-1.3 4.2 4.1-5.7h-3z" fill="#fff" fill-opacity=".85" stroke="none"/>' : '')
      + '</svg>';
  }

  /* ============ 偏好存取（localStorage 可能被禁用，全部兜底） ============ */
  function deviceName() {
    return ($('device-name').value || '').trim() || DEFAULT_NAME;
  }
  function savePrefs() {
    try {
      localStorage.setItem(LS.name, deviceName());
      localStorage.setItem(LS.features, JSON.stringify(state.features));
      localStorage.setItem(LS.ios, state.iosCompat ? '1' : '0');
      localStorage.setItem(LS.blackout, state.blackout ? '1' : '0');
      localStorage.setItem(LS.camFacing, state.camFacing === 'environment' ? 'environment' : 'user');
    } catch (e) { /* 忽略 */ }
  }
  function loadPrefs() {
    try {
      let n = localStorage.getItem(LS.name);
      /* 旧版把 iPadOS 桌面 UA 当成 macOS，自动名会是「手机-xxxx」；升级后迁移成「iPad-xxxx」 */
      if (n && isIPadOS() && /^手机-[0-9a-f]{4}$/i.test(n)) {
        n = 'iPad-' + n.slice(3);
        localStorage.setItem(LS.name, n);
      }
      if (n) $('device-name').value = n;
      const f = localStorage.getItem(LS.features);
      if (f && !isPC) { try { state.features = Object.assign(state.features, JSON.parse(f)); } catch (e) { /* 忽略 */ } }
      state.iosCompat = localStorage.getItem(LS.ios) === '1';
      state.blackout = localStorage.getItem(LS.blackout) === '1';
      state.cachedCode = localStorage.getItem(LS.code) || '';
      const cf = localStorage.getItem(LS.camFacing);
      if (cf === 'environment' || cf === 'user') state.camFacing = cf;
    } catch (e) { /* 忽略 */ }
  }

  /* ============ WebSocket ============ */
  function send(obj) {
    const ws = state.ws;
    if (ws && ws.readyState === WebSocket.OPEN) {
      try { ws.send(JSON.stringify(obj)); } catch (e) { warnOnce('ws-send', 'WebSocket 发送失败'); }
    }
  }
  const OS_LABELS = { ipados: 'iPadOS', ios: 'iOS', macos: 'macOS', windows: 'Windows', android: 'Android', other: '其他' };
  function osLabel(os) {
    const key = String(os || '').toLowerCase();
    return OS_LABELS[key] || String(os || '—');
  }
  function detectOS() {
    const ua = navigator.userAgent || '';
    if (/android/i.test(ua)) return 'android';
    if (isIPadOS()) return 'ipados';                    /* iPadOS 桌面 UA 也是 Macintosh */
    if (/iphone|ipod/i.test(ua)) return 'ios';
    if (/windows/i.test(ua)) return 'windows';
    if (/mac/i.test(ua)) return 'macos';
    return 'other';
  }
  function sendHello() {
    if (LEGACY) {
      closeLegacy();
      state.welcomed = false;
      state.deviceId = null;
      ensureTransport();
      return;
    }
    const ws = state.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    if (isPC) {
      /* PC 界面只作观察者接入：不注册成设备、不参与 WebRTC、不占主控 */
      send({ type: 'hello', role: 'pc', name: deviceName(), os: detectOS() });
      return;
    }
    /* 只发送用户已经点过“验证”/确认过的码；输入框里尚未确认的内容不能自动提交 */
    const code = state.cachedCode || '';
    send({ type: 'hello', name: deviceName(), os: detectOS(), code, facing: state.camFacing, clientId: ensureClientId() });
  }
  /* 会话配对与旧浏览器降级通道（HTTP 轮询）：远程首次打开先 POST /api/pair 取会话 Cookie */
  function closeWs() {
    const ws = state.ws;
    state.ws = null;
    if (ws) {
      ws.onopen = null; ws.onmessage = null; ws.onerror = null; ws.onclose = null;
      try { ws.close(); } catch (e) { /* 忽略 */ }
    }
  }
  function closeLegacy() {
    state.legacyGen++;
    if (state.legacyTimer) { clearTimeout(state.legacyTimer); state.legacyTimer = null; }
    state.legacyStarting = false;
    state.legacyPolling = false;
    const id = state.deviceId;
    state.deviceId = null;
    if (LEGACY && id) {
      try {
        fetchTimeout('/api/device/leave', 1500, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: id }),
          credentials: 'same-origin'
        }).catch(function () {});
      } catch (e) { /* 忽略 */ }
    }
  }
  /* 页面关闭/刷新时尽量立即通知服务端移除旧设备；旧 Safari 无 sendBeacon 时退回同步请求 */
  function legacyLeaveNow() {
    if (!LEGACY) return;
    const id = state.deviceId;
    state.legacyGen++;
    if (state.legacyTimer) { clearTimeout(state.legacyTimer); state.legacyTimer = null; }
    state.legacyStarting = false;
    state.legacyPolling = false;
    state.deviceId = null;
    if (!id) return;
    try {
      const body = JSON.stringify({ id: id });
      if (navigator.sendBeacon) {
        let blob = null;
        try { blob = new Blob([body], { type: 'application/json' }); } catch (e) { /* 忽略 */ }
        if (navigator.sendBeacon('/api/device/leave', blob || body)) return;
      }
    } catch (e) { /* 继续尝试同步请求 */ }
    try {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/device/leave', false);
      xhr.setRequestHeader('Content-Type', 'application/json');
      xhr.send(JSON.stringify({ id: id }));
    } catch (e) { /* 忽略 */ }
  }
  function legacyUnsupported(key) {
    return LEGACY && (key === 'mic' || key === 'speaker' || key === 'cam' || key === 'wakelock');
  }
  function disableLegacyFeatures() {
    if (!LEGACY) return;
    state.features.mic = false;
    state.features.speaker = false;
    state.features.cam = false;
    state.features.wakelock = false;
    savePrefs();
  }
  /* 旧请求在重新配对后迟到的 401 不能清空新会话；用 authEpoch 丢弃 */
  function onAuthRequired(epoch) {
    if (epoch !== undefined && epoch !== state.authEpoch) return;
    if (state.authRequired && !state.full && !state.welcomed) {
      updateConn(); refreshPairBox(); maybeAutoPair();
      return;
    }
    state.authEpoch++;
    state.authRequired = true;
    state.hasSession = false;
    state.full = null;
    state.fullLoadedAt = 0;
    state.liveStatus = null;
    state.liveStatusAt = 0;
    state.wsStatus = null;
    state.wsStatusAt = 0;
    state.lastStatusTs = -1;
    state.statusAttempts = 0;
    state.statusOnline = true;
    state.online = true;
    state.welcomed = false;
    state.pairRequired = false;
    state.pairLock = false;
    state.kicked = false;
    state.deviceId = null;
    state.lastFetchMs = 0;
    stopMic();
    stopCam();
    closePc();
    closeWs();
    closeLegacy();
    hideMonitor();
    stopSensorPolling();
    syncCamPreview();
    releaseWakeLock();
    resetPcRetry();
    updateConn();
    refreshPairBox();
    maybeAutoPair();
  }
  function maybeAutoPair() {
    if (!state.cachedCode || state.pairingInFlight || state.autoPairAttempted) return;
    if (state.hasSession) return;
    const server = state.full && state.full.server;
    const legacyPair = LEGACY && IS_LOCAL && !!(server && server.pairing);
    if (!state.authRequired && !legacyPair) return;
    state.autoPairAttempted = true;
    submitPair(state.cachedCode, true);
  }
  async function submitPair(code, auto) {
    const value = String(code || '').replace(/\D/g, '').slice(0, 4);
    if (!value || state.pairingInFlight) return false;
    state.pairingInFlight = true;
    let res = null;
    try {
      res = await fetchTimeout('/api/pair', 5000, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: value }),
        credentials: 'same-origin'
      });
    } catch (e) {
      state.pairingInFlight = false;
      if (auto) state.autoPairAttempted = false;
      else toast('连接失败，请检查地址和端口');
      return false;
    }
    let data = null;
    try { data = await res.json(); } catch (e) { /* 忽略 */ }
    state.pairingInFlight = false;
    if (res.ok && data && data.ok) {
      state.authEpoch++;
      state.cachedCode = value;
      try { localStorage.setItem(LS.code, value); } catch (e) { /* 忽略 */ }
      state.authRequired = false;
      state.hasSession = true;
      state.pairRequired = false;
      state.pairLock = false;
      state.kicked = false;
      state.welcomed = false;
      state.autoPairAttempted = false;
      refreshPairBox();
      updateConn();
      if (!auto) toast('配对成功');
      pollState();
      const ws = state.ws;
      if (!LEGACY && ws && ws.readyState === WebSocket.OPEN) sendHello();
      else { closeWs(); closeLegacy(); ensureTransport(); }
      return true;
    }
    const status = res.status;
    if (auto) {
      if (status === 403 || status === 401) {
        state.cachedCode = '';
        try { localStorage.removeItem(LS.code); } catch (e) { /* 忽略 */ }
        toast('保存的配对码已失效，请重新输入');
      } else if (status === 429) {
        toast('尝试次数过多，请稍后再试');
      } else {
        state.autoPairAttempted = false;
      }
    } else if (status === 403) {
      toast('配对码错误');
      if (state.cachedCode === value) {
        state.cachedCode = '';
        try { localStorage.removeItem(LS.code); } catch (e) { /* 忽略 */ }
      }
    } else if (status === 429) {
      toast('尝试次数过多，请稍后再试');
    } else {
      toast('配对失败');
    }
    updateConn();
    refreshPairBox();
    return false;
  }
  function ensureTransport() {
    if (location.protocol === 'file:') return;
    if (state.authRequired) return;
    if (LEGACY) {
      const pairingOn = !!(state.full && state.full.server && state.full.server.pairing);
      if (pairingOn && !state.hasSession) return;
      startLegacy();
      return;
    }
    if (!IS_LOCAL && !state.hasSession) return;
    connectWs();
  }
  function scheduleLegacyPoll(ms) {
    if (state.legacyTimer) clearTimeout(state.legacyTimer);
    state.legacyTimer = setTimeout(pollLegacy, ms);
  }
  function scheduleLegacyRegister(ms) {
    if (state.legacyTimer) clearTimeout(state.legacyTimer);
    state.legacyTimer = setTimeout(registerLegacy, ms);
  }
  function startLegacy() {
    if (!LEGACY || state.authRequired) return;
    if (state.pairLock && state.pairRequired) return;
    if (state.legacyStarting || state.legacyPolling || state.legacyTimer) return;
    if (state.deviceId) scheduleLegacyPoll(0);
    else registerLegacy();
  }
  async function registerLegacy() {
    if (!LEGACY || state.authRequired || state.legacyStarting) return;
    if (state.pairLock && state.pairRequired) return;
    const pairingOn = !!(state.full && state.full.server && state.full.server.pairing);
    if (pairingOn && !state.hasSession) return;
    state.legacyStarting = true;
    const gen = state.legacyGen;
    const authEpoch = state.authEpoch;
    let res = null;
    try {
      res = await fetchTimeout('/api/device/register', 5000, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: deviceName(), os: detectOS(), facing: state.camFacing, clientId: ensureClientId() }),
        credentials: 'same-origin'
      });
    } catch (e) {
      if (gen !== state.legacyGen) return;
      state.legacyStarting = false;
      scheduleLegacyRegister(2000);
      return;
    }
    if (gen !== state.legacyGen) return;
    if (res.status === 401) { state.legacyStarting = false; onAuthRequired(authEpoch); return; }
    if (res.ok) {
      let data = null;
      try { data = await res.json(); } catch (e) { data = null; }
      if (gen !== state.legacyGen) return;
      if (!data || !data.ok || !data.id) {
        state.legacyStarting = false;
        scheduleLegacyRegister(2000);
        return;
      }
      state.deviceId = data.id;
      state.kicked = false;
      state.pairLock = false;
      state.pairRequired = false;
      scheduleLegacyPoll(800);
      const messages = data.messages || [];
      for (let i = 0; i < messages.length; i++) handleServerMessage(messages[i]);
      state.legacyStarting = false;
      return;
    }
    if (res.status === 409 || res.status === 403) {
      state.legacyStarting = false;
      state.pairRequired = true;
      state.pairLock = true;
      state.welcomed = false;
      updateConn();
      refreshPairBox();
      return;
    }
    state.legacyStarting = false;
    scheduleLegacyRegister(2000);
  }
  async function pollLegacy() {
    if (!LEGACY || state.authRequired || state.legacyPolling) return;
    state.legacyTimer = null;
    const id = state.deviceId;
    if (!id) return;
    state.legacyPolling = true;
    const gen = state.legacyGen;
    const authEpoch = state.authEpoch;
    let res = null;
    try {
      res = await fetchTimeout('/api/device/poll', 5000, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: id }),
        credentials: 'same-origin'
      });
    } catch (e) {
      if (gen !== state.legacyGen) return;
      state.legacyPolling = false;
      scheduleLegacyPoll(1500);
      return;
    }
    if (gen !== state.legacyGen) return;
    if (res.status === 401) { state.legacyPolling = false; onAuthRequired(authEpoch); return; }
    if (res.status === 404) {
      state.legacyPolling = false;
      state.deviceId = null;
      state.welcomed = false;
      updateConn();
      refreshPairBox();
      scheduleLegacyRegister(0);
      return;
    }
    if (res.status === 409) {
      state.legacyPolling = false;
      state.deviceId = null;
      state.welcomed = false;
      state.kicked = true;
      state.pairRequired = true;
      state.pairLock = true;
      updateConn();
      refreshPairBox();
      toast('已被新设备顶替（一对一模式）；需要重新接入请点「验证」');
      return;
    }
    if (res.ok) {
      let data = null;
      try { data = await res.json(); } catch (e) { data = null; }
      if (gen !== state.legacyGen) return;
      if (!data || !data.ok) {
        state.legacyPolling = false;
        scheduleLegacyPoll(1500);
        return;
      }
      const messages = data.messages || [];
      for (let i = 0; i < messages.length; i++) handleServerMessage(messages[i]);
      state.legacyPolling = false;
      if (gen === state.legacyGen) scheduleLegacyPoll(1000);
      return;
    }
    state.legacyPolling = false;
    scheduleLegacyPoll(1500);
  }
  function connectWs() {
    if (location.protocol === 'file:') return; /* file:// 预览：无服务端可连 */
    if (LEGACY) return;                              /* 旧浏览器改用 HTTP 轮询 */
    if (state.authRequired) return;
    if (!IS_LOCAL && !state.hasSession) return;
    /* 配对码被拒或被踢后必须由用户点击“验证”，暂停自动重连 */
    if (!isPC && state.pairLock) return;
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) return;
    let ws;
    try {
      ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    } catch (e) { warnOnce('ws-create', 'WebSocket 创建失败'); return; }
    state.ws = ws;
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => {
      state.wsWarned = false;
      sendHello();
    };
    ws.onmessage = onWsMessage;
    ws.onclose = () => {
      if (state.ws !== ws) return;
      state.ws = null;
      const wasWelcomed = state.welcomed;
      state.welcomed = false;
      /* 被踢/配对锁定时必须停止本地采集；普通断线保留采集，welcome 后重新协商 */
      if ((state.kicked && !isPC) || (!isPC && state.pairLock)) stopMediaSession();
      else closePc();
      if (state.kicked && !isPC) {
        /* 被顶替/被切单踢出：不自动重连（否则两台手机会互相顶替），显示配对框让用户手动点「验证」重新接入 */
        state.kicked = false;
        state.pairRequired = true;
        state.pairLock = true;
        updateConn(); refreshPairBox();
        return;
      }
      if (!isPC && state.pairLock) {
        /* 服务端已拒绝配对码并断开：保持等待验证，不自动拿输入框里的新码重连 */
        updateConn(); refreshPairBox();
        return;
      }
      state.pairRequired = false;
      updateConn(); refreshPairBox();
      if (!state.wsWarned) { state.wsWarned = true; warnOnce('ws-close', '连接断开，3 秒后自动重连'); }
      setTimeout(() => { if (!state.ws && !state.pairLock) connectWs(); }, 3000);
    };
    ws.onerror = () => { /* onclose 会随之触发，统一在那里处理 */ };
  }
  function onWsMessage(ev) {
    if (typeof ev.data !== 'string') {
      if (state.pcm) playPcmFrame(ev.data);
      return;
    }
    let msg;
    try { msg = JSON.parse(ev.data); } catch (e) { return; }
    handleServerMessage(msg);
  }
  function handleServerMessage(msg) {
    switch (msg.type) {
      case 'welcome': onWelcome(msg); break;
      case 'answer': onAnswer(msg); break;
      case 'ice': onIce(msg); break;
      case 'status': {
        const st = msg.status;
        if (!st) break;
        state.wsStatus = st;
        state.wsStatusAt = Date.now();
        state.statusOnline = true;
        /* 页面隐藏时不渲染；回到前台由 resumeBackgroundWork 立即拉一轮统一刷新 */
        if (!document.hidden) applyStatus(statusNow(), false);
        break;
      }
      case 'devices-changed':
        if (state.full) {
          state.full.devices = msg.devices || [];
          state.full.primaryDevice = msg.primaryDevice != null ? msg.primaryDevice : null;
          if (msg.mode) state.full.settings = Object.assign({}, state.full.settings, { deviceMode: msg.mode });
          renderFull();
        }
        pollState();
        break;
      case 'settings': {
        const s = msg.settings;
        if (s) {
          storeSettings(s);
          applySettings(s);
        }
        break;
      }
      case 'remote-toggle': onRemoteToggle(msg); break;
      case 'cam-active': onCamActive(msg); break;
      case 'cam-face': onCamFace(msg); break;
      case 'error':
        if (msg.kicked) { state.kicked = true; state.pairRequired = true; }
        warnOnce('srv-error', '服务端错误: ' + msg.message);
        toast(msg.message || '服务端错误');
        break;
    }
  }
  function onWelcome(msg) {
    if (msg && msg.ok && msg.settings) {
      storeSettings(msg.settings);
      applySettings(msg.settings);
    }
    if (msg && msg.ok && msg.monitorProfile !== undefined) {
      state.monitorProfile = msg.monitorProfile || null;
      if (msg.monitorProfile && msg.monitorProfile.settings) {
        state.welcomeSettings = Object.assign({}, state.welcomeSettings || {}, msg.monitorProfile.settings);
      }
      applyMonitorSettings((msg.monitorProfile && msg.monitorProfile.settings) || msg.settings || monitorSettingsNow());
    }
    if (msg && msg.ok && (msg.deviceProfileCount != null || msg.deviceProfilesMax != null)) {
      const prev = state.deviceProfiles || {};
      const count = msg.deviceProfileCount != null ? msg.deviceProfileCount : (prev.count != null ? prev.count : 0);
      const max = msg.deviceProfilesMax != null ? msg.deviceProfilesMax : (prev.max != null ? prev.max : 5);
      state.deviceProfiles = Object.assign({}, prev, {
        count: count,
        max: max,
        full: count >= max
      });
      renderDeviceProfiles();
    }
    if (msg && msg.ok && msg.role === 'pc') {
      /* PC 观察者：只收状态推送 */
      state.welcomed = true;
      state.pairRequired = false;
      state.authRequired = false;
      state.hasSession = true;
      refreshPairBox();
      updateConn();
      pollState();
      pollAudio();
      if (Date.now() - state.fullLoadedAt > 3000 || !hasAudioData()) loadFullState(false, true);
      if (needsStatus()) pollStatus();
      return;
    }
    if (msg && msg.ok) {
      state.deviceId = msg.deviceId || state.deviceId;
      state.welcomed = true;
      state.pairRequired = false;
      state.pairLock = false;
      state.kicked = false;
      state.authRequired = false;
      state.hasSession = true;
      refreshPairBox();
      try { if (state.cachedCode) localStorage.setItem(LS.code, state.cachedCode); } catch (e) { /* 忽略 */ }
      /* 恢复上次的开关状态并协商；媒体全关时只回传功能状态并清理残留采集/PC */
      resetPcRetry();
      if (hasActiveMedia()) scheduleSync();
      else stopMediaSession();
      if (state.features.monitor) showMonitor();
      if (state.features.wakelock) requestWakeLock();
      pollState();
      sendTelemetry();
      if (Date.now() - state.fullLoadedAt > 3000 || !hasAudioData()) loadFullState(false, true);
      pollStatus();
      if (state.advOpen) startSensorPolling();
      syncCamPreview();
    } else if (msg && msg.pairRequired) {
      state.pairRequired = true;
      state.pairLock = true;
      state.welcomed = false;
      /* 自动尝试失败后清除失效缓存；后续由用户点击“验证”/Enter 才提交输入框里的码 */
      state.cachedCode = '';
      try { localStorage.removeItem(LS.code); } catch (e) { /* 忽略 */ }
      stopMediaSession();
      refreshPairBox();
    }
    updateConn();
  }
  function onAnswer(msg) {
    if (!state.pc || !msg.sdp) return;
    /* 答案必须属于当前这次 PC：快速连续切换时，旧 answer 不能套到新 PC 上 */
    if (msg.seq != null && msg.seq !== state.offerSeq) return;
    const pc = state.pc;
    pc.setRemoteDescription(new RTCSessionDescription(msg.sdp))
      .then(() => { if (state.pc === pc) applyMicSenderSettings(); })
      .catch(() => warnOnce('answer', 'setRemoteDescription 失败'));
  }
  function onIce(msg) {
    if (state.pc && msg.candidate) {
      state.pc.addIceCandidate(msg.candidate).catch(() => { /* 重复/竞态候选忽略 */ });
    }
  }
  function onRemoteToggle(msg) {
    const key = msg.feature;
    if (!(key in state.features)) return;
    if (legacyUnsupported(key)) {
      state.features[key] = false;
      savePrefs();
      updateFeatureUI(key);
      sendFeatures();
      return;
    }
    state.features[key] = !!msg.enabled;
    savePrefs();
    updateFeatureUI(key);
    if (key === 'monitor') {
      msg.enabled ? showMonitor() : hideMonitor();
      if (msg.enabled && needsStatus()) pollStatus();
    }
    if (key === 'wakelock') { msg.enabled ? requestWakeLock() : releaseWakeLock(); }
    /* 音视频功能：应用本地状态并重新协商；其余只回传确认 */
    if (key === 'mic' || key === 'speaker' || key === 'cam') {
      resetPcRetry();
      if (hasActiveMedia()) scheduleSync();
      else stopMediaSession();
    } else sendFeatures();
  }
  function onCamActive(msg) {
    const c = state.full && state.full.camera;
    if (c) {
      c.active = !!msg.active;
      if (msg.width) c.width = msg.width;
      if (msg.height) c.height = msg.height;
      if (msg.fps != null) c.fps = msg.fps;
      renderCamera(c);
    }
  }
  function onCamFace(msg) {
    if (!msg || (msg.facing !== 'user' && msg.facing !== 'environment')) return;
    const changed = state.camFacing !== msg.facing;
    state.camFacing = msg.facing;
    savePrefs();
    updateCamFaceUI();
    if (isPC) return;
    /* 重复的 cam-face 不重开摄像头；设备不支持目标方向时 acquireCam 会回报实际方向 */
    if (!changed) return;
    toast('已切换为' + (state.camFacing === 'environment' ? '后摄' : '前摄'));
    if (state.features.cam) { resetPcRetry(); stopCam(); scheduleSync(); }
  }
  function closePc() {
    if (state.pc) {
      try {
        state.pc.onicecandidate = null;
        state.pc.ontrack = null;
        state.pc.onconnectionstatechange = null;
        state.pc.close();
      } catch (e) { /* 忽略 */ }
      state.pc = null;
    }
    state.micSender = null;
    stopPcmAudio();
    releaseRemoteAudio();
  }
  /* 是否还有音视频功能开启（监控/防睡眠不算媒体） */
  function hasActiveMedia() {
    return !!(state.features.mic || state.features.speaker || state.features.cam);
  }
  /* 媒体全部关闭：停止本地采集并释放 PC，通知服务端按功能开关释放媒体链；不重建连接。
     递增 syncVersion 使在途协商失效，避免旧 offer/answer 迟到后重新建连。 */
  function stopMediaSession() {
    resetPcRetry();
    state.syncVersion += 1;
    state.offerSeq = null;
    state.pendingSync = false;
    if (state.syncTimer) { clearTimeout(state.syncTimer); state.syncTimer = null; }
    stopMic();
    stopCam();
    closePc();
    sendFeatures();
  }

  /* ============ WebRTC（局域网直连，无需 STUN） ============ */
  function currentSettings() {
    return (state.full && state.full.settings) || state.welcomeSettings || {};
  }
  function storeSettings(s) {
    if (!s) return;
    state.welcomeSettings = Object.assign({}, state.welcomeSettings || {}, s);
    if (state.full && state.full.settings) {
      state.full.settings = Object.assign({}, state.full.settings, s);
    }
  }
  function settingInt(v, fallback, lo, hi) {
    if (v == null || v === '') return fallback;
    const n = Number(v);
    if (!Number.isFinite(n)) return fallback;
    return Math.max(lo, Math.min(hi, Math.round(n)));
  }
  function statusIntervalSeconds(s) {
    const src = (s && s.statusInterval != null) ? s : currentSettings();
    return settingInt(src.statusInterval, 1, 1, 60);
  }
  /* 轻量轮询与状态轮询都由服务端 status_interval（秒，1–60）驱动，电脑与手机端共用。
     页面隐藏时不建定时器（见 visibilitychange 的 pause/resume），回到前台立即补一轮。 */
  function needsStatus() {
    return isPC || state.welcomed;
  }
  function scheduleStatePolling(seconds) {
    const intervalSeconds = settingInt(seconds, statusIntervalSeconds(), 1, 60);
    if (state.pollTimer) clearInterval(state.pollTimer);
    if (state.statusTimer) clearInterval(state.statusTimer);
    state.pollTimer = null;
    state.statusTimer = null;
    state.pollIntervalMs = intervalSeconds * 1000;
    if (document.hidden) return;
    state.pollTimer = setInterval(pollState, state.pollIntervalMs);
    state.statusTimer = setInterval(pollStatus, state.pollIntervalMs);
  }
  function stopStatePolling() {
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
    if (state.statusTimer) { clearInterval(state.statusTimer); state.statusTimer = null; }
  }
  function scheduleTelemetry() {
    if (state.telemetryTimer) { clearInterval(state.telemetryTimer); state.telemetryTimer = null; }
    if (document.hidden) return;
    state.telemetryTimer = setInterval(sendTelemetry, 5000);
  }
  function stopTelemetry() {
    if (state.telemetryTimer) { clearInterval(state.telemetryTimer); state.telemetryTimer = null; }
  }
  /* 传感器源：仅高级设置展开且页面可见时每 5 秒刷新一次 */
  function startSensorPolling() {
    if (state.sensorTimer) return;
    if (!state.advOpen || document.hidden || state.authRequired) return;
    pollSensors(true);
    state.sensorTimer = setInterval(() => { pollSensors(false); }, 5000);
  }
  function stopSensorPolling() {
    if (state.sensorTimer) { clearInterval(state.sensorTimer); state.sensorTimer = null; }
  }
  function pauseBackgroundWork() {
    stopStatePolling();
    stopTelemetry();
    stopSensorPolling();
    stopCamPreview();
  }
  function resumeBackgroundWork() {
    scheduleStatePolling();
    scheduleTelemetry();
    if (state.advOpen && !state.authRequired) startSensorPolling();
    if (state.features.wakelock) requestWakeLock();
    pollState();
    if (needsStatus()) pollStatus();
    if (isPC) pollAudio();
    syncCamPreview();
  }
  function audioConfigFrom(s) {
    s = s || {};
    return {
      micKbps: settingInt(s.opusKbps, 192, 16, 510),
      micLatencyMs: settingInt(s.latencyMs, 60, 20, 300),
      speakerKbps: settingInt(s.speakerKbps, 256, 16, 510),
      speakerLatencyMs: settingInt(s.speakerLatencyMs, 80, 20, 300)
    };
  }
  function applyMicSenderSettings() {
    const sender = state.micSender;
    if (!sender) return;
    if (typeof sender.getParameters !== 'function' || typeof sender.setParameters !== 'function') {
      warnOnce('mic-bitrate', '当前浏览器不支持调节麦克风码率，将使用浏览器默认值');
      return;
    }
    const bitrate = audioConfigFrom(currentSettings()).micKbps * 1000;
    try {
      const p = sender.getParameters();
      if (!p.encodings || !p.encodings.length) p.encodings = [{}];
      p.encodings[0].maxBitrate = bitrate;
      const ret = sender.setParameters(p);
      if (ret && ret.catch) ret.catch(() => warnOnce('mic-bitrate-fail', '浏览器未接受麦克风码率设置'));
    } catch (e) {
      warnOnce('mic-bitrate-fail', '麦克风码率设置失败：' + (e && e.message ? e.message : e));
    }
  }
  function applyReceiverLatency(receiver, ms) {
    if (!receiver) return;
    const target = settingInt(ms, 80, 20, 300);
    /* playoutDelayHint（Chromium，秒）和 jitterBufferTarget（毫秒）能设就设；
       两者都不支持的浏览器仍可推进设置保存并调整服务端发送队列。 */
    if (receiver.playoutDelayHint !== undefined) {
      try { receiver.playoutDelayHint = target / 1000; } catch (e) { /* 忽略 */ }
    }
    if (receiver.jitterBufferTarget !== undefined) {
      try { receiver.jitterBufferTarget = target; } catch (e) { /* 忽略 */ }
    }
  }
  function settingsNow() {
    const s = currentSettings();
    return {
      camWidth: s && s.camWidth || 1280,
      camHeight: s && s.camHeight || 720,
      camFps: s && s.camFps || 30
    };
  }
  async function acquireMic() {
    if (state.micStream) return state.micStream;
    const st = currentSettings();
    const aec = !(st && st.micAec === false);
    /* AEC 开时用单声道采集：安卓 Chrome 在 echoCancellation=true 时会切到「语音通话」
       采集预设（AAUDIO_INPUT_PRESET_VOICE_COMMUNICATION），该通道按单声道工作；再叠加
       channelCount:2 + sampleRate 约束容易出兼容问题（实测一加平板 8 代出现电平拉满的
       滋滋杂音）。AEC 关时保持原来的 48k 双声道，麦克风最干净。 */
    const audio = aec
      ? { echoCancellation: true, noiseSuppression: false, autoGainControl: false, channelCount: 1 }
      : { echoCancellation: false, noiseSuppression: false, autoGainControl: false,
          channelCount: 2, sampleRate: 48000 };
    try {
      state.micStream = await navigator.mediaDevices.getUserMedia({ audio });
    } catch (e) {
      /* 约束不被支持时退回默认采集，避免功能直接不可用 */
      state.micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    }
    return state.micStream;
  }
  async function acquireCam() {
    if (state.camStream) return state.camStream;
    const s = settingsNow();
    const base = {
      width: { ideal: s.camWidth },
      height: { ideal: s.camHeight },
      frameRate: { ideal: s.camFps }
    };
    const want = state.camFacing;
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: Object.assign({ facingMode: { ideal: want } }, base)
      });
    } catch (e) {
      /* 个别设备不支持 facingMode 约束时回退到默认摄像头 */
      stream = await navigator.mediaDevices.getUserMedia({ video: base });
    }
    if (state.camFacing !== want) {
      /* 采集期间方向又被切换：这份旧流不能用，等下一次 scheduleSync 重新采集 */
      stream.getTracks().forEach((t) => t.stop());
      throw staleSyncError();
    }
    if (state.camStream) {
      stream.getTracks().forEach((t) => t.stop());
      return state.camStream;
    }
    state.camStream = stream;
    reportCamFacing(stream, want);
    return state.camStream;
  }
  function actualCamFacing(stream) {
    try {
      const t = stream && stream.getVideoTracks && stream.getVideoTracks()[0];
      const f = t && t.getSettings ? t.getSettings().facingMode : '';
      return (f === 'user' || f === 'environment') ? f : '';
    } catch (e) {
      return '';
    }
  }
  function reportCamFacing(stream, wanted) {
    if (isPC) return;
    const actual = actualCamFacing(stream);
    if (!actual || actual === wanted) return;
    /* 设备只有一个摄像头/驱动不理会 facingMode：把真实方向回报给电脑端，避免按钮显示与画面不一致 */
    state.camFacing = actual;
    savePrefs();
    updateCamFaceUI();
    if (state.ws && state.ws.readyState === WebSocket.OPEN) send({ type: 'cam-face', facing: actual });
    toast('该设备无法切换到' + (wanted === 'environment' ? '后摄' : '前摄')
          + '，实际使用' + (actual === 'environment' ? '后摄' : '前摄'));
  }
  function staleSyncError() {
    const e = new Error('sync-stale');
    e.stale = true;
    return e;
  }
  function stopMic() {
    if (state.micStream) { state.micStream.getTracks().forEach((t) => t.stop()); state.micStream = null; }
  }
  function stopCam() {
    if (state.camStream) { state.camStream.getTracks().forEach((t) => t.stop()); state.camStream = null; }
  }
  /* WebRTC 失败后的指数退避重试：避免 ICE 不可达时每 120ms 重建 PC 的死循环。
     连接成功或用户切换功能时清零；连续失败太多后停止自动重试。 */
  const PC_RETRY_MAX = 5;
  function clearPcRetry() {
    if (state.pcRetryTimer) { clearTimeout(state.pcRetryTimer); state.pcRetryTimer = null; }
  }
  function resetPcRetry() {
    clearPcRetry();
    state.pcRetryCount = 0;
  }
  function schedulePcRetry() {
    clearPcRetry();
    if (!hasActiveMedia() || !state.welcomed) return;
    if (state.pcRetryCount >= PC_RETRY_MAX) {
      warnOnce('pc-fail-limit', 'WebRTC 连续失败，已停止自动重试；请切换媒体开关后再试');
      return;
    }
    const delay = Math.min(500 * Math.pow(2, state.pcRetryCount), 8000);
    state.pcRetryCount += 1;
    state.pcRetryTimer = setTimeout(() => {
      state.pcRetryTimer = null;
      if (hasActiveMedia() && state.welcomed) scheduleSync();
    }, delay);
  }
  /* 功能变化 → 销毁旧连接重建，并发新 offer（节流合并连续点击） */
  function scheduleSync() {
    state.syncVersion += 1;
    if (state.syncTimer) clearTimeout(state.syncTimer);
    state.syncTimer = setTimeout(() => { state.syncTimer = null; syncMedia(); }, 120);
  }
  function syncMedia() {
    if (state.negotiating) { state.pendingSync = true; return; }
    state.negotiating = true;
    function finish(err) {
      if (err) warnOnce('sync', '同步失败: ' + (err && err.message ? err.message : err));
      state.negotiating = false;
      if (state.pendingSync) { state.pendingSync = false; scheduleSync(); }
    }
    /* 旧 Safari 没有 Promise.finally：用 then 的双回调收尾并避免未处理拒绝 */
    doSync().then(() => finish(), finish);
  }
  async function doSync() {
    if (!state.welcomed || !state.ws || state.ws.readyState !== WebSocket.OPEN) return;
    const f = state.features;
    /* 媒体全关：不创建新 PC/offer（服务端可能已关闭 PC）；清掉可能残留的定时器/在途协商 */
    if (!hasActiveMedia()) { stopMediaSession(); return; }
    /* 老旧浏览器没有 WebRTC（例如 iOS 10 的 Safari）：配对、状态和监控仍可用 */
    if (typeof RTCPeerConnection !== 'function') {
      if (f.mic || f.speaker || f.cam) {
        toast('当前系统不支持实时音视频（需 iOS 11+ 或现代浏览器），配对、状态和监控仍可使用');
        if (f.mic) { state.features.mic = false; updateFeatureUI('mic'); }
        if (f.speaker) { state.features.speaker = false; updateFeatureUI('speaker'); }
        if (f.cam) { state.features.cam = false; updateFeatureUI('cam'); }
        savePrefs();
      }
      sendFeatures();
      closePc();
      return;
    }
    /* 只有音频（无摄像头）：走 WebSocket PCM，不创建 WebRTC 连接，
       电脑端不必为音频加载 aiortc/av/numpy；摄像头或浏览器不支持时仍走下面的 WebRTC。 */
    if (!f.cam && (f.mic || f.speaker) && pcmSupported()) {
      const pcmVersion = state.syncVersion;
      state.offerSeq = null;
      closePc();
      try {
        await startPcmAudio(f, pcmVersion);
      } catch (err) {
        if (err && err.stale) {
          stopPcmAudio();
          if (!state.features.mic) stopMic();
          return;
        }
        if (pcmVersion !== state.syncVersion
            && (!hasActiveMedia()
                || (err && err.name !== 'NotAllowedError' && err.name !== 'NotFoundError'))) {
          stopPcmAudio();
          if (!state.features.mic) stopMic();
          return;
        }
        warnOnce('negotiate', '协商失败: ' + (err && err.message ? err.message : err));
        if (err && (err.name === 'NotAllowedError' || err.name === 'NotFoundError')) {
          if (state.features.mic && !state.micStream) { state.features.mic = false; updateFeatureUI('mic'); }
          if (state.features.cam && !state.camStream) { state.features.cam = false; updateFeatureUI('cam'); }
          savePrefs(); sendFeatures();
          toast(err.name === 'NotAllowedError' ? '音视频权限被拒绝，已关闭对应开关' : '未找到可用音视频设备');
        } else {
          toast('音视频协商失败：' + (err && err.message ? err.message : err));
        }
        stopPcmAudio();
        closePc();
      }
      return;
    }
    const version = state.syncVersion;
    state.offerSeq = null;            /* 新 PC 尚未发 offer：丢弃之前连接迟到的 answer */
    closePc();
    const pc = new RTCPeerConnection({ iceServers: [] });
    state.pc = pc;
    pc.onicecandidate = (e) => {
      if (e.candidate && state.ws && state.ws.readyState === WebSocket.OPEN) {
        send({ type: 'ice', candidate: e.candidate });
      }
    };
    pc.ontrack = (e) => {
      /* 电脑声音 → 手机：远端音轨挂到 <audio autoplay> */
      const stream = (e.streams && e.streams[0]) || new MediaStream([e.track]);
      const a = $('remote-audio');
      a.srcObject = stream;
      tryPlayRemote();
    };
    pc.onconnectionstatechange = () => {
      if (pc !== state.pc) return;
      if (pc.connectionState === 'connected') {
        resetPcRetry();
        return;
      }
      if (pc.connectionState !== 'failed') return;
      /* 只有仍有媒体功能开启时才重建；全部关闭时服务端关闭 PC 属预期，不重连 */
      if (hasActiveMedia()) {
        warnOnce('pc-fail', 'WebRTC 连接失败，尝试重建');
        schedulePcRetry();
      } else {
        stopMediaSession();
      }
    };
    try {
      /* 纯 HTTP 局域网 / 老旧浏览器没有 getUserMedia（需 HTTPS 或 localhost） */
      if ((f.mic || f.cam) && (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)) {
        toast('当前环境不支持音视频采集（需 HTTPS 或 localhost）');
        if (f.mic) { state.features.mic = false; updateFeatureUI('mic'); }
        if (f.cam) { state.features.cam = false; updateFeatureUI('cam'); }
        savePrefs();
        sendFeatures();
        closePc();
        return;
      }
      if (f.mic) {
        const s = await acquireMic();
        if (version !== state.syncVersion) throw staleSyncError();
        const tr = pc.addTransceiver(s.getAudioTracks()[0], { direction: 'sendonly' });
        state.micSender = tr.sender;
      } else stopMic();
      if (f.cam) {
        const s = await acquireCam();
        if (version !== state.syncVersion) throw staleSyncError();
        pc.addTransceiver(s.getVideoTracks()[0], { direction: 'sendonly' });
      } else stopCam();
      if (f.speaker) {
        const tr = pc.addTransceiver('audio', { direction: 'recvonly' });
        /* 播放缓冲提示（属性存在才设置，兼容旧浏览器） */
        if (tr && tr.receiver) applyReceiverLatency(tr.receiver, audioConfigFrom(currentSettings()).speakerLatencyMs);
      }
      if (version !== state.syncVersion) throw staleSyncError();
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      if (version !== state.syncVersion) throw staleSyncError();
      applyMicSenderSettings();
      state.offerSeq = version;
      send({ type: 'offer', seq: version, sdp: { type: offer.type, sdp: offer.sdp },
             features: Object.assign({}, f) });
    } catch (err) {
      if (err && err.stale) {
        closePc();
        /* 协商期间采集刚完成但开关已关闭：停掉对应采集，避免全关后仍有麦克风/摄像头在运行 */
        if (!state.features.mic) stopMic();
        if (!state.features.cam) stopCam();
        return;
      }
      /* 本次协商已被全关/新开关取代：全关时静默清理；PC 被关闭导致的非权限类错误交给后续协商，不提示失败 */
      if (version !== state.syncVersion
          && (!hasActiveMedia()
              || (err && err.name !== 'NotAllowedError' && err.name !== 'NotFoundError'))) {
        closePc();
        if (!state.features.mic) stopMic();
        if (!state.features.cam) stopCam();
        return;
      }
      warnOnce('negotiate', '协商失败: ' + err.message);
      if (err.name === 'NotAllowedError' || err.name === 'NotFoundError') {
        /* 权限被拒 / 无设备：回退对应开关，避免死循环 */
        if (state.features.mic && !state.micStream) { state.features.mic = false; updateFeatureUI('mic'); }
        if (state.features.cam && !state.camStream) { state.features.cam = false; updateFeatureUI('cam'); }
        savePrefs(); sendFeatures();
        toast(err.name === 'NotAllowedError' ? '音视频权限被拒绝，已关闭对应开关' : '未找到可用音视频设备');
      } else {
        toast('音视频协商失败：' + err.message);
      }
      closePc();
    }
  }

  /* ============ 功能开关 ============ */
  function setFeature(key, on) {
    if (legacyUnsupported(key)) {
      state.features[key] = false;
      updateFeatureUI(key);
      toast('当前浏览器不支持实时音视频或防睡眠，配对、状态和监控仍可使用');
      return;
    }
    if (state.features[key] === on) { updateFeatureUI(key); return; }
    state.features[key] = on;
    savePrefs();
    updateFeatureUI(key);
    if (key === 'wakelock') { on ? requestWakeLock() : releaseWakeLock(); }
    if (key === 'cam') updateCamLoading();
    if (key === 'monitor') {
      on ? showMonitor() : hideMonitor();
      if (on && needsStatus()) pollStatus();
    }
    echoWarnToast(key, on);
    if (key === 'mic' || key === 'speaker' || key === 'cam') {
      /* 媒体全关：立即释放 PC/采集并通知服务端，不重建连接；仍有媒体开启时按原逻辑重协商 */
      resetPcRetry();
      if (hasActiveMedia()) {
        if (state.welcomed) scheduleSync();
      } else {
        stopMediaSession();
      }
    } else if (state.welcomed) {
      sendFeatures();
    }
  }
  /* 回声提醒：手机麦克风与电脑声音同时开启、且环回采集的是同一块输出设备时提示 */
  function echoWarnToast(key, on, both) {
    if (!on || (key !== 'mic' && key !== 'speaker')) return;
    const a = state.full && state.full.audio;
    if (!a) return;
    if (a.echoRisk && (both || (state.features.mic && state.features.speaker))) {
      toast('回声提醒：Windows 默认输出是虚拟声卡，平板会听到自己的声音。把默认输出改成扬声器/耳机即可');
    } else if (key === 'speaker' && a.monitorEcho) {
      toast('回声提醒：本机试听开着，电脑声音→手机会把试听声音也传回手机；测完请关掉本机试听');
    }
  }
  function sendFeatures() {
    const features = Object.assign({}, state.features);
    if (LEGACY) {
      if (state.welcomed && state.deviceId) postJSON('/api/device/features', { id: state.deviceId, features: features });
      return;
    }
    send({ type: 'features', features: features });
  }
  function updateFeatureUI(key) {
    if (isPC) return; /* PC 卡片由 renderPcCards 按服务端设备状态驱动 */
    const on = !!state.features[key];
    const card = $('card-' + key);
    const disabled = legacyUnsupported(key);
    if (card) {
      card.classList.toggle('active', on);
      card.classList.toggle('disabled', disabled);
    }
    const box = $('feature-' + key);
    if (box) {
      box.disabled = disabled;
      if (box.checked !== on) box.checked = on;
    }
    const n = FEATURES.filter((x) => state.features[x.key]).length;
    setText('feature-sum', n + '/5 开启');
    if (key === 'wakelock') {
      $('card-wakelock').classList.toggle('ios-on', on);
      const sub = $('ios-switch');
      if (sub) sub.disabled = !on;
    }
  }
  function refreshFeatureUI() {
    FEATURES.forEach((f) => updateFeatureUI(f.key));
  }

  /* ============ 防睡眠（Wake Lock + iOS 兼容） ============ */
  async function requestWakeLock() {
    if (!state.features.wakelock) return;
    const epoch = ++state.wakeEpoch;
    if (!isPC && !LEGACY && state.iosCompat) setIosCompat(true);
    if (state.wakeLock) {
      try { state.wakeLock.release(); } catch (e) { /* 忽略 */ }
      state.wakeLock = null;
    }
    try {
      if ('wakeLock' in navigator) {
        const lock = await navigator.wakeLock.request('screen');
        if (epoch !== state.wakeEpoch || !state.features.wakelock) {
          try { lock.release(); } catch (e) { /* 忽略 */ }
          return;
        }
        state.wakeLock = lock;
        if (lock && typeof lock.addEventListener === 'function') {
          lock.addEventListener('release', () => {
            if (state.wakeLock === lock) state.wakeLock = null;
          });
        }
      } else {
        warnOnce('wakelock', '此浏览器不支持 Wake Lock');
      }
    } catch (e) { /* 权限/环境不允许时静默 */ }
  }
  function releaseWakeLock() {
    state.wakeEpoch++;
    if (state.wakeLock) {
      try { state.wakeLock.release(); } catch (e) { /* 忽略 */ }
      state.wakeLock = null;
    }
    setIosCompat(false);
  }
  document.addEventListener('visibilitychange', () => {
    /* 统一处理后台/前台：隐藏时暂停轮询、遥测、传感器刷新与相机预览（状态采集租约随之中止）；
       回到前台立即补一轮，并重新申请 Wake Lock（系统会在后台自动释放旧锁）。 */
    if (document.hidden || document.visibilityState === 'hidden') pauseBackgroundWork();
    else resumeBackgroundWork();
  });
  /* iOS 兼容模式：iOS Safari 对 Wake Lock 支持有限，
     兜底方案是让一个隐藏的 muted 视频循环播放 —— 系统认为有媒体在播放，
     就不会自动锁屏。这里用 4×4 canvas 的 captureStream 生成静默视频流，
     无需任何外部视频文件。 */
  function setIosCompat(on) {
    try {
      if (on) {
        if (!state.iosVid) {
          const cv = document.createElement('canvas');
          cv.width = 4; cv.height = 4;
          cv.getContext('2d').fillRect(0, 0, 4, 4);
          const stream = cv.captureStream(2);
          const v = document.createElement('video');
          v.muted = true; v.autoplay = true; v.loop = true; v.playsInline = true;
          v.style.cssText = 'position:fixed;width:4px;height:4px;opacity:.01;pointer-events:none;';
          v.srcObject = stream;
          v.play().catch(() => { /* 忽略 */ });
          state.iosVid = v;
          document.body.appendChild(v);
        } else {
          state.iosVid.play().catch(() => { /* 忽略 */ });
        }
      } else if (state.iosVid) {
        const v = state.iosVid;
        state.iosVid = null;
        try {
          v.pause();
          if (v.srcObject) {
            v.srcObject.getTracks().forEach((t) => { try { t.stop(); } catch (e) { /* 忽略 */ } });
            v.srcObject = null;
          }
          v.remove();
        } catch (e) { /* 忽略清理失败 */ }
      }
    } catch (e) { warnOnce('iosvid', 'iOS 兼容视频初始化失败'); }
  }

  /* 全屏辅助：全黑模式和监控面板共用。requestFullscreen 需要用户手势；
     不支持（如 iPhone Safari 的普通元素全屏）时静默退回视口覆盖层。 */
  function pageFullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
  }
  function requestPageFullscreen() {
    if (pageFullscreenElement()) return;
    const el = document.documentElement;
    const fn = el.requestFullscreen || el.webkitRequestFullscreen;
    if (!fn) return;
    try {
      const p = fn.call(el);
      if (p && p.catch) p.catch(() => { /* 忽略 */ });
    } catch (e) { /* 忽略 */ }
  }
  function exitPageFullscreen() {
    if (!pageFullscreenElement()) return;
    const fn = document.exitFullscreen || document.webkitExitFullscreen;
    if (!fn) return;
    try {
      const p = fn.call(document);
      if (p && p.catch) p.catch(() => { /* 忽略 */ });
    } catch (e) { /* 忽略 */ }
  }

  /* ============ 监控覆盖层（OLED 纯黑模式） ============ */
  function showMonitor() {
    $('monitor').hidden = false;
    updateMonitorClock();
    if (!monClockTimer) monClockTimer = setInterval(updateMonitorClock, 500); /* 桌面时钟每秒跳动 */
    /* 全屏需要用户手势，失败也无妨：覆盖层本身铺满视口 */
    requestPageFullscreen();
  }
  function hideMonitor() {
    $('monitor').hidden = true;
    if (monClockTimer) { clearInterval(monClockTimer); monClockTimer = null; }
    if (!state.blackout) exitPageFullscreen();
  }

  /* ============ 全黑模式（纯黑覆盖层，点按唤醒） ============ */
  function applyBlackout() {
    const layer = $('blackout');
    if (layer) layer.hidden = isPC || !state.blackout;
    const sw = $('blackout-switch');
    if (sw && sw.checked !== state.blackout) sw.checked = state.blackout;
  }
  function setBlackout(on) {
    const was = !!state.blackout;
    state.blackout = !!on;
    savePrefs();
    applyBlackout();
    if (isPC) return;
    if (state.blackout) requestPageFullscreen();
    else if (was && !state.features.monitor) exitPageFullscreen();
  }

  /* ============ 渲染：状态读数 ============ */
  function tempClass(t) {
    if (t == null) return '';
    if (t >= 75) return 'c-hot';
    if (t >= 60) return 'c-warn';
    return 'c-ok';
  }
  function fmtNet(v) {
    if (v == null) return '—';
    v = Number(v);
    if (v >= 100) return (v / 1024).toFixed(1) + ' GB/s';
    if (v >= 1) return v.toFixed(1) + ' MB/s';
    return Math.round(v * 1024) + ' KB/s';
  }
  function statusNow() {
    /* 状态来源：/api/status?live=1（专用状态轮询）与 WS 推送取较新者；都过期时回退首屏 full 快照。 */
    const freshMs = Math.max(4000, statusIntervalSeconds() * 1000 + 1500);
    const now = Date.now();
    const liveFresh = !!(state.liveStatus && now - state.liveStatusAt < freshMs);
    const wsFresh = !!(state.wsStatus && now - state.wsStatusAt < freshMs);
    if (liveFresh && wsFresh) {
      const lt = state.liveStatus.ts != null ? Number(state.liveStatus.ts) : -1;
      const wt = state.wsStatus.ts != null ? Number(state.wsStatus.ts) : -1;
      return wt > lt ? state.wsStatus : state.liveStatus;
    }
    if (liveFresh) return state.liveStatus;
    if (wsFresh) return state.wsStatus;
    if (state.full && state.full.status) return state.full.status;
    return state.liveStatus || state.wsStatus || null;
  }
  /* 状态卡语义：加载中 / 数据不可用 / 无传感器数据；同一快照不重复渲染 */
  function updateStatusState(st) {
    const panel = $('status-panel');
    const chip = $('status-state');
    let mode = '';
    if (!st) mode = state.statusAttempts > 0 ? 'unavailable' : 'loading';
    else if (state.statusOnline === false) mode = 'unavailable';
    else if (st.hardwareSensors === false) mode = 'nosensor';
    if (panel) {
      panel.classList.toggle('st-loading', mode === 'loading');
      panel.classList.toggle('st-unavailable', mode === 'unavailable');
      panel.classList.toggle('st-nosensor', mode === 'nosensor');
    }
    if (!chip) return;
    const label = mode === 'loading' ? '正在加载…'
      : mode === 'unavailable' ? '数据不可用'
      : mode === 'nosensor' ? '无传感器数据' : '';
    if (!label) { chip.hidden = true; chip.textContent = ''; return; }
    chip.hidden = false;
    if (chip.textContent !== label) chip.textContent = label;
    chip.className = 'chip mono ' + (mode === 'unavailable' ? 'state-bad' : 'state-warn');
  }
  function applyStatus(st, force) {
    if (!st) {
      renderStatus(null);
      renderMonitor(null);
      renderBatt(null, state.full);
      updateStatusState(null);
      return;
    }
    const ts = st.ts != null ? Number(st.ts) : null;
    if (!force && ts != null && state.lastStatusTs != null && ts <= state.lastStatusTs) {
      updateStatusState(st);
      return;
    }
    if (ts != null) state.lastStatusTs = ts;
    renderStatus(st);
    renderBatt(st, state.full);
    renderMonitor(st);
    updateStatusState(st);
  }
  let sensorHintSince = 0;
  function updateSensorHint(st) {
    const el = $('sensor-hint');
    const monHint = $('mon-sensor-hint');
    const noSensor = !!(st && st.hardwareSensors === false);
    if (monHint) monHint.classList.toggle('hidden', !noSensor);
    if (!el) return;
    /* 旧版服务端没有 hardwareSensors 字段时保持隐藏；虚拟机里 LHM 可能
       加载成功却没有任何温度/风扇/显存值，所以由服务端按实际读数判断。 */
    if (!noSensor) {
      sensorHintSince = 0;
      el.classList.add('hidden');
      return;
    }
    if (!sensorHintSince) sensorHintSince = Date.now();
    if (Date.now() - sensorHintSince >= 4000) el.classList.remove('hidden');
  }
  function renderStatus(st) {
    const cpu = st && st.cpu, gpu = st && st.gpu, ram = st && st.ram,
      net = st && st.net, fans = st && st.fans, bat = st && st.pcBattery;
    if (cpu) {
      setText('cpu-name', cpu.name || 'CPU');
      const t = cpu.temp != null ? Number(cpu.temp) : null;
      setText('cpu-temp', t != null ? t.toFixed(1) + '°C' : '--°C');
      setClass('cpu-temp', 'stat-value big ' + tempClass(t));
      setText('cpu-load', '负载 ' + (cpu.load != null ? Number(cpu.load).toFixed(1) : '--') + '%');
      const srcId = cpu.tempSourceId, srcName = cpu.tempSource;
      setText('cpu-temp-src', '温度来源: ' + (srcId && srcId !== 'auto' ? (srcName || srcId) : '自动'));
      setBar('cpu-load-bar', cpu.load != null ? clamp(cpu.load, 0, 100) : 0);
      const clocks = (cpu.clocks || []).filter((c) =>
        c && Number.isFinite(Number(c.mhz)) && Number(c.mhz) > 0);
      renderBySig('cpu-clocks', clocks
        .map((c) => '<span class="clock-chip mono">' + esc(c.name) + ' ' + Math.round(Number(c.mhz)) + 'MHz</span>').join('')
        || '<span class="dim">暂无频率数据</span>');
    }
    if (gpu) {
      setText('gpu-name', gpu.name || 'GPU');
      const t = gpu.temp != null ? Number(gpu.temp) : null;
      setText('gpu-temp', t != null ? t.toFixed(1) + '°C' : '--°C');
      setClass('gpu-temp', 'stat-value mono ' + tempClass(t));
      setText('gpu-load', gpu.load != null ? Number(gpu.load).toFixed(1) + '%' : '--%');
      setClass('gpu-load', 'stat-value mono ' + (gpu.load != null && gpu.load >= 85 ? 'c-warn' : ''));
      setText('gpu-mem', gpu.mem != null ? Number(gpu.mem).toFixed(1) + 'GB' : '--GB');
      setBar('gpu-load-bar', gpu.load != null ? clamp(gpu.load, 0, 100) : 0);
    }
    if (ram) {
      setText('ram-text', (ram.used != null ? Number(ram.used).toFixed(1) : '--') + '/' + (ram.total != null ? Number(ram.total).toFixed(1) : '--') + 'GB');
      setBar('ram-bar', ram.load != null ? clamp(ram.load, 0, 100) : 0);
    }
    if (fans !== undefined) {
      renderBySig('fan-list', (fans || [])
        .map((f) => '<div class="fan-row"><span>' + esc(f.name) + '</span>'
          + '<span class="mono">' + (f.rpm != null ? Math.round(f.rpm) + ' RPM' : '—') + '</span>'
          + '<div class="bar sm"><i style="width:' + clamp(f.rpm / 2500 * 100, 0, 100).toFixed(1) + '%"></i></div></div>').join('')
        || '<div class="dim">未检测到风扇</div>');
    }
    const bstat = $('pc-battery-stat');
    if (bat) {
      bstat.classList.remove('hidden');
      setText('pc-batt', Math.round(bat.level) + '%' + (bat.charging ? ' ⚡' : ''));
      setBar('pc-batt-bar', clamp(bat.level, 0, 100));
    } else {
      bstat.classList.add('hidden'); /* 台式机为 null → 隐藏 */
    }
    if (net) {
      setText('net-up', fmtNet(net.up));
      setText('net-down', fmtNet(net.down));
    }
    setText('status-ts', st && st.ts ? new Date(st.ts * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '—');
    updateSensorHint(st);
    updateStatusState(st);
  }
  /* 电量条：本机电池 + 已连设备电池 */
  function renderBatt(st, d) {
    const items = [];
    const bat = st && st.pcBattery;
    if (bat && bat.level != null) {
      items.push({ name: '电脑电池', type: '本机', level: Math.round(bat.level),
                   charging: !!bat.charging, wireless: false });
    }
    ((d && d.devices) || []).forEach((dev) => {
      if (dev.battery && dev.battery.level != null) {
        items.push({ name: dev.name || '手机', type: osLabel(dev.os),
                     level: Math.round(dev.battery.level), charging: !!dev.battery.charging,
                     wireless: true });
      } else if (dev.batteryNote) {
        items.push({ name: dev.name || '手机', type: osLabel(dev.os), level: null,
                     charging: false, wireless: true, note: dev.batteryNote });
      }
    });
    const readable = items.filter((it) => it.level != null).length;
    const unreadable = items.length - readable;
    setText('batt-sum', items.length
      ? (readable ? readable + ' 项' + (unreadable ? '，' + unreadable + ' 不可读' : '')
                  : unreadable + ' 项不可读')
      : '暂无数据');
    renderBySig('batt-strip', items.map((it) => {
      if (it.level == null) {
        return '<div class="batt-chip unavailable' + (it.wireless ? ' wireless' : '') + '">'
          + batterySvg(null, false)
          + '<div class="batt-mid"><div class="batt-name">' + esc(it.name) + '</div>'
          + '<div class="batt-type">' + esc(it.type) + (it.note ? ' · ' + esc(it.note) : '') + '</div></div>'
          + '<span class="batt-pct na">不可读</span>'
          + '</div>';
      }
      const cls = it.level <= 10 ? 'crit' : it.level <= 20 ? 'low' : '';
      return '<div class="batt-chip' + (it.wireless ? ' wireless' : '') + '">'
        + batterySvg(it.level, it.charging)
        + '<div class="batt-mid"><div class="batt-name">' + esc(it.name) + '</div>'
        + '<div class="batt-bar"><i class="' + cls + '" style="width:'
        + clamp(it.level, 0, 100).toFixed(1) + '%"></i></div>'
        + '<div class="batt-type">' + esc(it.type) + '</div></div>'
        + '<span class="batt-pct">' + it.level + '%' + (it.charging ? ' ⚡' : '') + '</span>'
        + '</div>';
    }).join('') || '<div class="empty">暂无电量数据（连接手机后自动显示）</div>');
  }

  function renderMonitor(st) {
    if (!state.features.monitor) return;
    const cpu = st && st.cpu, gpu = st && st.gpu, ram = st && st.ram, net = st && st.net, fans = st && st.fans;
    updateMonitorClock();
    const ct = cpu && cpu.temp != null ? Number(cpu.temp) : null;
    setText('mon-cpu', ct != null ? ct.toFixed(1) + '°C' : '--°C');
    setClass('mon-cpu', 'mon-v' + (ct == null ? '' : ct >= 75 ? ' mon-hot' : ct >= 60 ? ' mon-warm' : ''));
    setText('mon-cpu-load', '负载 ' + (cpu && cpu.load != null ? Number(cpu.load).toFixed(1) : '--') + '%');
    const gt = gpu && gpu.temp != null ? Number(gpu.temp) : null;
    setText('mon-gpu', gt != null ? gt.toFixed(1) + '°C' : '--°C');
    setClass('mon-gpu', 'mon-v' + (gt == null ? '' : gt >= 75 ? ' mon-hot' : gt >= 60 ? ' mon-warm' : ''));
    setText('mon-gpu-load', '负载 ' + (gpu && gpu.load != null ? Number(gpu.load).toFixed(1) : '--') + '%');
    setText('mon-ram', ram && ram.load != null ? Number(ram.load).toFixed(0) + '%' : '--%');
    setText('mon-ram-text', ram ? Number(ram.used).toFixed(1) + '/' + Number(ram.total).toFixed(1) + 'GB' : '--/--GB');
    setText('mon-net', net && net.down != null ? '↓ ' + fmtNet(net.down) : '—');
    setText('mon-net-d', '↑ ' + (net ? fmtNet(net.up) : '—'));
    /* 电量来源可配置：phone=监控手机自身，pc=电脑电池（台式机通常没有） */
    const batSource = monitorConfigFrom().batterySource;
    let bat = null, batNote = '';
    if (batSource === 'pc') {
      bat = st && st.pcBattery;
      if (bat && bat.level != null) batNote = '电脑';
      else if (st) batNote = '未检测到电池';
    } else {
      const full = state.full || {};
      const devs = Array.isArray(full.devices) ? full.devices : [];
      let me = state.deviceId ? devs.find((d) => d.id === state.deviceId) : null;
      if (!me && !state.deviceId) {
        me = (full.primaryDevice != null
          ? devs.find((d) => d.id === full.primaryDevice) : null)
          || devs.find((d) => d.battery && d.battery.level != null)
          || devs[0] || null;
      }
      bat = me && me.battery;
      if (bat && bat.level != null) batNote = '手机';
      else if (me && me.batteryNote) batNote = me.batteryNote;
      else if (me) batNote = '不可读';
    }
    if (bat && bat.level != null) {
      const lvl = Math.round(bat.level);
      setText('mon-batt', lvl + '%' + (bat.charging ? ' ⚡' : ''));
      setClass('mon-batt', 'mon-v' + (lvl <= 10 ? ' mon-hot' : lvl <= 20 ? ' mon-warm' : ''));
    } else {
      setText('mon-batt', '—');
      setClass('mon-batt', 'mon-v');
    }
    setText('mon-batt-note', batNote);
    const up = state.full && state.full.server ? state.full.server.uptime : null;
    setText('mon-uptime', formatUptime(up));
    renderBySig('mon-fans', (fans || [])
      .map((f) => '<span class="mon-fan">' + esc(f.name) + ' <b>' + (f.rpm != null ? Math.round(f.rpm) : '—') + '</b></span>').join('')
      || '<span class="mon-fan">风扇 —</span>');
    const clocks = (cpu && cpu.clocks || []).filter((c) =>
      c && Number.isFinite(Number(c.mhz)) && Number(c.mhz) > 0);
    renderBySig('mon-clocks', clocks
      .map((c) => '<span class="mon-clock">' + esc(c.name) + ' ' + Math.round(Number(c.mhz)) + '</span>').join('')
      || '<span class="mon-clock">—</span>');
    renderFps(st);
  }

  /* ============ 渲染：摄像头 ============ */
  function camSpinnerWanted() {
    if (isPC) {
      const t = pcTarget();
      return !!(t && t.features && t.features.cam);
    }
    return !!(state.welcomed && state.features.cam);
  }
  function updateCamLoading() {
    const ph = $('cam-ph');
    const sp = $('cam-spinner');
    const img = $('cam-preview');
    if (!ph || !sp || !img) return;
    const waiting = camSpinnerWanted() && img.hidden;
    ph.classList.toggle('loading', waiting);
    sp.classList.toggle('hidden', !waiting);
  }
  function renderCamera(cam) {
    if (cam && cam.active) {
      let info = (cam.width && cam.height)
        ? ('推流中 ' + cam.width + '×' + cam.height + ' @ ' + (cam.fps != null ? Number(cam.fps).toFixed(1) : '--') + ' fps')
        : '推流中（等待首帧…）';
      if (cam.deviceName) info += ' · 源: ' + cam.deviceName;
      if (cam.obs) info += ' · OBS 虚拟摄像头已启用';
      setText('cam-info', info);
    } else {
      setText('cam-info', '未推流');
    }
    updateCamLoading();
    updateCamFaceUI();
  }
  /* 前后摄切换：手机端改本机采集；PC 端远程切换被控手机 */
  function updateCamFaceUI() {
    let cur = state.camFacing;
    let disabled = false;
    if (isPC) {
      const t = pcTarget();
      cur = (t && t.camFacing === 'environment') ? 'environment' : 'user';
      disabled = !t;
    }
    document.querySelectorAll('#cam-face-row .seg-btn').forEach((b) => {
      b.classList.toggle('on', b.getAttribute('data-face') === cur);
      b.disabled = disabled;
    });
  }
  function setCamFacing(facing) {
    const f = facing === 'environment' ? 'environment' : 'user';
    if (isPC) {
      const t = pcTarget();
      if (!t) { toast('等待被控端接入后再切换摄像头'); return; }
      postJSON('/api/devices/' + encodeURIComponent(t.id) + '/cam-face', { facing: f }).then((ok) => {
        if (ok) {
          t.camFacing = f;
          updateCamFaceUI();
          toast('已切换为' + (f === 'environment' ? '后摄' : '前摄'));
        } else toast('摄像头切换失败');
      });
      return;
    }
    if (state.camFacing === f) return;
    state.camFacing = f;
    savePrefs();
    updateCamFaceUI();
    if (state.ws && state.ws.readyState === WebSocket.OPEN) send({ type: 'cam-face', facing: f });
    if (state.features.cam) { resetPcRetry(); stopCam(); scheduleSync(); }
    toast('已切换为' + (f === 'environment' ? '后摄' : '前摄'));
  }
  /* 摄像头预览：仅在 PC 观察者控制着已开摄像头的设备、且页面可见时运行；
     失败时指数退避（1.2s → 2.4s → 4.8s → 9.6s，上限 10s），关闭/隐藏即停止。 */
  function stopCamPreview() {
    if (state.camPreviewTimer) { clearTimeout(state.camPreviewTimer); state.camPreviewTimer = null; }
    state.camPreviewGen = (state.camPreviewGen || 0) + 1; /* 使在途请求的回调失效，避免重复调度链 */
    state.camFailCount = 0;
  }
  function camPreviewPlaceholder() {
    const img = $('cam-preview');
    if (img) {
      img.hidden = true;
      img.onload = null;
      img.onerror = null;
      img.removeAttribute('src');
    }
    const ph = $('cam-ph');
    if (ph) ph.classList.remove('hidden');
    setText('cam-time', '—');
    updateCamLoading();
  }
  function syncCamPreview() {
    if (!isPC || !$('cam-preview')) return;
    if (camSpinnerWanted() && !document.hidden) {
      if (!state.camPreviewTimer) camPreviewTick();
    } else {
      stopCamPreview();
      camPreviewPlaceholder();
    }
  }
  function camPreviewTick() {
    state.camPreviewTimer = null;
    if (!isPC || !$('cam-preview')) return;
    if (!camSpinnerWanted() || document.hidden) { camPreviewPlaceholder(); return; }
    const img = $('cam-preview');
    const gen = (state.camPreviewGen = (state.camPreviewGen || 0) + 1);
    let done = false;
    const finish = (ok) => {
      if (done) return;
      done = true;
      /* 已被 stop/sync 作废的在途请求不再调度下一轮，避免出现两条并行定时链 */
      if (gen !== state.camPreviewGen) return;
      if (!camSpinnerWanted() || document.hidden) { stopCamPreview(); camPreviewPlaceholder(); return; }
      if (ok) {
        state.camFailCount = 0;
        state.camPreviewTimer = setTimeout(camPreviewTick, 1200);
      } else {
        state.camFailCount = Math.min(state.camFailCount + 1, 4);
        state.camPreviewTimer = setTimeout(camPreviewTick, Math.min(10000, 1200 * Math.pow(2, state.camFailCount)));
      }
    };
    img.onload = () => {
      if (gen !== state.camPreviewGen) { done = true; return; }
      img.hidden = false;
      const ph = $('cam-ph');
      if (ph) ph.classList.add('hidden');
      setText('cam-time', new Date().toLocaleTimeString('zh-CN', { hour12: false }));
      updateCamLoading();
      finish(true);
    };
    img.onerror = () => {
      if (gen !== state.camPreviewGen) { done = true; return; }
      img.hidden = true;
      img.removeAttribute('src');
      const ph = $('cam-ph');
      if (ph) ph.classList.remove('hidden');
      setText('cam-time', '—');
      updateCamLoading();
      finish(false);
    };
    img.src = '/api/cam/snapshot.jpg?_=' + Date.now();
    /* 极端情况下图片既无 load 也无 error：12 秒兜底按失败处理，避免预览卡住 */
    setTimeout(() => { if (!done) finish(false); }, 12000);
  }

  /* ============ 渲染：设备面板（手机/电脑都显示） ============ */
  function devBattHtml(d) {
    const bat = d.battery;
    const battNote = d.batteryNote;
    if (bat && bat.level != null) {
      return batterySvg(bat.level, bat.charging) + '<span class="mono">' + Math.round(bat.level) + '%</span>';
    }
    if (battNote) return batterySvg(null, false) + '<span class="mono dim" title="' + esc(battNote) + '">电量不可读</span>';
    return '<span class="mono dim">电量未知</span>';
  }
  function deviceCard(d, isMaster) {
    const own = d.id === state.deviceId;
    const f = d.features || {};
    let toggles;
    if (isPC) {
      toggles = DEV_FEATURES.map((x) =>
        '<div class="dt"><span class="dt-k">' + x.label + '</span>'
        + '<span class="switch xs"><input type="checkbox" data-dev="' + esc(d.id) + '" data-feature="' + x.key + '"'
        + (f[x.key] ? ' checked' : '') + ' aria-label="' + esc(x.label) + '"><span class="track"><span class="knob"></span></span></span></div>').join('');
      if (!isMaster) toggles += '<button class="btn-ghost btn-master" type="button" data-primary="' + esc(d.id) + '">设为控制对象</button>';
    } else {
      toggles = DEV_FEATURES.map((x) =>
        '<span class="dt-chip' + (f[x.key] ? ' on' : '') + '">' + x.label + '</span>').join('');
    }
    return '<div class="dev-card' + (own ? ' own' : '') + (isMaster ? ' master' : '') + '" data-dev-id="' + esc(d.id) + '">'
      + '<div class="dev-head"><div class="dev-name">' + esc(d.name || '未知设备') + (own ? '<span class="tag">本机</span>' : '') + (isMaster ? '<span class="tag tag-master">' + (isPC ? '控制对象' : '电脑控制中') + '</span>' : '') + '</div>'
      + '<div class="dev-meta"><span class="dev-os mono">' + esc(osLabel(d.os)) + '</span> · <span class="dev-lat mono" data-lat="' + esc(d.id) + '">' + (d.latencyMs != null ? Math.round(d.latencyMs) + 'ms' : '—') + '</span></div></div>'
      + '<div class="dev-batt" data-batt="' + esc(d.id) + '">' + devBattHtml(d) + '</div>'
      + '<div class="dev-toggles">' + toggles + '</div></div>';
  }
  function renderDevices() {
    const d = state.full;
    if (!d) return;
    const devs = d.devices || [];
    const pid = d.primaryDevice != null ? d.primaryDevice : (devs[0] && devs[0].id) || null;
    const master = (devs.some((x) => x.id === pid) ? pid : (devs[0] && devs[0].id)) || null;
    setText('dev-count', devs.length + ' 台');
    setText('dev-mode-chip', '模式: ' + (d.settings && d.settings.deviceMode === 'single' ? '一对一' : '一对多'));
    const line = $('dev-primary-line');
    if (line) {
      if (!devs.length) line.textContent = '当前：暂无设备接入';
      else if (isPC) {
        const p = devs.find((x) => x.id === master) || devs[0];
        line.textContent = '当前控制对象：' + (p.name || '设备') + ' · 上方功能开关控制的就是这台';
      } else {
        const me = devs.find((x) => x.id === state.deviceId);
        if (!state.welcomed || !me) {
          const target = devs.find((x) => x.id === master) || devs[0];
          line.textContent = '本机：未接入' + (state.welcomed ? '' : '（输入配对码后接入）')
            + (devs.length && target ? ' · 电脑当前控制：' + (target.name || '设备') : '');
        } else {
          line.textContent = '本机：' + (me.name || '手机')
            + (me.id === master ? ' · 被控端（电脑当前控制本机）' : ' · 被控端（电脑当前控制另一台）');
        }
      }
    }
    /* 设备卡片按结构签名重建；电池/延迟等高频字段做字段级更新，不再每秒整块重建 innerHTML */
    const list = $('dev-list');
    if (!list) return;
    const structSig = JSON.stringify({
      master: master,
      own: String(state.deviceId == null ? '' : state.deviceId),
      list: devs.map((x) => [String(x.id), x.name || '', x.os || '', x.features || {}, x.batteryNote || ''])
    });
    if (list.dataset.structSig !== structSig) {
      list.dataset.structSig = structSig;
      const html = devs.map((x) => deviceCard(x, x.id === master)).join('')
        || '<div class="empty">' + (isPC ? '暂无设备连接（手机浏览器打开本页并输入配对码）' : '暂无设备接入（用手机浏览器打开本页）') + '</div>';
      if (list.dataset.sig !== html) { list.dataset.sig = html; list.innerHTML = html; }
    }
    if (!devs.length) return;
    const battEls = list.querySelectorAll('[data-batt]');
    for (let i = 0; i < battEls.length; i++) {
      const bid = battEls[i].getAttribute('data-batt');
      const dev = devs.filter((x) => String(x.id) === String(bid))[0];
      if (!dev) continue;
      const html = devBattHtml(dev);
      if (battEls[i].dataset.sig !== html) { battEls[i].dataset.sig = html; battEls[i].innerHTML = html; }
    }
    const latEls = list.querySelectorAll('[data-lat]');
    for (let j = 0; j < latEls.length; j++) {
      const lid = latEls[j].getAttribute('data-lat');
      const dev = devs.filter((x) => String(x.id) === String(lid))[0];
      const txt = dev && dev.latencyMs != null ? Math.round(dev.latencyMs) + 'ms' : '—';
      if (latEls[j].textContent !== txt) latEls[j].textContent = txt;
    }
  }
  function fillSelect(id, list, val, noneLabel) {
    const el = $(id);
    if (!el) return;
    const sig = JSON.stringify({ l: (list || []).map((o) => [o.id, o.name]), v: String(val == null ? '' : val) });
    if (el.dataset.sig === sig) return;
    if (document.activeElement === el) { el.dataset.pending = sig; return; } /* 打开着下拉不打断 */
    el.dataset.sig = sig;
    el.innerHTML = (noneLabel ? '<option value="">' + noneLabel + '</option>' : '')
      + (list || []).map((o) => '<option value="' + esc(o.id) + '"' + (String(o.id) === String(val) ? ' selected' : '') + '>' + esc(o.name || o.id) + '</option>').join('');
  }
  function renderAudioSelects(a) {
    fillSelect('mic-target', a.outputs || [], a.micTarget, '未指定');
    /* 环回：默认「自动跟随系统默认输出」，只列真正的环回设备 */
    const loops = (a.inputs || []).filter((x) => x.loopback);
    fillSelect('loopback',
      [{ id: 'auto', name: '自动（跟随系统默认输出）' }].concat(loops),
      a.loopback || 'auto', null);
    renderMonitorAudio(a);
  }
  /* 本机试听面板 + 两条电平条（PC 端） */
  function renderMonitorAudio(a) {
    if (!a) return;
    const sw = $('monitor-switch');
    if (sw && document.activeElement !== sw) sw.checked = !!a.monitorEnabled;
    const mSel = $('monitor-target');
    if (mSel) {
      const list = [{ id: 'auto', name: '自动（首选本机扬声器/耳机）' }].concat(a.outputs || []);
      const sig = JSON.stringify({ l: list.map((o) => [o.id, o.name]), v: String(a.monitorTarget || 'auto') });
      if (mSel.dataset.sig !== sig) {
        if (document.activeElement === mSel) {
          mSel.dataset.pending = sig;   /* 正在展开下拉，不打断 */
        } else {
          mSel.dataset.sig = sig;
          const want = String(a.monitorTarget || 'auto');
          mSel.innerHTML = list.map((o) => '<option value="' + esc(o.id) + '"' + (String(o.id) === want ? ' selected' : '') + '>' + esc(o.name || o.id) + '</option>').join('');
        }
      }
    }
    const mErr = $('monitor-error');
    if (mErr) {
      if (a.monitorError) {
        const msg = '本机试听无法播放：请连接或唤醒扬声器/耳机，或换一个试听输出设备';
        if (mErr.dataset.msg !== msg) {
          mErr.dataset.msg = msg;
          mErr.textContent = msg;
        }
        mErr.title = String(a.monitorError);
        mErr.hidden = false;
      } else {
        if (mErr.dataset.msg) {
          mErr.dataset.msg = '';
          mErr.textContent = '';
        }
        mErr.removeAttribute('title');
        mErr.hidden = true;
      }
    }
    const mWarn = $('monitor-warning');
    if (mWarn) {
      const w = a.monitorWarning ? String(a.monitorWarning) : '';
      if (w) {
        if (mWarn.dataset.msg !== w) {
          mWarn.dataset.msg = w;
          mWarn.textContent = w;
        }
        mWarn.hidden = false;
      } else {
        if (mWarn.dataset.msg) {
          mWarn.dataset.msg = '';
          mWarn.textContent = '';
        }
        mWarn.hidden = true;
      }
    }
    const setLvl = (id, vId, peak) => {
      const v = Math.max(0, Math.min(1, Number(peak) || 0));
      const bar = $(id);
      if (bar) bar.style.width = (v * 100).toFixed(1) + '%';
      const txt = $(vId);
      if (txt) txt.textContent = Math.round(v * 100) + '%';
    };
    setLvl('lvl-mic', 'lvl-mic-v', a.micLevel);
    setLvl('lvl-cap', 'lvl-cap-v', a.captureLevel);
  }
  function renderEchoWarn() {
    const el = $('echo-warn');
    if (!el) return;
    const a = state.full && state.full.audio;
    if (!a || (!a.echoRisk && !a.monitorEcho)) { el.hidden = true; return; }
    const parts = [];
    if (a.echoRisk) {
      const loop = a.echoLoopName || '默认输出设备';
      parts.push('<b>回声风险：</b>「电脑声音 → 手机」正在环回采集 <span class="mono">' + esc(loop)
        + '</span>，而手机麦克风也输出到同一块设备。同时打开「麦克风 → 电脑」和「电脑声音 → 手机」会把手机麦克风的声音传回手机（听到回声）。'
        + '把 Windows 默认输出改回扬声器/耳机（原道 NICEHCK / 显示器 HDMI 等），或只开其中一个开关即可。<b>静音</b>这块默认输出不影响环回采集，也能让电脑本机无声。');
    }
    if (a.monitorEcho) {
      const mon = a.monitorName || '当前试听输出设备';
      parts.push('<b>回声风险（本机试听）：</b>本机试听正在把手机麦克风播到 <span class="mono">' + esc(mon)
        + '</span>，而「电脑声音 → 手机」环回采集的正是这块设备——同时开着这两个功能，手机麦克风的声音会被采回去传回手机（听到回声）。'
        + '测完麦克风后请把「本机试听」关掉；也可以把试听输出设备换成另一块声卡。');
    }
    const html = parts.join('<br>');
    if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; }
    el.hidden = false;
  }
  function setSelectValue(id, val) {
    const el = $(id);
    if (!el || val == null) return;
    const s = String(val);
    if (document.activeElement === el) return;
    if (el.value === s) return;
    let hit = false;
    for (let i = 0; i < el.options.length; i++) if (el.options[i].value === s) { hit = true; break; }
    if (!hit) { /* 服务端值不在预设列表时动态追加，避免显示空白 */
      const o = document.createElement('option');
      o.value = s;
      o.textContent = s;
      el.appendChild(o);
    }
    el.value = s;
  }
  function applySettings(s) {
    if (!s) return;
    if ($('language-select') && !state.languageSaving) {
      const langPref = s.language || 'auto';
      if (window.DeepLinkI18n && typeof window.DeepLinkI18n.setPreference === 'function') {
        window.DeepLinkI18n.setPreference(langPref);
      } else if (document.activeElement !== $('language-select')) {
        $('language-select').value = langPref;
      }
    }
    setSelectValue('opus-kbps', s.opusKbps);
    setSelectValue('latency-ms', s.latencyMs);
    setSelectValue('speaker-kbps', s.speakerKbps);
    setSelectValue('speaker-latency-ms', s.speakerLatencyMs);
    if (s.camWidth && s.camHeight) setSelectValue('cam-res', s.camWidth + 'x' + s.camHeight);
    setSelectValue('cam-fps', s.camFps);
    setSelectValue('device-mode', s.deviceMode || 'multi');
    setSelectValue('mic-aec', s.micAec === false ? '0' : '1');
    applyMonitorColor(s.monitorColor || '#00e5ff');
    applyMonitorSettings(Object.assign({}, monitorSettingsNow(), s));
    /* 手机端：AEC 设置被改（自己或电脑端改的都算）且麦克风正开着 → 重新采集并重协商 */
    const nowAec = s.micAec !== false;
    if (lastMicAec !== null && lastMicAec !== nowAec) {
      lastMicAec = nowAec;
      if (state.features && state.features.mic && !isPC && state.welcomed) {
        stopMic();
        scheduleSync();
      }
    } else if (lastMicAec === null) {
      lastMicAec = nowAec;
    }
    const portEl = $('srv-port');
    if (portEl && document.activeElement !== portEl) {
      const p = (s.port != null) ? String(s.port) : '8555';
      if (portEl.value !== p) portEl.value = p;
    }
    renderPortHint();
    /* 音频参数变化：麦克风码率可在现有发送器上即时生效；扬声器码率/缓冲需要服务端重建
       编码器与发送队列，交给 scheduleSync 触发一次重协商。首次设置只记录基线，不重连。 */
    const cfg = audioConfigFrom(s);
    if (lastAudioCfg) {
      if (cfg.micKbps !== lastAudioCfg.micKbps && state.micSender) applyMicSenderSettings();
      if (!isPC && state.welcomed && state.features.speaker
          && (cfg.speakerKbps !== lastAudioCfg.speakerKbps
              || cfg.speakerLatencyMs !== lastAudioCfg.speakerLatencyMs)) {
        scheduleSync();
      }
    }
    lastAudioCfg = cfg;
    /* 修改更新频率后立即重排定时器；renderFull 每轮都会调用本函数，间隔没变时保持原定时器。 */
    const nextIntervalSeconds = statusIntervalSeconds(s);
    if (!document.hidden && state.pollTimer && state.pollIntervalMs !== nextIntervalSeconds * 1000) {
      scheduleStatePolling(nextIntervalSeconds);
      if (needsStatus()) pollStatus();
    }
  }
  /* 温度源 / 风扇源下拉（选项来自 /api/sensors，含实时读数提示） */
  function renderSourceSelects() {
    const s = state.full && state.full.settings;
    const sen = state.sensors;
    if (!sen || sen.available === false) return;
    const label = (x) => (x.kind === 'gpu' ? '[GPU] ' : x.kind === 'cpu' ? '[CPU] ' : x.kind === 'acpi' ? '[ACPI] ' : '')
      + x.name + (x.value != null ? '' : '（无读数）');
    fillSelect('temp-source',
      [{ id: 'auto', name: '自动（优先 CPU，读不到用 ACPI / GPU）' }]
        .concat((sen.tempSources || []).map((x) => ({ id: x.id, name: label(x) }))),
      (s && s.tempSource) || 'auto', null);
    fillSelect('fan-source',
      [{ id: 'auto', name: '自动（全部风扇）' }]
        .concat((sen.fanSources || []).map((x) => ({ id: x.id, name: x.name + (x.value != null ? '（' + Math.round(x.value) + ' RPM）' : '') }))),
      (s && s.fanSource) || 'auto', null);
  }
  /* 带超时的 fetch：现代浏览器用 AbortController，老 Safari 没有时退回 Promise.race */
  function fetchTimeout(url, ms, opts) {
    const config = Object.assign({ cache: 'no-store', credentials: 'same-origin' }, opts || {});
    let ctrl = null;
    if (typeof AbortController === 'function') {
      ctrl = new AbortController();
      config.signal = ctrl.signal;
    }
    let timer = null;
    const timeout = new Promise((resolve, reject) => {
      timer = setTimeout(() => {
        if (ctrl) { try { ctrl.abort(); } catch (e) { /* 忽略 */ } }
        reject(new Error('timeout'));
      }, ms);
    });
    return Promise.race([fetch(url, config), timeout]).then(
      (res) => { clearTimeout(timer); return res; },
      (err) => { clearTimeout(timer); throw err; }
    );
  }
  /* 传感器源只在高级设置展开且页面可见时按需刷新（/api/sensors?live=1，每 5 秒一次） */
  async function pollSensors(force) {
    if (!force && (document.hidden || !state.advOpen)) return;
    if (state.authRequired) return;
    const epoch = state.authEpoch;
    try {
      const res = await fetchTimeout('/api/sensors?live=1', 3000);
      if (res.status === 401) { onAuthRequired(epoch); return; }
      if (res.ok) {
        state.sensors = await res.json();
        renderSourceSelects();
      }
    } catch (e) { /* 服务端不支持时静默 */ }
  }

  /* ============ 按需加载 / 转圈加载动画 ============ */
  function updateLoadingUi() {
    const chip = $('loading-chip');
    if (chip) chip.classList.toggle('hidden', !state.loadingShown);
  }
  function loadingBegin() {
    state.loadingCount++;
    if (!state.loadingShown && !state.loadingTimer) {
      state.loadingTimer = setTimeout(function () {
        state.loadingTimer = null;
        if (state.loadingCount > 0) {
          state.loadingShown = true;
          updateLoadingUi();
        }
      }, 180);
    }
  }
  function loadingEnd() {
    state.loadingCount = Math.max(0, state.loadingCount - 1);
    if (state.loadingCount === 0) {
      if (state.loadingTimer) {
        clearTimeout(state.loadingTimer);
        state.loadingTimer = null;
      }
      state.loadingShown = false;
      updateLoadingUi();
    }
  }
  function hasAudioData() {
    return !!(state.full && state.full.audio);
  }
  /* full=1 只用于：首屏、重连后、高级设置展开且距上次超过 30s（audio 设备列表与完整配置）。
     常规轮询只用 /api/state?light=1；状态与传感器分别由 /api/status?live=1、/api/sensors?live=1 获取。 */
  function loadFullState(showSpinner, refresh) {
    if (state.fullLoading) return state.fullLoading;
    if (!refresh && hasAudioData()) {
      state.fullRetryAt = 0;
      return Promise.resolve(true);
    }
    const epoch = state.authEpoch;
    if (showSpinner) loadingBegin();
    const task = (async () => {
      const t0 = performance.now();
      try {
        const res = await fetchTimeout('/api/state?full=1', 15000);
        if (res.status === 401) { onAuthRequired(epoch); return false; }
        if (!res.ok) {
          if (epoch === state.authEpoch) {
            warnOnce('full-load', '完整状态加载失败，稍后重试');
            state.fullRetryAt = Date.now() + 5000;
            if (showSpinner) toast('完整状态加载失败，稍后重试');
          }
          return false;
        }
        const data = await res.json();
        if (epoch !== state.authEpoch) return false;
        state.full = data;
        state.fullLoadedAt = Date.now();
        state.lastFetchMs = Math.round(performance.now() - t0);
        state.online = true;
        state.authRequired = false;
        if (!IS_LOCAL) state.hasSession = true;
        state.fullRetryAt = 0;
        renderFull();
        ensureTransport();
        if (LEGACY && IS_LOCAL) maybeAutoPair();
        return true;
      } catch (e) {
        if (epoch === state.authEpoch) {
          warnOnce('full-load', '完整状态加载失败，稍后重试');
          state.fullRetryAt = Date.now() + 5000;
          if (showSpinner) toast('完整状态加载失败，稍后重试');
        }
        return false;
      }
    })();
    let wrapped = null;
    wrapped = task.then(function (ok) {
      if (showSpinner) loadingEnd();
      if (state.fullLoading === wrapped) state.fullLoading = null;
      return ok;
    }, function (err) {
      if (showSpinner) loadingEnd();
      if (state.fullLoading === wrapped) state.fullLoading = null;
      throw err;
    });
    state.fullLoading = wrapped;
    return wrapped;
  }
  /* 展开高级设置时：距上次 full 超过 30 秒才刷新一次（避免每次展开都拉 full） */
  function refreshFullForAdv() {
    const fresh = hasAudioData() && (Date.now() - state.fullLoadedAt < 30000);
    if (fresh || state.fullLoading) return;
    if (Date.now() < (state.fullRetryAt || 0)) return;
    loadFullState(true, true);
  }
  function renderPortHint() {
    const d = state.full;
    const hint = $('port-hint');
    if (!hint) return;
    const port = (d && d.settings && d.settings.port != null) ? Number(d.settings.port) : 8555;
    const hp = (d && d.server && d.server.httpsPort) ? Number(d.server.httpsPort) : (port + 1);
    const ips = (d && d.server && d.server.ips) || [];
    if (ips.length) {
      hint.innerHTML = '手机访问: <b>https://' + esc(ips[0]) + ':' + esc(String(hp)) + '/</b>'
        + '（需先接受证书；http 地址会自动跳转）';
    } else hint.textContent = '手机访问: 见主界面顶部地址';
  }
  /* 高级设置中的网络/配对/启动项 */
  function renderServerSettings(d) {
    if (!d) return;
    const s = d.settings || {};
    const srv = d.server || {};
    const ips = (srv.allIps || []).slice();
    let cur = String(s.publicIp || srv.publicIp || 'auto');
    if (cur !== 'auto' && ips.indexOf(cur) < 0) cur = 'auto';
    fillSelect('public-ip',
      [{ id: 'auto', name: '自动（仅默认路由地址）' }]
        .concat(ips.map((ip) => ({ id: ip, name: ip }))),
      cur, null);
    const cEl = $('pair-code-edit');
    if (cEl && document.activeElement !== cEl) {
      const pc = String(srv.pairCode != null ? srv.pairCode : (s.pairCode || ''));
      if (cEl.value !== pc) cEl.value = pc;
    }
    const setCheck = (id, val) => {
      const el = $(id);
      if (el && document.activeElement !== el) el.checked = !!val;
    };
    setCheck('randomize-start', s.randomizeOnStart);
    setCheck('autostart-switch', s.autostart);
    setCheck('tray-switch', s.minimizeToTray !== false);
    setCheck('disconnect-alert-switch', s.disconnectAlert !== false);
    const statusEl = $('status-interval');
    if (statusEl && document.activeElement !== statusEl) {
      const iv = settingInt(s.statusInterval, 1, 1, 60);
      if (statusEl.value !== String(iv)) statusEl.value = String(iv);
    }
  }

  /* ============ 渲染：全量快照 ============ */
  function renderFull() {
    const d = state.full;
    if (!d) { updateConn(); refreshPairBox(); return; }
    /* 页脚：版本 + 延迟（用 /api/state 请求耗时估算） */
    setText('ft-version', (d.server && d.server.name ? d.server.name : 'DeepLink') + ' v' + (d.server && d.server.version ? d.server.version : '—'));
    setText('ft-latency', '延迟 ' + (state.lastFetchMs ? state.lastFetchMs + ' ms' : '—'));
    updateRoleUI();
    if (isPC && d.server) {
      setText('pair-code-big', d.server.pairCode || '----');
      $('pair-panel').classList.toggle('pair-off', !d.server.pairing);
      const sw = $('pairing-switch');
      if (sw && document.activeElement !== sw) sw.checked = !!d.server.pairing;
      const hp = d.server.httpsPort || ((d.server.port || 8555) + 1);
      renderBySig('ip-list', (d.server.ips || [])
        .map((ip) => '<a class="ip-chip" href="https://' + ip + ':' + hp + '/" target="_blank" rel="noopener">https://' + ip + ':' + hp + '/</a>').join('')
        || '<span class="dim">未获取到局域网地址</span>');
    }
    renderDevices();
    if (isPC) {
      renderPcCards();
      const mix = $('mix-switch');
      if (mix && document.activeElement !== mix) mix.checked = !!(d.audio && d.audio.mixEnabled);
    } else {
      /* 手机端：说明上方开关控制的是本机 */
      const devs = d.devices || [];
      const pid = d.primaryDevice != null ? d.primaryDevice : (devs[0] && devs[0].id) || null;
      const me = devs.find((x) => x.id === state.deviceId);
      const label = $('pc-target-label');
      if (label) {
        label.textContent = !devs.length ? '未接入'
          : (!me ? '本机 · 被控端（等待接入）'
            : (me.id === pid ? '本机 · 被控端（电脑当前控制本机）' : '本机 · 被控端（电脑当前控制另一台）'));
      }
    }
    if (d.audio) renderAudioSelects(d.audio);
    renderEchoWarn();
    renderServerSettings(d);
    renderDeviceProfiles();
    if (isPC) refreshDeviceProfiles(false);
    if (!isPC && state.welcomeSettings) applySettings(Object.assign({}, d.settings, state.welcomeSettings));
    else applySettings(d.settings);
    renderSourceSelects();
    renderCamera(d.camera);
    /* 与 WS 推送 / 状态轮询共用去重（同一 ts 不重复整块渲染状态与监控） */
    applyStatus(statusNow(), false);
    refreshPairBox();
    updateConn();
    syncCamPreview();
  }
  function updateConn() {
    let cls, label;
    const devN = (state.full && Array.isArray(state.full.devices)) ? state.full.devices.length : 0;
    if (state.authRequired) { cls = 'conn-dot conn-pair'; label = '需要配对'; }
    else if (isPC) {
      /* 电脑主控端：左上角显示被控设备接入情况（而不是页面自身与服务器的链路） */
      if (!state.welcomed) { cls = 'conn-dot conn-off'; label = '未连接'; }
      else if (devN > 0) { cls = 'conn-dot conn-ok'; label = '已连接 · ' + devN + ' 台设备'; }
      else { cls = 'conn-dot conn-pair'; label = '等待设备接入'; }
    } else if (state.welcomed) { cls = 'conn-dot conn-ok'; label = '已连接'; }
    else if (state.pairLock) {
      cls = 'conn-dot conn-pair'; label = '等待验证';
    } else if (state.pairRequired
      || (state.full && state.full.server && state.full.server.pairing && !state.welcomed)) {
      cls = 'conn-dot conn-pair'; label = '配对中';
    } else { cls = 'conn-dot conn-off'; label = '未连接'; }
    setClass('conn-dot', cls);
    setText('conn-text', label);
  }
  function refreshPairBox() {
    const pairingOn = !!(state.full && state.full.server && state.full.server.pairing);
    const need = state.authRequired
      || (isPC ? false : (state.pairRequired
        || (pairingOn && !state.welcomed)
        || (LEGACY && pairingOn && !state.hasSession)));
    document.body.classList.toggle('auth-required', !!state.authRequired);
    const box = $('pair-box');
    if (!box) return;
    if (need) box.classList.remove('hidden');
    else box.classList.add('hidden');
  }

  /* ============ 轮询：轻量状态（/api/state?light=1） + 专用状态（/api/status?live=1） ============ */
  function mergeLightState(data) {
    /* light 快照里 status/audio 恒为 null；保留已加载的完整字段，只合并轻量部分 */
    const patch = Object.assign({}, data);
    if (!patch.audio) delete patch.audio;
    if (patch.status == null) delete patch.status;
    state.full = Object.assign({}, state.full || {}, patch);
  }
  async function pollState() {
    const t0 = performance.now();
    const epoch = state.authEpoch;
    let data = null;
    let unauthorized = false;
    try {
      const res = await fetchTimeout('/api/state?light=1', 3000);
      if (res.status === 401) unauthorized = true;
      else if (res.ok) data = await res.json();
    } catch (e) { /* 服务端未运行（含 file:// 预览）：静默降级 */ }
    if (epoch !== state.authEpoch) return;
    if (unauthorized) {
      onAuthRequired(epoch);
      return;
    }
    if (data) {
      mergeLightState(data);
      state.lastFetchMs = Math.round(performance.now() - t0);
      state.online = true;
      state.authRequired = false;
      if (!IS_LOCAL) state.hasSession = true;
      renderFull();
      if (isPC) pollAudio();
      ensureTransport();
      if (LEGACY && IS_LOCAL) maybeAutoPair();
    } else if (state.full) {
      state.lastFetchMs = 0; /* 保留旧数据，延迟显示 — */
      renderFull();
    } else {
      updateConn();
      refreshPairBox();
    }
  }
  /* 音频设备/电平独立轮询（PC 端）：轻量 /api/audio 只返回音频字段，避免为刷新电平每秒拉 full=1。
     设备列表由服务端 2 秒缓存，电平每次实时读取；页面隐藏时由 pauseBackgroundWork 的轮询暂停自然停发。 */
  async function pollAudio() {
    if (!isPC || document.hidden || state.audioInFlight || state.authRequired) return;
    const epoch = state.authEpoch;
    state.audioInFlight = true;
    try {
      const res = await fetchTimeout('/api/audio', 4000);
      if (res.status === 401) { onAuthRequired(epoch); return; }
      if (!res.ok) return;
      const data = await res.json();
      if (epoch !== state.authEpoch) return;
      if (!state.full) state.full = {};
      state.full.audio = data;
      renderAudioSelects(data);
      renderEchoWarn();
    } catch (e) { /* 单次音频轮询失败不打断主轮询 */ }
    finally { state.audioInFlight = false; }
  }
  /* 专用状态轮询：仅页面可见且需要展示状态时按更新频率请求；每次调用续期服务端状态采集租约。
     与 WS status 推送共用 applyStatus 去重（同一 ts 不重复渲染）。 */
  async function pollStatus() {
    if (state.statusInFlight || document.hidden || !needsStatus()) return;
    const epoch = state.authEpoch;
    state.statusInFlight = true;
    try {
      const res = await fetchTimeout('/api/status?live=1', 4000);
      if (res.status === 401) { onAuthRequired(epoch); return; }
      if (!res.ok) { markStatusFail(epoch); return; }
      const data = await res.json();
      if (epoch !== state.authEpoch) return;
      state.statusAttempts++;
      state.statusOnline = true;
      if (data && data.status) {
        state.liveStatus = data.status;
        state.liveStatusAt = Date.now();
      }
      if (data && data.sensors) {
        state.sensors = data.sensors;
        renderSourceSelects();
      }
      applyStatus(statusNow(), false);
      updateStatusState(statusNow());
    } catch (e) {
      markStatusFail(epoch);
    } finally {
      state.statusInFlight = false;
    }
  }
  function markStatusFail(epoch) {
    if (epoch !== undefined && epoch !== state.authEpoch) return;
    state.statusAttempts++;
    /* WS 推送仍在持续时，轮询偶发失败不判为“数据不可用” */
    const wsFresh = !!(state.wsStatus
      && Date.now() - state.wsStatusAt < Math.max(4000, statusIntervalSeconds() * 1000 + 1500));
    state.statusOnline = wsFresh;
    updateStatusState(statusNow());
  }
  async function postJSON(url, body) {
    const epoch = state.authEpoch;
    try {
      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        cache: 'no-store',
        credentials: 'same-origin'
      });
      if (res.status === 401) { onAuthRequired(epoch); throw new Error('HTTP 401'); }
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      return !!(data && data.ok);
    } catch (e) {
      warnOnce('post:' + url, 'POST 失败 ' + url);
      return false;
    }
  }
  /* 设置保存（读取服务端错误信息，并把返回值合并到当前状态） */
  async function postSettings(patch, okMsg) {
    const epoch = state.authEpoch;
    try {
      const res = await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
        cache: 'no-store',
        credentials: 'same-origin'
      });
      if (res.status === 401) { onAuthRequired(epoch); return false; }
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || !data.ok) {
        toast((data && data.error) ? data.error : '设置保存失败');
        return false;
      }
      const out = data.settings || {};
      if (state.full) {
        if (state.full.settings) Object.assign(state.full.settings, out);
        if (state.full.server) {
          if (out.port != null) state.full.server.port = out.port;
          if (out.httpsPort != null) state.full.server.httpsPort = out.httpsPort;
          if (out.publicIp != null) state.full.server.publicIp = out.publicIp;
          if (out.pairCode != null) state.full.server.pairCode = out.pairCode;
        }
      }
      if (okMsg) toast(okMsg);
      pollState();
      return true;
    } catch (e) {
      toast('设置保存失败');
      return false;
    }
  }

  /* ============ 遥测（每 5 秒） ============ */
  async function sendTelemetry() {
    if (!state.welcomed) return;
    let battery = null;
    let batteryNote = null;
    try {
      if (navigator.getBattery) {
        const b = await navigator.getBattery();
        const pct = Number(b.level) * 100;
        if (!Number.isFinite(pct)) throw new Error('电量值无效');
        battery = { level: Math.max(0, Math.min(100, Math.round(pct))), charging: !!b.charging };
      } else {
        batteryNote = isIPadOS() ? 'iPadOS 不向网页提供电量' : '当前浏览器不支持读取电量';
      }
    } catch (e) {
      /* 浏览器拒绝或读取失败：明确告诉电脑端为什么没有电量 */
      batteryNote = isIPadOS() ? 'iPadOS 不向网页提供电量' : '浏览器拒绝或无法读取电量';
    }
    const payload = { battery: battery, batteryNote: batteryNote, latencyMs: state.lastFetchMs || 0 };
    if (LEGACY) {
      if (state.deviceId) postJSON('/api/device/telemetry', Object.assign({ id: state.deviceId }, payload));
      return;
    }
    send(Object.assign({ type: 'telemetry' }, payload));
  }

  /* ============ 事件绑定 ============ */
  /* PC 端：五张大卡片 = 主控设备（手机）的远程开关，数据源是服务端设备真实状态 */
  function pcTarget() {
    if (!isPC) return null;
    const d = state.full || {};
    const devs = d.devices || [];
    if (!devs.length) return null;
    const pid = d.primaryDevice;
    return devs.find((x) => x.id === pid) || devs[0];
  }
  function renderPcCards() {
    if (!isPC) return;
    const t = pcTarget();
    const label = $('pc-target-label');
    if (label) label.textContent = t ? '控制设备: ' + (t.name || '手机') : '等待手机连接…';
    FEATURES.forEach((f) => {
      const on = t ? !!(t.features && t.features[f.key]) : false;
      $('card-' + f.key).classList.toggle('active', on);
      $('card-' + f.key).classList.toggle('disabled', !t);
      const box = $('feature-' + f.key);
      if (box && box.checked !== on) box.checked = on;
    });
    const sum = $('feature-sum');
    if (sum) {
      const n = t ? FEATURES.filter((f) => t.features && t.features[f.key]).length : 0;
      sum.textContent = t ? (n + '/' + FEATURES.length + ' 开启') : '0/5 开启';
    }
  }
  async function pcToggle(key, on) {
    const t = pcTarget();
    if (!t) { toast('还没有可控制的设备'); renderPcCards(); return; }
    const ok = await postJSON('/api/devices/' + encodeURIComponent(t.id) + '/toggle', { feature: key, enabled: on });
    if (ok) {
      if (!t.features) t.features = {};
      t.features[key] = on;
      echoWarnToast(key, on, !!(t.features.mic && t.features.speaker));
      renderPcCards();
      pollState(); /* 立即与服务端对账，手机回传的真实状态马上同步 */
    } else {
      toast('远程开关失败');
      renderPcCards();
    }
  }
  function buildCards() {
    $('feature-cards').innerHTML = FEATURES.map((f) =>
      '<div class="card" id="card-' + f.key + '">'
      + '<div class="card-top"><span class="ico">' + ICO[f.key] + '</span>'
      + '<span class="switch"><input type="checkbox" id="feature-' + f.key + '"><span class="track"><span class="knob"></span></span></span></div>'
      + '<div class="card-title">' + f.title + '</div>'
      + '<div class="card-desc">' + f.desc + '</div>'
      + (f.sub ? '<label class="sub-row' + (f.subAlways ? ' sub-always' : '') + '"><span>' + f.sub + '</span>'
        + '<span class="switch xs"><input type="checkbox" id="' + (f.subId || 'ios-switch') + '"><span class="track"><span class="knob"></span></span></span></label>' : '')
      + '</div>').join('');
    FEATURES.forEach((f) => {
      $('feature-' + f.key).addEventListener('change', (e) => {
        if (isPC) { pcToggle(f.key, e.target.checked); return; }
        setFeature(f.key, e.target.checked);
      });
    });
    $('ios-switch').addEventListener('change', (e) => {
      state.iosCompat = e.target.checked;
      savePrefs();
      setIosCompat(e.target.checked && state.features.wakelock && !isPC);
    });
    /* 整卡可点：点击卡片空白处/图标/标题/描述切换开关；开关与子开关自身由原生控件处理，避免双触发 */
    $('feature-cards').addEventListener('click', (e) => {
      const target = e.target;
      if (!target || !target.closest) return;
      if (target.closest('input, label, .switch, .sub-row, a, button')) return;
      const card = target.closest('.card');
      if (!card || !card.id || card.classList.contains('disabled')) return;
      const box = $('feature-' + card.id.replace(/^card-/, ''));
      if (!box || box.disabled) return;
      box.click();
    });
  }
  function selectAdvTab(name) {
    const tabs = document.querySelectorAll('#adv-tabs [data-adv-tab]');
    let found = false;
    for (let i = 0; i < tabs.length; i++) if (tabs[i].getAttribute('data-adv-tab') === name) found = true;
    if (!found) name = 'common';
    state.advTab = name;
    for (let i = 0; i < tabs.length; i++) {
      const on = tabs[i].getAttribute('data-adv-tab') === name;
      tabs[i].classList.toggle('on', on);
      tabs[i].setAttribute('aria-selected', String(on));
      tabs[i].setAttribute('tabindex', on ? '0' : '-1');
    }
    const panes = document.querySelectorAll('#adv-body [data-adv-pane]');
    for (let j = 0; j < panes.length; j++) {
      const on = panes[j].getAttribute('data-adv-pane') === name;
      panes[j].hidden = !on;
      panes[j].classList.toggle('on', on);
    }
    if (name === 'ui' && isPC) refreshDeviceProfiles(true);
  }
  function bindEvents() {
    $('device-name').addEventListener('change', () => { savePrefs(); sendHello(); });
    $('pair-send').addEventListener('click', () => {
      const v = ($('pair-code').value || '').trim();
      if (!v && !state.cachedCode) { toast('请输入 4 位配对码'); return; }
      state.autoPairAttempted = false;
      submitPair(v || state.cachedCode, false);
    });
    $('pair-code').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') $('pair-send').click();
    });
    $('pair-code').addEventListener('input', (e) => {
      const clean = e.target.value.replace(/\D/g, '').slice(0, 4);
      if (e.target.value !== clean) e.target.value = clean;
    });
    /* 高级设置折叠 + 分组标签页 */
    $('adv-btn').addEventListener('click', () => {
      const open = $('adv-panel').classList.toggle('open');
      state.advOpen = !!open;
      $('adv-btn').setAttribute('aria-expanded', String(open));
      if (open) {
        refreshFullForAdv();
        startSensorPolling();
        if (isPC) refreshDeviceProfiles(true);
      } else {
        stopSensorPolling();
      }
    });
    const advTabs = $('adv-tabs');
    if (advTabs) {
      advTabs.addEventListener('click', (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('[data-adv-tab]') : null;
        if (btn) selectAdvTab(btn.getAttribute('data-adv-tab'));
      });
      advTabs.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' && e.key !== 'Home' && e.key !== 'End') return;
        const tabs = [];
        for (let i = 0; i < advTabs.children.length; i++) {
          if (advTabs.children[i].getAttribute('data-adv-tab')) tabs.push(advTabs.children[i]);
        }
        if (!tabs.length) return;
        let idx = -1;
        for (let j = 0; j < tabs.length; j++) if (tabs[j].getAttribute('aria-selected') === 'true') idx = j;
        if (idx < 0) idx = 0;
        if (e.key === 'ArrowLeft') idx = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === 'ArrowRight') idx = (idx + 1) % tabs.length;
        else if (e.key === 'Home') idx = 0;
        else idx = tabs.length - 1;
        e.preventDefault();
        tabs[idx].focus();
        selectAdvTab(tabs[idx].getAttribute('data-adv-tab'));
      });
    }
    /* 音频设备选择 */
    $('mic-target').addEventListener('change', audioSelectHandler);
    $('loopback').addEventListener('change', audioSelectHandler);
    if ($('monitor-target')) $('monitor-target').addEventListener('change', audioSelectHandler);
    document.addEventListener('focusout', (e) => {
      if (e.target.id === 'mic-target' || e.target.id === 'loopback' || e.target.id === 'monitor-target') {
        const el = e.target;
        if (el.dataset.pending) { el.dataset.sig = ''; delete el.dataset.pending; }
        if (state.full && state.full.audio) renderAudioSelects(state.full.audio);
      }
    });
    /* 设置项（麦克风/扬声器音质与缓冲、摄像头分辨率/帧率）——只发驼峰键，值非法则跳过 */
    ['opus-kbps', 'latency-ms', 'speaker-kbps', 'speaker-latency-ms', 'cam-res', 'cam-fps'].forEach((id) => {
      $(id).addEventListener('change', () => {
        if (!state.full || !state.full.settings) return;
        const s = {};
        const ov = Number($('opus-kbps').value);
        if (Number.isFinite(ov)) s.opusKbps = ov;
        const lv = Number($('latency-ms').value);
        if (Number.isFinite(lv)) s.latencyMs = lv;
        const skv = Number($('speaker-kbps').value);
        if (Number.isFinite(skv)) s.speakerKbps = skv;
        const slv = Number($('speaker-latency-ms').value);
        if (Number.isFinite(slv)) s.speakerLatencyMs = slv;
        const wh = String($('cam-res').value).split('x').map(Number);
        if (wh.length === 2 && Number.isFinite(wh[0]) && Number.isFinite(wh[1])) { s.camWidth = wh[0]; s.camHeight = wh[1]; }
        const fv = Number($('cam-fps').value);
        if (Number.isFinite(fv)) s.camFps = fv;
        postJSON('/api/settings', s).then((ok) => {
          if (ok) {
            Object.assign(state.full.settings, s);
            applySettings(s);
          }
          else toast('设置保存失败');
        });
      });
    });
    /* 端口热切换（服务端多站点共存，旧端口重启前不关） */
    $('port-apply').addEventListener('click', async () => {
      if (!state.full) return;
      const v = Number($('srv-port').value);
      const why = portProblem(v);
      if (why) { toast(why); return; }
      if (v === state.full.settings.port) { toast('端口未变化'); return; }
      try {
        const res = await fetch('/api/settings', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ port: v }), cache: 'no-store'
        });
        const data = await res.json().catch(() => null);
        if (data && data.ok) {
          const s = data.settings || {};
          state.full.settings.port = v;
          if (state.full.server) {
            state.full.server.port = v;
            if (s.httpsPort) state.full.server.httpsPort = s.httpsPort;
          }
          renderPortHint();
          if (s.warning) toast(s.warning);
          else toast('端口已改为 ' + v + '，手机请用新地址访问');
        } else {
          toast((data && data.error) ? data.error : '端口修改失败');
        }
      } catch (e) {
        toast('端口修改失败');
      }
    });
    /* 对外显示 IP / 配对码 / 随机化 / 开机自启 / 托盘最小化 */
    if ($('public-ip')) {
      $('public-ip').addEventListener('change', () => {
        const v = $('public-ip').value || 'auto';
        postSettings({ publicIp: v }, v === 'auto' ? '已恢复自动选择地址' : '对外显示 IP 已保存');
      });
    }
    if ($('pair-code-edit')) {
      const applyPairCode = async () => {
        const el = $('pair-code-edit');
        const v = (el.value || '').replace(/\D/g, '').slice(0, 4);
        if (!/^\d{4}$/.test(v)) { toast('配对码必须是 4 位数字'); return; }
        const old = state.full && state.full.server ? String(state.full.server.pairCode || '') : '';
        if (v === old) { toast('配对码未变化'); return; }
        const ok = await postSettings({ pairCode: v }, '配对码已更新');
        if (!ok) el.value = old;
      };
      $('pair-code-apply').addEventListener('click', applyPairCode);
      $('pair-code-edit').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') applyPairCode();
      });
      $('pair-code-edit').addEventListener('input', (e) => {
        const clean = e.target.value.replace(/\D/g, '').slice(0, 4);
        if (e.target.value !== clean) e.target.value = clean;
      });
    }
    if ($('randomize-start')) {
      $('randomize-start').addEventListener('change', async (e) => {
        const on = e.target.checked;
        const ok = await postSettings({ randomizeOnStart: on },
          on ? '已开启：下次启动随机 IP、端口和配对码' : '已关闭启动时随机');
        if (!ok) e.target.checked = !on;
      });
    }
    if ($('randomize-now')) {
      $('randomize-now').addEventListener('click', async () => {
        const epoch = state.authEpoch;
        try {
          const res = await fetchTimeout('/api/randomize', 8000, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
          });
          if (res.status === 401) { onAuthRequired(epoch); return; }
          const data = await res.json().catch(() => null);
          if (!res.ok || !data || !data.ok) {
            toast((data && data.error) ? data.error : '随机化失败');
            return;
          }
          const out = data.settings || {};
          if (state.full) {
            if (state.full.settings) {
              Object.assign(state.full.settings, {
                publicIp: out.publicIp, pairCode: out.pairCode, port: out.port
              });
            }
            if (state.full.server) {
              Object.assign(state.full.server, {
                publicIp: out.publicIp, pairCode: out.pairCode,
                port: out.port, httpsPort: out.httpsPort
              });
            }
          }
          renderFull();
          if (out.warning) toast(out.warning);
          else toast('已随机：配对码 ' + (out.pairCode || '') + '，端口 ' + out.port);
          pollState();
        } catch (e) {
          toast('随机化失败，请检查服务是否正常运行');
        }
      });
    }
    if ($('autostart-switch')) {
      $('autostart-switch').addEventListener('change', async (e) => {
        const on = e.target.checked;
        const ok = await postSettings({ autostart: on },
          on ? '已开启开机自动启动' : '已关闭开机自动启动');
        if (!ok) e.target.checked = !on;
      });
    }
    if ($('tray-switch')) {
      $('tray-switch').addEventListener('change', async (e) => {
        const on = e.target.checked;
        const ok = await postSettings({ minimizeToTray: on },
          on ? '关闭主窗口时将最小化到托盘' : '关闭主窗口时将直接退出程序');
        if (!ok) e.target.checked = !on;
      });
    }
    if ($('disconnect-alert-switch')) {
      $('disconnect-alert-switch').addEventListener('change', async (e) => {
        const on = e.target.checked;
        const ok = await postSettings({ disconnectAlert: on },
          on ? '已开启连接异常提醒' : '已关闭连接异常提醒');
        if (!ok) e.target.checked = !on;
      });
    }
    if ($('language-select')) {
      $('language-select').addEventListener('change', async (e) => {
        const v = e.target.value;
        const prev = (state.full && state.full.settings && state.full.settings.language) || 'auto';
        state.languageSaving = true;
        if (window.DeepLinkI18n) window.DeepLinkI18n.setPreference(v);
        let ok = false;
        try {
          ok = await postSettings({ language: v }, '语言已切换');
        } finally {
          state.languageSaving = false;
        }
        if (!ok) {
          e.target.value = prev;
          if (window.DeepLinkI18n) window.DeepLinkI18n.setPreference(prev);
        }
      });
    }
    if ($('status-interval') && $('status-interval-apply')) {
      const applyStatusInterval = async () => {
        const el = $('status-interval');
        const v = Number(el.value);
        if (!Number.isFinite(v) || Math.round(v) !== v || v < 1 || v > 60) {
          toast('更新频率需为 1–60 之间的整数');
          el.value = String(statusIntervalSeconds());
          return;
        }
        const current = statusIntervalSeconds();
        if (v === current) { el.value = String(current); return; }
        const ok = await postSettings({ statusInterval: v }, '更新频率已更新');
        if (ok) {
          el.value = String(v);
          scheduleStatePolling(v);
          if (needsStatus()) pollStatus();
        } else {
          el.value = String(statusIntervalSeconds());
        }
      };
      $('status-interval-apply').addEventListener('click', applyStatusInterval);
      $('status-interval').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          applyStatusInterval();
        }
      });
    }
    /* 配对模式 / 温度源 / 风扇源 */
    $('device-mode').addEventListener('change', () => {
      const v = $('device-mode').value;
      postJSON('/api/settings', { deviceMode: v }).then((ok) => {
        if (ok) {
          if (state.full && state.full.settings) state.full.settings.deviceMode = v;
          toast(v === 'single' ? '已切换为一对一模式（其余设备已断开）' : '已切换为一对多模式');
          pollState();
        } else toast('模式切换失败');
      });
    });
    ['temp-source', 'fan-source'].forEach((id) => {
      $(id).addEventListener('change', () => {
        const key = id === 'temp-source' ? 'tempSource' : 'fanSource';
        const v = $(id).value || 'auto';
        postJSON('/api/settings', { [key]: v }).then((ok) => {
          if (ok) {
            if (state.full && state.full.settings) state.full.settings[key] = v;
            toast('已保存，读数即时生效');
          } else toast('保存失败');
        });
      });
    });
    $('temp-refresh').addEventListener('click', () => {
      toast('正在刷新传感器列表…');
      pollSensors(true);
    });
    /* 手机麦克风回声消除（AEC）开关 */
    if ($('mic-aec')) {
      $('mic-aec').addEventListener('change', () => {
        const v = $('mic-aec').value === '1';
        postJSON('/api/settings', { micAec: v }).then((ok) => {
          if (ok) {
            if (state.full && state.full.settings) state.full.settings.micAec = v;
            applySettings(state.full && state.full.settings);
            toast(v ? '已开启回声消除' : '已关闭回声消除');
          } else toast('保存失败');
        });
      });
    }
    /* PC：配对开关（假定服务端提供 POST /api/pairing；失败自动回退） */
    $('pairing-switch').addEventListener('change', async (e) => {
      const on = e.target.checked;
      const ok = await postJSON('/api/pairing', { enabled: on });
      if (!ok) {
        e.target.checked = !on;
        toast('切换配对模式失败（服务端可能不支持）');
      }
    });
    /* PC：混音开关 */
    $('mix-switch').addEventListener('change', async (e) => {
      const on = e.target.checked;
      const ok = await postJSON('/api/mix', { enabled: on });
      if (!ok) { e.target.checked = !on; toast('混音切换失败'); }
    });
    /* PC：本机试听开关（把手机麦克风在本机播放） */
    if ($('monitor-switch')) {
      $('monitor-switch').addEventListener('change', async (e) => {
        const on = e.target.checked;
        const ok = await postJSON('/api/monitor', { enabled: on });
        if (!ok) {
          e.target.checked = !on;
          toast('本机试听切换失败');
        } else {
          toast(on ? '本机试听已开启：对着手机说话，本机应能听到' : '本机试听已关闭');
          pollState();
        }
      });
    }
    /* PC：设备远程开关（事件委托，列表重绘后仍有效） */
    $('dev-list').addEventListener('change', (e) => {
      const el = e.target;
      if (!el.matches('input[type="checkbox"][data-dev]')) return;
      const dev = el.dataset.dev, feature = el.dataset.feature, enabled = el.checked;
      postJSON('/api/devices/' + encodeURIComponent(dev) + '/toggle', { feature: feature, enabled: enabled })
        .then((ok) => {
          if (!ok) { el.checked = !enabled; toast('远程开关失败'); return; }
          pollState();
        });
    });
    /* PC：设为控制对象（事件委托） */
    $('dev-list').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-primary]');
      if (!btn) return;
      const did = btn.getAttribute('data-primary');
      postJSON('/api/devices/' + encodeURIComponent(did) + '/primary', {}).then((ok) => {
        if (ok) { toast('已设为控制对象'); pollState(); }
        else toast('设为控制对象失败');
      });
    });
    /* 监控覆盖层：点按退出 */
    $('monitor').addEventListener('click', () => setFeature('monitor', false));
    /* 全黑模式：点按/回车/空格唤醒，Esc 也可退出；不触发下方监控层 */
    const blackoutLayer = $('blackout');
    if (blackoutLayer) {
      blackoutLayer.addEventListener('click', (e) => {
        if (isPC || !state.blackout) return;
        e.stopPropagation();
        setBlackout(false);
      });
      blackoutLayer.addEventListener('keydown', (e) => {
        if (isPC || !state.blackout) return;
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setBlackout(false); }
      });
      ['touchmove', 'wheel'].forEach((ev) => blackoutLayer.addEventListener(ev, (e) => {
        if (!isPC && state.blackout) e.preventDefault();
      }, false));
    }
    const blackoutSw = $('blackout-switch');
    if (blackoutSw) blackoutSw.addEventListener('change', (e) => {
      if (!isPC) setBlackout(e.target.checked);
    });
    document.addEventListener('keydown', (e) => {
      if (!isPC && state.blackout && e.key === 'Escape') setBlackout(false);
    });
    /* 手机摄像头前/后摄切换 */
    if ($('cam-face-row')) {
      $('cam-face-row').addEventListener('click', (e) => {
        const btn = e.target.closest('.seg-btn[data-face]');
        if (btn && !btn.disabled) setCamFacing(btn.getAttribute('data-face'));
      });
    }
    /* 本机角色切换（浏览器访问的电脑） */
    if ($('role-apply')) {
      $('role-apply').addEventListener('click', () => {
        applyRoleChoice($('role-sel').value === 'master' ? 'master' : 'slave');
      });
    }
    /* 监控面板（息屏显示）自定义颜色 */
    if ($('mon-color')) {
      $('mon-color').addEventListener('input', () => applyMonitorColor($('mon-color').value));
      $('mon-color').addEventListener('change', () => {
        const v = $('mon-color').value || '#00e5ff';
        applyMonitorColor(v);
        saveMonitorSettings({ monitorColor: v }).then((ok) => {
          if (ok) toast('息屏显示颜色已保存');
        });
      });
    }
    if ($('mon-color-reset')) {
      $('mon-color-reset').addEventListener('click', () => {
        applyMonitorColor('#00e5ff');
        saveMonitorSettings({ monitorColor: '#00e5ff' }).then((ok) => {
          if (ok) toast('已恢复默认颜色');
        });
      });
    }
    /* 监控面板自定义：字号、显示项/顺序、布局、位置、对齐（即时预览 + POST 保存，电脑/手机同步） */
    const monFsRange = $('mon-font-size'), monFsNum = $('mon-font-size-num');
    const onMonFsCommit = (raw) => {
      const v = settingInt(raw, 36, 12, 96);
      const cur = monitorConfigFrom().fontSize;
      if (v === cur) { syncMonitorControls(monitorConfigFrom()); return; }
      saveMonitorSettings({ monitorFontSize: v });
    };
    if (monFsRange) {
      monFsRange.addEventListener('input', () => {
        applyMonitorSettings(Object.assign({}, monitorSettingsNow(), { monitorFontSize: settingInt(monFsRange.value, 36, 12, 96) }));
      });
      monFsRange.addEventListener('change', () => onMonFsCommit(monFsRange.value));
    }
    if (monFsNum) monFsNum.addEventListener('change', () => onMonFsCommit(monFsNum.value));
    ['mon-layout', 'mon-position', 'mon-align', 'mon-batt-source'].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener('change', () => {
        const patch = {};
        if (id === 'mon-layout') patch.monitorLayout = el.value === 'list' ? 'list' : 'grid';
        else if (id === 'mon-position') patch.monitorPosition = (el.value === 'top' || el.value === 'bottom') ? el.value : 'center';
        else if (id === 'mon-align') patch.monitorAlign = (el.value === 'left' || el.value === 'right') ? el.value : 'center';
        else patch.monitorBatterySource = el.value === 'pc' ? 'pc' : 'phone';
        saveMonitorSettings(patch);
      });
    });
    const monFieldsEl = $('mon-fields');
    if (monFieldsEl) {
      monFieldsEl.addEventListener('change', (e) => {
        const t = e.target;
        if (!t || !t.getAttribute || t.getAttribute('data-mon-check') == null) return;
        saveMonitorSettings({ monitorFields: readMonitorFields().join(',') });
      });
      monFieldsEl.addEventListener('click', (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('[data-mon-move]') : null;
        if (!btn) return;
        const row = btn.closest('[data-mon-row]');
        if (!row) return;
        const dir = btn.getAttribute('data-mon-move') === 'up' ? -1 : 1;
        const sib = dir < 0 ? row.previousElementSibling : row.nextElementSibling;
        if (!sib || !sib.getAttribute || sib.getAttribute('data-mon-row') == null) return;
        if (dir < 0) monFieldsEl.insertBefore(row, sib);
        else monFieldsEl.insertBefore(sib, row);
        saveMonitorSettings({ monitorFields: readMonitorFields().join(',') });
        try { btn.focus(); } catch (err) { /* 忽略 */ }
      });
    }
    /* 游戏帧率酷词 */
    const fpsSave = () => saveMonitorSettings(readFpsPatchFromUi());
    if ($('fps-style')) $('fps-style').addEventListener('change', fpsSave);
    ['fps-custom-no-game-enabled', 'fps-custom-probing-enabled', 'fps-custom-blocked-enabled'].forEach((id) => {
      if ($(id)) $(id).addEventListener('change', fpsSave);
    });
    ['fps-custom-no-game', 'fps-custom-probing', 'fps-custom-blocked', 'fps-custom-active'].forEach((id) => {
      if ($(id)) $(id).addEventListener('change', fpsSave);
    });
    /* 每台设备的监控方案（仅电脑端列表） */
    const profileList = $('device-profile-list');
    if (profileList) {
      profileList.addEventListener('click', (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('[data-profile-del]') : null;
        if (btn) deleteDeviceProfile(btn.getAttribute('data-profile-del'));
      });
    }
  }
  function populateStaticSelects() {
    const bitrateHtml = (def) => [96, 128, 160, 192, 256, 320, 384, 510].map((v) =>
      '<option value="' + v + '">' + v + ' kbps'
      + (v === def ? '（默认）' : (v === 510 ? '（最高）' : '')) + '</option>').join('');
    $('opus-kbps').innerHTML = bitrateHtml(192);
    $('speaker-kbps').innerHTML = bitrateHtml(256);
    const lat = [[40, '40 ms（低延迟）'], [60, '60 ms（均衡）'], [80, '80 ms'],
      [120, '120 ms'], [200, '200 ms（高缓冲）']];
    const latencyHtml = (def) => lat.map((p) =>
      '<option value="' + p[0] + '">' + p[1] + (p[0] === def ? '（默认）' : '') + '</option>').join('');
    $('latency-ms').innerHTML = latencyHtml(60);
    $('speaker-latency-ms').innerHTML = latencyHtml(80);
    $('cam-res').innerHTML = [
      ['640×360', 640, 360], ['960×540', 960, 540], ['1280×720', 1280, 720], ['1920×1080', 1920, 1080]
    ].map((p) => '<option value="' + p[1] + 'x' + p[2] + '">' + p[0] + '</option>').join('');
    $('cam-fps').innerHTML = [15, 24, 30, 60].map((v) => '<option value="' + v + '">' + v + ' fps</option>').join('');
  }
  function audioSelectHandler() {
    const a = state.full && state.full.audio;
    if (!a) return;
    const body = {
      micTarget: $('mic-target').value || a.micTarget || '',
      loopback: $('loopback').value || a.loopback || 'auto'
    };
    if ($('monitor-target')) body.monitorTarget = $('monitor-target').value || 'auto';
    postJSON('/api/audio/select', body).then((ok) => {
      if (ok) {
        a.micTarget = body.micTarget;
        a.loopback = body.loopback;
        if (body.monitorTarget !== undefined) a.monitorTarget = body.monitorTarget;
        renderAudioSelects(a);
        pollState();
      } else toast('音频设备切换失败');
    });
  }

  /* ============ 启动 ============ */
  function startApp() {
    if (isPC) document.body.classList.add('pc');
    if (window.pywebview && window.pywebview.api) document.body.classList.add('app');
    window.addEventListener('pagehide', legacyLeaveNow);
    window.addEventListener('pageshow', function (ev) {
      if (ev && ev.persisted && LEGACY) ensureTransport();
    });
    window.addEventListener('resize', onWindowResize);
    if (!isPC && isMobileDevice() && $('role-field')) $('role-field').style.display = 'none';
    buildCards();
    populateStaticSelects();
    bindEvents();
    selectAdvTab('common');
    migrateLegacyPrefs();
    loadPrefs();
    disableLegacyFeatures();
    if (LEGACY && $('legacy-note')) $('legacy-note').hidden = false;
    refreshFeatureUI();
    updateRoleUI();
    applyBlackout();
    applyMonitorSettings();
    renderDeviceProfiles();
    if (state.features.wakelock) requestWakeLock();
    if (state.features.monitor) showMonitor();
    if (!LEGACY && IS_LOCAL) connectWs();
    loadingBegin();
    pollState().then(loadingEnd, loadingEnd);
    loadFullState(true, true);
    if (needsStatus()) pollStatus();
    scheduleStatePolling();
    scheduleTelemetry();
    if (state.advOpen) startSensorPolling();
    syncCamPreview();
    updateCamFaceUI();
    updateConn();
    refreshPairBox();
  }
  function init() {
    if (isMobileDevice()) {
      storeRole('slave');
      try {
        const p = new URLSearchParams(location.search);
        let changed = false;
        if (p.has('view')) { p.delete('view'); changed = true; }
        if (p.get('role') === 'master') { p.delete('role'); changed = true; }
        if (changed) {
          history.replaceState(null, '', location.pathname
            + (p.toString() ? '?' + p.toString() : '') + location.hash);
        }
      } catch (e) { /* 忽略 */ }
    }
    bindRoleModal();
    window.addEventListener('pywebviewready', () => document.body.classList.add('app'));
    const role = decideRole();
    activeRole = role;
    if (role === 'master' && !isPC) {
      /* 主控网页：切到 ?view=pc 控制界面（程序窗口 URL 本身已带 ?view=pc） */
      const p = new URLSearchParams(location.search);
      p.delete('role');
      p.set('view', 'pc');
      location.replace(location.pathname + '?' + p.toString());
      return;
    }
    if (role === 'ask') { showRoleModal(); return; }
    startApp();
  }
  init();

})();
