"""dongxiuskin.gui - PySide6 原生 Windows 界面包（延迟导入，避免阻塞首次启动引导）。"""
from __future__ import annotations

__all__ = ["DongxiuSkinNativeWindow", "run_native_ui"]


def __getattr__(name: str):
    if name in ("DongxiuSkinNativeWindow", "run_native_ui"):
        from . import native_window
        return getattr(native_window, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
