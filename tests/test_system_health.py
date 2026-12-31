from __future__ import annotations

import json
from pathlib import Path

from dongxiuskin.core.system_health import evaluate_project_health


def test_health_report_on_current_project() -> None:
    root = Path(__file__).resolve().parents[1]
    report = evaluate_project_health(root)
    assert 0 <= report.score <= 100
    assert report.status in {"healthy", "degraded", "critical"}
    assert report.metrics["valid_json_files"] >= 2
    assert report.metrics["manifest_schema_ok"] is True
    assert report.metrics["synergy_rules_ok"] is True
    assert report.metrics["augment_count"] >= 300
    assert report.metrics["playstyle_total"] >= 300
    assert report.score >= 90
    assert report.status == "healthy"
    payload = report.to_dict()
    parsed = json.loads(json.dumps(payload, ensure_ascii=False))
    assert parsed["score"] == report.score


def test_health_report_detects_missing_core(tmp_path: Path) -> None:
    report = evaluate_project_health(tmp_path)
    assert report.status == "critical"
    assert any(issue.code == "MISSING_CORE" for issue in report.issues)


def test_health_report_detects_manifest_schema_warning(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    core_dir = tmp_path / "dongxiuskin" / "core"
    core_dir.mkdir(parents=True)
    for name in ("__init__.py", "config.py", "fsutil.py"):
        (core_dir / name).write_text("", encoding="utf-8")
    manifest_dir = tmp_path / "data" / "mayhem"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "manifest.json").write_text('{"foo": "bar"}', encoding="utf-8")

    report = evaluate_project_health(tmp_path)
    assert report.metrics["manifest_schema_ok"] is False
    assert any(issue.code == "MANIFEST_SCHEMA" for issue in report.issues)


def test_health_report_counts_mayhem_bak_files(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    core_dir = tmp_path / "dongxiuskin" / "core"
    core_dir.mkdir(parents=True)
    for name in ("__init__.py", "config.py", "fsutil.py"):
        (core_dir / name).write_text("", encoding="utf-8")
    manifest_dir = tmp_path / "data" / "mayhem"
    backups_dir = manifest_dir / "backups"
    backups_dir.mkdir(parents=True)
    (manifest_dir / "item_aliases.json.bak_hybrid").write_text("{}", encoding="utf-8")
    (backups_dir / "trending_playstyles.bak.json").write_text("{}", encoding="utf-8")

    report = evaluate_project_health(tmp_path)
    assert report.metrics["mayhem_bak_files"] == 1
    assert report.metrics["mayhem_archived_backups"] == 1
    assert any(issue.code == "MAYHEM_BACKUP_RESIDUE" for issue in report.issues)


def test_health_report_detects_broken_synergy_rules(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    core_dir = tmp_path / "dongxiuskin" / "core"
    core_dir.mkdir(parents=True)
    for name in ("__init__.py", "config.py", "fsutil.py"):
        (core_dir / name).write_text("", encoding="utf-8")
    manifest_dir = tmp_path / "data" / "mayhem"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "synergy_rules.json").write_text('{"rules": []}', encoding="utf-8")

    report = evaluate_project_health(tmp_path)
    assert report.metrics["synergy_rules_ok"] is False
    assert any(issue.code == "SYNERGY_RULES_BROKEN" for issue in report.issues)


def test_cli_prints_health_summary() -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, str(root / "main.py"), "--cli"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0
    assert "健康:" in proc.stdout
    assert "/100 (" in proc.stdout
