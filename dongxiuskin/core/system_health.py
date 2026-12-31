"""系统健康与自检快照（System Health & Self-Diagnostics）。

提供零外部依赖的确定性系统体检，用于评估配置完整性、核心清单文件、
备份目录影子导入风险以及皮肤库目录结构。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class HealthIssue:
    severity: str  # "info" | "warn" | "error"
    code: str
    message: str


@dataclass(frozen=True)
class SystemHealthReport:
    score: int
    status: str
    issues: list[HealthIssue]
    metrics: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "status": self.status,
            "issues": [asdict(i) for i in self.issues],
            "metrics": dict(self.metrics),
        }


def evaluate_project_health(project_root: str | Path) -> SystemHealthReport:
    root = Path(project_root).resolve()
    issues: list[HealthIssue] = []
    score = 100

    # 1. 核心入口与包检查
    required_paths = [
        root / "main.py",
        root / "dongxiuskin" / "core" / "__init__.py",
        root / "dongxiuskin" / "core" / "config.py",
        root / "dongxiuskin" / "core" / "fsutil.py",
        root / "config.json",
    ]
    missing_core = [str(p.relative_to(root)) for p in required_paths if not p.exists()]
    if missing_core:
        score -= 35
        issues.append(HealthIssue("error", "MISSING_CORE", f"缺少核心文件: {', '.join(missing_core)}"))

    # 2. 备份目录影子导入风险检查
    shadowed_pkgs = [
        p for p in (root / "backup").rglob("dongxiuskin") if p.is_dir() and (p / "__init__.py").exists()
    ] if (root / "backup").exists() else []
    if shadowed_pkgs:
        score -= 10
        issues.append(
            HealthIssue(
                "warn",
                "BACKUP_SHADOW_PKG",
                f"检测到 {len(shadowed_pkgs)} 个 backup 内残留 dongxiuskin 包，需确保测试/运行隔离",
            )
        )

    # 3. 关键 JSON 清单语法校验
    json_targets = [
        root / "config.json",
        root / "version.json",
        root / "data" / "mayhem" / "manifest.json",
        root / "data" / "dongxiuskin-library.json",
    ]
    invalid_json: list[str] = []
    valid_json_count = 0
    manifest_ok = True
    manifest_patch = ""
    manifest_live_patch = ""
    for jf in json_targets:
        if not jf.exists():
            continue
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
            valid_json_count += 1
            if jf.name == "manifest.json" and isinstance(data, dict):
                manifest_patch = str(data.get("patch") or data.get("cn_patch") or "")
                manifest_live_patch = str(data.get("live_patch") or "")
                has_real_schema = any(
                    k in data
                    for k in ("schema_version", "patch", "live_patch", "generated_at", "files", "version", "updated_at")
                )
                if not has_real_schema:
                    manifest_ok = False
                    score -= 10
                    issues.append(HealthIssue("warn", "MANIFEST_SCHEMA", "manifest.json 缺少常见清单字段"))
        except (ValueError, OSError):
            invalid_json.append(str(jf.relative_to(root)))
            score -= 15
            issues.append(HealthIssue("error", "CORRUPT_JSON", f"JSON 解析失败: {jf.relative_to(root)}"))

    # 4. 皮肤库目录统计、synergy_rules 完整性守卫与 mayhem 残留备份统计
    skins_classic = root / "skins" / "classic"
    classic_dirs = sum(1 for d in skins_classic.iterdir() if d.is_dir()) if skins_classic.exists() else 0
    mayhem_dir = root / "data" / "mayhem"
    synergy_ok = True
    synergy_path = mayhem_dir / "synergy_rules.json"
    if synergy_path.exists():
        try:
            from dongxiuskin.core.mayhem_build_audit import audit_synergy_rules_integrity

            syn_data = json.loads(synergy_path.read_text(encoding="utf-8"))
            syn_issues = audit_synergy_rules_integrity(syn_data)
            if syn_issues:
                synergy_ok = False
                score -= 20
                issues.append(
                    HealthIssue(
                        "error",
                        "SYNERGY_RULES_BROKEN",
                        f"synergy_rules.json 完整性异常: {'; '.join(syn_issues)}",
                    )
                )
        except (ValueError, OSError):
            synergy_ok = False
            score -= 20
            issues.append(HealthIssue("error", "SYNERGY_RULES_CORRUPT", "synergy_rules.json 解析失败"))

    aug_count = 0
    aug_path = mayhem_dir / "augments.json"
    if aug_path.exists():
        try:
            aug_data = json.loads(aug_path.read_text(encoding="utf-8"))
            if isinstance(aug_data, dict):
                aug_count = len(aug_data)
        except (ValueError, OSError):
            score -= 10
            issues.append(HealthIssue("warn", "AUGMENTS_CORRUPT", "augments.json 解析失败"))

    playstyle_stats: dict[str, Any] = {"total": 0, "grades": {"A": 0, "B": 0, "C": 0, "D": 0}, "low_confidence_count": 0}
    tp_path = mayhem_dir / "trending_playstyles.json"
    if tp_path.exists():
        try:
            from dongxiuskin.core.mayhem_build_audit import summarize_playstyle_grades

            tp_raw = json.loads(tp_path.read_text(encoding="utf-8"))
            tp_map = tp_raw.get("playstyles", tp_raw) if isinstance(tp_raw, dict) else {}
            if isinstance(tp_map, dict):
                playstyle_stats = summarize_playstyle_grades(tp_map)
        except (ValueError, OSError):
            score -= 10
            issues.append(HealthIssue("warn", "PLAYSTYLES_CORRUPT", "trending_playstyles.json 解析失败"))

    backups_dir = mayhem_dir / "backups"
    mayhem_bak_files = 0
    mayhem_archived_backups = 0
    if mayhem_dir.exists():
        for p in mayhem_dir.rglob("*"):
            if not p.is_file() or not (".bak" in p.name or ".corrupt." in p.name):
                continue
            if backups_dir.exists() and backups_dir in p.parents:
                mayhem_archived_backups += 1
            else:
                mayhem_bak_files += 1
    if mayhem_bak_files > 0:
        score -= min(10, mayhem_bak_files * 2)
        issues.append(
            HealthIssue(
                "info",
                "MAYHEM_BACKUP_RESIDUE",
                f"检测到 {mayhem_bak_files} 个 data/mayhem 散落备份/损坏残留文件",
            )
        )

    score = max(0, min(100, score))
    if score >= 90:
        status = "healthy"
    elif score >= 70:
        status = "degraded"
    else:
        status = "critical"

    metrics = {
        "root": str(root),
        "shadowed_packages": len(shadowed_pkgs),
        "valid_json_files": valid_json_count,
        "invalid_json_files": len(invalid_json),
        "manifest_schema_ok": manifest_ok,
        "manifest_patch": manifest_patch,
        "manifest_live_patch": manifest_live_patch,
        "synergy_rules_ok": synergy_ok,
        "augment_count": aug_count,
        "playstyle_total": playstyle_stats["total"],
        "playstyle_low_confidence": playstyle_stats["low_confidence_count"],
        "playstyle_grades": playstyle_stats["grades"],
        "mayhem_bak_files": mayhem_bak_files,
        "mayhem_archived_backups": mayhem_archived_backups,
        "classic_skin_dirs": classic_dirs,
    }
    return SystemHealthReport(score=score, status=status, issues=issues, metrics=metrics)
