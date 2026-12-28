"""DongxiuSkin - 本地换肤启动器（独立绿色版）。

分层结构：
  core     配置 / 日志 / 皮肤包 / LCU / 授权 / 挂载状态机 / 更新 / 无黑框补丁
  gui      PySide6 原生 Windows 界面 + Tkinter 兼容回退
  plugins  Pengu 客户端选皮肤插件
"""
__version__ = "0.1.0"
__all__ = ["core", "gui"]

import os as _os

# 限制 OpenBLAS/OMP/MKL 预分配线程池大小，防止 32 线程 CPU 上 import numpy 瞬间吃掉 ~740MB 提交内存
for _blas_env in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    _os.environ.setdefault(_blas_env, "2")

from .core.noconsole import install_no_console_patch

install_no_console_patch()
