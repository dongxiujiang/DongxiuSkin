"""DongxiuSkinConfig - 配置读写。

所有相对路径均基于 DONGXIUSKIN_APP_DIR（即项目根目录），
确保项目文件夹移动到任意位置后仍可独立运行。
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .fsutil import atomic_write_json, backup_corrupt_file

DONGXIUSKIN_APP_DIR = Path(__file__).resolve().parents[2]


def _detect_lol_game_dir() -> str:
    """自动探测国服/WeGame/拳头英雄联盟真实安装目录（支持任意盘符与自定义文件夹）。

    优先级：
      1. 正在运行的 LeagueClientUx.exe 进程命令行（100% 精准，无视任意自定义目录）
      2. Windows 注册表（Tencent\\LOL / WeGame / Uninstall 项）
      3. 全盘（C~Z）常见路径 + 一层目录浅扫（WeGameApps / Games / Tencent / LOL 等）
    """
    def _is_lol_root(d: Path) -> bool:
        try:
            return (d / "Game" / "League of Legends.exe").exists() or (d / "LeagueClient" / "LeagueClient.exe").exists()
        except OSError:
            return False

    # 1) 优先从运行中的 LeagueClientUx.exe 进程读取（任意自定义路径 100% 命中）
    if os.name == "nt":
        try:
            from .lcupeb import dongxiuskin_lcu_from_peb
            peb = dongxiuskin_lcu_from_peb()
            if peb.ok and peb.game_dir:
                p = Path(peb.game_dir)
                if _is_lol_root(p):
                    return p.as_posix()
        except Exception:
            pass

    # 2) 查注册表（国服 WeGame / Tencent LOL 常见键）
    if os.name == "nt":
        try:
            import winreg
            reg_probes = (
                (winreg.HKEY_CURRENT_USER, r"Software\Tencent\LOL", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\LOL", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\LOL", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\英雄联盟", "InstallLocation"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\英雄联盟", "InstallLocation"),
            )
            for hive, subkey, valname in reg_probes:
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        val, _ = winreg.QueryValueEx(k, valname)
                        if val:
                            p = Path(str(val).strip().strip('"'))
                            if p.name.lower() == "leagueclient":
                                p = p.parent
                            if _is_lol_root(p):
                                return p.as_posix()
                except OSError:
                    pass
        except Exception:
            pass

    # 3) 扫描本机所有可用盘符（C~Z）的常见路径及浅层游戏目录
    rel_candidates = (
        "WeGameApps/英雄联盟（含经典模式）",
        "WeGameApps/英雄联盟",
        "WeGame/WeGameApps/英雄联盟（含经典模式）",
        "WeGame/WeGameApps/英雄联盟",
        "Program Files/Tencent/英雄联盟",
        "Program Files (x86)/Tencent/英雄联盟",
        "Tencent/英雄联盟",
        "Games/英雄联盟",
        "Game/英雄联盟",
        "英雄联盟",
        "英雄联盟（含经典模式）",
        "Riot Games/League of Legends",
    )
    drives = [f"{chr(c)}:" for c in range(ord("C"), ord("Z") + 1) if Path(f"{chr(c)}:/").exists()]
    for drive in drives:
        root = Path(drive + "/")
        for rel in rel_candidates:
            cand = root / rel
            if _is_lol_root(cand):
                return cand.as_posix()
    # 浅层兜底：扫描每个盘顶层目录（如 D:\MyGames\英雄联盟、E:\LOL）
    for drive in drives:
        root = Path(drive + "/")
        try:
            for top in root.iterdir():
                if not top.is_dir():
                    continue
                if _is_lol_root(top):
                    return top.as_posix()
                low = top.name.lower()
                if any(k in low for k in ("wegame", "game", "tencent", "lol", "riot", "英雄联盟", "游戏")):
                    try:
                        for sub in top.iterdir():
                            if sub.is_dir() and _is_lol_root(sub):
                                return sub.as_posix()
                    except OSError:
                        pass
        except OSError:
            pass
    return ""


@dataclass
class DongxiuSkinConfig:
    font_scale: float = 1.0
    lang: str = "zh-CN"
    theme: str = "dark"
    api_base: str = "https://TARGET_AUTH_HOST/api/v1"
    version_index_url: str = "https://TARGET_UPDATE_HOST/version.json"
    skin_library: str = "skins"
    game_dir: str = "C:/WeGameApps/英雄联盟（含经典模式）"
    tools_dir: str = "bin"
    loader_dir: str = "pengu"
    bridge_port: int = 50000
    game_patch: str = "16.23"
    injector_elevate: bool = True
    license_path: str = "data/dongxiuskin_license.dat"
    log_path: str = "data/dongxiuskin-run.log"
    mayhem_enabled: bool = True
    mayhem_data_repo: str = ""
    mayhem_hotkeys: dict[str, str] = field(
        default_factory=lambda: {
            "scan_picked": "f6",
            "next_style": "f7",
            "scan_cards": "f10",
            "toggle_overlay": "f11",
        }
    )
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | os.PathLike | None = None) -> "DongxiuSkinConfig":
        p = Path(path) if path else DONGXIUSKIN_APP_DIR / "config.json"
        cfg = cls()
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("config root must be a JSON object")
                for k in list(asdict(cfg).keys()):
                    if k in raw and k != "extra":
                        if k == "mayhem_hotkeys" and isinstance(raw[k], dict):
                            merged = dict(cfg.mayhem_hotkeys)
                            for hk, hv in raw[k].items():
                                if isinstance(hv, str) and hv.strip():
                                    merged[hk] = hv.strip().lower()
                            cfg.mayhem_hotkeys = merged
                        else:
                            setattr(cfg, k, raw[k])
                extra_val = raw.get("extra", {})
                cfg.extra = dict(extra_val) if isinstance(extra_val, dict) else {}
            except (ValueError, OSError):
                backup_corrupt_file(p)
        cfg._sanitize()
        # 新电脑若默认路径下没有 LOL（或被移动），自动全盘+进程+注册表探测并写回
        if not (cfg.game_path / "Game" / "League of Legends.exe").exists():
            found = _detect_lol_game_dir()
            if found:
                cfg.game_dir = found
                try:
                    cfg.save(p)
                except OSError:
                    pass
        return cfg

    def _sanitize(self) -> None:
        """规整配置字段边界，防止外部手改或异常值导致启动崩溃。"""
        try:
            fs = float(self.font_scale)
        except (TypeError, ValueError):
            fs = 1.0
        self.font_scale = max(0.5, min(3.0, fs))
        if self.theme not in ("light", "dark"):
            self.theme = "dark"
        try:
            port = int(self.bridge_port)
        except (TypeError, ValueError):
            port = 50000
        self.bridge_port = port if 1024 <= port <= 65535 else 50000
        if not isinstance(self.extra, dict):
            self.extra = {}

    def save(self, path: str | os.PathLike | None = None) -> Path:
        self._sanitize()
        p = Path(path) if path else DONGXIUSKIN_APP_DIR / "config.json"
        return atomic_write_json(p, asdict(self), ensure_ascii=False, indent=2)

    def resolve(self, value: str | os.PathLike) -> Path:
        p = Path(value)
        return p if p.is_absolute() else (DONGXIUSKIN_APP_DIR / p).resolve()

    @property
    def library_dir(self) -> Path:
        return self.resolve(self.skin_library)

    @property
    def bin_dir(self) -> Path:
        return self.resolve(self.tools_dir)

    @property
    def pengu_dir(self) -> Path:
        return self.resolve(self.loader_dir)

    @property
    def game_path(self) -> Path:
        return self.resolve(self.game_dir)

    @property
    def pem_path(self) -> Path:
        return self.bin_dir / "riotgames.pem"

    @property
    def index_path(self) -> Path:
        return self.resolve("data/dongxiuskin-library.json")
