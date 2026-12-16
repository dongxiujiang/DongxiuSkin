"""DongxiuSkin 运行产物清理工具（安全白名单）。

只删除可自动重建的运行时产物，绝不触碰源码、配置、皮肤库索引。

用法：
  python tools/dongxiuskin_clean.py            # 预览（默认 dry-run）
  python tools/dongxiuskin_clean.py --apply    # 实际执行清理
  python tools/dongxiuskin_clean.py --verify   # 仅校验核心文件完整性
  python tools/dongxiuskin_clean.py --apply --force   # 忽略进程占用警告强制清理
"""
from __future__ import annotations

import argparse
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 可安全删除（程序运行时自动重建）
REMOVABLE_DIRS = [
    "data/overlay-engine",
    "data/overlay",
]
REMOVABLE_FILES = [
    "data/dongxiuskin-run.log",
    "data/dongxiuskin-ui.log",
    "data/dongxiuskin-crash.log",
    "data/bridge-events.jsonl",
    "data/bridge-events.log",
]
REMOVABLE_GLOBS = ["**/__pycache__"]

# 必须保留（校验用）
PROTECTED = [
    "main.py",
    "config.json",
    "version.json",
    "run.bat",
    "build_exe.bat",
    "README.md",
    "assets/dongxiuskin.ico",
    "assets/dongxiuskin.png",
    "launcher/dongxiuskin_launcher.cs",
    "data/dongxiuskin-library.json",
    "data/dongxiuskin-zh-cn.json",
    "bin/mod-tools.exe",
    "bin/cslol-dll.dll",
    "bin/ltk_compat.exe",
    "pengu/core.dll",
    "pengu/plugins/DongxiuSkinUnlock/index.js",
    "dongxiuskin/__init__.py",
    "dongxiuskin/core/app.py",
    "dongxiuskin/core/audio.py",
    "dongxiuskin/core/i18n.py",
    "dongxiuskin/core/lcu.py",
    "dongxiuskin/core/lcupeb.py",
    "dongxiuskin/core/overlay.py",
    "dongxiuskin/core/skinfetch.py",
    "dongxiuskin/core/bridge.py",
    "dongxiuskin/core/noconsole.py",
    "dongxiuskin/gui/native_window.py",
    "dongxiuskin/gui/theme.py",
    "dongxiuskin/gui/widgets.py",
    "dongxiuskin/gui/bootstrap.py",
    "dongxiuskin/plugins/DongxiuSkinUnlock/index.js",
    "tools/dongxiuskin_server.py",
    "tests/test_core.py",
    "tests/test_properties.py",
]


def dongxiuskin_port_busy(port: int = 50000) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def dongxiuskin_injector_running() -> list[str]:
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=8,
        ).stdout.decode("utf-8", "replace")
    except Exception:
        return []
    names = []
    for line in out.splitlines():
        low = line.lower()
        if '"mod-tools.exe"' in low or '"ltk-manager.exe"' in low:
            names.append(line.split(",")[0].strip('"'))
    return names


def dongxiuskin_targets() -> list[Path]:
    out: list[Path] = []
    for rel in REMOVABLE_DIRS:
        p = ROOT / rel
        if p.exists():
            out.append(p)
    for rel in REMOVABLE_FILES:
        p = ROOT / rel
        if p.exists():
            out.append(p)
    for pattern in REMOVABLE_GLOBS:
        out.extend(p for p in ROOT.glob(pattern) if p.is_dir())
    return out


def dongxiuskin_size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def dongxiuskin_verify() -> bool:
    missing = [rel for rel in PROTECTED if not (ROOT / rel).exists()]
    if missing:
        print("[verify] MISSING protected files:")
        for rel in missing:
            print(f"  - {rel}")
        return False
    print(f"[verify] OK — {len(PROTECTED)} protected files intact")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="DongxiuSkin runtime artifact cleaner")
    ap.add_argument("--apply", action="store_true", help="actually delete")
    ap.add_argument("--verify", action="store_true", help="verify protected files only")
    ap.add_argument("--force", action="store_true", help="ignore running-process warning")
    args = ap.parse_args()

    if args.verify:
        return 0 if dongxiuskin_verify() else 1

    targets = dongxiuskin_targets()
    total = sum(dongxiuskin_size(p) for p in targets)
    print(f"root: {ROOT}")
    print(f"targets: {len(targets)}  reclaim: {total / 1024 / 1024:.2f} MB")
    for p in targets:
        print(f"  {dongxiuskin_size(p) / 1024 / 1024:8.2f} MB  {p.relative_to(ROOT)}")

    if not args.apply:
        print("\n[preview] no files removed. use --apply to execute.")
        return 0

    warnings = []
    if dongxiuskin_port_busy():
        warnings.append("skin-change server is listening on port 50000 (Ctrl+C it first)")
    injectors = dongxiuskin_injector_running()
    if injectors:
        warnings.append(f"injector running: {', '.join(injectors)}")
    if warnings and not args.force:
        print("\n[abort] running components detected:")
        for w in warnings:
            print(f"  - {w}")
        print("stop them first, or pass --force")
        return 2

    removed = 0
    failed = []
    for p in targets:
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            removed += 1
            print(f"[removed] {p.relative_to(ROOT)}")
        except OSError as exc:
            failed.append((p, exc))
            print(f"[failed] {p.relative_to(ROOT)}: {exc}")

    print(f"\nremoved={removed} failed={len(failed)} reclaimed={total / 1024 / 1024:.2f}MB")
    ok = dongxiuskin_verify()
    return 0 if ok and not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
