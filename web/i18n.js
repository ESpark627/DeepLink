/* DeepLink 界面翻译（ES5 兼容，静态词表 + 动态模板） */
(function () {
  'use strict';

  if (window.DeepLinkI18n) return;

  var DATA = window.DEEPLINK_I18N || {};
  var FALLBACK_LANGUAGES = [
    { code: 'zh-CN', label: '简体中文' },
    { code: 'zh-TW', label: '繁體中文' },
    { code: 'en', label: 'English' },
    { code: 'ja', label: '日本語' },
    { code: 'ko', label: '한국어' },
    { code: 'es', label: 'Español' },
    { code: 'fr', label: 'Français' },
    { code: 'de', label: 'Deutsch' },
    { code: 'ru', label: 'Русский' }
  ];
  var languages = (DATA.languages && DATA.languages.length) ? DATA.languages.slice() : FALLBACK_LANGUAGES;
  var languageCodes = Object.create(null);
  var i;
  for (i = 0; i < languages.length; i++) {
    if (languages[i] && languages[i].code) languageCodes[languages[i].code] = true;
  }

  var rawSource = DATA.source || [];
  var dataByLang = DATA.data || {};
  var sources = [];
  var sourceIndex = Object.create(null);
  for (i = 0; i < rawSource.length; i++) {
    var ns = norm(rawSource[i]);
    sources.push(ns);
    if (sourceIndex[ns] === undefined) sourceIndex[ns] = i;
  }

  var ATTRS = ['placeholder', 'title', 'aria-label', 'alt'];
  var SKIP_TAGS = {
    SCRIPT: 1, STYLE: 1, TEXTAREA: 1, CODE: 1, PRE: 1, NOSCRIPT: 1, TEMPLATE: 1
  };
  var CAPTURE_TRANSLATE = {
    '温度来源: {0}': true,
    '音视频协商失败：{0}': true
  };
  var templateRules = buildTemplateRules();

  var preference = 'auto';
  var current = 'zh-CN';
  var ready = false;
  var initialized = false;
  var observer = null;
  var textState = new WeakMap();
  var attrState = new WeakMap();

  function norm(s) {
    return String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  }

  function hasCjk(s) {
    return /[\u3400-\u9fff\uf900-\ufaff]/.test(String(s == null ? '' : s));
  }

  function escapeRegExp(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function escHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function buildTemplateRules() {
    var rules = [];
    var re, m, tmp, pattern, literalLength, groups, last, t;
    for (var k = 0; k < sources.length; k++) {
      tmp = sources[k];
      if (!tmp || tmp.indexOf('{') < 0) continue;
      re = /\{(\d+)\}/g;
      groups = [];
      pattern = '^';
      literalLength = 0;
      last = 0;
      while ((m = re.exec(tmp))) {
        var lit = tmp.slice(last, m.index);
        pattern += escapeRegExp(lit) + '(.+?)';
        literalLength += lit.length;
        groups.push(parseInt(m[1], 10));
        last = m.index + m[0].length;
      }
      if (!groups.length) continue;
      var tail = tmp.slice(last);
      pattern += escapeRegExp(tail) + '$';
      literalLength += tail.length;
      t = CAPTURE_TRANSLATE[tmp] === true;
      rules.push({
        re: new RegExp(pattern),
        groups: groups,
        index: k,
        literalLength: literalLength,
        translateCaptures: t
      });
    }
    rules.sort(function (a, b) { return b.literalLength - a.literalLength; });
    return rules;
  }

  function lookup(lang, idx) {
    if (idx == null || idx < 0 || idx >= sources.length) return null;
    if (lang === 'zh-CN') return sources[idx];
    var arr = dataByLang[lang];
    if (arr && idx < arr.length && arr[idx] != null && arr[idx] !== '') return arr[idx];
    var en = dataByLang.en;
    if (lang !== 'en' && en && idx < en.length && en[idx] != null && en[idx] !== '') return en[idx];
    return sources[idx];
  }

  function translateCore(core, depth) {
    if (current === 'zh-CN') return core;
    if (!core) return core;
    var exact = sourceIndex[core];
    if (exact !== undefined) {
      var tv = lookup(current, exact);
      return tv == null ? core : tv;
    }
    if ((depth || 0) > 2) return core;
    for (var r = 0; r < templateRules.length; r++) {
      var rule = templateRules[r];
      var m = rule.re.exec(core);
      if (!m) continue;
      var tpl = lookup(current, rule.index);
      if (tpl == null) return core;
      var vals = [];
      for (var g = 0; g < rule.groups.length; g++) {
        var val = m[g + 1] || '';
        if (rule.translateCaptures) val = translateCore(norm(val), (depth || 0) + 1);
        vals.push(val);
      }
      return tpl.replace(/\{(\d+)\}/g, function (_, num) {
        var n = parseInt(num, 10);
        for (var v = 0; v < rule.groups.length; v++) {
          if (rule.groups[v] === n) return vals[v];
        }
        return '{' + num + '}';
      });
    }
    return core;
  }

  function translateDisplay(raw) {
    if (raw == null) return raw;
    var s = String(raw);
    if (!hasCjk(s)) return s;
    var lead = s.match(/^\s*/)[0];
    var trail = s.match(/\s*$/)[0];
    var core = s.slice(lead.length, s.length - trail.length);
    if (!core) return s;
    var normalized = core.replace(/\s+/g, ' ');
    var out = translateCore(normalized, 0);
    if (out === normalized) return s;
    return lead + out + trail;
  }

  function parentElement(node) {
    var p = node && node.parentNode;
    while (p && p.nodeType !== 1) p = p.parentNode;
    return p || null;
  }

  function isSkipped(el) {
    while (el && el.nodeType === 1) {
      var tag = (el.tagName || '').toUpperCase();
      if (SKIP_TAGS[tag]) return true;
      if (el.hasAttribute && el.hasAttribute('data-no-i18n')) return true;
      if (el.isContentEditable) return true;
      el = el.parentNode;
    }
    return false;
  }

  function translateTextNode(node) {
    if (!node || node.nodeType !== 3) return;
    if (!ready && !initialized) return;
    var raw = node.nodeValue;
    if (raw == null) return;
    var st = textState.get(node);
    var source;
    if (st && raw === st.out) source = st.src;
    else { source = raw; st = null; }

    if (current === 'zh-CN') {
      if (st) {
        textState.delete(node);
        if (raw === st.out) node.nodeValue = st.src;
      }
      return;
    }
    if (!source || !hasCjk(source)) {
      if (st) {
        textState.delete(node);
        if (raw !== source) node.nodeValue = source;
      }
      return;
    }
    var out = translateDisplay(source);
    if (out === source) {
      if (st) {
        textState.delete(node);
        if (raw !== source) node.nodeValue = source;
      }
      return;
    }
    textState.set(node, { src: source, out: out });
    if (raw !== out) node.nodeValue = out;
  }

  function translateAttr(el, attr) {
    if (!el || el.nodeType !== 1) return;
    var raw = el.getAttribute(attr);
    if (raw == null) return;
    var map = attrState.get(el);
    var st = map ? map[attr] : null;
    var source;
    if (st && raw === st.out) source = st.src;
    else { source = raw; st = null; }

    if (current === 'zh-CN') {
      if (st) {
        delete map[attr];
        if (raw === st.out) el.setAttribute(attr, st.src);
      }
      return;
    }
    if (!source || !hasCjk(source)) {
      if (st) {
        delete map[attr];
        if (raw !== source) el.setAttribute(attr, source);
      }
      return;
    }
    var out = translateDisplay(source);
    if (out === source) {
      if (st) {
        delete map[attr];
        if (raw !== source) el.setAttribute(attr, source);
      }
      return;
    }
    if (!map) {
      map = Object.create(null);
      attrState.set(el, map);
    }
    map[attr] = { src: source, out: out };
    if (raw !== out) el.setAttribute(attr, out);
  }

  function walk(node) {
    if (!node) return;
    if (node.nodeType === 3) {
      if (!isSkipped(parentElement(node))) translateTextNode(node);
      return;
    }
    if (node.nodeType === 1) {
      if (isSkipped(node)) return;
      for (var a = 0; a < ATTRS.length; a++) {
        if (node.hasAttribute && node.hasAttribute(ATTRS[a])) translateAttr(node, ATTRS[a]);
      }
      for (var c = node.firstChild; c; c = c.nextSibling) walk(c);
    } else if (node.nodeType === 9 || node.nodeType === 11) {
      for (var d = node.firstChild; d; d = d.nextSibling) walk(d);
    }
  }

  function processAddedNode(node) {
    if (!node) return;
    if (node.nodeType === 3) {
      if (!isSkipped(parentElement(node))) translateTextNode(node);
    } else if (node.nodeType === 1) {
      walk(node);
    } else if (node.nodeType === 11) {
      for (var c = node.firstChild; c; c = c.nextSibling) walk(c);
    }
  }

  function onMutations(mutations) {
    if (!mutations || !mutations.length) return;
    if (current === 'zh-CN') return;
    for (var m = 0; m < mutations.length; m++) {
      var rec = mutations[m];
      if (rec.type === 'childList') {
        for (var a = 0; a < rec.addedNodes.length; a++) processAddedNode(rec.addedNodes[a]);
      } else if (rec.type === 'characterData') {
        if (rec.target && rec.target.nodeType === 3
            && !isSkipped(parentElement(rec.target))) translateTextNode(rec.target);
      } else if (rec.type === 'attributes') {
        if (rec.target && rec.target.nodeType === 1
            && ATTRS.indexOf(rec.attributeName) >= 0
            && !isSkipped(rec.target)) translateAttr(rec.target, rec.attributeName);
      }
    }
  }

  function startObserver() {
    if (observer) {
      observer.disconnect();
      observer = null;
    }
    if (!window.MutationObserver || !document.documentElement) return;
    try {
      observer = new MutationObserver(onMutations);
      observer.observe(document.documentElement, {
        childList: true,
        characterData: true,
        subtree: true,
        attributes: true,
        attributeFilter: ATTRS
      });
    } catch (e) {
      observer = null;
    }
  }

  function mapLocale(raw) {
    var s = String(raw == null ? '' : raw).toLowerCase().replace(/_/g, '-');
    if (!s) return null;
    if (s === 'zh-hans' || s.indexOf('zh-hans-') === 0
        || s === 'zh-cn' || s.indexOf('zh-cn-') === 0
        || s === 'zh-sg' || s.indexOf('zh-sg-') === 0) return 'zh-CN';
    if (s === 'zh-hant' || s.indexOf('zh-hant-') === 0
        || s === 'zh-tw' || s.indexOf('zh-tw-') === 0
        || s === 'zh-hk' || s.indexOf('zh-hk-') === 0
        || s === 'zh-mo' || s.indexOf('zh-mo-') === 0) return 'zh-TW';
    if (s === 'zh' || s.indexOf('zh-') === 0) return 'zh-CN';
    if (s === 'en' || s.indexOf('en-') === 0) return 'en';
    if (s === 'ja' || s.indexOf('ja-') === 0) return 'ja';
    if (s === 'ko' || s.indexOf('ko-') === 0) return 'ko';
    if (s === 'es' || s.indexOf('es-') === 0) return 'es';
    if (s === 'fr' || s.indexOf('fr-') === 0) return 'fr';
    if (s === 'de' || s.indexOf('de-') === 0) return 'de';
    if (s === 'ru' || s.indexOf('ru-') === 0) return 'ru';
    return null;
  }

  function detectLanguage() {
    var list = [];
    var i;
    try {
      if (navigator.languages && navigator.languages.length) {
        for (i = 0; i < navigator.languages.length; i++) list.push(navigator.languages[i]);
      }
      if (navigator.language) list.push(navigator.language);
    } catch (e) {}
    for (i = 0; i < list.length; i++) {
      var mapped = mapLocale(list[i]);
      if (mapped) return mapped;
    }
    return 'en';
  }

  function normalizePreference(pref) {
    if (pref == null) return 'auto';
    var s = String(pref);
    if (!s || s === 'auto') return 'auto';
    if (languageCodes[s]) return s;
    var mapped = mapLocale(s);
    return mapped || 'auto';
  }

  function resolvePreference(pref) {
    return pref === 'auto' ? detectLanguage() : pref;
  }

  function updateDocumentLang() {
    if (document.documentElement) document.documentElement.setAttribute('lang', current);
  }

  function populateLanguageSelect() {
    var sel = document.getElementById('language-select');
    if (!sel) return;
    sel.setAttribute('data-no-i18n', '');
    var html = '<option value="auto">' + escHtml(translateCore('自动（跟随系统语言）', 0)) + '</option>';
    for (var k = 0; k < languages.length; k++) {
      var l = languages[k];
      if (!l || !l.code) continue;
      html += '<option value="' + escHtml(l.code) + '">' + escHtml(l.label || l.code) + '</option>';
    }
    sel.innerHTML = html;
    try { sel.value = preference; } catch (e) {}
    if (sel.value !== preference) sel.value = 'auto';
  }

  function syncLanguageSelect() {
    var sel = document.getElementById('language-select');
    if (!sel) return;
    var autoOpt = null;
    for (var k = 0; k < sel.options.length; k++) {
      if (sel.options[k].value === 'auto') { autoOpt = sel.options[k]; break; }
    }
    if (autoOpt) {
      var label = translateCore('自动（跟随系统语言）', 0);
      if (autoOpt.textContent !== label) autoOpt.textContent = label;
    }
    if (sel.value !== preference) {
      try { sel.value = preference; } catch (e) {}
      if (sel.value !== preference) sel.value = 'auto';
    }
  }

  function refresh() {
    if (!document.body) { syncLanguageSelect(); return; }
    var hadObserver = !!observer;
    if (observer) {
      observer.disconnect();
      observer = null;
    }
    walk(document.documentElement);
    syncLanguageSelect();
    if (hadObserver) startObserver();
  }

  function setPreference(pref) {
    var p = normalizePreference(pref);
    var lang = resolvePreference(p);
    var changed = lang !== current;
    preference = p;
    current = lang;
    updateDocumentLang();
    if (ready) {
      if (changed) refresh();
      else syncLanguageSelect();
    }
    return current;
  }

  function init() {
    if (initialized) return;
    initialized = true;
    current = resolvePreference(preference);
    updateDocumentLang();
    populateLanguageSelect();
    if (document.documentElement) walk(document.documentElement);
    syncLanguageSelect();
    startObserver();
    ready = true;
  }

  function formatDate(d) {
    if (!(d instanceof Date)) d = new Date(d);
    if (isNaN(d.getTime())) return '';
    try {
      if (typeof Intl !== 'undefined' && Intl.DateTimeFormat) {
        return new Intl.DateTimeFormat(current, {
          year: 'numeric', month: 'long', day: 'numeric', weekday: 'short'
        }).format(d);
      }
    } catch (e) {}
    var wk = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][d.getDay()];
    return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + wk;
  }

  function translate(text) {
    return translateDisplay(text);
  }

  window.DeepLinkI18n = {
    languages: languages,
    setPreference: setPreference,
    getPreference: function () { return preference; },
    getLanguage: function () { return current; },
    translate: translate,
    formatDate: formatDate,
    refresh: refresh
  };

  if (document.body) init();
  else if (document.addEventListener) document.addEventListener('DOMContentLoaded', init, false);
})();
