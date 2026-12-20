"""DongxiuSkinPengu - Pengu Loader 客户端劫持/恢复。

复用原版现成的 Pengu Loader（core.dll 伪装 d3d9.dll），不重复造轮子：
  劫持 = 关闭客户端 -> 复制 core.dll -> LeagueClient/d3d9.dll + 启用 plugins
  恢复 = 关闭客户端 -> 删除 d3d9.dll（或还原 .bak） + 禁用 plugins
安装根：C:\\Program Files\\Pengu Loader（可用构造参数覆盖）。
"""
from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .config import DONGXIUSKIN_APP_DIR

DEFAULT_LOADER_DIR = DONGXIUSKIN_APP_DIR / "pengu"
DEFAULT_GAME_DIR = r"C:\WeGameApps\英雄联盟（含经典模式）"
CLIENT_PROCESSES = ("LeagueClientUx.exe", "LeagueClient.exe", "RiotClientServices.exe")
# 国服 WeGame 版：快捷方式指向 WeGameLauncher\launcher.exe，
# 直接跑 LeagueClient.exe 缺少 WeGame 引导参数会被 ACE 拒绝启动。
LAUNCHER_REL = "WeGameLauncher/launcher.exe"


@dataclass
class DongxiuSkinPenguResult:
    ok: bool
    action: str
    message: str
    detail: str = ""


