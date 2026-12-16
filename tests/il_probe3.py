# -*- coding: utf-8 -*-
"""反编译 System.Management 的平台支持判定(静态字段初始化器), 修正短跳转解码。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.dotnet import init_clr  # noqa: E402

clr = init_clr()
if clr is None:
    sys.exit(1)
clr.AddReference(str(ROOT / "lib" / "System.Management8.dll"))
import System  # noqa: E402

asm = None
for a in System.AppDomain.CurrentDomain.GetAssemblies():
    n = a.GetName()
    if n.Name == "System.Management" and n.Version.Major == 8:
        asm = a
        break


def fmt(m):
    try:
        return f"{m.DeclaringType.FullName}::{m.Name}"
    except Exception:
        return str(m)


def resolve(module, tok):
    try:
        return fmt(module.ResolveMember(tok))
    except Exception:
        return f"tok{tok:x}"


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
        if op in (0x28, 0x6F):   # call / callvirt
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} {'callvirt' if op == 0x6F else 'call'} {resolve(module, tok)}")
        elif op in (0x2B, 0x2C, 0x2D):  # 短跳转 1 字节
            off = il[i] if il[i] < 128 else il[i] - 256
            i += 1
            print(f"{indent}{i-2:04x} br[0x{op:x}] -> {i + off:04x}")
        elif op in (0x38, 0x39, 0x3A):  # 长跳转 4 字节
            off = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            if off >= 0x80000000:
                off -= 0x100000000
            i += 4
            print(f"{indent}{i-5:04x} br[0x{op:x}] -> {i + off:04x}")
        elif op == 0x72:  # ldstr
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            try:
                print(f"{indent}{i-5:04x} ldstr {module.ResolveString(tok)!r}")
            except Exception:
                print(f"{indent}{i-5:04x} ldstr ?")
        elif op == 0x73:
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} newobj {resolve(module, tok)}")
        elif op == 0x7E:  # ldsfld
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} ldsfld {resolve(module, tok)}")
        elif op == 0x80:  # stsfld
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} stsfld {resolve(module, tok)}")
        elif op == 0x7B:  # ldfld
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} ldfld {resolve(module, tok)}")
        elif op == 0x16:  # ldc.i4.0
            print(f"{indent}{i-1:04x} ldc.i4.0")
        elif op == 0x17:  # ldc.i4.1
            print(f"{indent}{i-1:04x} ldc.i4.1")
        elif op == 0x2A:
            print(f"{indent}{i-1:04x} ret")
        elif op in (0x02, 0x03, 0x04, 0x25, 0x26, 0x00):
            pass
        elif op in (0x0E, 0x0F, 0x12, 0x13, 0x1E, 0x1F, 0x11):
            i += 1
        else:
            i += 4


t = asm.GetType("System.Management.ManagementObjectSearcher")
flags = (System.Reflection.BindingFlags.Static |
         System.Reflection.BindingFlags.NonPublic |
         System.Reflection.BindingFlags.Public)
for m in t.GetMethods(flags):
    if m.Name in ("InitializePlatformSupport", "CheckPlatformSupport", "ThrowIfNotSupported"):
        print(f"== {m.Name} ==")
        decode(m, "  ")
# 静态字段: 找含 platform/support 的
for f in t.GetFields(flags):
    if "platform" in f.Name.lower() or "support" in f.Name.lower():
        print(f"field: {f.Name} : {f.FieldType.FullName} (static={f.IsStatic}, literal={f.IsLiteral})")
        if f.IsLiteral or (f.IsStatic and not f.IsInitOnly):
            print("   value =", f.GetRawConstantValue())
print("== paramless ctor (修正解码) ==")
for c in t.GetConstructors(System.Reflection.BindingFlags.Instance |
                           System.Reflection.BindingFlags.NonPublic |
                           System.Reflection.BindingFlags.Public):
    if len(c.GetParameters()) == 0:
        decode(c, "  ")
        break
