#!/usr/bin/env python3
"""独立启动 DongxiuSkin 性能与进程管家（无黑框，支持独立使用或提权运行）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_k, "2")

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.gui.perf_manager import run_standalone_manager

if __name__ == "__main__":
    raise SystemExit(run_standalone_manager())
