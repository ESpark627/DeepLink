# -*- coding: utf-8 -*-
"""纯 Python 解析 WebView2.WinForms.dll 的 CLR 元数据, 定位 TypeRef 的 Name 字符串在 #Strings 堆中的实际偏移。"""
import struct

DLL = r".venv\Lib\site-packages\webview\lib\Microsoft.Web.WebView2.WinForms.dll"

with open(DLL, "rb") as f:
    d = f.read()

# --- PE 解析 ---
e_lfanew = struct.unpack_from("<I", d, 0x3C)[0]
num_sections = struct.unpack_from("<H", d, e_lfanew + 6)[0]
opt_size = struct.unpack_from("<H", d, e_lfanew + 20)[0]
opt_off = e_lfanew + 24
sections_off = opt_off + opt_size

sections = []
for i in range(num_sections):
    o = sections_off + i * 40
    name = d[o:o + 8].rstrip(b"\x00").decode("ascii", "replace")
    vsize, vaddr, rawsize, rawaddr = struct.unpack_from("<IIII", d, o + 8)
    sections.append((name, vaddr, vsize, rawaddr, rawsize))

def rva_to_off(rva):
    for name, vaddr, vsize, rawaddr, rawsize in sections:
        if vaddr <= rva < vaddr + max(vsize, rawsize):
            return rawaddr + (rva - vaddr)
    raise ValueError("RVA 不在任何节内: 0x%x" % rva)

# --- CLI 头 ---
magic = struct.unpack_from("<H", d, opt_off)[0]
dir_base = opt_off + (96 if magic == 0x10B else 112)
dd = dir_base + 14 * 8  # CLI 目录
cli_rva, cli_size = struct.unpack_from("<II", d, dd)
cli = rva_to_off(cli_rva)
meta_rva, meta_size = struct.unpack_from("<II", d, cli + 8)
meta = rva_to_off(meta_rva)

signature, major, minor, reserved, verlen = struct.unpack_from("<IHHII", d, meta)
version = d[meta + 16:meta + 16 + verlen].decode("ascii")
flags, streams = struct.unpack_from("<HH", d, meta + 16 + verlen)
print("元数据版本:", version, "流数量:", streams)

pos = meta + 16 + verlen + 4
streams_info = {}
for _ in range(streams):
    offset, size = struct.unpack_from("<II", d, pos)
    pos += 8
    name_end = d.index(b"\x00", pos)
    name = d[pos:name_end].decode("ascii")
    pos = (name_end + 1 + 3) & ~3
    streams_info[name] = (meta + offset, size)

print("流:", {k: (hex(v[0]), v[1]) for k, v in streams_info.items()})

strings_off, strings_size = streams_info["#Strings"]
table_off, table_size = streams_info["#~"]

# --- #~ 流: 表头 ---
reserved, major, minor, heap_sizes, reserved2, valid, sorted = struct.unpack_from("<IBBBQ B Q".replace(" ", ""), d, table_off)
# 上面格式写错了, 重新来: Reserved(4) Major(1) Minor(1) HeapSizes(1) Reserved2(1) Valid(8) Sorted(8)
reserved, major, minor, heap_sizes, reserved2 = struct.unpack_from("<IBBBB", d, table_off)
valid, sorted_mask = struct.unpack_from("<QQ", d, table_off + 8)
big_string = bool(heap_sizes & 0x01)
big_guid = bool(heap_sizes & 0x02)
big_blob = bool(heap_sizes & 0x04)
print("HeapSizes: string=%s guid=%s blob=%s" % (big_string, big_guid, big_blob))

TABLE_NAMES = ["Module", "TypeRef", "TypeDef", "FieldPtr", "Field", "MethodPtr", "MethodDef",
               "ParamPtr", "Param", "InterfaceImpl", "MemberRef", "Constant", "CustomAttribute",
               "FieldMarshal", "DeclSecurity", "ClassLayout", "FieldLayout", "StandAloneSig",
               "EventMap", "EventPtr", "Event", "PropertyMap", "PropertyPtr", "Property",
               "MethodSemantics", "MethodImpl", "ModuleRef", "TypeSpec", "ImplMap", "FieldRVA",
               "ENCLog", "ENCMap", "Assembly", "AssemblyProcessor", "AssemblyOS", "AssemblyRef",
               "AssemblyRefProcessor", "AssemblyRefOS", "File", "ExportedType", "ManifestResource",
               "NestedClass", "GenericParam", "MethodSpec", "GenericParamConstraint"]

