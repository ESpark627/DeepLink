"""诊断: WebView2.WinForms 在 CoreCLR net8 下的 ContextMenu TypeLoadException"""
from pathlib import Path
import clr_loader, pythonnet
pythonnet.set_runtime(clr_loader.get_coreclr(runtime_config=r'lib\runtimeconfig.json'))
import clr
clr.AddReference('System.Windows.Forms')
import System.Windows.Forms as WF
print('WF loaded from:', WF.__name__)
print('ContextMenu:', hasattr(WF, 'ContextMenu'))
print('ContextMenuStrip:', hasattr(WF, 'ContextMenuStrip'))
print('Button:', hasattr(WF, 'Button'))
try:
    print('Control.ContextMenu prop:', WF.Control.ContextMenu)
except Exception as e:
    print('Control.ContextMenu ERR:', type(e).__name__, e)

# 直接看 8.0.19 程序集里到底有没有这些类型
from System.Reflection import Assembly
wf = Assembly.LoadFrom(r'C:\Program Files\dotnet\shared\Microsoft.WindowsDesktop.App\8.0.19\System.Windows.Forms.dll')
for name in ('System.Windows.Forms.ContextMenu', 'System.Windows.Forms.ContextMenuStrip',
             'System.Windows.Forms.Menu', 'System.Windows.Forms.MainMenu'):
    try:
        t = wf.GetType(name, False)
        print('GetType', name, '->', t is not None)
    except Exception as e:
        print('GetType', name, 'EXC:', e)

# WebView2.WinForms 元数据里谁引用了 ContextMenu
clr.AddReference(r'C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.0.19\System.Reflection.MetadataLoadContext.dll')
clr.AddReference(r'C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.0.19\System.Reflection.Metadata.dll')
from System.Collections.Generic import List
from System import String
from System.Reflection import MetadataLoadContext, PathAssemblyResolver
dll = str(Path(__file__).resolve().parent.parent / '.venv' / 'Lib' / 'site-packages' / 'webview' / 'lib' / 'Microsoft.Web.WebView2.WinForms.dll')
paths = List[String]()
paths.Add(dll)
paths.Add(r'C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.0.19\System.Runtime.dll')
paths.Add(r'C:\Program Files\dotnet\shared\Microsoft.WindowsDesktop.App\8.0.19\System.Windows.Forms.dll')
mlc = MetadataLoadContext(PathAssemblyResolver(paths))
asm = mlc.LoadFromAssemblyPath(dll)
t = asm.GetType('Microsoft.Web.WebView2.WinForms.WebView2')
print('WebView2 type:', t is not None, '| base:', t.BaseType.FullName if t else None)
hits = 0
for p in t.GetProperties():
    pn = str(p.PropertyType.FullName)
    if 'ContextMenu' in pn:
        print('PROP', p.Name, ':', pn); hits += 1
for m in t.GetMethods():
    rt = str(m.ReturnType.FullName)
    ps = [str(x.ParameterType.FullName) for x in m.GetParameters()]
    if 'ContextMenu' in rt or any('ContextMenu' in s for s in ps):
        print('METHOD', m.Name, '->', rt, ps); hits += 1
for c in t.GetConstructors():
    ps = [str(x.ParameterType.FullName) for x in c.GetParameters()]
    if any('ContextMenu' in s for s in ps):
        print('CTOR', ps); hits += 1
print('contextmenu hits:', hits)
