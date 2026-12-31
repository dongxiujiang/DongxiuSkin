"""DongxiuSkinDiagnostics - 独立于 GUI 的环境体检与缓存路径展示辅助模块。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .system_health import evaluate_project_health


@dataclass(frozen=True)
class DiagnosticItem:
    name: str
    level: str   # "ok" | "warn" | "err"
    detail: str

    def as_tuple(self) -> tuple[str, str, str]:
        return (self.name, self.level, self.detail)


def collect_diagnostics(app: Any, ifeo_state: tuple[bool, bool, str]) -> list[DiagnosticItem]:
    """收集 6 项核心运行环境体检结果（无 Qt 依赖，可独立单测与 CLI 复用）。"""
    is_admin = bool(app.overlay.dongxiuskin_is_admin())
    st = app.pengu.dongxiuskin_status()
    ifeo_set, ifeo_current, _ = ifeo_state
    bin_ok = (app.config.bin_dir / "mod-tools.exe").exists() and (app.config.bin_dir / "ltk_compat.exe").exists()
    game_ok = (app.config.game_path / "Game" / "DATA").exists() or app.config.game_path.exists()
    health = evaluate_project_health(app.config.app_dir if hasattr(app.config, "app_dir") else Path(__file__).resolve().parents[2])
    ifeo_level = "ok" if (ifeo_set and ifeo_current) else "warn"
    ifeo_desc = (
        "已开启（指向当前内置插件）"
        if (ifeo_set and ifeo_current)
        else (
            "检测到旧目录路径，请回首页点「① 首次开启换肤插件」刷新"
            if ifeo_set
            else "未开启，请回首页点「① 首次开启换肤插件」"
        )
    )
    return [
        DiagnosticItem("管理员权限", "ok" if is_admin else "warn", "已获取" if is_admin else "建议用管理员身份打开"),
        DiagnosticItem(
            "内置插件加载器 (pengu/)",
            "ok" if st.get("loader_installed") else "err",
            "已就绪" if st.get("loader_installed") else f"缺失 {app.pengu.core_dll}",
        ),
        DiagnosticItem(
            "内置换肤工具链 (bin/)",
            "ok" if bin_ok else "err",
            "mod-tools / ltk_compat 完整" if bin_ok else f"缺失工具，请检查 {app.config.bin_dir}",
        ),
        DiagnosticItem("换肤插件激活状态 (IFEO)", ifeo_level, ifeo_desc),
        DiagnosticItem(
            "游戏安装目录",
            "ok" if game_ok else "err",
            str(app.config.game_path) if game_ok else "路径不存在，请在下方「游戏与路径设置」修改",
        ),
        DiagnosticItem(
            "本地皮肤库资料 (skins/)",
            "ok" if app.library.skins else "err",
            f"共 {len(app.library.skins):,} 款可用",
        ),
        DiagnosticItem(
            "项目健康快照",
            "ok" if health.status == "healthy" else ("warn" if health.status == "degraded" else "err"),
            f"评分 {health.score}/100（{health.status}，告警 {len(health.issues)} 项）",
        ),
    ]


def format_diagnostics_text(items: list[tuple[str, str, str]]) -> str:
    return "\n".join(f"[{lv.upper()}] {n}: {d}" for n, lv, d in items)


def format_clean_target_label(path: Path, root: Path) -> str:
    """安全展示相对路径，避免缓存目录位于项目外时 relative_to 抛 ValueError。"""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)