rows = []
for i, name in enumerate(TABLE_NAMES):
    n = (valid >> i) & 1
    if n:
        cnt = struct.unpack_from("<I", d, table_off + 24 + 4 * sum(1 for j in range(i) if (valid >> j) & 1))[0]
        rows.append((i, name, cnt))

tables = {}
ROWSIZES = {
    "Module": 10, "TypeRef": 6, "TypeDef": 14, "FieldPtr": 2, "Field": 6, "MethodPtr": 2,
    "MethodDef": 14, "ParamPtr": 2, "Param": 6, "InterfaceImpl": 4, "MemberRef": 6,
    "Constant": 6, "CustomAttribute": 6, "FieldMarshal": 4, "DeclSecurity": 6,
    "ClassLayout": 8, "FieldLayout": 4, "StandAloneSig": 4, "EventMap": 4, "EventPtr": 2,
    "Event": 6, "PropertyMap": 4, "PropertyPtr": 2, "Property": 6, "MethodSemantics": 6,
    "MethodImpl": 6, "ModuleRef": 4, "TypeSpec": 4, "ImplMap": 8, "FieldRVA": 8,
    "ENCLog": 8, "ENCMap": 4, "Assembly": 16, "AssemblyProcessor": 4, "AssemblyOS": 12,
    "AssemblyRef": 18, "AssemblyRefProcessor": 4, "AssemblyRefOS": 12, "File": 4,
    "ExportedType": 8, "ManifestResource": 8, "NestedClass": 4, "GenericParam": 8,
    "MethodSpec": 4, "GenericParamConstraint": 4,
}
cursor = table_off + 24 + 4 * len(rows)
for tid, name, cnt in rows:
    tables[name] = (cursor, cnt)
    print("表 %-18s 行数=%4d 偏移=0x%x" % (name, cnt, cursor))
    cursor += cnt * ROWSIZES[name]
print("表数据结束: 0x%x (应为 #Strings 起点 0x%x)" % (cursor, strings_off))

# 直接读 TypeRef 表: ResolutionScope(2) Name(2/4) Namespace(2/4)
tr, n_tr = tables["TypeRef"]
str_w = 4 if big_string else 2
def read_str(idx):
    p = strings_off + idx
    end = d.index(b"\x00", p)
    return d[p:end].decode("utf-8", "replace")

print("=== 全部 TypeRef 行 ===")
for i in range(n_tr):
    o = tr + i * (2 + str_w * 2)
    scope, = struct.unpack_from("<H", d, o)
    name_idx = struct.unpack_from("<I" if big_string else "<H", d, o + 2)[0]
    ns_idx = struct.unpack_from("<I" if big_string else "<H", d, o + 2 + str_w)[0]
    name = read_str(name_idx)
    ns = read_str(ns_idx)
    if i < 12:
        print("TypeRef[%d] scope=%d '%s.%s'" % (i, scope, ns, name))
    if "Context" in name or "Menu" in name or name in ("Button", "StatusStrip"):
        print("TypeRef[%d] scope=%d '%s.%s' name@#Strings=0x%x(文件偏移 0x%x)" % (
            i, scope, ns, name, name_idx, strings_off + name_idx))
print("(前 12 行 + 含 Context/Menu/Button/StatusStrip 的行)")

# MethodDef 里名字含 ContextMenu 的行
md, n_md = tables["MethodDef"]
md_ws = str_w
print("=== MethodDef 含 ContextMenu ===")
for i in range(n_md):
    o = md + i * (4 + 2 + 2 + md_ws + (4 if big_blob else 2) + 2)
    name_idx = struct.unpack_from("<I" if big_string else "<H", d, o + 8)[0]
    sig_idx = struct.unpack_from("<I" if big_blob else "<H", d, o + 8 + md_ws)[0]
    name = read_str(name_idx)
    if "ContextMenu" in name:
        print("MethodDef[%d] '%s' sig_blob=0x%x" % (i, name, sig_idx))

# Property 表里名字含 ContextMenu 的行
pr, n_pr = tables["Property"]
print("=== Property 含 ContextMenu ===")
for i in range(n_pr):
    o = pr + i * (2 + md_ws + (4 if big_blob else 2))
    name_idx = struct.unpack_from("<I" if big_string else "<H", d, o + 2)[0]
    sig_idx = struct.unpack_from("<I" if big_blob else "<H", d, o + 2 + md_ws)[0]
    name = read_str(name_idx)
    if "ContextMenu" in name:
        print("Property[%d] '%s' sig_blob=0x%x" % (i, name, sig_idx))
