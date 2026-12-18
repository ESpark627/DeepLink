/* DeepLink legacy page — standalone ES5 client for old browsers (iOS 6.1.3 Safari / iPhone 4S).
 *
 * Route: normal same-origin device WebSocket  (ws(s)://<host>/ws) first; if the
 *   socket fails before welcome (old Safari rejects self-signed WSS), fall back
 *   automatically to pure-HTTPS /api/device/register + /api/device/poll (status,
 *   monitor and speaker all work over plain XHR/HTTP).
 *   1. POST /api/pair {code}            -> session cookie
 *   2. WS hello {type:'hello', role:'device', name, os, clientId, code}
 *   3. features {speaker, monitor, mic:false, cam:false, wakelock}
 *   4. speaker: Web Audio ScriptProcessor plays int16le stereo 48 kHz PCM. On a
 *      WebSocket it receives binary frames after audio-mode; on the HTTPS-poll
 *      fallback it pulls /api/audio/pcm with XHR. This avoids <audio>, whose
 *      media engine on old iOS rejects the self-signed certificate.
 *   5. iOS 6 Web Audio starts muted; BufferSource is started inside a user
 *      touch/click (the speaker button does this before play starts).
 *   6. /api/status?live=1 every 2 s + WS {type:'status'}; /api/state?light=1 every 5 s; devices-changed push.
 *   7. monitor profile: welcome.monitorProfile + POST /api/device-profile (fallback /api/device/profile).
 *
 * ES5 only: no arrow functions, let/const, template literals, classes, Promise/async/await,
 * Object.assign, Array.from, .includes, .closest, classList, dataset, fetch, for...of, spread.
 * Regex literals are avoided on purpose (new RegExp) so the static ES5 checker stays simple.
 */
