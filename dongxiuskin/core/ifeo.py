"""DongxiuSkinIfo - 官方 Pengu Loader 兼容的 IFEO 激活（ACE 安全路径）。

证据：Pengu Loader.exe UTF16 字符串序列（偏移段 38-59）：
  SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options
  Debugger
  reg add "HKLM\\<BASE>\\<LaneClientUx.exe>" /v "Debugger" /t REG_SZ /d "rundll32 \\"...\\", #6000" /f
  LeagueClient.exe / LeagueClientUx.exe
  rundll32 "<core.dll>", #6000

关键：IFEO 结构是每个进程名一个【子键】，Debugger 是该子键下的值。
不是把进程名当作 IFEO_BASE 下的值名 —— 那是错误位置，激活不会生效。

core.dll 导出 ordinal 6000 = 加载器入口（codex-analysis2.txt 已列）。
IFEO 在进程创建早期加载 core.dll，不产生远程线程，ACE 不拦截。
"""
from __future__ import annotations

import winreg
from dataclasses import dataclass
from pathlib import Path

IFEO_BASE = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options"
# 只挂 LeagueClientUx.exe。LeagueClient.exe 是主进程，WeGameLauncher 启动它；
# 若它也被 IFEO 拦截，bootstrapper 拿到主进程命令行却去创建 UX → 客户端起不来。
# 原版 Pengu Loader 的 IFEO 只针对 UX 进程。
TARGETS = ("LeagueClientUx.exe",)


@dataclass
class DongxiuSkinIfoResult:
    ok: bool
    message: str
    entries: list[str]


def _debugger_value(core_dll: Path) -> str:
    # 原版 ikun换肤.exe 的精确 UTF16 token: 'rundll32 "' + core.dll + '", #6000'
    # 实测带 %* 会因 Windows IFEO 自动转发叠加而报 error 0x00000002，去掉。
    return f'rundll32 "{core_dll}", #6000'


def _subkey(name: str) -> str:
    return f"{IFEO_BASE}\\{name}"


def dongxiuskin_ifeo_install(core_dll: str | Path, game_dir: str | Path | None = None) -> DongxiuSkinIfoResult:
    core = Path(core_dll).resolve()
    if not core.exists():
        return DongxiuSkinIfoResult(False, f"core.dll 不存在: {core}", [])
    # 原版 IFEO Debugger 指向 loader 根的 core.dll（pengu_proxy.txt 告知 loaderpath）。
    val = _debugger_value(core)
    entries: list[str] = []
    for name in TARGETS:
        try:
            sub = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, _subkey(name),
                                     0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY)
            try:
                winreg.SetValueEx(sub, "Debugger", 0, winreg.REG_SZ, val)
                entries.append(name)
            finally:
                winreg.CloseKey(sub)
        except OSError:
            # 单个进程失败不致命；两个都失败才返回失败
            pass
    ok = bool(entries)
    return DongxiuSkinIfoResult(
        ok,
        f"IFEO 已设置: {', '.join(entries)} -> {val}" if ok else "IFEO 设置失败（需管理员 / HKLM 64 位视图）",
        entries,
    )


def dongxiuskin_ifeo_remove() -> DongxiuSkinIfoResult:
    removed: list[str] = []
    # 清理全部可能的键（包括旧版本误设的 LeagueClient.exe）
    for name in ("LeagueClientUx.exe", "LeagueClient.exe"):
        try:
            sub = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _subkey(name),
                                 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY)
            try:
                winreg.DeleteValue(sub, "Debugger")
                removed.append(name)
            finally:
                winreg.CloseKey(sub)
        except OSError:
            pass
    return DongxiuSkinIfoResult(True, f"IFEO 已清除: {', '.join(removed) or '无'}", removed)


def dongxiuskin_ifeo_status() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in ("LeagueClientUx.exe", "LeagueClient.exe"):
        try:
            sub = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _subkey(name),
                                 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
            try:
                out[name] = str(winreg.QueryValueEx(sub, "Debugger")[0])
            finally:
                winreg.CloseKey(sub)
        except OSError:
            out[name] = ""
    return out
