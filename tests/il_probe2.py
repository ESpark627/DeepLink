# -*- coding: utf-8 -*-
"""对比两个 System.Management 程序集里 ManagementObjectSearcher 的无参构造 IL。
修复 resolver 打印完整 DeclaringType。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.dotnet import init_clr  # noqa: E402

clr = init_clr()
if clr is None:
    sys.exit(1)
import System  # noqa: E402


def find_asm(name_part, major):
    for a in System.AppDomain.CurrentDomain.GetAssemblies():
        n = a.GetName()
        if n.Name == "System.Management" and n.Version.Major == major and name_part in (a.Location or ""):
            return a
    return None


def fmt_member(m):
    try:
        dt = m.DeclaringType
        return f"{dt.FullName}::{m.Name}"
    except Exception:
        return str(m)


def decode(mi, indent=""):
    body = mi.GetMethodBody()
    if body is None:
        print(f"{indent}(no body)")
        return
    il = body.GetILAsByteArray()
    module = mi.Module
    i = 0
    while i < len(il):
        op = il[i]
        i += 1
        if op == 0x28:
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            try:
                m = module.ResolveMember(tok)
                print(f"{indent}{i-5:04x} call {fmt_member(m)}")
            except Exception:
                print(f"{indent}{i-5:04x} call ?tok{tok:x}")
        elif op in (0x2B, 0x2C, 0x2D, 0x38, 0x39, 0x3B, 0x3C):
            off = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} br[0x{op:x}] -> {i + off:04x}")
        elif op == 0x72:
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            try:
                print(f"{indent}{i-5:04x} ldstr {module.ResolveString(tok)!r}")
            except Exception:
                print(f"{indent}{i-5:04x} ldstr ?")
        elif op == 0x73:
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} newobj {resolve_tok(module, tok)}")
        elif op == 0x6F:
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            try:
                m = module.ResolveMember(tok)
                print(f"{indent}{i-5:04x} callvirt {fmt_member(m)}")
            except Exception:
                print(f"{indent}{i-5:04x} callvirt ?tok{tok:x}")
        elif op == 0x7A:
            print(f"{indent}{i-1:04x} throw")
        elif op == 0x2A:
            print(f"{indent}{i-1:04x} ret")
        elif op in (0x02, 0x03, 0x04, 0x16, 0x17, 0x25, 0x26, 0x00):
            pass
        elif op in (0x0E, 0x0F, 0x12, 0x13, 0x1E, 0x1F):
            i += 1
        else:
            i += 4


def resolve_tok(module, tok):
    try:
        m = module.ResolveMember(tok)
        return fmt_member(m)
    except Exception:
        return f"tok{tok:x}"


for path, major in ((str(ROOT / "lib" / "System.Management.dll"), 4),
                    (str(ROOT / "lib" / "System.Management8.dll"), 8)):
    clr.AddReference(path)
    asm = find_asm(path, major)
    if asm is None:
        print(f"\n===== {path}: NOT LOADED =====")
        continue
    print(f"\n===== {asm.Location} =====")
    t = asm.GetType("System.Management.ManagementObjectSearcher")
    for c in t.GetConstructors(System.Reflection.BindingFlags.Instance |
                               System.Reflection.BindingFlags.Public |
                               System.Reflection.BindingFlags.NonPublic):
        ps = c.GetParameters()
        print(f"-- ctor({len(ps)} args)")
        decode(c, "   ")
        if len(ps) == 0:
            break
