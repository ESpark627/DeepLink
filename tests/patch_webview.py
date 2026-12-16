# -*- coding: utf-8 -*-
"""修补 pywebview 的 winforms.py: .NET 8/10 移除了 FileDialogNative+IFileDialog 等
Vista 对话框内部互操作类型, 原版 OpenFolderDialog 在类体里对这些 None 直接 .GetMethod
导致导入崩溃。本脚本把反射结果全部空值安全化, show() 在类型缺失时抛 NotImplementedError。
DeepLink 不使用文件夹选择对话框, 此修补仅保证导入成功。幂等: 有标记则跳过。
"""
import io
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN = os.path.join(BASE, ".venv", "Lib", "site-packages", "webview", "platforms", "winforms.py")
MARK = "DEEPLINK-PATCHED"


def main():
    with io.open(WIN, "r", encoding="utf-8") as f:
        src = f.read()
    if MARK in src:
        print("已修补过, 跳过")
        return

    old_block = """class OpenFolderDialog:
    foldersFilter = 'Folders|\\n'
    flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic
    windowsFormsAssembly = Assembly.LoadWithPartialName('System.Windows.Forms')
    iFileDialogType = windowsFormsAssembly.GetType(
        'System.Windows.Forms.FileDialogNative+IFileDialog'
    )
    OpenFileDialogType = windowsFormsAssembly.GetType('System.Windows.Forms.OpenFileDialog')
    FileDialogType = windowsFormsAssembly.GetType('System.Windows.Forms.FileDialog')
    createVistaDialogMethodInfo = OpenFileDialogType.GetMethod('CreateVistaDialog', flags)
    onBeforeVistaDialogMethodInfo = OpenFileDialogType.GetMethod('OnBeforeVistaDialog', flags)
    getOptionsMethodInfo = FileDialogType.GetMethod('GetOptions', flags)
    setOptionsMethodInfo = iFileDialogType.GetMethod('SetOptions', flags)
    fosPickFoldersBitFlag = (
        windowsFormsAssembly.GetType('System.Windows.Forms.FileDialogNative+FOS')
        .GetField('FOS_PICKFOLDERS')
        .GetValue(None)
    )

    vistaDialogEventsConstructorInfo = windowsFormsAssembly.GetType(
        'System.Windows.Forms.FileDialog+VistaDialogEvents'
    ).GetConstructor(flags, None, [FileDialogType], [])
    adviseMethodInfo = iFileDialogType.GetMethod('Advise')
    unadviseMethodInfo = iFileDialogType.GetMethod('Unadvise')
    showMethodInfo = iFileDialogType.GetMethod('Show')
"""
    new_block = """class OpenFolderDialog:
    # DEEPLINK-PATCHED: .NET 8/10 已移除 FileDialogNative+IFileDialog 等 Vista 对话框
    # 内部互操作类型, 原版类体反射会 None.GetMethod 崩溃; 此处全部空值安全化。
    # DeepLink 不用文件夹选择对话框, show() 在类型缺失时抛 NotImplementedError。
    foldersFilter = 'Folders|\\n'
    flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic
    windowsFormsAssembly = Assembly.LoadWithPartialName('System.Windows.Forms')
    iFileDialogType = windowsFormsAssembly.GetType(
        'System.Windows.Forms.FileDialogNative+IFileDialog'
    )
    OpenFileDialogType = windowsFormsAssembly.GetType('System.Windows.Forms.OpenFileDialog')
    FileDialogType = windowsFormsAssembly.GetType('System.Windows.Forms.FileDialog')
    createVistaDialogMethodInfo = OpenFileDialogType.GetMethod('CreateVistaDialog', flags)
    onBeforeVistaDialogMethodInfo = OpenFileDialogType.GetMethod('OnBeforeVistaDialog', flags)
    getOptionsMethodInfo = FileDialogType.GetMethod('GetOptions', flags)
    setOptionsMethodInfo = (iFileDialogType.GetMethod('SetOptions', flags)
                            if iFileDialogType is not None else None)
    _fosType = windowsFormsAssembly.GetType('System.Windows.Forms.FileDialogNative+FOS')
    fosPickFoldersBitFlag = (_fosType.GetField('FOS_PICKFOLDERS').GetValue(None)
                             if _fosType is not None else 0)
    _vdeType = windowsFormsAssembly.GetType('System.Windows.Forms.FileDialog+VistaDialogEvents')
    vistaDialogEventsConstructorInfo = (_vdeType.GetConstructor(flags, None, [FileDialogType], [])
                                        if _vdeType is not None else None)
    adviseMethodInfo = (iFileDialogType.GetMethod('Advise')
                        if iFileDialogType is not None else None)
    unadviseMethodInfo = (iFileDialogType.GetMethod('Unadvise')
                          if iFileDialogType is not None else None)
    showMethodInfo = (iFileDialogType.GetMethod('Show')
                      if iFileDialogType is not None else None)
"""
    count = src.count(old_block)
    print("匹配类体块:", count)
    if count != 1:
        print("预期恰好 1 处, 中止")
        return
    src = src.replace(old_block, new_block)

    old_show = """    @classmethod
    def show(cls, parent=None, initialDirectory=None, allow_multiple=False, title=None):
        openFileDialog = WinForms.OpenFileDialog()
"""
    new_show = """    @classmethod
    def show(cls, parent=None, initialDirectory=None, allow_multiple=False, title=None):
        if OpenFolderDialog.createVistaDialogMethodInfo is None:
            raise NotImplementedError('Folder dialog is not available on this platform')
        openFileDialog = WinForms.OpenFileDialog()
"""
    c2 = src.count(old_show)
    print("匹配 show() 头部:", c2)
    if c2 != 1:
        print("预期恰好 1 处, 中止")
        return
    src = src.replace(old_show, new_show)

    with io.open(WIN, "w", encoding="utf-8") as f:
        f.write(src)
    print("winforms.py 已修补")


if __name__ == "__main__":
    main()
