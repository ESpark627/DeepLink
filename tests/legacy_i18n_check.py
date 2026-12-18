# -*- coding: utf-8 -*-
"""Pure helper: static checks for the legacy page's i18n and ES5 constraints.

Run:  .venv\\Scripts\\python.exe tests\\legacy_i18n_check.py

Checks
  1. Every string key referenced by web/legacy.html (data-i18n / data-field-label)
     and by web/legacy.js (T('...') / fmtT('...')) exists in ALL 9 languages of
     web/legacy-i18n.js.
  2. The 9 languages are exactly the ones required by the product (zh-CN, zh-TW,
     en, ja, ko, es, fr, de, ru).
  3. FPS fixed words cruise/space/short have 3 states x 9 languages; auto and
     standby are NOT localised (must stay English STANDBY/PROBING/SHIELDED).
  4. web/legacy.js / web/legacy-i18n.js contain no modern JS syntax (ES5 scan),
     and no regex literals in legacy.js (so the scan stays simple).
  5. Keys used with plain T(key) dynamic lookups are covered by the static set.

This module is imported by tests/legacy_page_test.py and can also be run alone.
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
LANG_CODES = ["zh-CN", "zh-TW", "en", "ja", "ko", "es", "fr", "de", "ru"]
LANG_LABELS = {
    "zh-CN": "简体中文",
    "zh-TW": "繁體中文",
    "en": "English",
    "ja": "日本語",
    "ko": "한국어",
    "es": "Español",
    "fr": "Français",
    "de": "Deutsch",
    "ru": "Русский",
}
FPS_STYLES = ["cruise", "space", "short"]
FPS_STATES = ["no_game", "probing", "blocked"]


def read_text(name):
    with open(os.path.join(WEB, name), "r", encoding="utf-8") as f:
        return f.read()


def load_i18n():
    """Parse web/legacy-i18n.js (a single `window.DeepLinkLegacyI18N = {...};` literal)."""
    src = read_text("legacy-i18n.js")
    m = re.search(r"window\.DeepLinkLegacyI18N\s*=\s*(\{.*\})\s*;\s*$", src, re.S)
    if not m:
        raise AssertionError("legacy-i18n.js: cannot find `window.DeepLinkLegacyI18N = {...};`")
    data = json.loads(m.group(1))
    return data


def html_keys(html):
    keys = set(re.findall(r'data-i18n="([A-Za-z0-9_]+)"', html))
    for f in re.findall(r'data-field-label="([A-Za-z0-9_]+)"', html):
        keys.add("lbl_" + f)
    for f in re.findall(r'data-fps-label="([A-Za-z0-9_]+)"', html):
        keys.add(f)
    return keys


def js_keys(js):
    keys = set()
    for pat in (r"\bT\(\s*'([A-Za-z0-9_]+)'\s*\)", r"\bfmtT\(\s*'([A-Za-z0-9_]+)'"):
        keys.update(re.findall(pat, js))
    return keys


def collect_used_keys():
    html = read_text("legacy.html")
    js = read_text("legacy.js")
    return html_keys(html) | js_keys(js)


def check_i18n(verbose=False):
    data = load_i18n()
    text = data.get("text") or {}
    fps = data.get("fps") or {}
    errors = []
    if data.get("langs") != LANG_CODES:
        errors.append("langs should be %r, got %r" % (LANG_CODES, data.get("langs")))
    for code in LANG_CODES:
        if code not in text:
            errors.append("missing language in text: " + code)
    used = collect_used_keys()
    for code in LANG_CODES:
        d = text.get(code) or {}
        missing = sorted(k for k in used if k not in d)
        if missing:
            errors.append("%s: missing keys: %s" % (code, ", ".join(missing)))
        empty = sorted(k for k in used if k in d and not str(d[k]).strip())
        if empty:
            errors.append("%s: empty values: %s" % (code, ", ".join(empty)))
    # placeholders {0}/{1} must match between zh-CN and each language
    base = text.get("zh-CN") or {}
    for code in LANG_CODES:
        d = text.get(code) or {}
        for k, v in base.items():
            if k not in d:
                continue
            for ph in ("{0}", "{1}"):
                if (ph in str(v)) != (ph in str(d[k])):
                    errors.append("%s: placeholder %s mismatch in %s" % (code, ph, k))
    # FPS fixed words
    for style in FPS_STYLES:
        entry = fps.get(style) or {}
        for code in LANG_CODES:
            words = entry.get(code)
            if not isinstance(words, dict):
                errors.append("fps.%s missing language %s" % (style, code))
                continue
            for st in FPS_STATES:
                if not str(words.get(st, "")).strip():
                    errors.append("fps.%s.%s missing state %s" % (style, code, st))
    for style in ("auto", "standby"):
        if style in fps:
            errors.append("fps.%s must stay hard-coded English in legacy.js, not localised" % style)
    extras = sorted(k for k in (text.get("zh-CN") or {}) if k not in used)
    if verbose:
        print("used keys: %d" % len(used))
        print("zh-CN keys: %d" % len(base))
        if extras:
            print("unused zh-CN keys: " + ", ".join(extras))
        print("errors: %d" % len(errors))
    for e in errors:
        print("I18N ERROR: " + e)
    return errors, used


# ---------------------------------------------------------------------------
# ES5 static scan
# ---------------------------------------------------------------------------

ES5_PATTERNS = [
    ("arrow function", re.compile(r"=>")),
    ("let/const declaration", re.compile(r"\b(?:let|const)\s+[A-Za-z_$]")),
    ("template literal", re.compile(r"`")),
    ("class declaration", re.compile(r"\bclass\s+[A-Za-z_$]")),
    ("async function", re.compile(r"\basync\b")),
    ("await", re.compile(r"\bawait\b")),
    ("Promise", re.compile(r"\bPromise\b")),
    ("fetch(", re.compile(r"\bfetch\s*\(")),
    ("Object.assign", re.compile(r"Object\.assign")),
    ("Object.entries/values/fromEntries", re.compile(r"Object\.(?:entries|values|fromEntries)")),
    ("Array.from", re.compile(r"Array\.from")),
    (".includes(", re.compile(r"\.includes\s*\(")),
    (".closest(", re.compile(r"\.closest\s*\(")),
    ("classList", re.compile(r"\.classList\b")),
    (".dataset", re.compile(r"\.dataset\b")),
    ("for...of", re.compile(r"\bfor\s*\([^)]*\bof\b")),
    ("spread/rest", re.compile(r"\.\.\.")),
    ("default parameter", re.compile(r"function\s*[A-Za-z0-9_$]*\s*\([^)]*=[^)]*\)")),
    ("optional chaining", re.compile(r"\?\.(?!\d)")),
    ("nullish coalescing", re.compile(r"\?\?")),
    ("URLSearchParams", re.compile(r"\bURLSearchParams\b")),
    ("finally", re.compile(r"\bfinally\s*\{")),
    ("Array.prototype.includes", re.compile(r"\.includes\s*\(")),
]
# an assignment like `x = ...` inside a function call is not a default parameter,
# so the default-parameter check above is intentionally only a warning; ES5 scan
# flags it and we whitelist the few false positives below.
DEFAULT_PARAM_ALLOW = []

REGEX_LITERAL = re.compile(r"(?<![A-Za-z0-9_$\)\]\}])\s*/(?![/*])(?:\\.|[^/\\\n])+?/[gimuy]*")


def strip_comments_and_strings(src):
    """Remove // and /* */ comments and string literals (single/double quote only)."""
    out = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = src.find("\n", i)
            if j < 0:
                j = n
            out.append(" " * (j - i))
            i = j
            continue
        if c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            if j < 0:
                j = n - 2
            seg = src[i:j + 2]
            out.append("".join("\n" if ch == "\n" else " " for ch in seg))
            i = j + 2
            continue
        if c in ("'", '"'):
            q = c
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == q:
                    j += 1
                    break
                j += 1
            out.append(" " * (j - i))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


