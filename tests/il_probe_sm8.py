# -*- coding: utf-8 -*-
"""反编译 ManagementObjectSearcher..ctor 的 IL, 找 PlatformNotSupported 守卫的判定条件。"""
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
    if a.GetName().Name == "System.Management" and a.GetName().Version.Major == 8:
        asm = a
        break

t = asm.GetType("System.Management.ManagementObjectSearcher")
ctor = None
for c in t.GetConstructors():
    ps = c.GetParameters()
    if len(ps) == 2 and str(ps[0].ParameterType) == "System.String":
        ctor = c
        break
print("ctor:", ctor)

ONE_BYTE = set(range(0x00, 0x20)) - {0x0E, 0x0F, 0x12, 0x13, 0x1E, 0x1F, 0x11}  # 简化: 单字节主集
module = ctor.Module


def resolve_token(tok):
    try:
        if (tok >> 24) == 0x0A:   # MemberRef
            return str(module.ResolveMember(tok))
        if (tok >> 24) == 0x06:   # MethodDef
            return str(module.ResolveMethod(tok))
        if (tok >> 24) == 0x04:   # FieldDef
            return str(module.ResolveField(tok))
        if (tok >> 24) == 0x0B:   # TypeRef
            return str(module.ResolveType(tok))
    except Exception as e:
        return f"?tok{tok:x}({e})"
    return f"tok{tok:x}"


def decode(mi, indent=""):
    body = mi.GetMethodBody()
    if body is None:
        return
    il = body.GetILAsByteArray()
    i = 0
    while i < len(il):
        op = il[i]
        i += 1
        if op == 0x28:   # call
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} call {resolve_token(tok)}")
        elif op in (0x2B, 0x2C, 0x2D, 0x38, 0x39, 0x3B, 0x3C):  # br/brfalse/brtrue
            off = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} br[0x{op:x}] -> {i + off:04x}")
        elif op == 0x72:  # ldstr
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            try:
                s = module.ResolveString(tok)
                print(f"{indent}{i-5:04x} ldstr {s!r}")
            except Exception:
                print(f"{indent}{i-5:04x} ldstr ?")
        elif op == 0x73:  # newobj
            tok = il[i] | il[i+1] << 8 | il[i+2] << 16 | il[i+3] << 24
            i += 4
            print(f"{indent}{i-5:04x} newobj {resolve_token(tok)}")
        elif op == 0x7A:  # throw
            print(f"{indent}{i-1:04x} throw")
        elif op == 0x02:  # ldarg.0
            print(f"{indent}{i-1:04x} ldarg.0")
        elif op == 0x03:  # ldarg.1
            print(f"{indent}{i-1:04x} ldarg.1")
        elif op == 0x04:  # ldarg.2
            print(f"{indent}{i-1:04x} ldarg.2")
        elif op == 0x2A:  # ret
            print(f"{indent}{i-1:04x} ret")
        elif op in ONE_BYTE:
            pass  # 忽略其余单字节指令
        else:
            # 带操作数的其他指令按 1/2/4 字节跳过(粗略)
            if op in (0x0E, 0x0F):   # ldarg.s/ldarga.s
                i += 1
            elif op == 0x12:         # ldloca.s
                i += 1
            elif op == 0x13:         # ldloc.s
                i += 1
            elif op in (0x1E, 0x1F): # ldc.i4.s/ldc.r4 操作数
                i += 1
            else:
                i += 4


decode(ctor)
print("---- Initialize (若 ctor 调用它) ----")
for m in t.GetMethods(System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic):
    if m.Name == "Initialize" and len(m.GetParameters()) == 3:
        decode(m, "  ")
        break
