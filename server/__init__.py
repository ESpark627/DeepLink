"""DeepLink深度连接 — 局域网设备中枢服务端"""
import os

# 在任何服务端子模块导入 numpy 之前生效（直接源码运行/测试入口也会经过这里）。
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

__version__ = "1.37"