def es5_scan_file(name):
    """Return list of (line_no, pattern_name, line_text) violations."""
    src = read_text(name)
    code = strip_comments_and_strings(src)
    problems = []
    for pname, rx in ES5_PATTERNS:
        for m in rx.finditer(code):
            line_no = code.count("\n", 0, m.start()) + 1
            line_text = src.splitlines()[line_no - 1].strip() if line_no - 1 < len(src.splitlines()) else ""
            if pname == "default parameter" and any(a in line_text for a in DEFAULT_PARAM_ALLOW):
                continue
            problems.append((line_no, pname, line_text[:160]))
    # regex literal scan (raw source; legacy.js must not use regex literals)
    if name == "legacy.js":
        raw = strip_comments_and_strings(src)
        # look for `/.../` tokens not preceded by an identifier/)/]/}/digit and not // or /*
        for m in REGEX_LITERAL.finditer(raw):
            line_no = raw.count("\n", 0, m.start()) + 1
            line_text = src.splitlines()[line_no - 1].strip() if line_no - 1 < len(src.splitlines()) else ""
            problems.append((line_no, "regex literal", line_text[:160]))
    problems.sort()
    return problems


def es5_scan():
    errs = []
    for name in ("legacy.js", "legacy-i18n.js"):
        for line_no, pname, text in es5_scan_file(name):
            errs.append("%s:%d [%s] %s" % (name, line_no, pname, text))
    for e in errs:
        print("ES5 ERROR: " + e)
    return errs


def main():
    verbose = "-v" in sys.argv
    e1, used = check_i18n(verbose is True)
    e2 = es5_scan()
    print("i18n errors: %d, es5 errors: %d, used keys: %d" % (len(e1), len(e2), len(used)))
    return 1 if (e1 or e2) else 0


if __name__ == "__main__":
    sys.exit(main())
