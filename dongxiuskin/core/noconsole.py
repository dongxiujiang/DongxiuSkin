"""Windows 全局静默子进程补丁：禁止 tasklist/netstat/reg/pip 等弹出闪动黑框。"""
from __future__ import annotations

import subprocess
import sys

_PATCHED = False


def install_no_console_patch() -> None:
    global _PATCHED
    if _PATCHED or sys.platform != "win32":
        return
    _PATCHED = True
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    new_con = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    orig_init = subprocess.Popen.__init__

    def _patched_init(self, *args, **kwargs):
        flags = int(kwargs.get("creationflags", 0) or 0)
        if not (flags & new_con):
            kwargs["creationflags"] = flags | no_win
        if "startupinfo" not in kwargs or kwargs["startupinfo"] is None:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
            kwargs["startupinfo"] = si
        return orig_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _patched_init  # type: ignore[method-assign]