class DongxiuSkinPengu:
    def __init__(self, loader_dir: str | Path = DEFAULT_LOADER_DIR,
                 game_dir: str | Path = DEFAULT_GAME_DIR) -> None:
        self.loader_root = Path(loader_dir)
        self.game_root = Path(game_dir)
        self.core_dll = self.loader_root / "core.dll"
        self.client_dir = self.game_root / "LeagueClient"
        self.target_dll = self.client_dir / "d3d9.dll"
        self.backup_dll = self.client_dir / "d3d9.dll.bak-dongxiuskin"
        self.config_file = self.loader_root / "config"
        self.plugins_config = self.loader_root / "config.ini"

    @staticmethod
    def dongxiuskin_client_running() -> list[str]:
        running = []
        for name in CLIENT_PROCESSES:
            try:
                out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6).stdout
                if name.lower() in out.lower():
                    running.append(name)
            except (OSError, subprocess.SubprocessError):
                pass
        return running

    @staticmethod
    def dongxiuskin_stop_client() -> tuple[bool, str]:
        """关闭客户端进程，释放 d3d9.dll 文件锁。返回 (是否全部关闭, 说明)。"""
        errors = []
        for name in CLIENT_PROCESSES:
            try:
                proc = subprocess.run(["taskkill", "/F", "/IM", name],
                                      capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)
                if proc.returncode != 0 and "access is denied" in proc.stderr.lower():
                    errors.append(f"{name}: Access denied (需管理员)")
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(f"{name}: {exc}")
        # 等待文件锁释放
        for _ in range(20):
            if not DongxiuSkinPengu.dongxiuskin_client_running():
                return True, "客户端已关闭"
            time.sleep(0.5)
        if errors:
            return False, "无法关闭客户端（" + "; ".join(errors) + "）。请以管理员身份启动启动器后重试。"
        return False, "客户端进程仍在运行，请手动退出客户端后重试"

    def dongxiuskin_sync_plugin(self) -> None:
        """确保 loader_root/plugins/DongxiuSkinUnlock/index.js 与项目内源码同步。"""
        src = DONGXIUSKIN_APP_DIR / "dongxiuskin" / "plugins" / "DongxiuSkinUnlock" / "index.js"
        dst = self.loader_root / "plugins" / "DongxiuSkinUnlock" / "index.js"
        if not src.exists():
            return
        try:
            if dst.resolve() == src.resolve():
                return
        except OSError:
            pass
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        except OSError:
            pass

    def _write_loader_config(self, disabled: bool) -> None:
        self.dongxiuskin_sync_plugin()
        value = "1" if disabled else "0"
        text = f"[General]\r\ndisabled={value}\r\nloaderpath={self.loader_root}\r\n"
        # core.dll 作为 d3d9.dll 在客户端目录加载，读的是同目录 config.ini；
        # 同时写 loader 自身目录的 config.ini，兼容两种加载方式。
        for target in (self.client_dir / "config.ini", self.plugins_config):
            try:
                from .fsutil import atomic_write_text
                atomic_write_text(target, text, encoding="utf-16")
            except OSError:
                pass

    def dongxiuskin_hot_restart_ux(self, pem_path: Path | None = None) -> bool:
        """通过 LCU POST /riotclient/kill-and-restart-ux 热重启客户端 UI，让 IFEO 生效。"""
        import base64
        import urllib.request
        from .lcu import DongxiuSkinLcuClient

        lcu = DongxiuSkinLcuClient.dongxiuskin_from_running_client(pem_path=pem_path)
        if not lcu.connected or not lcu.lock:
            return False
        try:
            ctx = lcu.dongxiuskin_ssl_context()
            auth = base64.b64encode(f"riot:{lcu.lock.password}".encode()).decode()
            req = urllib.request.Request(
                lcu.lock.base + "/riotclient/kill-and-restart-ux",
                data=b"",
                method="POST",
                headers={"Authorization": f"Basic {auth}"},
            )
            urllib.request.urlopen(req, context=ctx, timeout=10).read()
            return True
        except Exception:
            return False

    def dongxiuskin_start_client(self) -> int:
        """若客户端未运行，以管理员方式拉起游戏入口。"""
        if self.dongxiuskin_client_running():
            return 0
        exe = self.launcher_exe
        if not exe.exists():
            return 1
        try:
            import ctypes
            r = ctypes.windll.shell32.ShellExecuteW(None, "runas", str(exe), None, str(exe.parent), 1)
            return 0 if int(r) > 32 else 1
        except OSError:
            return 1

    @property
    def launcher_exe(self) -> Path:
        """WeGame 版真实入口：WeGameLauncher\\launcher.exe（快捷方式 TargetPath）。"""
        p = self.game_root / LAUNCHER_REL
        if p.exists():
            return p
        return self.client_dir / "LeagueClient.exe"

    def dongxiuskin_restart_client(self) -> DongxiuSkinPenguResult:
        """关闭并重新启动客户端。用于劫持/恢复后让新配置生效。"""
        ok, msg = self.dongxiuskin_stop_client()
        if not ok:
            return DongxiuSkinPenguResult(False, "restart", msg)
        self._write_loader_config(disabled=False)
        exe = self.launcher_exe
        if not exe.exists():
            return DongxiuSkinPenguResult(False, "restart", f"缺少客户端程序: {exe}")
        try:
            import ctypes
            r = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", str(exe), None, str(exe.parent), 1)
            if int(r) <= 32:
                return DongxiuSkinPenguResult(False, "restart", f"启动客户端失败 ShellExecuteW={r}")
        except OSError as exc:
            return DongxiuSkinPenguResult(False, "restart", f"启动客户端失败: {exc}")
        return DongxiuSkinPenguResult(True, "restart", "客户端已重新启动", str(exe))

    def dongxiuskin_status(self) -> dict:
        hijacked = False
        if self.target_dll.exists() and self.core_dll.exists():
            try:
                import hashlib
                h = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
                hijacked = h(self.target_dll) == h(self.core_dll)
            except OSError:
                hijacked = self.target_dll.exists()
        return {
            "loader_installed": self.core_dll.exists(),
            "hijacked": hijacked,
            "dll_present": self.target_dll.exists(),
            "backup_exists": self.backup_dll.exists(),
            "client_dir_exists": self.client_dir.exists(),
            "client_config_exists": (self.client_dir / "config.ini").exists(),
            "client_running": self.dongxiuskin_client_running(),
            "target_dll": str(self.target_dll),
        }

    def dongxiuskin_hijack(self) -> DongxiuSkinPenguResult:
        if not self.core_dll.exists():
            return DongxiuSkinPenguResult(False, "hijack", f"缺少 Pengu Loader: {self.core_dll}")
        if not self.client_dir.exists():
            return DongxiuSkinPenguResult(False, "hijack", f"缺少客户端目录: {self.client_dir}")

        # 客户端占用 d3d9.dll 会导致 WinError 32，先关闭
        if self.dongxiuskin_client_running():
            ok, msg = self.dongxiuskin_stop_client()
            if not ok:
                return DongxiuSkinPenguResult(False, "hijack", msg)

        try:
            # 已存在则先备份（仅备份一次，不覆盖已有备份）
            if self.target_dll.exists() and not self.backup_dll.exists():
                shutil.copy2(self.target_dll, self.backup_dll)
            shutil.copy2(self.core_dll, self.target_dll)
            self._write_loader_config(disabled=False)
        except OSError as exc:
            return DongxiuSkinPenguResult(False, "hijack", f"劫持失败: {exc}")
        return DongxiuSkinPenguResult(True, "hijack", "劫持完成，重启客户端生效",
                                  str(self.target_dll))

    def dongxiuskin_restore(self) -> DongxiuSkinPenguResult:
        # 同样先释放文件锁
        if self.dongxiuskin_client_running():
            ok, msg = self.dongxiuskin_stop_client()
            if not ok:
                return DongxiuSkinPenguResult(False, "restore", msg)
        removed = False
        try:
            if self.target_dll.exists():
                self.target_dll.unlink()
                removed = True
            if self.backup_dll.exists():
                shutil.copy2(self.backup_dll, self.target_dll)
                removed = False
            self._write_loader_config(disabled=True)
        except OSError as exc:
            return DongxiuSkinPenguResult(False, "restore", f"恢复失败: {exc}")
        msg = "已恢复原版（删除注入 DLL）" if removed else "已恢复原版（还原备份 DLL）"
        return DongxiuSkinPenguResult(True, "restore", msg, str(self.target_dll))
