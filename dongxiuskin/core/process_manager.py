"""DongxiuSkin 进程与系统性能管理核心（完全关闭 / EcoQoS 效率限流 / 锁小核 / 释放内存 / 可逆开机自启管理）。

所有操作均内置系统关键进程白名单保护：
- 绝不允许结束或限制 Windows 核心系统进程、显卡驱动、反作弊、英雄联盟游戏本体或当前管理进程；
- 开机自启禁用采用 Windows 原生 StartupApproved\\Run 机制（与任务管理器完全同步，不删除原注册表项，随时一键恢复）。
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import psutil

if sys.platform == "win32":
    import winreg


# ── 系统关键进程与游戏本体白名单（全小写） ─────────────────────────────
PROTECTED_EXES = frozenset({
    "system",
    "system idle process",
    "registry",
    "memory compression",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "lsaiso.exe",
    "svchost.exe",
    "dwm.exe",
    "explorer.exe",
    "fontdrvhost.exe",
    "conhost.exe",
    "audiodg.exe",
    "ctfmon.exe",
    "sihost.exe",
    "taskhostw.exe",
    "runtimebroker.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "shellexperiencehost.exe",
    "textinputhost.exe",
    "dllhost.exe",
    "wudfhost.exe",
    "spoolsv.exe",
    "msmpeng.exe",
    "mpdefendercoreservice.exe",
    "securityhealthservice.exe",
    "securityhealthsystray.exe",
    "nvdisplay.container.exe",
    "nvcontainer.exe",
    "vgtray.exe",
    "vgc.exe",
    "league of legends.exe",
    "riotclientservices.exe",
    "riotclientcrashhandler.exe",
})

# ── 常见软件分组与游戏优化建议映射 ────────────────────────────────────
# exe_lower -> (group_key, display_name, advice_level, advice_note)
# advice_level: "close" (建议游戏时彻底关闭), "limit" (建议限流/释放内存), "normal" (按需处理)
APP_CATALOG: Dict[str, Tuple[str, str, str, str]] = {
    "qqbrowser.exe": ("qqbrowser", "QQ 浏览器", "limit", "多进程/扩展吃内存，建议限核+释放内存或游戏时关闭"),
    "msedge.exe": ("msedge", "Microsoft Edge 浏览器", "limit", "多进程浏览器，建议限流或关闭多余标签"),
    "chrome.exe": ("chrome", "Google Chrome 浏览器", "limit", "多进程浏览器，建议限流或关闭多余标签"),
    "qq.exe": ("qq", "QQ (NTQQ)", "limit", "关闭窗口后仍常驻后台，建议彻底关闭或限流"),
    "weixin.exe": ("wechat", "微信 (Weixin)", "limit", "含小程序内核，建议限核+释放内存"),
    "wechatappex.exe": ("wechat", "微信 (Weixin)", "limit", "含小程序内核，建议限核+释放内存"),
    "wechat.exe": ("wechat", "微信 (WeChat)", "limit", "含小程序内核，建议限核+释放内存"),
    "awesun.exe": ("awesun", "向日葵远程控制 (AweSun)", "close", "开机自启远控后台，游戏时无需运行，建议彻底关闭"),
    "sunloginclient.exe": ("awesun", "向日葵远程控制 (AweSun)", "close", "开机自启远控后台，游戏时无需运行，建议彻底关闭"),
    "gameviewer.exe": ("gameviewer", "网易 UU 远程 (GameViewer)", "close", "远控常驻后台，游戏时无需运行，建议彻底关闭"),
    "memusvc.exe": ("memu", "逍遥模拟器服务 (MEmuSVC)", "close", "模拟器后台服务，游戏时无需运行，建议彻底关闭"),
    "lolaicoach.exe": ("wegame_extra", "WeGame AI 教练/录制", "close", "局内狂吃内存与 CPU，强烈建议游戏时关闭"),
    "icreatelol.exe": ("wegame_extra", "WeGame AI 教练/录制", "close", "局内狂吃内存与 CPU，强烈建议游戏时关闭"),
    "recorder.exe": ("wegame_extra", "WeGame AI 教练/录制", "close", "局内录制占内存与 IO，建议关闭"),
    "tgp_daemon.exe": ("wegame", "WeGame 后台服务", "limit", "建议限制优先级或小核运行"),
    "wegame.exe": ("wegame", "WeGame 主程序", "limit", "建议限制优先级或小核运行"),
    "leagueclient.exe": ("lol_client", "LOL 客户端大厅", "limit", "建议在 LOL 设置中开启「游戏期间关闭客户端」"),
    "leagueclientux.exe": ("lol_client", "LOL 客户端大厅", "limit", "建议在 LOL 设置中开启「游戏期间关闭客户端」"),
    "leagueclientuxrender.exe": ("lol_client", "LOL 客户端大厅", "limit", "局内常驻占 ~2GB 内存，建议客户端设置关闭"),
    "steam.exe": ("steam", "Steam 平台", "close", "非 Steam 游戏期间可彻底关闭省内存"),
    "steamwebhelper.exe": ("steam", "Steam 平台", "close", "非 Steam 游戏期间可彻底关闭省内存"),
    "gemini.exe": ("gemini", "Gemini 桌面端", "limit", "Electron 应用占内存，建议游戏时限流或关闭"),
    "argus-admin.exe": ("argus", "Argus 后台服务", "limit", "后台持续占用 CPU，建议限核降优先级"),
    "dingtalk.exe": ("dingtalk", "钉钉", "limit", "Electron 办公软件，游戏时建议关闭或限流"),
    "feishu.exe": ("feishu", "飞书", "limit", "Electron 办公软件，游戏时建议关闭或限流"),
    "cloudmusic.exe": ("cloudmusic", "网易云音乐", "limit", "听歌可保留并限核+释放内存"),
    "qqmusic.exe": ("qqmusic", "QQ 音乐", "limit", "听歌可保留并限核+释放内存"),
}

# 建议禁用开机自启的关键字匹配（小写）
STARTUP_RECOMMEND_DISABLE = {
    "awesun": "远程控制软件，用时再开即可，无需开机常驻",
    "sunlogin": "远程控制软件，用时再开即可，无需开机常驻",
    "gameviewer": "网易 UU 远程，用时再开即可，无需开机常驻",
    "memusvc": "逍遥模拟器后台服务，不玩模拟器时纯占资源",
    "steam": "游戏平台，玩 Steam 游戏时手动打开即可",
    "qqnt": "QQ 后台常驻 (/background)，关闭窗口也不退，建议手动开启",
    "qq": "QQ 后台常驻，建议手动开启",
    "weixin": "微信自启，可按需保留或手动打开",
    "cc switch": "非系统必需工具，可按需关闭自启",
}


@dataclass
class ProcessGroupInfo:
    group_key: str
    display_name: str
    exe_names: List[str]
    pids: List[int]
    proc_count: int
    rss_mb: float
    commit_mb: float
    cpu_pct: float
    advice_level: str = "normal"  # close | limit | normal | protected
    advice_note: str = ""
    is_limited: bool = False
    limit_desc: str = ""
    protected: bool = False


@dataclass
class StartupItem:
    name: str
    command: str
    hive: str  # "HKCU" | "HKLM"
    enabled: bool
    recommend_disable: bool = False
    note: str = ""


@dataclass
class ActionResult:
    ok_count: int = 0
    fail_count: int = 0
    freed_rss_mb: float = 0.0
    freed_commit_mb: float = 0.0
    message: str = ""
    errors: List[str] = field(default_factory=list)


# ── Windows Win32 底层限制封装（EcoQoS / 释放工作集） ──────────────────
class _PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_ulong),
        ("ControlMask", ctypes.c_ulong),
        ("StateMask", ctypes.c_ulong),
    ]


_PROCESS_SET_INFORMATION = 0x0200
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ProcessPowerThrottling = 4
_PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
_PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1


def _set_win_eco_qos(pid: int, enable: bool) -> bool:
    """为指定进程开启/关闭 Windows 11 效率模式 (EcoQoS)。"""
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_SET_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        state = _PROCESS_POWER_THROTTLING_STATE()
        state.Version = _PROCESS_POWER_THROTTLING_CURRENT_VERSION
        state.ControlMask = _PROCESS_POWER_THROTTLING_EXECUTION_SPEED
        state.StateMask = _PROCESS_POWER_THROTTLING_EXECUTION_SPEED if enable else 0
        res = kernel32.SetProcessInformation(
            handle,
            _ProcessPowerThrottling,
            ctypes.byref(state),
            ctypes.sizeof(state),
        )
        return bool(res)
    except Exception:
        return False
    finally:
        kernel32.CloseHandle(handle)


def _trim_win_working_set(pid: int) -> bool:
    """通知 Windows 立即清理指定进程的空闲物理工作集内存。"""
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    handle = kernel32.OpenProcess(
        _PROCESS_SET_QUOTA | _PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
    )
    if not handle:
        return False
    try:
        ok = bool(psapi.EmptyWorkingSet(handle))
        return ok
    except Exception:
        return False
    finally:
        kernel32.CloseHandle(handle)


def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class ProcessManager:
    """线程安全的进程监控、完全关闭、性能限流与可逆开机自启管理器。"""

    def __init__(self) -> None:
        self._logical_cpus = max(1, os.cpu_count() or 1)
        self._limited_groups: Dict[str, str] = {}  # group_key -> limit_desc
        self._self_pid = os.getpid()

    @property
    def logical_cpus(self) -> int:
        return self._logical_cpus

    def system_summary(self) -> Dict[str, float]:
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        cpu = psutil.cpu_percent(interval=None)
        return {
            "cpu_pct": round(cpu, 1),
            "ram_used_gb": round(vm.used / (1024 ** 3), 2),
            "ram_total_gb": round(vm.total / (1024 ** 3), 2),
            "ram_pct": round(vm.percent, 1),
            "ram_avail_gb": round(vm.available / (1024 ** 3), 2),
            "swap_used_gb": round(sw.used / (1024 ** 3), 2),
            "swap_total_gb": round(sw.total / (1024 ** 3), 2),
            "logical_cpus": float(self._logical_cpus),
        }

    def scan_process_groups(
        self,
        min_commit_mb: float = 20.0,
        include_protected: bool = False,
    ) -> List[ProcessGroupInfo]:
        """扫描并按软件聚合所有非系统进程，按提交内存降序排列。"""
        groups: Dict[str, dict] = {}
        for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                pid = int(p.info["pid"])
                if pid <= 4 or pid == self._self_pid:
                    continue
                raw_name = (p.info["name"] or "").strip()
                if not raw_name:
                    continue
                exe_low = raw_name.lower()
                protected = exe_low in PROTECTED_EXES
                if protected and not include_protected:
                    continue

                mem = p.info.get("memory_info")
                rss_mb = (getattr(mem, "rss", 0) or 0) / 1048576.0
                priv = getattr(mem, "private", None)
                commit_mb = (priv if priv is not None else getattr(mem, "rss", 0)) / 1048576.0
                cpu_pct = (p.info.get("cpu_percent") or 0.0) / self._logical_cpus

                cat = APP_CATALOG.get(exe_low)
                if cat:
                    gkey, dname, advice, note = cat
                else:
                    gkey = exe_low
                    dname = raw_name[:-4] if exe_low.endswith(".exe") else raw_name
                    advice = "protected" if protected else "normal"
                    note = "系统或游戏保护进程" if protected else ""

                entry = groups.get(gkey)
                if entry is None:
                    entry = {
                        "group_key": gkey,
                        "display_name": dname,
                        "exe_names": set(),
                        "pids": [],
                        "rss_mb": 0.0,
                        "commit_mb": 0.0,
                        "cpu_pct": 0.0,
                        "advice_level": advice,
                        "advice_note": note,
                        "protected": protected,
                    }
                    groups[gkey] = entry
                entry["exe_names"].add(raw_name)
                entry["pids"].append(pid)
                entry["rss_mb"] += rss_mb
                entry["commit_mb"] += commit_mb
                entry["cpu_pct"] += cpu_pct
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        result: List[ProcessGroupInfo] = []
        for gkey, e in groups.items():
            if not e["protected"] and e["advice_level"] == "normal":
                if e["commit_mb"] < min_commit_mb and e["rss_mb"] < min_commit_mb:
                    continue
            limit_desc = self._limited_groups.get(gkey, "")
            result.append(
                ProcessGroupInfo(
                    group_key=gkey,
                    display_name=e["display_name"],
                    exe_names=sorted(e["exe_names"]),
                    pids=e["pids"],
                    proc_count=len(e["pids"]),
                    rss_mb=round(e["rss_mb"], 1),
                    commit_mb=round(e["commit_mb"], 1),
                    cpu_pct=round(e["cpu_pct"], 1),
                    advice_level=e["advice_level"],
                    advice_note=e["advice_note"],
                    is_limited=bool(limit_desc),
                    limit_desc=limit_desc,
                    protected=e["protected"],
                )
            )

        result.sort(key=lambda x: (x.commit_mb, x.rss_mb), reverse=True)
        return result

    def _safe_target_procs(self, pids: List[int]) -> List[psutil.Process]:
        procs: List[psutil.Process] = []
        seen = set()
        for pid in pids:
            if pid <= 4 or pid == self._self_pid or pid in seen:
                continue
            try:
                p = psutil.Process(pid)
                if (p.name() or "").lower() in PROTECTED_EXES:
                    continue
                seen.add(pid)
                procs.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return procs

    def terminate_group(self, group: ProcessGroupInfo) -> ActionResult:
        """彻底结束指定软件的全部进程（含子进程与后台托盘进程）。"""
        res = ActionResult()
        if group.protected:
            res.errors.append(f"{group.display_name} 属于保护进程，禁止关闭")
            res.message = res.errors[0]
            return res

        targets = self._safe_target_procs(group.pids)
        extra: List[psutil.Process] = []
        seen_pids = {p.pid for p in targets}
        for p in targets:
            try:
                for ch in p.children(recursive=True):
                    if ch.pid not in seen_pids and (ch.name() or "").lower() not in PROTECTED_EXES:
                        seen_pids.add(ch.pid)
                        extra.append(ch)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        targets.extend(extra)

        rss_before = 0.0
        commit_before = 0.0
        for p in targets:
            try:
                mi = p.memory_info()
                rss_before += (mi.rss or 0) / 1048576.0
                commit_before += (getattr(mi, "private", mi.rss) or 0) / 1048576.0
                p.terminate()
            except psutil.NoSuchProcess:
                res.ok_count += 1
            except psutil.AccessDenied:
                res.fail_count += 1
                res.errors.append(f"PID {p.pid} 权限不足（请以管理员身份运行）")
            except Exception as exc:
                res.fail_count += 1
                res.errors.append(f"PID {p.pid}: {exc}")

        gone, alive = psutil.wait_procs(targets, timeout=1.5)
        res.ok_count += len(gone)
        for p in alive:
            try:
                p.kill()
                res.ok_count += 1
            except psutil.NoSuchProcess:
                res.ok_count += 1
            except psutil.AccessDenied:
                res.fail_count += 1
                res.errors.append(f"PID {p.pid} 强制结束被拒绝")
            except Exception as exc:
                res.fail_count += 1
                res.errors.append(f"PID {p.pid}: {exc}")

        self._limited_groups.pop(group.group_key, None)
        res.freed_rss_mb = round(rss_before, 1)
        res.freed_commit_mb = round(commit_before, 1)
        res.message = (
            f"已关闭 {group.display_name}：{res.ok_count} 个进程"
            f"（释放约 {res.freed_commit_mb:.0f} MB 提交 / {res.freed_rss_mb:.0f} MB 物理内存）"
        )
        if res.fail_count:
            res.message += f"，{res.fail_count} 个因权限不足跳过"
        return res

    def limit_group(
        self,
        group: ProcessGroupInfo,
        max_cores: int = 2,
        strict_idle: bool = False,
        trim_memory: bool = True,
    ) -> ActionResult:
        """限制软件性能：降 CPU 优先级 + 开启 Win11 效率模式(EcoQoS) + 锁定到末尾小核 + 可选释放物理内存。"""
        res = ActionResult()
        if group.protected:
            res.errors.append(f"{group.display_name} 属于保护进程，禁止限制")
            res.message = res.errors[0]
            return res

        max_cores = max(1, min(int(max_cores), self._logical_cpus))
        affinity_cores = list(range(self._logical_cpus - max_cores, self._logical_cpus))
        prio = (
            psutil.IDLE_PRIORITY_CLASS
            if strict_idle and sys.platform == "win32"
            else (psutil.BELOW_NORMAL_PRIORITY_CLASS if sys.platform == "win32" else 10)
        )

        targets = self._safe_target_procs(group.pids)
        rss_before = 0.0
        rss_after = 0.0
        for p in targets:
            try:
                mi0 = p.memory_info()
                rss_before += (mi0.rss or 0) / 1048576.0
                p.nice(prio)
                p.cpu_affinity(affinity_cores)
                _set_win_eco_qos(p.pid, True)
                if trim_memory:
                    _trim_win_working_set(p.pid)
                mi1 = p.memory_info()
                rss_after += (mi1.rss or 0) / 1048576.0
                res.ok_count += 1
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                res.fail_count += 1
                res.errors.append(f"PID {p.pid} 权限不足")
            except Exception as exc:
                res.fail_count += 1
                res.errors.append(f"PID {p.pid}: {exc}")

        mode_label = "极低(Idle)" if strict_idle else "低(Eco)"
        desc = f"{mode_label} · 限{max_cores}核"
        if res.ok_count > 0:
            self._limited_groups[group.group_key] = desc
        res.freed_rss_mb = round(max(0.0, rss_before - rss_after), 1)
        res.message = (
            f"已限制 {group.display_name}（{res.ok_count} 个进程 -> {desc} + Win11 效率模式）"
            + (f"，释放物理内存 {res.freed_rss_mb:.0f} MB" if trim_memory else "")
        )
        return res

    def restore_group(self, group: ProcessGroupInfo) -> ActionResult:
        """恢复指定软件的默认 CPU 优先级、全核心亲和性与关闭效率模式。"""
        res = ActionResult()
        all_cores = list(range(self._logical_cpus))
        normal_prio = psutil.NORMAL_PRIORITY_CLASS if sys.platform == "win32" else 0
        for p in self._safe_target_procs(group.pids):
            try:
                p.nice(normal_prio)
                p.cpu_affinity(all_cores)
                _set_win_eco_qos(p.pid, False)
                res.ok_count += 1
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                res.fail_count += 1
            except Exception as exc:
                res.fail_count += 1
                res.errors.append(str(exc))

        self._limited_groups.pop(group.group_key, None)
        res.message = f"已恢复 {group.display_name}（{res.ok_count} 个进程恢复正常优先级与全核调度）"
        return res

    def trim_group_memory(self, group: ProcessGroupInfo) -> ActionResult:
        """不关闭、不限速，仅将后台空闲物理内存压出给游戏使用。"""
        res = ActionResult()
        rss_before = 0.0
        rss_after = 0.0
        for p in self._safe_target_procs(group.pids):
            try:
                rss_before += (p.memory_info().rss or 0) / 1048576.0
                if _trim_win_working_set(p.pid):
                    res.ok_count += 1
                else:
                    res.fail_count += 1
                rss_after += (p.memory_info().rss or 0) / 1048576.0
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                res.fail_count += 1
        res.freed_rss_mb = round(max(0.0, rss_before - rss_after), 1)
        res.message = f"已清理 {group.display_name} 空闲工作集：释放物理内存 {res.freed_rss_mb:.0f} MB"
        return res

    # ── 开机自启项管理（Windows 原生 StartupApproved\\Run 可逆开关） ────
    def list_startup_items(self) -> List[StartupItem]:
        if sys.platform != "win32":
            return []
        items: List[StartupItem] = []
        run_subkey = r"Software\Microsoft\Windows\CurrentVersion\Run"
        approved_subkey = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"

        for hive_name, root_key in (("HKCU", winreg.HKEY_CURRENT_USER), ("HKLM", winreg.HKEY_LOCAL_MACHINE)):
            approved_map: Dict[str, bool] = {}
            try:
                with winreg.OpenKey(root_key, approved_subkey, 0, winreg.KEY_READ) as ak:
                    idx = 0
                    while True:
                        try:
                            vname, vdata, _ = winreg.EnumValue(ak, idx)
                            idx += 1
                            if isinstance(vdata, (bytes, bytearray)) and len(vdata) >= 1:
                                approved_map[vname.lower()] = (vdata[0] % 2 == 0)
                        except OSError:
                            break
            except OSError:
                pass

            try:
                with winreg.OpenKey(root_key, run_subkey, 0, winreg.KEY_READ) as rk:
                    idx = 0
                    while True:
                        try:
                            vname, vcmd, _ = winreg.EnumValue(rk, idx)
                            idx += 1
                            cmd_str = str(vcmd or "")
                            low_blob = f"{vname} {cmd_str}".lower()
                            rec_disable = False
                            note = ""
                            for kw, desc in STARTUP_RECOMMEND_DISABLE.items():
                                if kw in low_blob:
                                    rec_disable = True
                                    note = desc
                                    break
                            enabled = approved_map.get(vname.lower(), True)
                            items.append(
                                StartupItem(
                                    name=vname,
                                    command=cmd_str,
                                    hive=hive_name,
                                    enabled=enabled,
                                    recommend_disable=rec_disable,
                                    note=note,
                                )
                            )
                        except OSError:
                            break
            except OSError:
                continue

        items.sort(key=lambda x: (not x.recommend_disable, not x.enabled, x.name.lower()))
        return items

    def set_startup_enabled(self, item: StartupItem, enabled: bool) -> Tuple[bool, str]:
        """使用 Windows 原生 StartupApproved\\Run 启用或禁用开机自启（100% 可逆）。"""
        if sys.platform != "win32":
            return False, "仅支持 Windows 系统"
        root_key = winreg.HKEY_CURRENT_USER if item.hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        approved_subkey = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
        payload = bytes([0x02 if enabled else 0x03] + [0x00] * 11)
        try:
            with winreg.CreateKeyEx(root_key, approved_subkey, 0, winreg.KEY_SET_VALUE) as ak:
                winreg.SetValueEx(ak, item.name, 0, winreg.REG_BINARY, payload)
            state_txt = "已启用" if enabled else "已禁用（随时可一键恢复）"
            return True, f"{item.name} ({item.hive}) {state_txt}"
        except PermissionError:
            return False, f"{item.name} 位于 {item.hive}，需要管理员权限才能修改"
        except OSError as exc:
            return False, f"修改 {item.name} 失败：{exc}"
