# -*- coding: utf-8 -*-
"""受控复现: pythonnet 反射 WebView2 时哪个成员触发 TypeLoadException。"""
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEBVIEW_LIB = os.path.join(BASE, ".venv", "Lib", "site-packages", "webview", "lib")

import clr_loader
import pythonnet

pythonnet.set_runtime(clr_loader.get_coreclr(runtime_config=os.path.join(BASE, "lib", "runtimeconfig.json")))
import clr

from System.Reflection import Assembly, BindingFlags
from System import TypeLoadException

clr.AddReference("System.Windows.Forms")

wv2_asm = Assembly.LoadFrom(os.path.join(WEBVIEW_LIB, "Microsoft.Web.WebView2.WinForms.dll"))
t = wv2_asm.GetType("Microsoft.Web.WebView2.WinForms.WebView2")
print("WebView2 类型:", t)

flags = BindingFlags.Public | BindingFlags.Instance | BindingFlags.Static | BindingFlags.FlattenHierarchy
culprits = []
for m in t.GetMembers(flags):
    try:
        if hasattr(m, "PropertyType"):
            _ = m.PropertyType
            try:
                _ = m.GetIndexParameters()
            except Exception:
                pass
        elif hasattr(m, "ReturnType"):
            _ = m.ReturnType
            _ = m.GetParameters()
        elif hasattr(m, "FieldType"):
            _ = m.FieldType
        elif hasattr(m, "EventHandlerType"):
            _ = m.EventHandlerType
        elif hasattr(m, "BaseType") and hasattr(m, "Name"):
            pass  # nested type
    except TypeLoadException as e:
        culprits.append((str(m.MemberType), m.Name, str(e)))
        print("  !!! 触发:", m.MemberType, m.Name, "->", e)

if not culprits:
    print("GetMembers(FlattenHierarchy) 无成员触发 TypeLoadException")
    print("=> 逐一检查基类链:")
    b = t
    while b is not None and str(b.FullName) != "System.Object":
        b = b.BaseType
        print("  基类:", b)
        try:
            for m in b.GetMembers(BindingFlags.Public | BindingFlags.Instance | BindingFlags.Static | BindingFlags.DeclaredOnly):
                try:
                    if hasattr(m, "PropertyType"):
                        _ = m.PropertyType
                    elif hasattr(m, "ReturnType"):
                        _ = m.ReturnType
                        _ = m.GetParameters()
                    elif hasattr(m, "FieldType"):
                        _ = m.FieldType
                    elif hasattr(m, "EventHandlerType"):
                        _ = m.EventHandlerType
                except TypeLoadException as e:
                    culprits.append(("base:" + str(b.FullName), m.Name, str(e)))
                    print("  !!! 基类触发:", b.FullName, m.MemberType, m.Name, "->", e)
        except Exception as e:
            print("  基类枚举异常:", b, e)
    print("基类链检查完毕")
print("culprits 总数:", len(culprits))
print("=" * 50)
print("在基类链上按 DeclaredOnly 搜索名字含 ContextMenu 的成员:")
b = t
depth = 0
while b is not None:
    bf = str(b.FullName)
    print("  [%d] %s" % (depth, bf))
    try:
        for m in b.GetMembers(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static | BindingFlags.DeclaredOnly):
            if "ContextMenu" in m.Name:
                print("      * 声明成员:", m.MemberType, m.Name)
                try:
                    if hasattr(m, "PropertyType"):
                        print("        类型:", m.PropertyType)
                    elif hasattr(m, "ReturnType"):
                        print("        返回:", m.ReturnType)
                except Exception as e:
                    print("        解析失败:", type(e).__name__, e)
    except Exception as e:
        print("     枚举异常:", type(e).__name__, e)
    if bf == "System.Object":
        break
    b = b.BaseType
    depth += 1
print("接口:")
for i in t.GetInterfaces():
    if "ContextMenu" in str(i.FullName):
        print("  接口引用 CM:", i.FullName)
print("=" * 50)
# 运行时 Control 的直接检查
ctrl = clr.GetClrType(System.Windows.Forms.Control) if False else None
print("运行时 Control 声明成员(DeclaredOnly)名字含 ContextMenu:")
from System.Windows.Forms import Control as _Control
for m in _Control.GetMembers(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static | BindingFlags.DeclaredOnly):
    if "ContextMenu" in m.Name:
        print("  *", m.MemberType, m.Name)
