# -*- coding: utf-8 -*-
"""用 System.Reflection.Metadata 检查 TypeRef 的名字到底存在哪里。"""
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DLL = os.path.join(BASE, ".venv", "Lib", "site-packages", "webview", "lib", "Microsoft.Web.WebView2.WinForms.dll")

import clr_loader
import pythonnet

pythonnet.set_runtime(clr_loader.get_coreclr(runtime_config=os.path.join(BASE, "lib", "runtimeconfig.json")))
import clr

clr.AddReference("System.Reflection.Metadata")
from System.Reflection.PortableExecutable import PEReader
from System.Reflection.Metadata import MetadataReader
from System.IO import File

with open(DLL, "rb") as f:
    raw = f.read()

fs = File.OpenRead(DLL)
pe = PEReader(fs)
mr = pe.GetMetadataReader()

print("=== TypeRef 表(名字含 Context/Menu 的行) ===")
for h in mr.TypeReferences:
    row = mr.GetTypeReference(h)
    name = mr.GetString(row.Name)
    ns = mr.GetString(row.Namespace)
    if "Context" in name or "Menu" in name:
        name_bytes = mr.GetStringBytes(row.Name).ToArray()
        ns_bytes = mr.GetStringBytes(row.Namespace).ToArray()
        print("TypeRef:", ns + "." + name)
        print("   Name bytes:", bytes(name_bytes))
        print("   NS   bytes:", bytes(ns_bytes))

print("=== MemberRef 表(名字含 Context/Menu 的行) ===")
for h in mr.MemberReferences:
    row = mr.GetMemberReference(h)
    name = mr.GetString(row.Name)
    if "Context" in name or "Menu" in name:
        nb = mr.GetStringBytes(row.Name).ToArray()
        print("MemberRef:", name, "->", bytes(nb))
        # 父级是谁
        parent = row.Parent
        try:
            pt = mr.GetTypeReference(parent)
            print("   parent TypeRef:", mr.GetString(pt.Namespace) + "." + mr.GetString(pt.Name))
        except Exception:
            print("   parent: (非 TypeRef)")
pe.Dispose()
fs.Dispose()
