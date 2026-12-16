/* ================================================================
   DeepLink深度连接 · 悬浮窗逻辑（float.html）
   - 时钟 + 日期
   - 2 秒轮询轻量 /api/state（不用 WS），服务端未运行静默降级
   - pywebview 拖动/双击；普通浏览器调试时自动禁用拖动
   ================================================================ */
'use strict';

(() => {

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function setText(id, text) {
    const el = $(id);
    if (el && el.textContent !== text) el.textContent = text;
  }
  const _warnAt = {};
  function warnOnce(key, msg) {
    const now = Date.now();
    if (now - (_warnAt[key] || 0) < 10000) return;
    _warnAt[key] = now;
    console.warn('[DeepLink·Float]', msg);
  }

  /* ============ 时钟 ============ */
  const WEEK = ['日', '一', '二', '三', '四', '五', '六'];
  function pad(n) { return n < 10 ? '0' + n : '' + n; }
  function tick() {
    const d = new Date();
    setText('f-time', pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()));
    setText('f-date', d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日 周' + WEEK[d.getDay()]);
  }
  tick();
  setInterval(tick, 1000);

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

  /* ============ 轮询轻量 /api/state（2 秒，try/catch 优雅降级） ============ */
  let lastSig = '';
  async function poll() {
    let data = null;
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 2500);
      const res = await fetch('/api/state?light=1', { cache: 'no-store', signal: ctrl.signal });
      clearTimeout(timer);
      if (res.ok) data = await res.json();
    } catch (e) { /* file:// 预览或服务端未运行：保持占位 */ }
    if (data) render(data);
  }
  function render(data) {
    /* 数据未变化时不重绘，避免闪烁 */
    const sig = JSON.stringify({
      dev: (data.devices || []).map((d) => [d.name, d.battery]),
      cpu: data.status && data.status.cpu && data.status.cpu.temp
    });
    if (sig === lastSig) return;
    lastSig = sig;

    /* 主设备：取设备列表第一台 */
    const dev = (data.devices || [])[0] || null;
    const battEl = $('f-batt');
    if (dev) {
      setText('f-dev', dev.name || '设备');
      const b = dev.battery;
      if (b && typeof b.level === 'number') {
        battEl.innerHTML = batterySvg(b.level, b.charging) + '<span class="mono">' + Math.round(b.level) + '%</span>';
        battEl.classList.remove('hidden');
      } else {
        battEl.classList.add('hidden');
      }
    } else {
      setText('f-dev', '等待设备…');
      battEl.classList.add('hidden');
    }

    /* 右下角 CPU 温度 */
    const cpu = data.status && data.status.cpu;
    const t = cpu && cpu.temp != null ? Number(cpu.temp) : null;
    const cpuEl = $('f-cpu');
    setText('f-cpu', 'CPU ' + (t != null ? t.toFixed(1) + '°C' : '--°C'));
    cpuEl.className = 'cpu mono' + (t == null ? '' : t >= 75 ? ' hot' : t >= 60 ? ' warm' : '');
  }
  poll();
  setInterval(poll, 2000);

  /* ============ 拖动 / 双击（仅 pywebview 环境） ============ */
  function hasApi() {
    return !!(window.pywebview && window.pywebview.api
      && typeof window.pywebview.api.get_pos === 'function'
      && typeof window.pywebview.api.move === 'function');
  }
  function readPos(p) {
    if (Array.isArray(p)) return [Number(p[0]) || 0, Number(p[1]) || 0];
    if (p && typeof p === 'object') return [Number(p.x != null ? p.x : p.left) || 0, Number(p.y != null ? p.y : p.top) || 0];
    return null;
  }
  const drag = { active: false, offX: 0, offY: 0, last: 0 };

  document.addEventListener('pointerdown', async (e) => {
    if (!hasApi() || e.button !== 0) return;
    try {
      /* 先拿窗口左上角屏幕坐标，再记鼠标屏幕坐标与窗口左上角的偏移 */
      const pos = await window.pywebview.api.get_pos();
      const xy = readPos(pos);
      if (!xy) return;
      drag.active = true;
      drag.offX = e.screenX - xy[0];
      drag.offY = e.screenY - xy[1];
      drag.last = 0;
      document.getElementById('wrap').classList.add('dragging');
      const target = e.target;
      if (target.setPointerCapture) { try { target.setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ } }
    } catch (err) {
      drag.active = false; /* 无 pywebview 或调用失败：拖动自动禁用 */
    }
  });
  document.addEventListener('pointermove', (e) => {
    if (!drag.active) return;
    const now = Date.now();
    if (now - drag.last < 30) return; /* 约 30ms 节流 */
    drag.last = now;
    try {
      window.pywebview.api.move(
        Math.round(e.screenX - drag.offX),
        Math.round(e.screenY - drag.offY)
      );
    } catch (err) { drag.active = false; }
  });
  document.addEventListener('pointerup', () => {
    drag.active = false;
    document.getElementById('wrap').classList.remove('dragging');
  });
  document.addEventListener('pointercancel', () => {
    drag.active = false;
    document.getElementById('wrap').classList.remove('dragging');
  });
  document.addEventListener('dblclick', () => {
    if (hasApi() && typeof window.pywebview.api.show_main === 'function') {
      try { window.pywebview.api.show_main(); } catch (e) { /* 忽略 */ }
    }
  });

})();
