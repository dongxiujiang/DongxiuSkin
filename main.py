#!/usr/bin/env python3
"""DongxiuSkin 启动器入口（PySide6 原生界面 + 首次启动进度窗与异常弹窗保护）。"""
from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

for _blas_env in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ.setdefault(_blas_env, "2")

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _ensure_stdio() -> None:
    if sys.stdout is None or sys.stderr is None:
        log_dir = ROOT / "data"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_f = open(log_dir / "dongxiuskin-ui.log", "a", encoding="utf-8", errors="replace")
        if sys.stdout is None:
            sys.stdout = log_f
        if sys.stderr is None:
            sys.stderr = log_f


def _show_error_box(title: str, msg: str) -> None:
    try:
        log_path = ROOT / "data" / "dongxiuskin-crash.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(msg, encoding="utf-8")
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg[:1200], title, 0x10)
            return
        except Exception:
            pass
    print(msg, file=sys.stderr)


def dongxiuskin_main() -> int:
    _ensure_stdio()
    parser = argparse.ArgumentParser(description="DongxiuSkin Launcher")
    parser.add_argument("--cli", action="store_true", help="输出状态后退出")
    parser.add_argument("--config", type=str, default="", help="配置文件路径")
    args = parser.parse_args()

    from dongxiuskin.core.app import DongxiuSkinApp
    from dongxiuskin.core.config import DongxiuSkinConfig

    cfg = DongxiuSkinConfig.load(args.config or None)

    if args.cli:
        from dongxiuskin.core.system_health import evaluate_project_health

        app = DongxiuSkinApp(cfg)
        app.dongxiuskin_start(start_bridge=False)
        health = evaluate_project_health(ROOT)
        print(
            f"DongxiuSkin v{app.state.version} | 皮肤库: {app.state.skin_count} 款 | "
            f"LCU: {app.state.lcu_connected} | 健康: {health.score}/100 ({health.status})"
        )
        app.dongxiuskin_stop()
        return 0

    from dongxiuskin.gui.bootstrap import run_with_splash

    def _init_app() -> DongxiuSkinApp:
        a = DongxiuSkinApp(cfg)
        # 原生界面不监听 50000 端口，端口由 dongxiuskin_server.py 独占
        a.dongxiuskin_start(start_bridge=False)
        return a

    app, pyside_ok = run_with_splash(_init_app)
    if not pyside_ok:
        _show_error_box("DongxiuSkin 启动失败", "未检测到 PySide6，请确认网络连接或手动安装 PySide6 后重试。")
        return 1
    from dongxiuskin.gui.native_window import run_native_ui
    return run_native_ui(app)


if __name__ == "__main__":
    try:
        raise SystemExit(dongxiuskin_main())
    except SystemExit:
        raise
    except Exception:
        _show_error_box("DongxiuSkin 启动异常", traceback.format_exc())
        raise SystemExit(1)
