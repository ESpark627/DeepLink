"""日志：同时输出到控制台与 logs/app.log（滚动，最多 2MB x 2）"""
import logging
import sys
from logging.handlers import RotatingFileHandler

from server.paths import LOG_DIR

LOG_FILE = LOG_DIR / "app.log"


def setup_logging(level=logging.INFO):
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(level)
    if not any(getattr(h, "_deeplink", False) for h in root.handlers):
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh._deeplink = True
        root.addHandler(sh)
        try:
            fh = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
            fh.setFormatter(fmt)
            fh._deeplink = True
            root.addHandler(fh)
        except Exception:
            pass
    return logging.getLogger("deeplink")
