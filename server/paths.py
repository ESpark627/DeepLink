"""路径解析（frozen 感知）

- 源码运行：一切在项目根目录（web/、lib/、config.json、logs/）
- PyInstaller 冻结：资源（web/、lib/）随 exe 同级；配置与日志写入
  %LOCALAPPDATA%\\DeepLink（Program Files 等安装目录不可写）
"""
import os
import sys
from pathlib import Path

_FROZEN = bool(getattr(sys, "frozen", False))
_OVERRIDE = (os.environ.get("DEEPLINK_DATA_DIR") or "").strip()

if _OVERRIDE:
    # 多开实例：每个实例使用独立的数据目录（由 main.py 在导入前设置）
    DATA_DIR = Path(_OVERRIDE).expanduser()
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    APP_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) if _FROZEN else \
        Path(__file__).resolve().parent.parent
elif _FROZEN:
    # PyInstaller onedir: 资源打包在 _MEIPASS(_internal) 下; 配置与日志写入
    # %LOCALAPPDATA%\DeepLink(Program Files 等安装目录不可写)
    APP_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    _la = os.environ.get("LOCALAPPDATA") or str(APP_DIR)
    _candidate = Path(_la) / "DeepLink"
    # 写入探针：个别受限环境(组策略/杀软)可能拒写 AppData → 回退到系统临时目录
    try:
        _candidate.mkdir(parents=True, exist_ok=True)
        _probe = _candidate / ".write-test"
        _probe.touch()
        _probe.unlink()
        DATA_DIR = _candidate
    except OSError:
        import tempfile
        DATA_DIR = Path(tempfile.gettempdir()) / "DeepLink"
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    DATA_DIR = APP_DIR

WEB_DIR = APP_DIR / "web"
LIB_DIR = APP_DIR / "lib"
CONFIG_FILE = DATA_DIR / "config.json"
LOG_DIR = DATA_DIR / "logs"