(function () {
  'use strict';

  /* ------------------------------------------------------------------ *
   *  constants
   * ------------------------------------------------------------------ */

var VERSION = '1.47';
  var LS = {
    name: 'deeplink.name',
    code: 'deeplink.code',
    clientId: 'deeplink.clientId',
    lang: 'deeplink.lang',
    vol: 'deeplink.legacyVol',
    pending: 'deeplink.legacySettings'
  };
  var FIELD_LIST = ['cpu', 'gpu', 'ram', 'net', 'fans', 'clocks', 'fps', 'battery', 'uptime'];
  var MON_FIELD_DEFAULT = 'cpu,gpu,ram,net,fans,clocks,fps';
  var FPS_STYLE_LIST = ['auto', 'cruise', 'space', 'short', 'standby', 'custom'];
  var PROFILE_KEYS = [
    'monitorColor', 'monitorFontSize', 'monitorFields', 'monitorLayout', 'monitorPosition',
    'monitorAlign', 'monitorBatterySource',
    'fpsStyle', 'fpsCustomEnabled', 'fpsCustomNoGameEnabled', 'fpsCustomProbingEnabled',
    'fpsCustomBlockedEnabled', 'fpsCustomNoGame', 'fpsCustomProbing', 'fpsCustomBlocked',
    'fpsCustomActive'
  ];
  var VIEW_NAMES = ['boot', 'pair', 'offline', 'main'];
  var DEFAULT_COLOR = '#00e5ff';
  var DEFAULT_FONT = 36;

  /* FPS fixed words: auto and standby are always English (same as the modern
   * page): STANDBY / PROBING / SHIELDED. cruise/space/short are localized from
   * window.DeepLinkLegacyI18N.fps (9 languages, copied from i18n-data.js) by
   * fixedWordsFor() below. custom style falls back to the auto English words,
   * matching renderFps() in app.js. */
  var FPS_FIXED = {
    auto: { no_game: 'STANDBY', probing: 'PROBING', blocked: 'SHIELDED' },
    standby: { no_game: 'STANDBY', probing: 'PROBING', blocked: 'SHIELDED' }
  };

  /* 9 languages, same order as the modern page. _locales.json / i18n-data.js
   * use the same codes. Old stored values 'zh'/'en' are normalized below. */
  var LANG_LIST = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'es', 'fr', 'de', 'ru'];
  var LANG_META = {
    'zh-CN': { label: '中文', html: 'zh-CN' },
    'zh-TW': { label: '繁中', html: 'zh-TW' },
    'en': { label: 'EN', html: 'en' },
    'ja': { label: '日本語', html: 'ja' },
    'ko': { label: '한국어', html: 'ko' },
    'es': { label: 'ES', html: 'es' },
    'fr': { label: 'FR', html: 'fr' },
    'de': { label: 'DE', html: 'de' },
    'ru': { label: 'RU', html: 'ru' }
  };
  /* tiny per-language strings that are not part of the keyed dictionary */
  var MISC = {
    'zh-CN': { other: '其他', dev: '手机-' },
    'zh-TW': { other: '其他', dev: '手機-' },
    'en': { other: 'Other', dev: 'Phone-' },
    'ja': { other: 'その他', dev: 'スマホ-' },
    'ko': { other: '기타', dev: '휴대폰-' },
    'es': { other: 'Otro', dev: 'Teléfono-' },
    'fr': { other: 'Autre', dev: 'Téléphone-' },
    'de': { other: 'Andere', dev: 'Telefon-' },
    'ru': { other: 'Другое', dev: 'Телефон-' }
  };
  /* weekday names + date pattern id for the monitor sub-line */
  var DATE_META = {
    'zh-CN': { wd: ['日', '一', '二', '三', '四', '五', '六'], fmt: 0 },
    'zh-TW': { wd: ['日', '一', '二', '三', '四', '五', '六'], fmt: 1 },
    'en': { wd: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'], fmt: 2 },
    'ja': { wd: ['日', '月', '火', '水', '木', '金', '土'], fmt: 3 },
    'ko': { wd: ['일', '월', '화', '수', '목', '금', '토'], fmt: 4 },
    'es': { wd: ['dom', 'lun', 'mar', 'mié', 'jue', 'vie', 'sáb'], fmt: 4 },
    'fr': { wd: ['dim', 'lun', 'mar', 'mer', 'jeu', 'ven', 'sam'], fmt: 4 },
    'de': { wd: ['So', 'Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa'], fmt: 4 },
    'ru': { wd: ['вс', 'пн', 'вт', 'ср', 'чт', 'пт', 'сб'], fmt: 4 }
  };

  /* ------------------------------------------------------------------ *
   *  i18n: text data comes from web/legacy-i18n.js, loaded BEFORE this file:
   *    window.DeepLinkLegacyI18N = { langs, labels, fps, text: { code: {key: str} } }
   *  Self-contained; the modern i18n.js is NOT loaded on this page.
   * ------------------------------------------------------------------ */

  /* ------------------------------------------------------------------ *
   *  state
  /* ------------------------------------------------------------------ *
   *  state
   * ------------------------------------------------------------------ */

  var S = {
    lang: 'zh-CN',
    view: 'boot',
    conn: 'boot',            /* boot | pair | offline | connecting | connected | reconnecting */
    name: '',
    os: 'other',
    clientId: '',
    deviceId: '',
    pcName: '',
    mode: '',
    savedCode: '',
    autoCode: '',
    autoTried: false,
    pairBusy: false,
    pairFailMsg: '',
    probeBusy: false,
    authBusy: false,
    reauthTries: 0,
    everConnected: false,
    kicked: false,
    reconnects: 0,
    retryTimer: null,
    welcomeTimer: null,
    wsGen: 0,
    ws: null,
    wsOpen: false,
    transport: 'ws',          /* 'ws' | 'poll' */
    wsBroken: false,
    pollId: '',
    pollGen: 0,
    pollTimer: null,
    pollBusy: false,
    pollFail: 0,
    welcomed: false,
    audioSentRate: 0,
    audioToken: '',
    httpPort: 0,
    statusBusy: false,
    stateBusy: false,
    statusFail: 0,
    statusTimer: null,
    stateTimer: null,
    telemetryTimer: null,
    clockTimer: null,
    apiStatus: null,
    apiStatusAt: 0,
    wsStatus: null,
    wsStatusAt: 0,
    statusAt: 0,
    state: null,
    serverSettings: {},
    profile: null,
    profileSupported: false,
    profileFetching: false,
    pending: null,
    cfg: null,
    sheetOpen: false,
    draft: null,
    vol: 0.8,
    audio: null,
    speakerOn: false,
    monitorOn: true,
    monFull: false,
    wakeOn: false,
    wakeSource: '',
    wakeMsg: '',
    wakeStopping: false,
    wakeSentinel: null,
    wakeTimer: null,
    blackout: false,
    boUiTimer: null,
    scrollY: 0,
    toastTimer: null,
    battery: null,
    batteryHooked: false,
    events: []
  };

  var ELS = {};
  var D = document;
  var W = window;

  /* ------------------------------------------------------------------ *
   *  small helpers (ES5 safe)
   * ------------------------------------------------------------------ */

  function byId(id) {
    var el = ELS[id];
    if (!el) {
      el = D.getElementById(id);
      if (el) ELS[id] = el;
    }
    return el || null;
  }

  function on(el, type, fn) {
    if (!el || !el.addEventListener) return;
    el.addEventListener(type, fn, false);
  }

  function eachSel(sel, fn) {
    var list;
    try { list = D.querySelectorAll(sel); } catch (e) { return; }
    for (var i = 0; i < list.length; i++) fn(list[i], i);
  }

  function hasClass(el, cls) {
    if (!el) return false;
    return (' ' + String(el.className || '') + ' ').indexOf(' ' + cls + ' ') >= 0;
  }

  function addClass(el, cls) {
    if (el && cls && !hasClass(el, cls)) {
      el.className = (el.className ? String(el.className) + ' ' : '') + cls;
    }
  }

  function removeClass(el, cls) {
    if (!el || !cls) return;
    var parts = String(el.className || '').split(new RegExp('\\s+'));
    var out = [];
    for (var i = 0; i < parts.length; i++) {
      if (parts[i] && parts[i] !== cls) out.push(parts[i]);
    }
    el.className = out.join(' ');
  }

  function toggleClass(el, cls, value) {
    if (value) addClass(el, cls); else removeClass(el, cls);
  }

  function setText(target, text) {
    var el = (typeof target === 'string') ? byId(target) : target;
    if (el) el.textContent = (text == null) ? '' : String(text);
  }

  function textOf(target) {
    var el = (typeof target === 'string') ? byId(target) : target;
    return el ? String(el.textContent == null ? '' : el.textContent) : '';
  }

  function stopEv(ev) {
    if (!ev) return;
    try { if (ev.preventDefault) ev.preventDefault(); else ev.returnValue = false; } catch (e) {}
    try { if (ev.stopPropagation) ev.stopPropagation(); } catch (e2) {}
  }

  function trimStr(s) {
    return String(s == null ? '' : s).replace(new RegExp('^\\s+|\\s+$', 'g'), '');
  }

  function pad2(n) {
    n = Math.floor(Number(n) || 0);
    return (n < 10 ? '0' : '') + n;
  }

  function isNum(v) {
    if (v == null || v === '' || typeof v === 'boolean') return false;
    var n = Number(v);
    return !isNaN(n) && isFinite(n);
  }

  function clampInt(v, def, lo, hi) {
    if (!isNum(v)) return def;
    var n = Math.round(Number(v));
    if (n < lo) n = lo;
    if (n > hi) n = hi;
    return n;
  }

  function hasOwn(obj, key) {
    return !!obj && Object.prototype.hasOwnProperty.call(obj, key);
  }

  function onlyDigits(s) {
    return String(s == null ? '' : s).replace(new RegExp('[^0-9]', 'g'), '');
  }

  function getLS(key, def) {
    try {
      var v = W.localStorage.getItem(key);
      return v == null ? def : v;
    } catch (e) { return def; }
  }

  function setLS(key, val) {
    try { W.localStorage.setItem(key, String(val)); } catch (e) {}
  }

  function removeLS(key) {
    try { W.localStorage.removeItem(key); } catch (e) {}
  }

  function addEvent(msg) {
    S.events.push({ t: Date.now(), m: String(msg) });
    if (S.events.length > 80) S.events.splice(0, S.events.length - 80);
  }

  function winW() {
    return W.innerWidth || D.documentElement.clientWidth || D.body.clientWidth || 320;
  }

  function winH() {
    return W.innerHeight || D.documentElement.clientHeight || D.body.clientHeight || 480;
  }

  function getQuery(name) {
    var q = String(W.location.search || '');
    if (q.charAt(0) === '?') q = q.substring(1);
    if (!q) return '';
    var parts = q.split('&');
    for (var i = 0; i < parts.length; i++) {
      var kv = parts[i].split('=');
      var k = kv[0] || '';
      try { k = decodeURIComponent(k.replace(new RegExp('\\+', 'g'), ' ')); } catch (e) {}
      if (k === name) {
        var v = kv.length > 1 ? kv.slice(1).join('=') : '';
        try { v = decodeURIComponent(v.replace(new RegExp('\\+', 'g'), ' ')); } catch (e2) {}
        return v;
      }
    }
    return '';
  }

  /* ------------------------------------------------------------------ *
   *  i18n helpers
   * ------------------------------------------------------------------ */

  function i18nData() {
    var d = W.DeepLinkLegacyI18N;
    return (d && typeof d === 'object') ? d : null;
  }

  function i18nTexts() {
    var d = i18nData();
    return (d && d.text && typeof d.text === 'object') ? d.text : {};
  }

  function miscForLang(lang) {
    return MISC[lang] || MISC.en || { other: 'Other', dev: 'Phone-' };
  }

  /* Accepts the 9 codes plus legacy / alias forms: 'zh', 'zh-cn', 'zh_TW',
   * 'zh-Hant', 'zh-HK', 'en-US', 'ja-JP', ... Returns a LANG_LIST code or ''. */
  function normalizeLang(raw) {
    var l = String(raw == null ? '' : raw);
    try { l = l.replace(new RegExp('_', 'g'), '-').toLowerCase(); } catch (e) {}
    if (!l) return '';
    if (l.indexOf('zh') === 0) {
      if (l.indexOf('hant') >= 0 || l.indexOf('-tw') >= 0 || l.indexOf('-hk') >= 0 || l.indexOf('-mo') >= 0) return 'zh-TW';
      return 'zh-CN';
    }
    var base = l.split('-')[0];
    for (var i = 0; i < LANG_LIST.length; i++) {
      if (LANG_LIST[i].toLowerCase() === l || LANG_LIST[i].toLowerCase() === base) return LANG_LIST[i];
    }
    return '';
  }

  function T(key) {
    var texts = i18nTexts();
    var dict = texts[S.lang];
    if (dict && hasOwn(dict, key)) return dict[key];
    if (texts.en && hasOwn(texts.en, key)) return texts.en[key];
    if (texts['zh-CN'] && hasOwn(texts['zh-CN'], key)) return texts['zh-CN'][key];
    return key;
  }

  function fmtT(key, a, b) {
    var s = T(key);
    if (a != null) s = s.split('{0}').join(String(a));
    if (b != null) s = s.split('{1}').join(String(b));
    return s;
  }

  function detectLang() {
    var list = [];
    try {
      if (W.navigator.languages && W.navigator.languages.length) list = W.navigator.languages;
    } catch (e) { list = []; }
    if (!list || !list.length) {
      var l = '';
      try { l = String(W.navigator.language || W.navigator.userLanguage || ''); } catch (e2) { l = ''; }
      if (l) list = [l];
    }
    for (var i = 0; i < list.length; i++) {
      var n = normalizeLang(list[i]);
      if (n) return n;
    }
    return (list && list.length) ? 'en' : 'zh-CN';
  }

  function nextLang(code) {
    var cur = normalizeLang(code) || 'zh-CN';
    var idx = LANG_LIST.indexOf(cur);
    return LANG_LIST[(idx + 1) % LANG_LIST.length];
  }

  function applyI18n() {
    var lang = normalizeLang(S.lang) || 'en';
    var meta = LANG_META[lang] || LANG_META.en;
    try { D.documentElement.lang = meta.html; } catch (e) {}
    try { D.title = T('title'); } catch (e2) {}
    eachSel('[data-i18n]', function (el) {
      var key = el.getAttribute('data-i18n');
      if (key) setText(el, T(key));
    });
    eachSel('[data-field-label]', function (el) {
      var f = el.getAttribute('data-field-label');
      if (f) setText(el, T('lbl_' + f));
    });
    var lb = byId('btn-lang');
    if (lb) {
      var next = nextLang(lang);
      var nextMeta = LANG_META[next] || LANG_META.en;
      setText(lb, meta.label);
      lb.setAttribute('title', T('lang_switch') + ' → ' + nextMeta.label);
      lb.setAttribute('aria-label', T('lang_switch') + ': ' + nextMeta.label);
    }
    renderVol();
    renderSpeaker();
    renderWake();
    updateConnUI();
    if (S.sheetOpen) fillSheet();
    if (S.view === 'pair') updatePairButton();
  }

  function toggleLang() {
    S.lang = nextLang(S.lang);
    setLS(LS.lang, S.lang);
    addEvent('lang:' + S.lang);
    applyI18n();
    renderMonitor();
  }

  /* ------------------------------------------------------------------ *
   *  config: defaults  /* ------------------------------------------------------------------ *
   *  config: defaults, normalize, merge, effective
   * ------------------------------------------------------------------ */

  function defaultCfg() {
    return {
      monitorColor: DEFAULT_COLOR,
      monitorFontSize: DEFAULT_FONT,
      monitorFields: MON_FIELD_DEFAULT,
      monitorLayout: 'grid',
      monitorPosition: 'center',
      monitorAlign: 'center',
      monitorBatterySource: 'phone',
      fpsStyle: 'auto',
      fpsCustomEnabled: false,
      fpsCustomNoGameEnabled: false,
      fpsCustomProbingEnabled: false,
      fpsCustomBlockedEnabled: false,
      fpsCustomNoGame: '',
      fpsCustomProbing: '',
      fpsCustomBlocked: '',
      fpsCustomActive: ''
    };
  }

  function snakeKey(k) {
    return String(k).replace(new RegExp('([A-Z])', 'g'), function (m) { return '_' + m.toLowerCase(); });
  }

  function validColor(v) {
    return typeof v === 'string' && (new RegExp('^#[0-9a-fA-F]{6}$')).test(v);
  }

  function parseFields(v) {
    var raw = '';
    if (Object.prototype.toString.call(v) === '[object Array]') raw = v.join(',');
    else raw = String(v == null ? '' : v);
    var parts = raw.split(',');
    var out = [];
    for (var i = 0; i < parts.length; i++) {
      var k = trimStr(parts[i]);
      if (FIELD_LIST.indexOf(k) >= 0 && out.indexOf(k) < 0) out.push(k);
    }
    return out;
  }

  function normalizeCfg(raw) {
    var s = (raw && typeof raw === 'object') ? raw : {};
    var cfg = defaultCfg();
    if (validColor(s.monitorColor)) cfg.monitorColor = String(s.monitorColor).toLowerCase();
    cfg.monitorFontSize = clampInt(s.monitorFontSize, DEFAULT_FONT, 12, 96);
    cfg.monitorFields = parseFields(s.monitorFields != null ? s.monitorFields : MON_FIELD_DEFAULT).join(',');
    cfg.monitorLayout = (s.monitorLayout === 'list') ? 'list' : 'grid';
    cfg.monitorPosition = (s.monitorPosition === 'top' || s.monitorPosition === 'bottom') ? s.monitorPosition : 'center';
    cfg.monitorAlign = (s.monitorAlign === 'left' || s.monitorAlign === 'right') ? s.monitorAlign : 'center';
    cfg.monitorBatterySource = (s.monitorBatterySource === 'pc') ? 'pc' : 'phone';
    cfg.fpsStyle = FPS_STYLE_LIST.indexOf(s.fpsStyle) >= 0 ? s.fpsStyle : 'auto';
    cfg.fpsCustomEnabled = (s.fpsCustomEnabled === true || s.fpsCustomEnabled === 1);
    cfg.fpsCustomNoGameEnabled = (s.fpsCustomNoGameEnabled === true || s.fpsCustomNoGameEnabled === 1);
    cfg.fpsCustomProbingEnabled = (s.fpsCustomProbingEnabled === true || s.fpsCustomProbingEnabled === 1);
    cfg.fpsCustomBlockedEnabled = (s.fpsCustomBlockedEnabled === true || s.fpsCustomBlockedEnabled === 1);
    cfg.fpsCustomNoGame = String(s.fpsCustomNoGame == null ? '' : s.fpsCustomNoGame).slice(0, 24);
    cfg.fpsCustomProbing = String(s.fpsCustomProbing == null ? '' : s.fpsCustomProbing).slice(0, 24);
    cfg.fpsCustomBlocked = String(s.fpsCustomBlocked == null ? '' : s.fpsCustomBlocked).slice(0, 24);
    cfg.fpsCustomActive = String(s.fpsCustomActive == null ? '' : s.fpsCustomActive).slice(0, 24);
    return cfg;
  }

  function mergeCfg(base, raw) {
    if (!raw || typeof raw !== 'object') return base;
    for (var i = 0; i < PROFILE_KEYS.length; i++) {
      var k = PROFILE_KEYS[i];
      if (hasOwn(raw, k)) base[k] = raw[k];
      else {
        var sk = snakeKey(k);
        if (hasOwn(raw, sk)) base[k] = raw[sk];
      }
    }
    return base;
  }

  function effectiveCfg() {
    var c = defaultCfg();
    c = mergeCfg(c, S.serverSettings || {});
    if (S.profile && S.profile.settings) c = mergeCfg(c, S.profile.settings);
    if (S.pending) c = mergeCfg(c, S.pending);
    return normalizeCfg(c);
  }

  function monitorCfgFrom(cfg) {
    var s = cfg || {};
    return {
      color: validColor(s.monitorColor) ? String(s.monitorColor).toLowerCase() : DEFAULT_COLOR,
      fontSize: clampInt(s.monitorFontSize, DEFAULT_FONT, 12, 96),
      fields: parseFields(s.monitorFields != null ? s.monitorFields : MON_FIELD_DEFAULT),
      layout: s.monitorLayout === 'list' ? 'list' : 'grid',
      position: (s.monitorPosition === 'top' || s.monitorPosition === 'bottom') ? s.monitorPosition : 'center',
      align: (s.monitorAlign === 'left' || s.monitorAlign === 'right') ? s.monitorAlign : 'center',
      batterySource: s.monitorBatterySource === 'pc' ? 'pc' : 'phone'
    };
  }

  function fpsCfgFrom(s) {
    s = s || {};
    return {
      style: FPS_STYLE_LIST.indexOf(s.fpsStyle) >= 0 ? s.fpsStyle : 'auto',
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

  function fixedWordsFor(style) {
    if (style === 'cruise' || style === 'space' || style === 'short') {
      var d = i18nData();
      var fps = (d && d.fps && typeof d.fps === 'object') ? d.fps : null;
      var entry = fps ? fps[style] : null;
      var words = entry ? (entry[S.lang] || entry.en) : null;
      if (words) return words;
      /* fallbacks mirror the modern English strings */
      if (style === 'cruise') return { no_game: 'Cruise standby', probing: 'Cruise detecting', blocked: 'Cruise blocked' };
      if (style === 'space') return { no_game: 'Deep space standby', probing: 'Deep space detecting', blocked: 'Deep space silent' };
      return { no_game: 'Standby', probing: 'Detecting', blocked: 'Silent' };
    }
    if (style === 'standby') return FPS_FIXED.standby;
    return FPS_FIXED.auto;
  }

  function fpsWordFor(cfg, stateName) {
    if (cfg.style === 'custom') {
      var custom = '';
      if (stateName === 'no_game') custom = cfg.noGameEnabled ? cfg.noGame : '';
      else if (stateName === 'probing') custom = cfg.probingEnabled ? cfg.probing : '';
      else custom = cfg.blockedEnabled ? cfg.blocked : '';
      if (custom && trimStr(custom)) return trimStr(custom);
      return FPS_FIXED.auto[stateName] || '';
    }
    var fixed = fixedWordsFor(cfg.style);
    return fixed[stateName] || '';
  }

  /* ------------------------------------------------------------------ *
   *  device identity
   * ------------------------------------------------------------------ */

  function cidValid(id) {
    return typeof id === 'string' && (new RegExp('^[A-Za-z0-9][A-Za-z0-9_.-]{5,63}$')).test(id);
  }

  function ensureClientId() {
    if (cidValid(S.clientId)) return S.clientId;
    var id = getLS(LS.clientId, '');
    if (!cidValid(id)) {
      var rand = '';
      try {
        if (W.crypto && W.crypto.getRandomValues && typeof Uint8Array !== 'undefined') {
          var a = new Uint8Array(12);
          W.crypto.getRandomValues(a);
          for (var i = 0; i < a.length; i++) rand += ('0' + a[i].toString(16)).slice(-2);
        }
      } catch (e) { rand = ''; }
      if (!rand) rand = Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
      id = 'dl-' + rand;
    }
    S.clientId = id;
    setLS(LS.clientId, id);
    return id;
  }

  function detectOS() {
    if (S.os && S.os !== 'other') return S.os;
    var ua = '';
    try { ua = String(W.navigator.userAgent || '').toLowerCase(); } catch (e) { ua = ''; }
    if (ua.indexOf('ipad') >= 0) S.os = 'ios';
    else if (ua.indexOf('iphone') >= 0 || ua.indexOf('ipod') >= 0) S.os = 'ios';
    else if (ua.indexOf('android') >= 0) S.os = 'android';
    else if (ua.indexOf('windows') >= 0) S.os = 'windows';
    else if (ua.indexOf('mac os x') >= 0 || ua.indexOf('macintosh') >= 0) S.os = 'macos';
    else S.os = 'other';
    return S.os;
  }

  function osLabel(os) {
    if (os === 'ios') return 'iOS';
    if (os === 'android') return 'Android';
    if (os === 'windows') return 'Windows';
    if (os === 'macos') return 'macOS';
    return miscForLang(S.lang).other || 'Other';
  }

  function loadName() {
    var n = getLS(LS.name, '');
    if (!n) {
      n = String(miscForLang(S.lang).dev || 'Phone-') + Math.random().toString(16).slice(2, 6).toUpperCase();
      setLS(LS.name, n);
    }
    S.name = n;
  }

  function shortId(id) {
    var s = String(id == null ? '' : id);
    if (!s) return '—';
    return s.slice(0, 6);
  }

  /* ------------------------------------------------------------------ *
   *  XHR helpers
   * ------------------------------------------------------------------ */

  function xhrRequest(method, url, body, timeoutMs, cb) {
    var xhr;
    try { xhr = new XMLHttpRequest(); } catch (e) { cb(0, null, 'xhr'); return; }
    var done = false;
    var timer = setTimeout(function () {
      if (done) return;
      done = true;
      try { xhr.abort(); } catch (e) {}
      cb(0, null, 'timeout');
    }, timeoutMs || 8000);
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4 || done) return;
      done = true;
      clearTimeout(timer);
      var status = 0;
      try { status = xhr.status; } catch (e) {}
      var data = null;
      var err = '';
      var text = '';
      try { text = xhr.responseText || ''; } catch (e2) { text = ''; }
      if (status >= 200 && status < 300) {
        if (text) {
          try { data = JSON.parse(text); } catch (e3) { err = 'parse'; }
        }
      } else if (status === 0) {
        err = 'network';
      } else {
        try { data = text ? JSON.parse(text) : null; } catch (e4) { data = null; }
      }
      cb(status, data, err);
    };
    try {
      xhr.open(method, url, true);
      try { xhr.setRequestHeader('Content-Type', 'application/json'); } catch (e5) {}
      try { xhr.setRequestHeader('Accept', 'application/json'); } catch (e6) {}
      xhr.send(body == null ? null : body);
    } catch (e7) {
      done = true;
      clearTimeout(timer);
      cb(0, null, 'send');
    }
  }

  function requestPaths(method, paths, body, timeoutMs, cb) {
    var idx = 0;
    function next() {
      if (idx >= paths.length) { cb(0, null, 'no-path'); return; }
      var p = paths[idx];
      idx++;
      xhrRequest(method, p, body, timeoutMs, function (status, data, err) {
        if (status === 404 || status === 405) { next(); return; }
        cb(status, data, err);
      });
    }
    next();
  }

  function httpsHint() {
    try {
      if (W.location.protocol === 'http:') return ' ' + T('pair_err_https');
    } catch (e) {}
    return '';
  }

  /* ------------------------------------------------------------------ *
   *  views / pairing / boot
   * ------------------------------------------------------------------ */

  function showView(name) {
    S.view = name;
    if (name !== 'main' && S.monFull) setMonFull(false);
    for (var i = 0; i < VIEW_NAMES.length; i++) {
      var el = byId('view-' + VIEW_NAMES[i]);
      if (!el) continue;
      toggleClass(el, 'active', VIEW_NAMES[i] === name);
    }
    if (name === 'pair' || name === 'offline') {
      try { W.scrollTo(0, 0); } catch (e) {}
    }
  }

  function updatePairButton() {
    var pb = byId('pair-submit');
    if (!pb) return;
    if (S.pairBusy) {
      pb.disabled = true;
      setText(pb, T('pairing'));
    } else {
      pb.disabled = false;
      setText(pb, T('pair_submit'));
    }
  }

  function showPair(prefill, err) {
    stopDataTimers();
    if (S.retryTimer) { clearTimeout(S.retryTimer); S.retryTimer = null; }
    stopPolling();
    closeWsSilent();
    S.welcomed = false;
    S.wsOpen = false;
    S.conn = 'pair';
    S.pairBusy = false;
    S.kicked = false;
    var ci = byId('pair-code');
    if (ci) {
      if (prefill) ci.value = onlyDigits(prefill).slice(0, 4);
      else if (err) ci.value = ci.value || '';
    }
    setText('pair-err', err || '');
    updatePairButton();
    showView('pair');
    addEvent('view:pair' + (err ? ' err' : ''));
  }

  function showOffline(msg) {
    stopDataTimers();
    if (S.retryTimer) { clearTimeout(S.retryTimer); S.retryTimer = null; }
    stopPolling();
    closeWsSilent();
    S.welcomed = false;
    S.wsOpen = false;
    S.conn = 'offline';
    S.kicked = false;
    setText('offline-err', msg || '');
    showView('offline');
    updateConnUI();
    addEvent('view:offline');
  }

  function scheduleOfflineRetry() {
    if (S.retryTimer) clearTimeout(S.retryTimer);
    S.retryTimer = setTimeout(function () {
      S.retryTimer = null;
      if (S.view === 'offline') {
        showView('boot');
        bootProbe();
      }
    }, 5000);
  }

  function showBoot() {
    S.conn = 'connecting';
    showView('boot');
    updateConnUI();
  }

  function pickAutoCode() {
    if (S.savedCode && S.savedCode.length === 4) return S.savedCode;
    if (S.autoCode && !S.autoTried && S.autoCode.length === 4) {
      S.autoTried = true;
      return S.autoCode;
    }
    return '';
  }

  /* Decide how to reach the server: pairing disabled -> WS without code;
   * pairing enabled -> pair with saved/URL code, else show the pair form. */
  function bootProbe() {
    if (S.probeBusy || S.pairBusy) return;
    S.probeBusy = true;
    addEvent('probe:start');
    xhrRequest('GET', '/api/state?light=1', null, 7000, function (status, data, err) {
      S.probeBusy = false;
      if (status === 200 && data && data.server) {
        applyStateData(data, true);
        if (data.server.pairing === false) {
          addEvent('probe:no-pairing');
          S.autoTried = true;
          connectWS('');
          return;
        }
        var code = pickAutoCode();
        if (code) { doPairAndConnect(code, true); return; }
        showPair('', '');
        return;
      }
      if (status === 401 || status === 403 || (data && data.pairRequired)) {
        var code2 = pickAutoCode();
        if (code2) { doPairAndConnect(code2, true); return; }
        showPair('', '');
        return;
      }
      /* network / server error */
      if (S.everConnected) {
        S.conn = 'reconnecting';
        updateConnUI();
        renderMonitor();
        scheduleRetry();
      } else {
        showOffline(T('offline_net'));
        scheduleOfflineRetry();
      }
      addEvent('probe:fail ' + (status || err || ''));
    });
  }

  function doPairAndConnect(code, auto) {
    if (S.pairBusy) return;
    code = onlyDigits(code).slice(0, 4);
    if (code.length !== 4) {
      if (S.view !== 'pair') showPair(code, T('pair_err_empty'));
      else setText('pair-err', T('pair_err_empty'));
      return;
    }
    S.pairBusy = true;
    S.autoCode = '';
    setText('pair-err', '');
    updatePairButton();
    if (S.view === 'offline') showView('boot');
    addEvent('pair:try');
    xhrRequest('POST', '/api/pair', JSON.stringify({ code: code }), 8000, function (status, data, err) {
      S.pairBusy = false;
      updatePairButton();
      if (status === 200 && data && data.ok !== false) {
        if (data.pairing === false) {
          S.savedCode = '';
          removeLS(LS.code);
          S.pairFailMsg = '';
          connectWS('');
          return;
        }
        S.savedCode = code;
        S.pairFailMsg = '';
        setLS(LS.code, code);
        addEvent('pair:ok');
        showView('boot');
        updateConnUI();
        connectWS(code);
        return;
      }
      if (status === 403 || status === 429) {
        var emsg = (status === 429) ? T('pair_err_rate') : T('pair_err_bad');
        if (data && typeof data.error === 'string' && data.error.indexOf('过多') >= 0) emsg = T('pair_err_rate');
        S.savedCode = '';
        removeLS(LS.code);
        S.pairFailMsg = emsg;
        addEvent('pair:fail ' + status);
        /* The code may have rotated while the 30-day session cookie is still valid:
         * try the WS with the cookie before giving up. */
        if (S.view !== 'pair') showView('boot');
        connectWS('');
        return;
      }
      S.pairFailMsg = '';
      var netmsg = (status === 0)
        ? (T('pair_err_net') || T('offline_net')) + httpsHint()
        : ((data && data.error) ? String(data.error) : T('pair_err_ser'));
      addEvent('pair:net-fail ' + (status || err || ''));
      if (S.everConnected) {
        S.conn = 'reconnecting';
        updateConnUI();
        scheduleRetry();
      } else {
        showOffline(netmsg);
        scheduleOfflineRetry();
      }
    });
  }

  function onPairSubmit() {
    if (S.pairBusy) return;
    var ci = byId('pair-code');
    var code = onlyDigits(ci ? ci.value : '').slice(0, 4);
    setText('pair-err', '');
    if (code.length !== 4) {
      setText('pair-err', T('pair_err_empty'));
      addEvent('pair:empty');
      return;
    }
    doPairAndConnect(code, false);
  }

  function onPairInput() {
    var ci = byId('pair-code');
    if (!ci) return;
    var digits = onlyDigits(ci.value).slice(0, 4);
    if (ci.value !== digits) ci.value = digits;
  }

  /* ------------------------------------------------------------------ *
   *  WebSocket
   * ------------------------------------------------------------------ */

  function send(obj) {
    if (S.transport === 'poll') {
      if (!S.pollId || !obj || typeof obj !== 'object') return false;
      if (obj.type === 'telemetry') {
        var tp = { id: S.pollId };
        if (obj.battery) tp.battery = obj.battery;
        if (obj.batteryNote) tp.batteryNote = obj.batteryNote;
        xhrRequest('POST', '/api/device/telemetry', JSON.stringify(tp), 5000, function () {});
        return true;
      }
      if (obj.type === 'features') {
        xhrRequest('POST', '/api/device/features',
          JSON.stringify({ id: S.pollId, features: obj.features || {} }), 5000, function () {});
        return true;
      }
      return false;
    }
    var ws = S.ws;
    if (!ws || ws.readyState !== 1) return false;
    try { ws.send(JSON.stringify(obj)); return true; } catch (e) { addEvent('send:fail'); return false; }
  }

  function wsUrl() {
    var proto = (String(W.location.protocol || '') === 'https:') ? 'wss://' : 'ws://';
    return proto + String(W.location.host || '') + '/ws';
  }

  function closeWsSilent() {
    S.wsGen++;
    if (S.welcomeTimer) { clearTimeout(S.welcomeTimer); S.welcomeTimer = null; }
    var ws = S.ws;
    S.ws = null;
    S.wsOpen = false;
    if (ws) {
      try { ws.onopen = null; ws.onmessage = null; ws.onclose = null; ws.onerror = null; } catch (e) {}
      try { ws.close(); } catch (e2) {}
    }
    S.audioSentRate = 0;
  }

  /* Automatic HTTPS-poll fallback for old Safari browsers that cannot open
   * wss:// with our self-signed certificate. The page only tries this after a
   * WebSocket failure before welcome, so normal browsers and the iPhone 4S
   * keep using the WebSocket PCM audio route. */
  function stopPolling(leave) {
    S.pollGen++;
    if (S.pollTimer) { clearTimeout(S.pollTimer); S.pollTimer = null; }
    S.pollBusy = false;
    if (S.speakerOn) forceSpeakerOff('poll-stop');
    var id = S.pollId;
    S.pollId = '';
    if (leave !== false && id) {
      try {
        xhrRequest('POST', '/api/device/leave', JSON.stringify({ id: id }), 1500, function () {});
      } catch (e) {}
    }
    if (S.transport === 'poll') S.transport = 'ws';
  }

  function pollLeaveSync() {
    if (S.transport !== 'poll' || !S.pollId) return;
    var body = JSON.stringify({ id: S.pollId });
    try {
      if (W.navigator && typeof W.navigator.sendBeacon === 'function') {
        if (W.navigator.sendBeacon('/api/device/leave', body)) return;
      }
    } catch (e) {}
    try {
      var x = new XMLHttpRequest();
      x.open('POST', '/api/device/leave', false);
      try { x.setRequestHeader('Content-Type', 'application/json'); } catch (e2) {}
      x.send(body);
    } catch (e3) {}
  }

  function startPollLoop() {
    if (S.pollTimer) clearTimeout(S.pollTimer);
    S.pollTimer = setTimeout(function () {
      S.pollTimer = null;
      pollTick();
    }, 500);
  }

  function pollTick() {
    if (S.transport !== 'poll' || !S.pollId) return;
    if (S.pollBusy) { startPollLoop(); return; }
    S.pollBusy = true;
    var gen = S.pollGen;
    xhrRequest('POST', '/api/device/poll', JSON.stringify({ id: S.pollId }), 8000, function (status, data, err) {
      S.pollBusy = false;
      if (gen !== S.pollGen) return;
      if (status === 401 || (data && data.pairRequired)) {
        handleAuthLost();
        return;
      }
      if (status === 404 || status === 409 || (data && (data.gone || data.kicked))) {
        var wasKicked = !!(data && data.kicked);
        var em = (data && data.error) ? String(data.error) : T('offline_net');
        if (wasKicked) {
          addEvent('poll:kicked');
          onKicked();
        } else {
          stopPolling(false);
          S.welcomed = false;
          S.wsOpen = false;
          showOffline(em);
          scheduleOfflineRetry();
        }
        return;
      }
      if (status === 200 && data && data.ok) {
        S.pollFail = 0;
        try {
          if (data.settings && typeof data.settings === 'object') {
            S.serverSettings = mergeCfg({}, data.settings);
            /* 服务器的 settings 已经是本设备合并后的有效值（含方案），
             * 旧的本地方案副本不能再覆盖它，否则电脑端改字号永远不生效。 */
            S.profile = null;
            S.cfg = effectiveCfg();
            applyMonitorConfig();
            renderMonitor();
          }
          var msgs = (Object.prototype.toString.call(data.messages) === '[object Array]') ? data.messages : [];
          for (var i = 0; i < msgs.length; i++) {
            if (!msgs[i]) continue;
            try { onWsText(JSON.stringify(msgs[i])); } catch (e) {}
          }
        } catch (e1) {
          addEvent('poll:render');
        }
      } else {
        S.pollFail++;
        if (S.pollFail >= 4) {
          S.conn = 'reconnecting';
          updateConnUI();
        }
      }
      startPollLoop();
    });
  }

  function startPolling() {
    closeWsSilent();
    stopPolling(false);
    S.transport = 'poll';
    var gen = S.pollGen;
    S.welcomed = false;
    S.wsOpen = false;
    S.kicked = false;
    S.pollFail = 0;
    S.conn = S.everConnected ? 'reconnecting' : 'connecting';
    if (S.view !== 'main') showView('boot');
    updateConnUI();
    addEvent('poll:start');
    var body = JSON.stringify({
      name: S.name || '设备',
      os: detectOS(),
      clientId: ensureClientId()
    });
    xhrRequest('POST', '/api/device/register', body, 8000, function (status, data, err) {
      if (gen !== S.pollGen) return;
      if (status === 401 || (data && data.pairRequired)) {
        handleAuthLost();
        return;
      }
      if (status === 200 && data && data.ok && data.id) {
        S.pollId = String(data.id);
        S.wsBroken = true;
        var msgs = (Object.prototype.toString.call(data.messages) === '[object Array]') ? data.messages : [];
        for (var i = 0; i < msgs.length; i++) {
          if (!msgs[i]) continue;
          try { onWsText(JSON.stringify(msgs[i])); } catch (e) {}
        }
        if (!S.welcomed) addEvent('poll:no-welcome');
        /* 注册成功后 welcome 已把 S.welcomed 置 true，轮询循环仍必须启动，
         * 否则设备只在注册那一刻收过一次数据，随后既不更新状态也等不到电脑改设置。 */
        startPollLoop();
        return;
      }
      S.transport = 'ws';
      if (S.everConnected) {
        S.conn = 'reconnecting';
        updateConnUI();
        scheduleRetry();
      } else {
        showOffline(T('offline_net'));
        scheduleOfflineRetry();
      }
      addEvent('poll:fail ' + (status || err || ''));
    });
  }

  function tryPollingFallback() {
    if (S.transport === 'poll') return false;
    if (S.pairFailMsg) return false;
    S.wsBroken = true;
    startPolling();
    return true;
  }

  function connectWS(code) {
    stopPolling(false);
    S.transport = 'ws';
    closeWsSilent();
    var gen = S.wsGen;
    S.kicked = false;
    S.welcomed = false;
    S.conn = (S.conn === 'reconnecting') ? 'reconnecting' : 'connecting';
    if (S.view !== 'main') showView('boot');
    updateConnUI();
    var ws;
    try { ws = new WebSocket(wsUrl()); } catch (e) {
      addEvent('ws:create-fail');
      onWsConnFail(gen);
      return;
    }
    S.ws = ws;
    try { ws.binaryType = 'arraybuffer'; } catch (e2) {}
    ws.onopen = function () {
      if (gen !== S.wsGen) return;
      S.wsOpen = true;
      addEvent('ws:open');
      sendHello(code);
    };
    ws.onmessage = function (ev) {
      if (gen !== S.wsGen) return;
      onWsMessage(ev);
    };
    ws.onclose = function () {
      if (gen !== S.wsGen) return;
      handleWsClose();
    };
    ws.onerror = function () {
      if (gen !== S.wsGen) return;
      addEvent('ws:error');
    };
    S.welcomeTimer = setTimeout(function () {
      if (gen !== S.wsGen || S.welcomed) return;
      S.welcomeTimer = null;
      addEvent('ws:welcome-timeout');
      onWsConnFail(gen);
    }, 9000);
  }

  function onWsConnFail(gen) {
    if (gen !== S.wsGen) return;
    if (tryPollingFallback()) return;
    closeWsSilent();
    if (S.everConnected) {
      S.conn = 'reconnecting';
      updateConnUI();
      startReconnect();
    } else {
      showOffline(T('offline_net'));
      scheduleOfflineRetry();
    }
  }

  function sendHello(code) {
    var msg = {
      type: 'hello',
      role: 'device',
      name: S.name || '设备',
      os: detectOS(),
      clientId: ensureClientId()
    };
    var c = onlyDigits(code || '');
    if (c.length === 4) msg.code = c;
    send(msg);
    addEvent('hello ' + (msg.code ? 'code' : 'nocode'));
  }

  function handleWsClose() {
    if (S.welcomeTimer) { clearTimeout(S.welcomeTimer); S.welcomeTimer = null; }
    var wasWelcomed = S.welcomed;
    S.ws = null;
    S.wsOpen = false;
    S.welcomed = false;
    S.audioSentRate = 0;
    if (S.speakerOn) {
      S.speakerOn = false;
      clearAudioBuffer();
      renderSpeaker();
    }
    stopDataTimers();
    if (S.kicked) { addEvent('ws:close-kicked'); return; }
    if (S.pairFailMsg) {
      var m = S.pairFailMsg;
      S.pairFailMsg = '';
      showPair('', m);
      return;
    }
    if (!S.everConnected || S.wsBroken) {
      if (tryPollingFallback()) return;
    }
    if (!S.everConnected) {
      showOffline(T('offline_net'));
      scheduleOfflineRetry();
      return;
    }
    if (wasWelcomed || S.conn === 'connected' || S.conn === 'connecting' || S.conn === 'reconnecting') {
      S.conn = 'reconnecting';
      updateConnUI();
      renderMonitor();
      startReconnect();
    }
  }

  function startReconnect() {
    S.conn = 'reconnecting';
    S.reconnects++;
    stopDataTimers();
    updateConnUI();
    renderMonitor();
    if (S.retryTimer) clearTimeout(S.retryTimer);
    var delay = Math.min(10000, Math.round(1000 * Math.pow(1.7, Math.min(S.reconnects - 1, 4))));
    addEvent('reconnect:wait ' + delay);
    S.retryTimer = setTimeout(function () {
      S.retryTimer = null;
      reconnectNow();
    }, delay);
  }

  function scheduleRetry() {
    if (S.retryTimer) clearTimeout(S.retryTimer);
    S.reconnects++;
    var delay = Math.min(10000, Math.round(1000 * Math.pow(1.7, Math.min(S.reconnects - 1, 4))));
    addEvent('retry:wait ' + delay);
    S.retryTimer = setTimeout(function () {
      S.retryTimer = null;
      bootProbe();
    }, delay);
  }

  function reconnectNow() {
    if (S.retryTimer) { clearTimeout(S.retryTimer); S.retryTimer = null; }
    S.kicked = false;
    if (S.view === 'pair' || S.view === 'offline') return;
    bootProbe();
  }

  function manualReconnect() {
    if (S.retryTimer) { clearTimeout(S.retryTimer); S.retryTimer = null; }
    stopPolling();
    S.wsBroken = false;
    S.transport = 'ws';
    if (S.view === 'pair' || S.view === 'offline') {
      showView('boot');
      updateConnUI();
      bootProbe();
      return;
    }
    S.kicked = false;
    S.reconnects = 0;
    S.pairFailMsg = '';
    closeWsSilent();
    S.welcomed = false;
    S.conn = 'reconnecting';
    if (S.speakerOn) {
      S.speakerOn = false;
      clearAudioBuffer();
      renderSpeaker();
    }
    stopDataTimers();
    updateConnUI();
    addEvent('manual:reconnect');
    reconnectNow();
  }

  /* ------------------------------------------------------------------ *
   *  incoming messages
   * ------------------------------------------------------------------ */

  function onWsMessage(ev) {
    var data = ev ? ev.data : null;
    if (typeof data === 'string') { onWsText(data); return; }
    if (data && typeof data === 'object' && typeof data.size === 'number' && typeof data.slice === 'function' && typeof FileReader !== 'undefined') {
      try {
        var fr = new FileReader();
        fr.onload = function () { if (fr.result) feedPcm(fr.result); };
        fr.readAsArrayBuffer(data);
      } catch (e) { addEvent('pcm:blob-fail'); }
      return;
    }
    feedPcm(data);
  }

  function onWsText(raw) {
    var msg;
    try { msg = JSON.parse(raw); } catch (e) { return; }
    if (!msg || typeof msg !== 'object') return;
    var type = msg.type;
    if (type === 'welcome') {
      if (S.welcomeTimer) { clearTimeout(S.welcomeTimer); S.welcomeTimer = null; }
      if (msg.ok === false) onWelcomeFail(msg);
      else onWelcome(msg);
      return;
    }
    if (!S.welcomed) return;
    if (type === 'status') {
      if (msg.status && typeof msg.status === 'object') {
        S.wsStatus = msg.status;
        S.wsStatusAt = Date.now();
        S.statusAt = S.wsStatusAt;
        renderMonitor();
      }
      return;
    }
    if (type === 'devices-changed') {
      applyDevicesMsg(msg);
      return;
    }
    if (type === 'settings') {
      onSettingsMsg(msg);
      return;
    }
    if (type === 'remote-toggle') {
      onRemoteToggle(msg);
      return;
    }
    if (type === 'error') {
      if (msg.kicked) { onKicked(); return; }
      if (msg.message) addEvent('ws:server-error ' + String(msg.message).slice(0, 40));
      return;
    }
  }

  function onWelcomeFail(msg) {
    var m = S.pairFailMsg || '';
    S.pairFailMsg = '';
    closeWsSilent();
    stopPolling();
    S.welcomed = false;
    S.wsOpen = false;
    S.audioSentRate = 0;
    if (S.speakerOn) { S.speakerOn = false; clearAudioBuffer(); renderSpeaker(); }
    stopDataTimers();
    if (msg && msg.kicked) {
      S.kicked = true;
      S.conn = 'offline';
      if (S.view === 'boot') showView('main');
      updateConnUI();
      addEvent('welcome:kicked');
      return;
    }
    showPair('', m || T('pair_err_expired'));
    addEvent('welcome:fail');
  }

  function onWelcome(msg) {
    if (S.welcomeTimer) { clearTimeout(S.welcomeTimer); S.welcomeTimer = null; }
    S.welcomed = true;
    if (S.transport === 'ws') {
      S.wsOpen = true;
      S.wsBroken = false;
    } else {
      S.wsOpen = false;
    }
    S.everConnected = true;
    S.kicked = false;
    S.reconnects = 0;
    S.reauthTries = 0;
    S.pairFailMsg = '';
    S.conn = 'connected';
    S.audioSentRate = 0;
    S.pcName = (msg.pc != null) ? String(msg.pc) : '';
    if (msg.deviceId != null) S.deviceId = String(msg.deviceId);
    if (msg.mode != null) S.mode = String(msg.mode);
    if (msg.clientId && cidValid(String(msg.clientId))) {
      S.clientId = String(msg.clientId);
      setLS(LS.clientId, S.clientId);
    }
    S.serverSettings = mergeCfg({}, msg.settings || {});
    S.audioToken = msg.audioToken ? String(msg.audioToken) : '';
    S.httpPort = (msg.settings && Number(msg.settings.port)) || 0;
    var hasProf = hasOwn(msg, 'monitorProfile');
    /* 轮询模式下 welcome 的 settings 已是本设备有效值；保留旧方案快照会在
     * 电脑改监控设置后继续覆盖新值，所以这里不再叠加方案。 */
    S.profile = (S.transport === 'poll') ? null
                                          : (hasProf ? (msg.monitorProfile || null) : null);
    S.profileSupported = hasProf;
    if (S.view !== 'main') showView('main');
    addEvent('welcome:' + (S.deviceId || ''));
    if (!hasProf) fetchProfileFallback();
    S.cfg = effectiveCfg();
    applyMonitorConfig();
    renderAll();
    renderSpeaker();
    pushFeatures();
    startDataTimers();
    addEvent('audio:trace');
    sendTelemetry();
  }

  function onSettingsMsg(msg) {
    if (!msg || !msg.settings || typeof msg.settings !== 'object') return;
    S.serverSettings = mergeCfg({}, msg.settings);
    addEvent('settings:push');
    /* The push carries the effective values; refresh our own profile afterwards so
     * that a profile deleted on the PC does not stay overlaid forever. */
    S.cfg = effectiveCfg();
    applyMonitorConfig();
    renderMonitor();
    if (S.profileSupported) refreshProfile();
  }

  function applyDevicesMsg(msg) {
    if (!S.state) S.state = {};
    if (Object.prototype.toString.call(msg.devices) === '[object Array]') S.state.devices = msg.devices;
    if (typeof msg.primaryDevice !== 'undefined') S.state.primaryDevice = msg.primaryDevice;
    if (msg.mode) S.mode = String(msg.mode);
    renderBatteryChip();
    renderMonitor();
  }

  function onKicked() {
    S.kicked = true;
    S.reconnects = 0;
    stopPolling(false);
    closeWsSilent();
    S.welcomed = false;
    S.wsOpen = false;
    S.conn = 'offline';
    if (S.speakerOn) { S.speakerOn = false; clearAudioBuffer(); renderSpeaker(); }
    stopDataTimers();
    if (S.retryTimer) { clearTimeout(S.retryTimer); S.retryTimer = null; }
    if (S.view === 'boot' || S.view === 'pair' || S.view === 'offline') showView('main');
    updateConnUI();
    renderMonitor();
    addEvent('kicked');
  }

  function onRemoteToggle(msg) {
    var f = msg.feature;
    var on = !!msg.enabled;
    if (f === 'speaker') {
      if (!on) {
        if (S.speakerOn) {
          S.speakerOn = false;
          clearAudioBuffer();
          renderSpeaker();
          pushFeatures();
        }
        return;
      }
      if (!S.welcomed) { pushFeatures(); return; }
      if (!audioSupported()) {
        toast(T('speaker_unsupported'));
        S.speakerOn = false;
        renderSpeaker();
        pushFeatures();
        return;
      }
      clearAudioBuffer();
      S.speakerOn = true;
      if (!startAudioStream(false)) {
        S.speakerOn = false;
        clearAudioBuffer();
        renderSpeaker();
        pushFeatures();
        toast(T('speaker_unsupported'));
        return;
      }
      renderSpeaker();
      pushFeatures();
      toast(T('toast_remote_speaker'));
      addEvent('remote:speaker-on');
      return;
    }
    if (f === 'monitor') {
      S.monitorOn = on;
      applyMonitorVisibility();
      renderMonitor();
      pushFeatures();
      toast(on ? T('toast_monitor_on') : T('toast_monitor_off'));
      addEvent('remote:monitor ' + (on ? 'on' : 'off'));
      return;
    }
    if (f === 'wakelock') {
      if (on) {
        startWake();
        toast(S.wakeOn ? T('toast_remote_wake') : T('wake_unavail'));
      } else {
        stopWake('');
      }
      pushFeatures();
      addEvent('remote:wakelock ' + (on ? 'on' : 'off'));
      return;
    }
    if (f === 'mic' || f === 'cam') {
      /* Not supported on the legacy page: make sure the PC sees them as off. */
      pushFeatures();
      return;
    }
  }

  /* ------------------------------------------------------------------ *
   *  polling: status / state / telemetry
   * ------------------------------------------------------------------ */

  function currentStatus() {
    var now = Date.now();
    var fresh = 8000;
    var a = S.apiStatus;
    var w = S.wsStatus;
    var aFresh = !!(a && now - S.apiStatusAt < fresh);
    var wFresh = !!(w && now - S.wsStatusAt < fresh);
    if (aFresh && wFresh) {
      var at = (a.ts != null && isNum(a.ts)) ? Number(a.ts) : -1;
      var wt = (w.ts != null && isNum(w.ts)) ? Number(w.ts) : -1;
      return wt > at ? w : a;
    }
    if (wFresh) return w;
    if (aFresh) return a;
    return a || w || null;
  }

  function pollStatus() {
    if (S.statusBusy || !S.welcomed) return;
    S.statusBusy = true;
    xhrRequest('GET', '/api/status?live=1', null, 7000, function (status, data, err) {
      S.statusBusy = false;
      if (status === 401 || (data && data.pairRequired)) { handleAuthLost(); return; }
      if (status === 200 && data && data.status && typeof data.status === 'object') {
        S.apiStatus = data.status;
        S.apiStatusAt = Date.now();
        S.statusAt = S.apiStatusAt;
        S.statusFail = 0;
      } else if (status !== 200) {
        S.statusFail++;
      }
      if (S.welcomed) renderMonitor();
    });
  }

  function pollState() {
    if (S.stateBusy || !S.welcomed) return;
    S.stateBusy = true;
    xhrRequest('GET', '/api/state?light=1', null, 7000, function (status, data, err) {
      S.stateBusy = false;
      if (status === 401 || (data && data.pairRequired)) { handleAuthLost(); return; }
      if (status === 200 && data) applyStateData(data, false);
    });
  }

  function applyStateData(data, isBoot) {
    if (!data || typeof data !== 'object') return;
    if (!S.state) S.state = {};
    if (data.server && typeof data.server === 'object') S.state.server = data.server;
    if (Object.prototype.toString.call(data.devices) === '[object Array]') S.state.devices = data.devices;
    if (typeof data.primaryDevice !== 'undefined') S.state.primaryDevice = data.primaryDevice;
    if (data.settings && typeof data.settings === 'object') {
      S.serverSettings = mergeCfg({}, data.settings);
      S.cfg = effectiveCfg();
      applyMonitorConfig();
    }
    renderAll();
    addEvent(isBoot ? 'state:boot' : 'state:poll');
  }

  function startDataTimers() {
    stopDataTimers();
    if (S.transport === 'poll') {
      S.telemetryTimer = setInterval(sendTelemetry, 5000);
      return;
    }
    S.statusTimer = setInterval(pollStatus, 2000);
    S.stateTimer = setInterval(pollState, 5000);
    S.telemetryTimer = setInterval(sendTelemetry, 5000);
    pollStatus();
    pollState();
  }

  function stopDataTimers() {
    if (S.statusTimer) { clearInterval(S.statusTimer); S.statusTimer = null; }
    if (S.stateTimer) { clearInterval(S.stateTimer); S.stateTimer = null; }
    if (S.telemetryTimer) { clearInterval(S.telemetryTimer); S.telemetryTimer = null; }
  }

  function handleAuthLost() {
    if (S.authBusy || S.pairBusy || S.view === 'pair' || S.view === 'offline') return;
    S.authBusy = true;
    S.reauthTries++;
    var code = S.savedCode;
    var tries = S.reauthTries;
    addEvent('auth:lost');
    stopPolling();
    closeWsSilent();
    S.welcomed = false;
    S.wsOpen = false;
    stopDataTimers();
    if (S.speakerOn) { S.speakerOn = false; clearAudioBuffer(); renderSpeaker(); }
    S.authBusy = false;
    if (code && code.length === 4 && tries <= 2) {
      S.pairFailMsg = T('pair_err_expired');
      toast(T('toast_auth'));
      doPairAndConnect(code, true);
    } else {
      showPair('', T('pair_err_expired'));
    }
  }

  function sendTelemetry() {
    if (!S.welcomed) return;
    var payload = { type: 'telemetry' };
    if (W.navigator && typeof W.navigator.getBattery === 'function') {
      try {
        var p = W.navigator.getBattery();
        if (p && typeof p.then === 'function') {
          p.then(function (b) {
            if (!S.welcomed) return;
            var pct = (b && isNum(b.level)) ? Number(b.level) * 100 : NaN;
            if (!isNaN(pct) && isFinite(pct)) {
              payload.battery = { level: Math.max(0, Math.min(100, Math.round(pct))), charging: !!b.charging };
              S.battery = b;
              hookBattery(b);
            } else {
              payload.batteryNote = T('telemetry_no_batt');
            }
            send(payload);
          }, function () {
            if (!S.welcomed) return;
            payload.batteryNote = T('telemetry_no_batt');
            send(payload);
          });
          return;
        }
      } catch (e) {}
    }
    payload.batteryNote = T('telemetry_no_batt');
    send(payload);
  }

  function hookBattery(b) {
    if (S.batteryHooked || !b || typeof b.addEventListener !== 'function') return;
    S.batteryHooked = true;
    try {
      b.addEventListener('levelchange', function () { sendTelemetry(); });
      b.addEventListener('chargingchange', function () { sendTelemetry(); });
    } catch (e) {}
  }

  /* ------------------------------------------------------------------ *
   *  profile sync (per-device monitor profile)
   * ------------------------------------------------------------------ */

  function profilePathsGet() {
    var q = '?clientId=' + encodeURIComponent(S.clientId);
    return ['/api/device-profile' + q, '/api/device/profile' + q];
  }

  function getProfile(cb) {
    if (!cidValid(S.clientId)) { cb(null, false); return; }
    requestPaths('GET', profilePathsGet(), null, 6000, function (status, data, err) {
      if (status === 401 || (data && data.pairRequired)) { cb(null, false); handleAuthLost(); return; }
      if (status === 200 && data && data.ok) { cb(data.profile || null, true); return; }
      cb(null, false);
    });
  }

  function refreshProfile() {
    if (!cidValid(S.clientId) || S.profileFetching || !S.profileSupported) return;
    S.profileFetching = true;
    getProfile(function (profile, supported) {
      S.profileFetching = false;
      if (!supported) return;
      S.profileSupported = true;
      S.profile = profile || null;
      if (S.welcomed) {
        S.cfg = effectiveCfg();
        applyMonitorConfig();
        renderMonitor();
      }
      addEvent('profile:refresh ' + (profile ? 'hit' : 'none'));
    });
  }

  function fetchProfileFallback() {
    if (!cidValid(S.clientId)) return;
    getProfile(function (profile, supported) {
      if (!supported) { S.profileSupported = false; addEvent('profile:unsupported'); return; }
      S.profileSupported = true;
      S.profile = profile || null;
      if (S.welcomed) {
        S.cfg = effectiveCfg();
        applyMonitorConfig();
        renderMonitor();
      }
      addEvent('profile:fallback ' + (profile ? 'hit' : 'none'));
    });
  }

  function syncProfile(cfg) {
    var cid = S.clientId;
    if (!cidValid(cid)) { toast(T('toast_saved_local')); return; }
    var body = JSON.stringify({ clientId: cid, name: S.name || '设备', os: detectOS(), settings: cfg });
    var paths = (S.profileSupported === false)
      ? ['/api/device/profile', '/api/device-profile']
      : ['/api/device-profile', '/api/device/profile'];
    addEvent('profile:save');
    requestPaths('POST', paths, body, 8000, function (status, data, err) {
      if (status === 401 || (data && data.pairRequired)) {
        toast(T('toast_saved_local'));
        handleAuthLost();
        return;
      }
      if (status === 200 && data && data.ok && data.profile) {
        S.profile = data.profile;
        S.profileSupported = true;
        S.pending = null;
        removeLS(LS.pending);
        S.cfg = effectiveCfg();
        applyMonitorConfig();
        renderMonitor();
        toast(T('toast_saved_sync'));
        addEvent('profile:synced');
        return;
      }
      var msg = (data && data.error) ? String(data.error) : T('save_fail');
      if (msg.length > 36) msg = msg.slice(0, 36) + '…';
      toast(msg + ' · ' + T('toast_saved_local'));
      addEvent('profile:local-only ' + (status || err || ''));
    });
  }

  /* ------------------------------------------------------------------ *
   *  rendering: connection / hero / battery / monitor
   * ------------------------------------------------------------------ */

  function updateHeroDev() {
    var os = detectOS();
    var txt = fmtT('dev_line', S.name || '设备', osLabel(os));
    if (S.deviceId) txt += fmtT('dev_id', shortId(S.deviceId));
    setText('hero-dev', txt);
  }

  function updateBanner() {
    var b = byId('banner');
    var txt = '';
    if (S.view === 'main') {
      if (S.kicked) txt = T('banner_kicked');
      else if (S.conn === 'reconnecting') txt = T('banner_reconnecting');
      else if (S.conn === 'offline' || S.conn === 'pair') txt = T('banner_offline');
    }
    if (txt) {
      setText('banner-text', txt);
      addClass(b, 'show');
    } else {
      setText('banner-text', '');
      removeClass(b, 'show');
    }
  }

  function updateConnUI() {
    var dot = byId('conn-dot');
    var txt = '';
    var cls = 'dot';
    if (S.conn === 'connected') { txt = T('conn_connected'); cls = 'dot ok'; }
    else if (S.conn === 'connecting') { txt = T('conn_connecting'); cls = 'dot wait'; }
    else if (S.conn === 'reconnecting') { txt = T('conn_reconnecting'); cls = 'dot wait'; }
    else if (S.conn === 'offline') { txt = T('conn_offline'); cls = 'dot bad'; }
    else if (S.conn === 'pair') { txt = T('conn_offline'); cls = 'dot'; }
    else { txt = T('conn_connecting'); cls = 'dot wait'; }
    if (dot) dot.className = cls;
    setText('conn-text', txt);
    setText('pc-name', S.pcName ? fmtT('pc_prefix', S.pcName) : '');
    var sub = '';
    if (S.conn === 'connected') sub = fmtT('conn_sub_connected', shortId(S.deviceId || ''));
    else if (S.conn === 'reconnecting') sub = fmtT('conn_sub_reconn', String(S.reconnects || 1));
    else if (S.conn === 'connecting' || S.conn === 'boot') sub = T('conn_connecting');
    else sub = T('conn_sub_offline');
    setText('conn-sub', sub);
    updateHeroDev();
    updateBanner();
  }

  function findDevice(id, devs) {
    if (id == null || id === '') return null;
    for (var i = 0; i < devs.length; i++) {
      if (devs[i] && String(devs[i].id) === String(id)) return devs[i];
    }
    return null;
  }

  function selfDevice() {
    var devs = (S.state && Object.prototype.toString.call(S.state.devices) === '[object Array]') ? S.state.devices : [];
    var me = findDevice(S.deviceId, devs);
    if (!me) {
      var pid = S.state ? S.state.primaryDevice : null;
      if (pid != null) me = findDevice(pid, devs);
    }
    if (!me) {
      for (var i = 0; i < devs.length; i++) {
        if (devs[i] && devs[i].battery && isNum(devs[i].battery.level)) { me = devs[i]; break; }
      }
    }
    return me || null;
  }

  function renderBatteryChip() {
    var me = selfDevice();
    var txt = T('batt_chip_none');
    if (me && me.battery && isNum(me.battery.level)) {
      var lvl = Math.round(Number(me.battery.level));
      txt = me.battery.charging ? fmtT('batt_chip_chg', lvl + '%') : fmtT('batt_chip', lvl + '%');
    }
    setText('hero-batt', txt);
  }

  function fmtNet(v) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (isNaN(n) || !isFinite(n)) return '—';
    if (n >= 100) return (n / 1024).toFixed(1) + ' GB/s';
    if (n >= 1) return n.toFixed(1) + ' MB/s';
    return Math.round(n * 1024) + ' KB/s';
  }

  function formatUptime(sec) {
    if (sec == null || sec === '') return '—';
    var n = Number(sec);
    if (isNaN(n) || !isFinite(n) || n < 0) return '—';
    var t = Math.floor(n);
    var d = Math.floor(t / 86400);
    var h = Math.floor((t % 86400) / 3600);
    var m = Math.floor((t % 3600) / 60);
    var s = t % 60;
    if (d > 0) return fmtT('up_d', d, h);
    if (h > 0) return fmtT('up_h', h, m);
    if (m > 0) return fmtT('up_m', m, s);
    return fmtT('up_s', s);
  }

  function fmtMonDate(d) {
    var meta = DATE_META[S.lang] || DATE_META.en;
    var wd = meta.wd[d.getDay()] || '';
    var y = d.getFullYear();
    var mo = d.getMonth() + 1;
    var da = d.getDate();
    if (meta.fmt === 0) return y + '年' + mo + '月' + da + '日 周' + wd;
    if (meta.fmt === 1) return y + '年' + mo + '月' + da + '日 週' + wd;
    if (meta.fmt === 2) return y + '-' + pad2(mo) + '-' + pad2(da) + ' ' + wd;
    if (meta.fmt === 3) return y + '年' + mo + '月' + da + '日 (' + wd + ')';
    return y + '-' + pad2(mo) + '-' + pad2(da) + ' (' + wd + ')';
  }

  function fmtClock(d) {
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function renderFps(st) {
    var fps = (st && st.fps && typeof st.fps === 'object') ? st.fps : {};
    var cfg = fpsCfgFrom(S.cfg);
    var stateName = fps.state || 'no_game';
    var text;
    if (stateName === 'running' && fps.fps != null && isNum(fps.fps)) {
      text = Number(fps.fps).toFixed(1) + ' FPS';
      if (cfg.style === 'custom' && cfg.enabled && trimStr(cfg.active)) text += ' ' + trimStr(cfg.active);
    } else if (stateName === 'running') {
      text = (cfg.style === 'custom' && cfg.enabled && trimStr(cfg.active))
        ? trimStr(cfg.active) : (fpsWordFor(cfg, 'probing') || 'STANDBY');
    } else if (stateName === 'error') {
      text = fpsWordFor(cfg, 'blocked') || 'SHIELDED';
    } else {
      text = fpsWordFor(cfg, stateName);
      if (!text) text = 'STANDBY';
    }
    setText('mon-fps', text);
    var sub = fps.game || fps.detail || '—';
    setText('mon-fps-sub', sub);
  }

  function applyMonitorVisibility() {
    var card = byId('mon-card');
    if (!S.monitorOn && S.monFull) {
      S.monFull = false;
      if (card) {
        removeClass(card, 'full');
        card.style.width = '';
        card.style.height = '';
      }
      try { D.body.style.overflow = ''; } catch (e) {}
      addEvent('monitor:full off');
    }
    if (card) card.style.display = S.monitorOn ? '' : 'none';
  }

  function renderMonFullBtn() {
    var btn = byId('btn-mon-full');
    if (!btn) return;
    var key = S.monFull ? 'mon_exit_full' : 'mon_full';
    btn.setAttribute('data-i18n', key);
    btn.setAttribute('aria-pressed', S.monFull ? 'true' : 'false');
    setText(btn, T(key));
  }

  function setMonFull(on) {
    on = !!on;
    if (on && !S.monitorOn) {
      toast(T('toast_monitor_off'));
      return;
    }
    var card = byId('mon-card');
    if (!card) return;
    S.monFull = on;
    toggleClass(card, 'full', on);
    if (on) {
      card.style.width = winW() + 'px';
      card.style.height = winH() + 'px';
    } else {
      card.style.width = '';
      card.style.height = '';
    }
    try { D.body.style.overflow = on ? 'hidden' : ''; } catch (e) {}
    try { W.scrollTo(0, 0); } catch (e2) {}
    renderMonFullBtn();
    applyMonitorConfig();
    renderMonitor();
    addEvent('monitor:full ' + (on ? 'on' : 'off'));
  }

  function applyMonitorConfig() {
    var c = monitorCfgFrom(S.cfg);
    var el = byId('monitor');
    if (el) {
      var cls = 'mon-grid';
      if (c.layout === 'list') cls += ' list';
      if (c.align === 'center') cls += ' align-center';
      else if (c.align === 'right') cls += ' align-right';
      el.className = cls;
    }
    var w = winW();
    var size;
    if (S.monFull) {
      size = Math.round(c.fontSize);
      if (size < 16) size = 16;
      if (size > 72) size = 72;
    } else {
      size = Math.round(c.fontSize * 0.66);
      if (w < 360) size = Math.round(size * 0.9);
      if (size < 14) size = 14;
      if (size > 38) size = 38;
    }
    for (var i = 0; i < FIELD_LIST.length; i++) {
      var f = FIELD_LIST[i];
      /* battery 单元的 DOM id 是 cell-batt（与 mon-batt 一致），其余是 cell-<field> */
      var cellName = (f === 'battery') ? 'batt' : f;
      var cell = byId('cell-' + cellName);
      if (cell) toggleClass(cell, 'hidden', c.fields.indexOf(f) < 0);
      var mv = byId('mon-' + f);
      if (mv) {
        mv.style.color = c.color;
        mv.style.fontSize = size + 'px';
      }
    }
    var view = byId('view-main');
    var card = byId('mon-card');
    var hero = byId('hero');
    var actions = byId('actions-card');
    var footer = byId('footer');
    if (view && card && hero && actions && footer) {
      if (c.position === 'top') view.insertBefore(card, hero);
      else if (c.position === 'bottom') view.insertBefore(card, footer);
      else view.insertBefore(card, actions);
    }
    applyMonitorVisibility();
  }

  function updateMonNote(st) {
    var note = '';
    var fields = parseFields(S.cfg.monitorFields);
    var offline = (S.conn === 'reconnecting' || S.conn === 'offline' || S.conn === 'pair');
    if (!fields.length) note = T('mon_empty');
    else if (!st) note = offline ? T('mon_stale') : T('mon_wait');
    else if (offline) note = T('mon_stale');
    var el = byId('mon-note');
    if (note) {
      setText(el, note);
      addClass(el, 'show');
    } else {
      setText(el, '');
      removeClass(el, 'show');
    }
  }

  function renderMonitor() {
    var now = new Date();
    setText('mon-date', fmtMonDate(now));
    setText('mon-ts', fmtClock(now));
    var st = currentStatus();
    var cfg = monitorCfgFrom(S.cfg);
    var cpu = (st && st.cpu && typeof st.cpu === 'object') ? st.cpu : null;
    var gpu = (st && st.gpu && typeof st.gpu === 'object') ? st.gpu : null;
    var ram = (st && st.ram && typeof st.ram === 'object') ? st.ram : null;
    var net = (st && st.net && typeof st.net === 'object') ? st.net : null;

    if (cpu && isNum(cpu.temp)) setText('mon-cpu', Number(cpu.temp).toFixed(1) + '°C');
    else setText('mon-cpu', '--°C');
    setText('mon-cpu-sub', T('load_prefix') + ((cpu && isNum(cpu.load)) ? Number(cpu.load).toFixed(1) : '--') + '%');

    if (gpu && isNum(gpu.temp)) setText('mon-gpu', Number(gpu.temp).toFixed(1) + '°C');
    else setText('mon-gpu', '--°C');
    setText('mon-gpu-sub', T('load_prefix') + ((gpu && isNum(gpu.load)) ? Number(gpu.load).toFixed(1) : '--') + '%');

    if (ram && isNum(ram.load)) setText('mon-ram', Number(ram.load).toFixed(0) + '%');
    else setText('mon-ram', '--%');
    if (ram && isNum(ram.used) && isNum(ram.total)) {
      setText('mon-ram-sub', Number(ram.used).toFixed(1) + '/' + Number(ram.total).toFixed(1) + 'GB');
    } else {
      setText('mon-ram-sub', '--/--GB');
    }

    setText('mon-net', (net && net.down != null) ? '↓ ' + fmtNet(net.down) : '—');
    setText('mon-net-sub', '↑ ' + (net ? fmtNet(net.up) : '—'));

    var fans = (st && Object.prototype.toString.call(st.fans) === '[object Array]') ? st.fans : [];
    var fanNames = [];
    var fanRpms = [];
    for (var fi = 0; fi < fans.length; fi++) {
      var fan = fans[fi];
      if (!fan || typeof fan !== 'object') continue;
      fanNames.push(String(fan.name == null ? ('#' + (fi + 1)) : fan.name));
      fanRpms.push((fan.rpm != null && isNum(fan.rpm)) ? String(Math.round(Number(fan.rpm))) : '—');
    }
    if (fanRpms.length) {
      setText('mon-fans', fanRpms.join('/'));
      setText('mon-fans-sub', 'RPM · ' + fanNames.join(' / '));
    } else {
      setText('mon-fans', '—');
      setText('mon-fans-sub', '—');
    }

    var clocks = (cpu && Object.prototype.toString.call(cpu.clocks) === '[object Array]') ? cpu.clocks : [];
    var clkNames = [];
    var clkMhz = [];
    for (var ci = 0; ci < clocks.length; ci++) {
      var ck = clocks[ci];
      if (!ck || typeof ck !== 'object') continue;
      if (ck.mhz == null || !isNum(ck.mhz) || Number(ck.mhz) <= 0) continue;
      clkNames.push(String(ck.name == null ? '' : ck.name));
      clkMhz.push(String(Math.round(Number(ck.mhz))));
    }
    if (clkMhz.length) {
      setText('mon-clocks', clkMhz[0] + ' MHz');
      setText('mon-clocks-sub', clkNames.join(' / ').replace(new RegExp('^\\s+|\\s+$', 'g'), '') || '—');
    } else {
      setText('mon-clocks', '—');
      setText('mon-clocks-sub', '—');
    }

    renderFps(st);

    /* battery: source configurable; phone = this device / primary / first readable */
    var bat = null;
    var batNote = '';
    if (cfg.batterySource === 'pc') {
      bat = st && st.pcBattery && typeof st.pcBattery === 'object' ? st.pcBattery : null;
      if (bat && isNum(bat.level)) batNote = T('batt_pc');
      else if (st) batNote = T('batt_none');
    } else {
      var me = selfDevice();
      bat = me && me.battery && typeof me.battery === 'object' ? me.battery : null;
      if (bat && isNum(bat.level)) batNote = T('batt_phone');
      else if (me && me.batteryNote) batNote = String(me.batteryNote);
      else if (me) batNote = T('batt_unread');
    }
    if (bat && isNum(bat.level)) {
      setText('mon-batt', Math.round(Number(bat.level)) + '%' + (bat.charging ? ' ⚡' : ''));
    } else {
      setText('mon-batt', '—');
    }
    setText('mon-batt-sub', batNote || '—');

    var up = (S.state && S.state.server) ? S.state.server.uptime : null;
    setText('mon-uptime', formatUptime(up));
    setText('mon-uptime-sub', T('uptime_sub'));

    updateMonNote(st);
  }

  function renderAll() {
    updateConnUI();
    renderBatteryChip();
    renderMonitor();
  }

  function renderVol() {
    var v = Math.round((Number(S.vol) || 0) * 100);
    if (v < 0) v = 0;
    if (v > 100) v = 100;
    var el = byId('vol');
    if (el && String(el.value) !== String(v)) el.value = String(v);
    setText('vol-val', v + '%');
  }

  /* ------------------------------------------------------------------ *
   *  speaker / PCM audio  (Web Audio ScriptProcessor, ES5)
   *
   * The server sends int16le stereo PCM at 48 kHz.  On a normal WebSocket we
   * receive it in binary frames; on the HTTPS-poll fallback (iPhone 5c / iOS
   * 10.3) we pull /api/audio/pcm with XHR.  Both paths feed the same queue.
   * This avoids <audio>, whose media engine on old iOS rejects self-signed
   * certificates even after Safari accepted the page certificate.
   * ------------------------------------------------------------------ */

  function audioSupported() {
    return !!(W.AudioContext || W.webkitAudioContext);
  }

  function audioPcmUrl(seq) {
    var ts = (new Date()).getTime();
    var tok = S.audioToken ? ('&token=' + encodeURIComponent(S.audioToken)) : '';
    var aft = (seq != null) ? ('&after=' + encodeURIComponent(String(seq))) : '';
    return '/api/audio/pcm?t=' + ts + aft + tok;
  }

  function audioRate() {
    return 48000;
  }

  function sendAudioMode() {
    if (!S.welcomed) return;
    if (S.transport === 'poll') return;
    if (S.audioSentRate === 48000) return;
    if (send({ type: 'audio-mode', mode: 'pcm', rate: 48000 })) {
      S.audioSentRate = 48000;
      addEvent('audio-mode 48000');
    }
  }

  function pushFeatures() {
    if (!S.welcomed) return;
    send({
      type: 'features',
      features: {
        mic: false,
        speaker: !!S.speakerOn,
        cam: false,
        monitor: !!S.monitorOn,
        wakelock: !!S.wakeOn
      }
    });
  }

  function makeProcessor(ctx) {
    var sizes = [1024, 2048, 4096];
    for (var i = 0; i < sizes.length; i++) {
      var p = null;
      try {
        if (typeof ctx.createScriptProcessor === 'function') {
          p = ctx.createScriptProcessor(sizes[i], 1, 2);
        }
      } catch (e1) { p = null; }
      if (!p) {
        try {
          if (typeof ctx.createJavaScriptNode === 'function') {
            p = ctx.createJavaScriptNode(sizes[i], 1, 2);
          }
        } catch (e2) { p = null; }
      }
      if (p) return p;
    }
    return null;
  }

  function initAudio() {
    if (S.audio && S.audio.ctx) return true;
    if (S.audio && S.audio.failed) return false;
    var Ctor = W.AudioContext || W.webkitAudioContext;
    if (!Ctor) { addEvent('audio:no-webaudio'); return false; }
    var ctx = null;
    try { ctx = new Ctor(); } catch (e) { ctx = null; }
    if (!ctx) {
      S.audio = { failed: true };
      addEvent('audio:create-fail');
      return false;
    }
    var proc = makeProcessor(ctx);
    if (!proc) {
      try { if (typeof ctx.close === 'function') ctx.close(); } catch (e1) {}
      S.audio = { failed: true };
      addEvent('audio:no-processor');
      return false;
    }
    var A = {
      ctx: ctx,
      proc: proc,
      el: null,
      rate: 48000,
      frames: 0,
      queuedFrames: 0,
      inSamples: 0,
      txSamples: 0,
      unlocked: false,
      playing: false,
      streaming: false,
      error: false,
      startedAt: Date.now(),
      queue: [],
      curL: null,
      curR: null,
      curLen: 0,
      curPos: 0,
      ratio: 48000 / (Number(ctx.sampleRate) || 48000),
      underruns: 0,
      procCalls: 0,
      dropped: 0,
      pullGen: 0,
      pullTimer: null,
      pullXhr: null,
      pullFails: 0,
      driver: null
    };
    S.audio = A;

    proc.onaudioprocess = function (ev) {
      var out = ev && ev.outputBuffer;
      if (!out) return;
      A.procCalls++;
      var n = 0;
      try { n = out.length; } catch (e) { return; }
      var lo = null;
      var ro = null;
      try {
        lo = out.getChannelData(0);
        if ((out.numberOfChannels || 2) > 1) ro = out.getChannelData(1);
      } catch (e1) { return; }
      if (!lo) return;
      var v = (typeof S.vol === 'number' && isFinite(S.vol)) ? S.vol : 0.8;
      if (v < 0) v = 0;
      if (v > 1) v = 1;
      var starved = false;
      for (var i = 0; i < n; i++) {
        while (A.curPos >= A.curLen) {
          if (A.queue.length) {
            var nx = A.queue.shift();
            A.curPos -= A.curLen;
            A.queuedFrames = Math.max(0, (A.queuedFrames || 0) - nx.len);
            A.curL = nx.l;
            A.curR = nx.r;
            A.curLen = nx.len;
          } else {
            A.curL = null;
            A.curR = null;
            A.curLen = 0;
            A.curPos = 0;
            break;
          }
        }
        if (!A.curL || A.curLen <= 0) {
          lo[i] = 0;
          if (ro) ro[i] = 0;
          starved = true;
          continue;
        }
        var idx = Math.floor(A.curPos);
        if (idx < 0) idx = 0;
        if (idx >= A.curLen) idx = A.curLen - 1;
        var frac = A.curPos - idx;
        var j = (idx + 1 < A.curLen) ? (idx + 1) : idx;
        var l = A.curL[idx] + (A.curL[j] - A.curL[idx]) * frac;
        var r = A.curR[idx] + (A.curR[j] - A.curR[idx]) * frac;
        lo[i] = l * v;
        if (ro) ro[i] = r * v;
        A.curPos += A.ratio;
      }
      if (starved) A.underruns++;
      if (!A.playing && A.unlocked && A.streaming) A.playing = true;
    };

    try { proc.connect(ctx.destination); } catch (e2) { addEvent('audio:connect-fail'); }
    try {
      var zero = ctx.createBuffer(1, 1, ctx.sampleRate || 44100);
      var drv = ctx.createBufferSource();
      drv.buffer = zero;
      try { drv.loop = true; } catch (e3) {}
      drv.connect(proc);
      if (typeof drv.start === 'function') drv.start(0);
      else if (typeof drv.noteOn === 'function') drv.noteOn(0);
      A.driver = drv;
    } catch (e4) { addEvent('audio:driver-fail'); }

    addEvent('audio:created');
    return true;
  }

  /* iOS 6 starts Web Audio muted until a BufferSource is started inside a
   * real user gesture.  iOS 9+ needs touchend; we call this from touchstart
   * and click (and from the speaker button itself).  Creating the context
   * directly inside the button tap is the most reliable unlock. */
  function unlockAudio(gesture) {
    var A = S.audio;
    if (!A || !A.ctx) return false;
    try {
      if (A.ctx.state === 'suspended' && typeof A.ctx.resume === 'function') {
        try { A.ctx.resume(); } catch (e0) {}
      }
    } catch (e00) {}
    if (gesture === false) return !!A.unlocked;
    if (!A.unlocked) {
      try {
        var buf = A.ctx.createBuffer(1, 1, A.ctx.sampleRate || 44100);
        var src = A.ctx.createBufferSource();
        src.buffer = buf;
        try { src.connect(A.ctx.destination); } catch (e1) {}
        if (typeof src.start === 'function') src.start(0);
        else if (typeof src.noteOn === 'function') src.noteOn(0);
        A.unlocked = true;
        addEvent('audio:unlocked');
      } catch (e2) {
        A.unlocked = false;
        addEvent('audio:unlock-fail');
      }
    }
    if (A.unlocked && S.speakerOn) {
      if (A.streaming) A.playing = true;
      renderSpeaker();
    }
    return !!A.unlocked;
  }

  function binaryToBuffer(s) {
    var n = s.length;
    var buf = new ArrayBuffer(n);
    var u = new Uint8Array(buf);
    for (var i = 0; i < n; i++) u[i] = s.charCodeAt(i) & 0xff;
    return buf;
  }

  function startPcmPullOnce(gen) {
    var A = S.audio;
    if (!A || !A.ctx || A.pullGen !== gen || !S.speakerOn) return;
    var xhr;
    try { xhr = new XMLHttpRequest(); } catch (e) { A.error = true; A.playing = false; renderSpeaker(); return; }
    A.pullXhr = xhr;
    try {
      xhr.open('GET', audioPcmUrl(A.pcmSeq), true);
      try { xhr.responseType = 'arraybuffer'; } catch (e1) {
        try { xhr.overrideMimeType('text/plain; charset=x-user-defined'); } catch (e2) {}
      }
    } catch (e3) {
      if (A.pullXhr === xhr) A.pullXhr = null;
      A.error = true; A.playing = false; renderSpeaker();
      return;
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      if (A.pullXhr !== xhr) return;
      A.pullXhr = null;
      if (A.pullGen !== gen || !S.speakerOn) return;
      var st = 0;
      try { st = xhr.status; } catch (e4) {}
      var resp = null;
      try { resp = xhr.response; } catch (e5) { resp = null; }
      if (resp == null) { try { resp = xhr.responseText; } catch (e5b) { resp = null; } }
      if (typeof resp === 'string') {
        try { resp = binaryToBuffer(resp); } catch (e6) { resp = null; }
      }
      if (st === 200 && resp && resp.byteLength) {
        try {
          var hs = xhr.getResponseHeader('X-Audio-Seq');
          if (hs != null && hs !== '') {
            var hseq = parseInt(hs, 10);
            if (hseq >= 0) A.pcmSeq = hseq;
          }
        } catch (e4b) {}
        feedPcm(resp);
        A.pullFails = 0;
      } else if (st === 401 || st === 403) {
        A.error = true; A.playing = false; renderSpeaker();
        addEvent('audio:pull-auth');
        return;
      } else if (st && st >= 400) {
        A.error = true; A.playing = false; renderSpeaker();
        addEvent('audio:pull-error ' + st);
        return;
      } else {
        A.pullFails = (A.pullFails || 0) + 1;
      }
      var delay = A.pullFails ? 100 : 0;
      A.pullTimer = setTimeout(function () {
        A.pullTimer = null;
        if (A.pullGen === gen && S.speakerOn) startPcmPullOnce(gen);
      }, delay);
    };
    try {
      xhr.send(null);
    } catch (e7) {
      if (A.pullXhr === xhr) A.pullXhr = null;
      A.pullFails = (A.pullFails || 0) + 1;
      A.pullTimer = setTimeout(function () {
        A.pullTimer = null;
        if (A.pullGen === gen && S.speakerOn) startPcmPullOnce(gen);
      }, 100);
    }
  }

  function startPcmPull() {
    var A = S.audio;
    if (!A || !A.ctx) return;
    A.pullGen++;
    A.pcmSeq = null;
    if (A.pullTimer) { clearTimeout(A.pullTimer); A.pullTimer = null; }
    if (A.pullXhr) {
      try { A.pullXhr.abort(); } catch (e) {}
      A.pullXhr = null;
    }
    startPcmPullOnce(A.pullGen);
  }

  function startAudioStream(gesture) {
    if (!initAudio()) return false;
    var A = S.audio;
    A.error = false;
    A.streaming = true;
    A.playing = false;
    unlockAudio(gesture);
    if (S.transport === 'poll') {
      startPcmPull();
    } else {
      sendAudioMode();
    }
    addEvent('audio:stream ' + S.transport);
    return true;
  }

  function resumeAudio() {
    if (!S.speakerOn) return;
    var A = S.audio;
    if (!A || !A.ctx) return;
    unlockAudio(true);
    if (S.transport === 'poll' && !A.pullXhr && !A.pullTimer) startPcmPull();
  }

  function clearAudioBuffer() {
    var A = S.audio;
    if (!A) return;
    A.pullGen = (A.pullGen || 0) + 1;
    if (A.pullTimer) { clearTimeout(A.pullTimer); A.pullTimer = null; }
    if (A.pullXhr) {
      try { A.pullXhr.abort(); } catch (e) {}
      A.pullXhr = null;
    }
    A.queue = [];
    A.curL = null;
    A.curR = null;
    A.curLen = 0;
    A.curPos = 0;
    A.frames = 0;
    A.queuedFrames = 0;
    A.inSamples = 0;
    A.txSamples = 0;
    A.pcmSeq = null;
    A.playing = false;
    A.streaming = false;
    A.error = false;
    A.reportedPlay = false;
  }

  function feedPcm(data) {
    if (data == null) return;
    var A = S.audio;
    if (!A || !A.ctx || !S.speakerOn) return;
    var buf = data;
    if (typeof buf === 'string') {
      try { buf = binaryToBuffer(buf); } catch (e0) { return; }
    }
    if (buf && buf.buffer && typeof buf.byteLength === 'number'
        && buf.byteLength !== buf.buffer.byteLength) {
      try {
        buf = buf.buffer.slice(buf.byteOffset || 0,
                               (buf.byteOffset || 0) + buf.byteLength);
      } catch (e1) { /* typed view works with Int16Array below */ }
    }
    if (!buf || typeof buf.byteLength !== 'number') return;
    var i16;
    try {
      i16 = new Int16Array(buf);
    } catch (e2) {
      try {
        i16 = new Int16Array(buf.buffer, buf.byteOffset || 0,
                             (buf.byteLength || 0) >> 1);
      } catch (e3) { return; }
    }
    var len = i16.length >> 1;
    if (len <= 0) return;
    var L = new Float32Array(len);
    var R = new Float32Array(len);
    for (var i = 0; i < len; i++) {
      L[i] = i16[i * 2] / 32768.0;
      R[i] = i16[i * 2 + 1] / 32768.0;
    }
    A.queue.push({ l: L, r: R, len: len });
    A.queuedFrames = (A.queuedFrames || 0) + len;
    var ms = 80;
    try {
      var cfgMs = Number(S.serverSettings && S.serverSettings.speakerLatencyMs);
      if (isFinite(cfgMs) && cfgMs >= 20) ms = cfgMs;
    } catch (e4) {}
    var maxLead = Math.max(4, Math.min(20, Math.round(ms / 20) + 2));
    var maxSamples = maxLead * 960;
    while (A.queue.length > 1 && A.queuedFrames > maxSamples) {
      var old = A.queue.shift();
      A.queuedFrames -= old.len;
      A.dropped = (A.dropped || 0) + 1;
    }
    while (A.queue.length > 60) {
      var old2 = A.queue.shift();
      A.queuedFrames -= old2.len;
      A.dropped = (A.dropped || 0) + 1;
    }
    A.frames++;
    A.inSamples += len;
    if (A.unlocked && A.streaming) A.playing = true;
  }

  function renderSpeaker() {
    var btn = byId('btn-speaker');
    var on = !!S.speakerOn;
    if (btn) {
      toggleClass(btn, 'on', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    }
    var txt;
    if (!audioSupported()) txt = T('speaker_unsupported');
    else if (on) {
      var A = S.audio;
      if (!S.welcomed) txt = T('speaker_noconn');
      else if (A && A.playing) txt = T('speaker_on');
      else if (A && A.error) txt = T('speaker_unsupported');
      else if (A && !A.unlocked) txt = T('speaker_resume');
      else txt = T('speaker_wait');
    } else {
      txt = T('speaker_off');
    }
    setText('speaker-state', txt);
  }

  function onSpeakerClick() {
    if (!S.welcomed) {
      toast(T('speaker_noconn'));
      return;
    }
    if (!S.speakerOn) {
      if (!audioSupported()) {
        toast(T('speaker_unsupported'));
        return;
      }
      clearAudioBuffer();
      S.speakerOn = true;
      if (!startAudioStream(true)) {
        S.speakerOn = false;
        clearAudioBuffer();
        renderSpeaker();
        pushFeatures();
        toast(T('speaker_unsupported'));
        return;
      }
      addEvent('speaker:on');
    } else {
      S.speakerOn = false;
      clearAudioBuffer();
      addEvent('speaker:off');
    }
    pushFeatures();
    renderSpeaker();
  }

  function forceSpeakerOff(reason) {
    if (!S.speakerOn) return;
    S.speakerOn = false;
    clearAudioBuffer();
    renderSpeaker();
    addEvent('speaker:force-off ' + (reason || ''));
  }

  /* ------------------------------------------------------------------ *
   *  keep-awake (best effort on iOS 6: tiny muted looping video)
   * ------------------------------------------------------------------ */

  function wakeVideo() {
    return byId('wake-video');
  }

  function wakeFail() {
    if (S.wakeSource !== 'video' && S.wakeSource !== 'wakeLock') return;
    S.wakeOn = false;
    S.wakeSource = '';
    S.wakePlaying = false;
    S.wakeMsg = T('wake_unavail');
    renderWake();
    pushFeatures();
    addEvent('wake:fail');
  }

  function wakeVideoPlaying() {
    if (!S.wakeOn || S.wakeSource !== 'video') return;
    S.wakePlaying = true;
    S.wakeMsg = '';
    renderWake();
    pushFeatures();
    addEvent('wake:video-playing');
  }

  function checkWakeVideo() {
    if (!S.wakeOn || S.wakeSource !== 'video') return;
    var v = wakeVideo();
    if (!v) { wakeFail(); return; }
    if (!v.paused || v.readyState >= 2) {
      wakeVideoPlaying();
    } else {
      wakeFail();
    }
  }

  function startWakeVideo() {
    var v = wakeVideo();
    if (!v || typeof v.play !== 'function') { wakeFail(); return; }
    S.wakeStopping = false;
    S.wakeOn = true;
    S.wakeSource = 'video';
    S.wakeMsg = '';
    S.wakePlaying = false;
    renderWake();
    pushFeatures();
    var p = null;
    try {
      v.muted = true;
      v.setAttribute('muted', 'muted');
      p = v.play();
    } catch (e) { p = null; }
    if (p && typeof p.then === 'function') {
      p.then(function () { wakeVideoPlaying(); }, function () { wakeFail(); });
    }
    if (S.wakeTimer) clearTimeout(S.wakeTimer);
    S.wakeTimer = setTimeout(function () {
      S.wakeTimer = null;
      checkWakeVideo();
    }, 1500);
    addEvent('wake:video-start');
  }

  function startWake() {
    S.wakeStopping = false;
    S.wakeMsg = '';
    if (W.navigator && W.navigator.wakeLock && typeof W.navigator.wakeLock.request === 'function') {
      try {
        var p = W.navigator.wakeLock.request('screen');
        if (p && typeof p.then === 'function') {
          S.wakeOn = true;
          S.wakeSource = 'wakeLock';
          renderWake();
          pushFeatures();
          p.then(function (sentinel) {
            if (!S.wakeOn || S.wakeSource !== 'wakeLock') {
              try { if (sentinel && sentinel.release) sentinel.release(); } catch (e) {}
              return;
            }
            S.wakeSentinel = sentinel;
            S.wakeMsg = '';
            renderWake();
            pushFeatures();
            addEvent('wake:wakelock');
          }, function () {
            if (S.wakeSource === 'wakeLock') {
              S.wakeOn = false;
              S.wakeSource = '';
              S.wakeMsg = '';
              addEvent('wake:wakelock-fail');
              startWakeVideo();
            }
          });
          return;
        }
      } catch (e2) {}
    }
    startWakeVideo();
  }

  function stopWake(msg) {
    S.wakeOn = false;
    S.wakePlaying = false;
    S.wakeStopping = true;
    if (S.wakeTimer) { clearTimeout(S.wakeTimer); S.wakeTimer = null; }
    if (S.wakeSentinel) {
      try { S.wakeSentinel.release(); } catch (e) {}
      S.wakeSentinel = null;
    }
    var v = wakeVideo();
    if (v) {
      try { v.pause(); } catch (e2) {}
    }
    setTimeout(function () { S.wakeStopping = false; }, 80);
    S.wakeSource = '';
    S.wakeMsg = msg || '';
    renderWake();
    pushFeatures();
    addEvent('wake:stop');
  }

  function toggleWake() {
    if (S.wakeOn) stopWake('');
    else startWake();
  }

  function renderWake() {
    var btn = byId('btn-wake');
    var on = !!S.wakeOn;
    if (btn) {
      toggleClass(btn, 'on', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    }
    var st;
    if (on) st = (S.wakeSource === 'wakeLock') ? T('wake_lock') : T('wake_on');
    else st = S.wakeMsg || T('wake_off');
    setText('wake-state', st);
    setText('wake-hint', on ? T('wake_hint_on') : T('wake_hint'));
  }

  /* ------------------------------------------------------------------ *
   *  blackout
   * ------------------------------------------------------------------ */

  function boClockText() {
    var d = new Date();
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  function revealBoUi() {
    if (!S.blackout) return;
    var bo = byId('blackout');
    addClass(bo, 'show-ui');
    if (S.boUiTimer) clearTimeout(S.boUiTimer);
    S.boUiTimer = setTimeout(function () {
      S.boUiTimer = null;
      if (S.blackout) removeClass(byId('blackout'), 'show-ui');
    }, 3200);
  }

  function enterBlackout() {
    if (S.blackout) return;
    if (S.monFull) setMonFull(false);
    S.blackout = true;
    try { S.scrollY = W.pageYOffset || D.documentElement.scrollTop || D.body.scrollTop || 0; } catch (e) { S.scrollY = 0; }
    var bo = byId('blackout');
    if (!bo) { S.blackout = false; return; }
    bo.style.width = winW() + 'px';
    bo.style.height = winH() + 'px';
    addClass(bo, 'show');
    addClass(bo, 'show-ui');
    bo.setAttribute('aria-hidden', 'false');
    try { D.body.style.overflow = 'hidden'; } catch (e2) {}
    try { W.scrollTo(0, 0); } catch (e3) {}
    setText('bo-clock', boClockText());
    if (S.boUiTimer) clearTimeout(S.boUiTimer);
    S.boUiTimer = setTimeout(function () {
      S.boUiTimer = null;
      if (S.blackout) removeClass(byId('blackout'), 'show-ui');
    }, 3200);
    addEvent('blackout:on');
  }

  function exitBlackout() {
    if (!S.blackout) return;
    S.blackout = false;
    var bo = byId('blackout');
    if (bo) {
      removeClass(bo, 'show');
      removeClass(bo, 'show-ui');
      bo.setAttribute('aria-hidden', 'true');
    }
    if (S.boUiTimer) { clearTimeout(S.boUiTimer); S.boUiTimer = null; }
    try { D.body.style.overflow = ''; } catch (e) {}
    try { W.scrollTo(0, S.scrollY || 0); } catch (e2) {}
    addEvent('blackout:off');
  }

  /* ------------------------------------------------------------------ *
   *  monitor settings sheet
   * ------------------------------------------------------------------ */

  function swatchEls() {
    var out = [];
    eachSel('#swatches .swatch', function (el) { out.push(el); });
    return out;
  }

  function markSwatch(color) {
    var want = String(color || '').toLowerCase();
    var list = swatchEls();
    for (var i = 0; i < list.length; i++) {
      toggleClass(list[i], 'on', String(list[i].getAttribute('data-color') || '').toLowerCase() === want);
    }
  }

  function markSeg(containerId, attr, value) {
    var box = byId(containerId);
    if (!box) return;
    var kids = box.childNodes;
    var want = String(value);
    for (var i = 0; i < kids.length; i++) {
      var el = kids[i];
      if (!el || el.nodeType !== 1) continue;
      if (String(el.getAttribute('data-' + attr)) === want) addClass(el, 'on');
      else removeClass(el, 'on');
    }
  }

  function sheetBox(field) {
    var box = byId('set-fields');
    if (!box) return null;
    var inputs = box.getElementsByTagName('input');
    for (var i = 0; i < inputs.length; i++) {
      if (inputs[i].getAttribute('data-field') === field) return inputs[i];
    }
    return null;
  }

  function cbVal(id) {
    var el = byId(id);
    return !!(el && el.checked);
  }

  function inputVal(id) {
    var el = byId(id);
    return el ? String(el.value == null ? '' : el.value) : '';
  }

  function fitSheet() {
    var panel = byId('sheet-panel');
    if (!panel) return;
    var h = Math.round(winH() * 0.86);
    if (h < 200) h = 200;
    panel.style.height = h + 'px';
  }

  function fillSheet() {
    var c = monitorCfgFrom(S.cfg);
    var f = fpsCfgFrom(S.cfg);
    S.draft = {
      color: c.color,
      fontSize: c.fontSize,
      layout: c.layout,
      position: c.position,
      align: c.align,
      battery: c.batterySource
    };
    for (var i = 0; i < FIELD_LIST.length; i++) {
      var box = sheetBox(FIELD_LIST[i]);
      if (box) box.checked = c.fields.indexOf(FIELD_LIST[i]) >= 0;
    }
    markSwatch(c.color);
    markSeg('seg-font', 'font', String(c.fontSize));
    markSeg('seg-layout', 'layout', c.layout);
    markSeg('seg-pos', 'pos', c.position);
    markSeg('seg-align', 'align', c.align);
    markSeg('seg-batt', 'batt', c.batterySource);
    var sel = byId('set-fps-style');
    if (sel) sel.value = f.style;
    var ce = byId('set-fps-custom-enabled');
    if (ce) ce.checked = (f.style === 'custom');
    var setCb = function (id, v) { var el = byId(id); if (el) el.checked = !!v; };
    var setVal = function (id, v) { var el = byId(id); if (el) el.value = v; };
    setCb('set-fps-nogame-enabled', f.noGameEnabled);
    setCb('set-fps-probing-enabled', f.probingEnabled);
    setCb('set-fps-blocked-enabled', f.blockedEnabled);
    setVal('set-fps-nogame', f.noGame);
    setVal('set-fps-probing', f.probing);
    setVal('set-fps-blocked', f.blocked);
    setVal('set-fps-active', f.active);
    syncFpsCustomVisibility();
    setText('sheet-msg', '');
  }

  function syncFpsCustomVisibility() {
    var sel = byId('set-fps-style');
    var style = sel ? String(sel.value) : 'auto';
    toggleClass(byId('fps-custom'), 'show', style === 'custom');
    var ce = byId('set-fps-custom-enabled');
    if (ce) ce.checked = (style === 'custom');
  }

  function openSheet() {
    if (S.sheetOpen) return;
    S.sheetOpen = true;
    fitSheet();
    fillSheet();
    var sh = byId('sheet');
    addClass(sh, 'show');
    if (sh) sh.setAttribute('aria-hidden', 'false');
    try { D.body.style.overflow = 'hidden'; } catch (e) {}
    addEvent('sheet:open');
  }

  function closeSheet() {
    if (!S.sheetOpen) return;
    S.sheetOpen = false;
    var sh = byId('sheet');
    removeClass(sh, 'show');
    if (sh) sh.setAttribute('aria-hidden', 'true');
    try { D.body.style.overflow = ''; } catch (e) {}
    setText('sheet-msg', '');
    addEvent('sheet:close');
  }

  function readSheetCfg() {
    var style = byId('set-fps-style') ? String(byId('set-fps-style').value) : 'auto';
    if (FPS_STYLE_LIST.indexOf(style) < 0) style = 'auto';
    var fields = [];
    for (var i = 0; i < FIELD_LIST.length; i++) {
      var box = sheetBox(FIELD_LIST[i]);
      if (box && box.checked) fields.push(FIELD_LIST[i]);
    }
    var d = S.draft || {};
    var raw = {
      monitorColor: d.color || DEFAULT_COLOR,
      monitorFontSize: d.fontSize != null ? d.fontSize : DEFAULT_FONT,
      monitorFields: fields.join(','),
      monitorLayout: d.layout || 'grid',
      monitorPosition: d.position || 'center',
      monitorAlign: d.align || 'center',
      monitorBatterySource: d.battery || 'phone',
      fpsStyle: style,
      fpsCustomEnabled: style === 'custom',
      fpsCustomNoGameEnabled: cbVal('set-fps-nogame-enabled'),
      fpsCustomProbingEnabled: cbVal('set-fps-probing-enabled'),
      fpsCustomBlockedEnabled: cbVal('set-fps-blocked-enabled'),
      fpsCustomNoGame: trimStr(inputVal('set-fps-nogame')).slice(0, 24),
      fpsCustomProbing: trimStr(inputVal('set-fps-probing')).slice(0, 24),
      fpsCustomBlocked: trimStr(inputVal('set-fps-blocked')).slice(0, 24),
      fpsCustomActive: trimStr(inputVal('set-fps-active')).slice(0, 24)
    };
    return normalizeCfg(raw);
  }

  function saveSheet() {
    var cfg = readSheetCfg();
    if (cfg.monitorFields === '') {
      setText('sheet-msg', T('field_err'));
      return;
    }
    setText('sheet-msg', '');
    S.pending = cfg;
    setLS(LS.pending, JSON.stringify(cfg));
    S.cfg = effectiveCfg();
    applyMonitorConfig();
    renderMonitor();
    closeSheet();
    addEvent('profile:save-ui');
    syncProfile(cfg);
  }

  /* ------------------------------------------------------------------ *
   *  toast
   * ------------------------------------------------------------------ */

  function toast(msg) {
    var el = byId('toast');
    if (!el) return;
    setText(el, msg);
    addClass(el, 'show');
    if (S.toastTimer) clearTimeout(S.toastTimer);
    S.toastTimer = setTimeout(function () {
      S.toastTimer = null;
      removeClass(byId('toast'), 'show');
    }, 2800);
  }

  /* ------------------------------------------------------------------ *
   *  clock (always running; cheap)
   * ------------------------------------------------------------------ */

  function tickClock() {
    var d = new Date();
    setText('mon-ts', fmtClock(d));
    setText('mon-date', fmtMonDate(d));
    if (S.blackout) setText('bo-clock', boClockText());
  }

  /* ------------------------------------------------------------------ *
   *  events
   * ------------------------------------------------------------------ */

  function onVolChange() {
    var el = byId('vol');
    var v = el ? Number(el.value) : 80;
    if (isNaN(v) || !isFinite(v)) v = 80;
    v = Math.max(0, Math.min(100, Math.round(v)));
    S.vol = v / 100;
    setLS(LS.vol, String(v));
    setText('vol-val', v + '%');
    /* Volume is applied while filling the ScriptProcessor output buffer. */
  }

  function onSegClick(ev, containerId, attr, onPick) {
    var target = ev ? (ev.target || ev.srcElement) : null;
    var box = byId(containerId);
    while (target && target !== box) {
      if (target.nodeType === 1 && target.getAttribute && target.getAttribute('data-' + attr) != null) {
        onPick(String(target.getAttribute('data-' + attr)));
        markSeg(containerId, attr, String(target.getAttribute('data-' + attr)));
        stopEv(ev);
        return;
      }
      target = target.parentNode;
    }
  }

  function bindEvents() {
    var form = byId('pair-form');
    on(form, 'submit', function (ev) { stopEv(ev); onPairSubmit(); });
    on(byId('pair-code'), 'input', onPairInput);
    on(byId('pair-code'), 'keyup', onPairInput);
    on(byId('btn-retry'), 'click', function (ev) {
      stopEv(ev);
      if (S.retryTimer) { clearTimeout(S.retryTimer); S.retryTimer = null; }
      showView('boot');
      updateConnUI();
      bootProbe();
    });
    on(byId('banner-btn'), 'click', function (ev) { stopEv(ev); manualReconnect(); });
    on(byId('btn-reconnect'), 'click', function (ev) { stopEv(ev); manualReconnect(); });
    on(byId('btn-lang'), 'click', function (ev) { stopEv(ev); toggleLang(); });
    on(byId('btn-speaker'), 'click', function (ev) { stopEv(ev); onSpeakerClick(); });
    on(byId('btn-wake'), 'click', function (ev) { stopEv(ev); toggleWake(); });
    on(byId('btn-blackout'), 'click', function (ev) { stopEv(ev); enterBlackout(); });
    on(byId('vol'), 'input', onVolChange);
    on(byId('vol'), 'change', onVolChange);

    on(byId('btn-mon-settings'), 'click', function (ev) { stopEv(ev); openSheet(); });
    on(byId('btn-mon-full'), 'click', function (ev) { stopEv(ev); setMonFull(!S.monFull); });
    on(byId('sheet-close'), 'click', function (ev) { stopEv(ev); closeSheet(); });
    on(byId('sheet'), 'click', function (ev) {
      var target = ev ? (ev.target || ev.srcElement) : null;
      if (target && target.id === 'sheet') closeSheet();
    });
    on(byId('sheet-save'), 'click', function (ev) { stopEv(ev); saveSheet(); });
    on(byId('set-fps-style'), 'change', function () {
      syncFpsCustomVisibility();
      var ce = byId('set-fps-custom-enabled');
      var style = byId('set-fps-style') ? String(byId('set-fps-style').value) : 'auto';
      if (ce) ce.checked = (style === 'custom');
    });
    on(byId('set-fps-custom-enabled'), 'change', function () {
      var ce = byId('set-fps-custom-enabled');
      var sel = byId('set-fps-style');
      if (!ce || !sel) return;
      if (ce.checked) sel.value = 'custom';
      else if (sel.value === 'custom') sel.value = 'auto';
      syncFpsCustomVisibility();
    });

    eachSel('#swatches .swatch', function (el) {
      on(el, 'click', function (ev) {
        stopEv(ev);
        var col = String(el.getAttribute('data-color') || '');
        if (!validColor(col)) return;
        if (S.draft) S.draft.color = col.toLowerCase();
        markSwatch(col);
      });
    });
    on(byId('seg-font'), 'click', function (ev) {
      onSegClick(ev, 'seg-font', 'font', function (v) {
        var n = Number(v);
        if (isNum(n)) { if (S.draft) S.draft.fontSize = Math.max(12, Math.min(96, Math.round(n))); }
      });
    });
    on(byId('seg-layout'), 'click', function (ev) {
      onSegClick(ev, 'seg-layout', 'layout', function (v) {
        if (S.draft) S.draft.layout = (v === 'list') ? 'list' : 'grid';
      });
    });
    on(byId('seg-pos'), 'click', function (ev) {
      onSegClick(ev, 'seg-pos', 'pos', function (v) {
        if (S.draft) S.draft.position = (v === 'top' || v === 'bottom') ? v : 'center';
      });
    });
    on(byId('seg-align'), 'click', function (ev) {
      onSegClick(ev, 'seg-align', 'align', function (v) {
        if (S.draft) S.draft.align = (v === 'left' || v === 'right') ? v : 'center';
      });
    });
    on(byId('seg-batt'), 'click', function (ev) {
      onSegClick(ev, 'seg-batt', 'batt', function (v) {
        if (S.draft) S.draft.battery = (v === 'pc') ? 'pc' : 'phone';
      });
    });

    var bo = byId('blackout');
    on(bo, 'click', function (ev) {
      var target = ev ? (ev.target || ev.srcElement) : null;
      if (target && target.id === 'bo-exit') { exitBlackout(); return; }
      revealBoUi();
    });
    on(byId('bo-exit'), 'click', function (ev) { stopEv(ev); exitBlackout(); });

    on(D, 'keydown', function (ev) {
      var key = ev ? (ev.key || ev.keyCode) : '';
      if (key === 'Escape' || key === 'Esc' || key === 27) {
        if (S.blackout) { exitBlackout(); stopEv(ev); }
        else if (S.sheetOpen) { closeSheet(); stopEv(ev); }
        else if (S.monFull) { setMonFull(false); stopEv(ev); }
      }
    });

    var v = wakeVideo();
    if (v) {
      on(v, 'playing', function () {
        if (S.wakeOn && S.wakeSource === 'video') wakeVideoPlaying();
      });
      on(v, 'pause', function () {
        if (S.wakeOn && S.wakeSource === 'video' && !S.wakeStopping) {
          S.wakeOn = false;
          S.wakeSource = '';
          S.wakePlaying = false;
          S.wakeMsg = T('wake_stopped');
          renderWake();
          pushFeatures();
          addEvent('wake:paused');
        }
      });
      on(v, 'error', function () {
        if (S.wakeOn) wakeFail();
        addEvent('wake:video-error');
      });
    }

    var resizeTimer = null;
    on(W, 'resize', function () {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () {
        resizeTimer = null;
        applyMonitorConfig();
        renderMonitor();
        if (S.blackout) {
          var b = byId('blackout');
          if (b) { b.style.width = winW() + 'px'; b.style.height = winH() + 'px'; }
        }
        if (S.monFull) {
          var mc = byId('mon-card');
          if (mc) { mc.style.width = winW() + 'px'; mc.style.height = winH() + 'px'; }
        }
        if (S.sheetOpen) fitSheet();
      }, 200);
    });
    on(W, 'orientationchange', function () {
      setTimeout(function () {
        applyMonitorConfig();
        renderMonitor();
        if (S.blackout) {
          var b = byId('blackout');
          if (b) { b.style.width = winW() + 'px'; b.style.height = winH() + 'px'; }
        }
        if (S.monFull) {
          var mc = byId('mon-card');
          if (mc) { mc.style.width = winW() + 'px'; mc.style.height = winH() + 'px'; }
        }
        if (S.sheetOpen) fitSheet();
      }, 350);
    });
    on(W, 'pagehide', function () {
      /* best effort: stop audio and keep-awake so we do not leak resources */
      pollLeaveSync();
      if (S.speakerOn) forceSpeakerOff('pagehide');
      if (S.wakeOn) stopWake('');
    });
    on(D, 'touchstart', function () {
      if (S.speakerOn && S.audio && S.audio.ctx && !S.audio.unlocked) unlockAudio();
    });
    on(D, 'click', function () {
      if (S.speakerOn && S.audio && S.audio.ctx && !S.audio.unlocked) unlockAudio();
    });
  }

  /* ------------------------------------------------------------------ *
   *  debug snapshot (used by tests; read-only)
   * ------------------------------------------------------------------ */

  function valOf(id) {
    var el = byId(id);
    if (!el) return '';
    return String(el.textContent == null ? '' : el.textContent);
  }

  function debugSnapshot() {
    var A = S.audio;
    var v = wakeVideo();
    return {
      version: VERSION,
      lang: S.lang,
      view: S.view,
      conn: S.conn,
      transport: S.transport,
      polling: !!(S.transport === 'poll' && S.pollId),
      connected: !!(S.welcomed && (S.transport === 'poll' ? !!S.pollId : (S.ws && S.ws.readyState === 1))),
      welcomed: !!S.welcomed,
      everConnected: !!S.everConnected,
      kicked: !!S.kicked,
      deviceId: S.deviceId,
      clientId: S.clientId,
      pcName: S.pcName,
      mode: S.mode,
      reconnects: S.reconnects,
      wsState: S.ws ? S.ws.readyState : -1,
      audio: A ? {
        state: A.playing ? 'playing' : 'idle',
        rate: A.rate,
        unlocked: !!A.unlocked,
        frames: A.frames,
        inSamples: A.inSamples,
        txSamples: A.txSamples,
        fill: A.queue ? A.queue.length : 0,
        dropped: A.dropped || 0,
        underruns: A.underruns || 0,
        procCalls: A.procCalls || 0,
        playing: !!A.playing,
        ready: A.ctx ? (A.ctx.state === 'running' ? 1 : 0) : -1,
        error: !!A.error
      } : null,
      speaker: { on: !!S.speakerOn, supported: audioSupported(), text: valOf('speaker-state') },
      wake: {
        on: !!S.wakeOn,
        source: S.wakeSource,
        msg: S.wakeMsg,
        text: valOf('wake-state'),
        videoPaused: v ? !!v.paused : null,
        videoReady: v ? Number(v.readyState) : -1
      },
      blackout: {
        on: !!S.blackout,
        shown: hasClass(byId('blackout'), 'show'),
        exitText: valOf('bo-exit'),
        clock: valOf('bo-clock')
      },
      monitor: {
        fields: parseFields(S.cfg.monitorFields),
        color: S.cfg.monitorColor,
        fontSize: S.cfg.monitorFontSize,
        layout: S.cfg.monitorLayout,
        position: S.cfg.monitorPosition,
        align: S.cfg.monitorAlign,
        batterySource: S.cfg.monitorBatterySource,
        fpsStyle: S.cfg.fpsStyle,
        full: !!S.monFull,
        fullShown: hasClass(byId('mon-card'), 'full'),
        visible: !!(byId('mon-card') && byId('mon-card').style.display !== 'none'),
        note: valOf('mon-note'),
        values: {
          cpu: valOf('mon-cpu'), cpuSub: valOf('mon-cpu-sub'),
          gpu: valOf('mon-gpu'), gpuSub: valOf('mon-gpu-sub'),
          ram: valOf('mon-ram'), ramSub: valOf('mon-ram-sub'),
          net: valOf('mon-net'), netSub: valOf('mon-net-sub'),
          fans: valOf('mon-fans'), fansSub: valOf('mon-fans-sub'),
          clocks: valOf('mon-clocks'), clocksSub: valOf('mon-clocks-sub'),
          fps: valOf('mon-fps'), fpsSub: valOf('mon-fps-sub'),
          batt: valOf('mon-batt'), battSub: valOf('mon-batt-sub'),
          uptime: valOf('mon-uptime'), uptimeSub: valOf('mon-uptime-sub')
        }
      },
      heroBatt: valOf('hero-batt'),
      status: currentStatus(),
      statusAt: S.statusAt,
      apiStatusAt: S.apiStatusAt,
      wsStatusAt: S.wsStatusAt,
      profile: {
        supported: !!S.profileSupported,
        hasProfile: !!S.profile,
        clientId: S.profile ? String(S.profile.clientId || '') : ''
      },
      pendingLocal: !!S.pending,
      settings: S.cfg,
      events: S.events.slice(-40)
    };
  }

  /* ------------------------------------------------------------------ *
   *  init
   * ------------------------------------------------------------------ */

  function loadPrefs() {
    var qlang = normalizeLang(getQuery('lang'));
    var lang = qlang || normalizeLang(getLS(LS.lang, ''));
    if (!lang) lang = detectLang();
    S.lang = lang;

    var volStr = getLS(LS.vol, '80');
    var volN = Number(volStr);
    if (isNaN(volN) || !isFinite(volN)) volN = 80;
    volN = Math.max(0, Math.min(100, Math.round(volN)));
    S.vol = volN / 100;

    var code = onlyDigits(getLS(LS.code, '')).slice(0, 4);
    S.savedCode = (code.length === 4) ? code : '';

    var qc = onlyDigits(getQuery('code')).slice(0, 4);
    if (qc.length === 4) S.autoCode = qc;

    var pend = null;
    var raw = getLS(LS.pending, '');
    if (raw) {
      var obj = null;
      try { obj = JSON.parse(raw); } catch (e) { obj = null; }
      if (obj && typeof obj === 'object') {
        for (var i = 0; i < PROFILE_KEYS.length; i++) {
          if (hasOwn(obj, PROFILE_KEYS[i])) { pend = obj; break; }
        }
      }
    }
    S.pending = pend;

    S.name = '';
    loadName();
    detectOS();
    ensureClientId();
    S.cfg = effectiveCfg();
  }

  function init() {
    loadPrefs();
    var body = D.body;
    if (body && body.className) {
      body.className = trimStr(String(body.className).replace(new RegExp('(^|\\s)no-js(?=\\s|$)', 'g'), ' '));
    }
    var ci = byId('pair-code');
    if (ci && S.autoCode) ci.value = S.autoCode;
    applyI18n();
    renderMonFullBtn();
    bindEvents();
    applyMonitorConfig();
    renderAll();
    renderVol();
    S.clockTimer = setInterval(tickClock, 1000);
    tickClock();
    showView('boot');
    S.conn = 'connecting';
    updateConnUI();
    addEvent('init v' + VERSION + ' lang=' + S.lang);
    bootProbe();
  }

  W.__legacy = {
    version: VERSION,
    snapshot: debugSnapshot,
    reconnect: manualReconnect,
    pair: function (code) { doPairAndConnect(code, false); },
    state: S
  };
  W.__legacyDebug = W.__legacy;

  if (D.readyState === 'loading') {
    on(D, 'DOMContentLoaded', init);
  } else {
    init();
  }
})();
