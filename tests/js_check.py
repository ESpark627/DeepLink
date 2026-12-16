# -*- coding: utf-8 -*-
"""app.js 括号/引号平衡快速校验（JS 感知的极简扫描器）。"""
import io
import re
import sys

SRC = io.open(sys.argv[1], 'r', encoding='utf-8').read()
i, n = 0, len(SRC)
stack = []
line = 1
ok = True
state = 'code'  # code | line_comment | block_comment | str | tpl

while i < n:
    c = SRC[i]
    nxt = SRC[i + 1] if i + 1 < n else ''
    if c == '\n':
        line += 1
        i += 1
        continue
    if state == 'line_comment':
        i += 1
        continue
    if state == 'block_comment':
        if c == '*' and nxt == '/':
            state = 'code'
            i += 2
        else:
            i += 1
        continue
    if state == 'str':
        if c == '\\':
            i += 2
            continue
        if c == state_char:
            state = 'code'
        i += 1
        continue
    if state == 'tpl':
        if c == '\\':
            i += 2
            continue
        if c == '`':
            state = 'code'
        elif c == '$' and nxt == '{':
            stack.append(('${', line))
            state = 'code'
        i += 1
        continue
    # code
    if c == '/' and nxt == '/':
        state = 'line_comment'
        i += 2
        continue
    if c == '/' and nxt == '*':
        state = 'block_comment'
        i += 2
        continue
    if c == '/' and nxt not in ('/', '*'):
        # 正则字面量判定: 前一个非空 token 是运算符/关键字才可能是正则(除法是普通二元运算)
        k = i - 1
        while k >= 0 and SRC[k].isspace():
            k -= 1
        prev = SRC[k] if k >= 0 else ''
        word = ''
        j = k
        while j >= 0 and (SRC[j].isalnum() or SRC[j] in '_$'):
            word = SRC[j] + word
            j -= 1
        kw = {'return', 'case', 'typeof', 'in', 'of', 'delete', 'void', 'new', 'do', 'else', 'throw'}
        if prev in '=(,:[!&|?{};>' or word in kw:
            found = -1
            j2 = i + 1
            in_cls = False
            while j2 < n:
                cc = SRC[j2]
                if cc == '\\':
                    j2 += 2
                    continue
                if cc == '[':
                    in_cls = True
                elif cc == ']':
                    in_cls = False
                elif cc == '/' and not in_cls:
                    found = j2
                    break
                elif not in_cls and (cc in '\'"`' or cc == '\n'):
                    break  # 正则内容里出现引号/换行 → 视为除法, 回退(字符类内引号合法)
                j2 += 1
            if found > 0:
                i = found + 1
                continue
    if c == "'" or c == '"':
        state = 'str'
        state_char = c
        i += 1
        continue
    if c == '`':
        state = 'tpl'
        i += 1
        continue
    if c in '([{':
        stack.append((c, line))
    elif c in ')]}':
        if not stack:
            print('L%d: 多余的 %s' % (line, c))
            ok = False
            break
        o, ol = stack.pop()
        if (o, c) not in (('(', ')'), ('[', ']'), ('{', '}'), ('${', '}')):
            print('L%d: %s 与 L%d 的 %s 不匹配' % (line, c, ol, o))
            ok = False
            break
    i += 1

if ok and stack:
    for o, ol in stack:
        print('L%d: 未闭合的 %s' % (ol, o))
    ok = False
print('OK' if ok else 'FAIL')
sys.exit(0 if ok else 1)
