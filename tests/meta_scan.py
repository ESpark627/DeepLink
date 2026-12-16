# -*- coding: utf-8 -*-
"""元数据扫描: 找出谁引用了 System.Windows.Forms.ContextMenu, 并验证 .NET 7 WinForms 是否仍有该类型。"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
META = os.path.join(BASE, "tests", "_meta")

import clr_loader
import pythonnet

pythonnet.set_runtime(clr_loader.get_coreclr(runtime_config=os.path.join(BASE, "lib", "runtimeconfig.json")))
import clr

clr.AddReference(os.path.join(META, "system.reflection.metadataloadcontext.dll"))
clr.AddReference(os.path.join(META, "system.collections.immutable.dll"))

from System.Reflection import MetadataLoadContext, PathAssemblyResolver
from System.Collections.Generic import List
from System import String

DOTNET = r"C:\Program Files\dotnet\shared"
CORE8 = os.path.join(DOTNET, "Microsoft.NETCore.App", "8.0.19")
DESK8 = os.path.join(DOTNET, "Microsoft.WindowsDesktop.App", "8.0.19")
CORE10 = os.path.join(DOTNET, "Microsoft.NETCore.App", "10.0.15")
DESK10 = os.path.join(DOTNET, "Microsoft.WindowsDesktop.App", "10.0.15")
WEBVIEW_LIB = os.path.join(BASE, ".venv", "Lib", "site-packages", "webview", "lib")


def collect_dlls(dirs):
    out = []
    for d in dirs:
        if not os.path.isdir(d):
            print("WARN 目录不存在:", d)
            continue
        for f in os.listdir(d):
            if f.lower().endswith(".dll"):
                out.append(os.path.join(d, f))
    return out


def scan_contextmenu(dll_path, label):
    print("=" * 60)
    print("扫描:", label)
    print("文件:", dll_path)
    search = collect_dlls([CORE8, DESK8, WEBVIEW_LIB, CORE10, DESK10])
    paths = List[String]()
    for p in search:
        paths.Add(p)
    resolver = PathAssemblyResolver(paths)
    mlc = MetadataLoadContext(resolver, "System.Private.CoreLib")
    try:
        asm = mlc.LoadFromAssemblyPath(dll_path)
    except Exception as e:
        print("加载失败:", e)
        return
    print("程序集:", asm.FullName)

    def typename(t):
        try:
            return str(t.FullName)
        except Exception:
            return str(t)

    def is_cm(t):
        try:
            n = str(t.FullName)
        except Exception:
            return False
        return n == "System.Windows.Forms.ContextMenu" or n == "System.Windows.Forms.Menu" or n == "System.Windows.Forms.MainMenu"

    hits = 0
    for t in asm.GetTypes():
        tn = str(t.FullName) if t.FullName else str(t)
        try:
            if t.BaseType and is_cm(t.BaseType):
                print("  [基类] %s -> %s" % (tn, t.BaseType.FullName)); hits += 1
            for i in t.GetInterfaces():
                if is_cm(i):
                    print("  [接口] %s : %s" % (tn, i.FullName)); hits += 1
        except Exception:
            pass
        try:
            for f in t.GetFields():
                if is_cm(f.FieldType):
                    print("  [字段] %s::%s : %s" % (tn, f.Name, typename(f.FieldType))); hits += 1
        except Exception:
            pass
        try:
            for p in t.GetProperties():
                if is_cm(p.PropertyType):
                    print("  [属性] %s::%s : %s" % (tn, p.Name, typename(p.PropertyType))); hits += 1
                try:
                    for prm in p.GetIndexParameters():
                        if is_cm(prm.ParameterType):
                            print("  [属性索引] %s::%s : %s" % (tn, p.Name, typename(prm.ParameterType))); hits += 1
                except Exception:
                    pass
        except Exception:
            pass
        try:
            for e in t.GetEvents():
                if is_cm(e.EventHandlerType):
                    print("  [事件] %s::%s : %s" % (tn, e.Name, typename(e.EventHandlerType))); hits += 1
        except Exception:
            pass
        try:
            for m in t.GetMethods():
                try:
                    if is_cm(m.ReturnType):
                        print("  [返回] %s::%s -> %s" % (tn, m.Name, typename(m.ReturnType))); hits += 1
                    for prm in m.GetParameters():
                        if is_cm(prm.ParameterType):
                            print("  [参数] %s::%s( %s : %s )" % (tn, m.Name, prm.Name, typename(prm.ParameterType))); hits += 1
                except Exception:
                    pass
        except Exception:
            pass
    print("引用 ContextMenu/Menu/MainMenu 的成员总数:", hits)


scan_contextmenu(
    os.path.join(WEBVIEW_LIB, "Microsoft.Web.WebView2.WinForms.dll"),
    "WebView2 SDK 1.0.4402.50 (net462)",
)
_ref7 = os.path.join(os.environ.get("TEMP", ""), "wdref7-pkg", "ref", "net7.0", "System.Windows.Forms.dll")
if os.path.isfile(_ref7):
    scan_contextmenu(_ref7, ".NET 7 WinForms 参考程序集 (ref/net7.0)")
else:
    print("跳过 .NET 7 WinForms 参考程序集（未找到 %TEMP%\\wdref7-pkg\\ref\\net7.0）")
