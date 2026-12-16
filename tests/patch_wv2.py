# -*- coding: utf-8 -*-
"""把 WebView2.WinForms.dll 中对 .NET 8 已移除的 System.Windows.Forms.ContextMenu 的引用
改写为同长度且存在的 StatusStrip。原理: 该程序集的 #Strings 堆中,
TypeRef[58] 的名字句柄指向 "get_ContextMenu" 方法名 blob 内部的子串 "ContextMenu"(文件偏移 0x4C04),
编译器共享子串存储。把 "get_ContextMenu" 整体改为 "get_StatusStrip"(等长替换),
TypeRef 名字、属性名、getter 名三者同步变为 StatusStrip, 反射可正常解析。
CoreCLR 不校验强名称签名, 按路径加载不受影响; IL 体中的成员调用我们从不触发。
"""
import os
import shutil

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DLL = os.path.join(BASE, ".venv", "Lib", "site-packages", "webview", "lib", "Microsoft.Web.WebView2.WinForms.dll")
BAK = DLL + ".orig"


def main():
    with open(DLL, "rb") as f:
        d = f.read()
    old = b"get_ContextMenu\x00"
    new = b"get_StatusStrip\x00"
    count = d.count(old)
    print("文件:", DLL, "大小:", len(d))
    print("匹配 b'get_ContextMenu\\x00' 次数:", count)
    if count == 0:
        print("已打过补丁, 跳过")
        return
    if count != 1:
        print("预期恰好 1 处, 中止")
        return
    if b"get_ContextMenuStrip" not in d:
        print("!! 未找到 get_ContextMenuStrip 保护串, 中止")
        return
    if not os.path.exists(BAK):
        shutil.copy2(DLL, BAK)
        print("已备份:", BAK)
    patched = d.replace(old, new)
    if b"get_ContextMenuStrip" not in patched or b"ContextMenuStrip" not in patched:
        print("!! 保护串被破坏, 中止")
        return
    with open(DLL, "wb") as f:
        f.write(patched)
    print("已写入补丁。开始验证...")

    import clr_loader
    import pythonnet

    pythonnet.set_runtime(clr_loader.get_coreclr(runtime_config=os.path.join(BASE, "lib", "runtimeconfig.json")))
    import clr

    from System.Reflection import Assembly, BindingFlags
    from System import TypeLoadException

    asm = Assembly.LoadFrom(DLL)
    t = asm.GetType("Microsoft.Web.WebView2.WinForms.WebView2")
    bad = 0
    for m in t.GetMembers(BindingFlags.Public | BindingFlags.Instance | BindingFlags.Static | BindingFlags.FlattenHierarchy):
        try:
            if hasattr(m, "PropertyType"):
                _ = m.PropertyType
            elif hasattr(m, "ReturnType"):
                _ = m.ReturnType
            elif hasattr(m, "FieldType"):
                _ = m.FieldType
            elif hasattr(m, "EventHandlerType"):
                _ = m.EventHandlerType
        except TypeLoadException as e:
            bad += 1
            print("  仍失败:", m.MemberType, m.Name, e)
    if bad == 0:
        print("反射验证通过 ✓")
        from Microsoft.Web.WebView2.WinForms import WebView2 as W2
        print("pythonnet import WebView2 OK:", W2)
        print("PATCH SUCCESS")
    else:
        print("仍有 %d 个成员失败" % bad)


if __name__ == "__main__":
    main()
