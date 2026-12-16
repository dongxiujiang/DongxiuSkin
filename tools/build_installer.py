"""DongxiuSkin 单文件小体积安装程序构建器。

流程：
  1. 剔除全部运行期缓存（data/overlay-engine、data/overlay、*.log）、backup/、__pycache__/、pengu 运行态文件；
  2. 调用系统 bsdtar LZMA2 固实压缩（多线程高压缩比 .tar.xz）生成极致小体积载荷；
  3. 用系统 .NET 4.0 csc.exe 编译带海克斯蓝金图标的原生 WinForms 安装向导 stub；
  4. 将 .tar.xz 载荷与 24 字节 DXSINST1 尾标拼接至 stub 末尾，产出单文件 dist/DongxiuSkin_Setup_v<ver>.exe。

用法：
  python tools/build_installer.py           # 完整离线安装包（含全部 11,051 款皮肤）
  python tools/build_installer.py --lite    # 极简更新包（不含 skins/，仅 ~3 MB）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSC_CANDIDATES = [
    Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
]


def _find_csc() -> Path:
    for p in CSC_CANDIDATES:
        if p.exists():
            return p
    raise FileNotFoundError("未找到系统 .NET 4.0 csc.exe")


def _compile_launcher(csc: Path, out_exe: Path) -> None:
    """编译最新 dongxiuskin.exe 启动器（优先使用内置 runtime\\pythonw.exe）。"""
    launcher_cs = ROOT / "launcher" / "dongxiuskin_launcher.cs"
    ico = ROOT / "assets" / "dongxiuskin.ico"
    if not launcher_cs.exists():
        return
    cmd = [
        str(csc), "/nologo", "/optimize+", "/target:winexe",
        f"/out:{out_exe}",
        "/r:System.Windows.Forms.dll",
    ]
    if ico.exists():
        cmd.append(f"/win32icon:{ico}")
    cmd.append(str(launcher_cs))
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="gbk", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"启动器编译失败:\n{proc.stdout}\n{proc.stderr}")


def _stage_runtime(stage_dir: Path, link_or_copy) -> int:
    """打包精简版独立 Python + PySide6 运行环境到 runtime/，使无 Python 电脑也能开箱即用。"""
    import fnmatch
    import importlib.util

    rt_dir = stage_dir / "runtime"
    rt_dir.mkdir(parents=True, exist_ok=True)
    base_prefix = Path(sys.base_prefix).resolve()
    count = 0

    # 1) 根目录核心可执行文件与运行库 DLL
    top_patterns = (
        "python.exe", "pythonw.exe", "python3.dll", "python3*.dll",
        "vcruntime*.dll", "msvcp*.dll", "libffi*.dll", "libcrypto*.dll",
        "libssl*.dll", "sqlite3.dll", "tcl86t.dll", "tk86t.dll", "zlib*.dll",
    )
    for f in base_prefix.iterdir():
        if not f.is_file():
            continue
        low = f.name.lower()
        if any(fnmatch.fnmatch(low, pat) for pat in top_patterns):
            link_or_copy(f, rt_dir / f.name)
            count += 1

    # 2) DLLs 目录（标准库 C 扩展与依赖 DLL）
    dlls_src = base_prefix / "DLLs"
    if dlls_src.exists():
        for f in dlls_src.iterdir():
            if not f.is_file():
                continue
            if f.suffix.lower() in (".pyd", ".dll"):
                link_or_copy(f, rt_dir / "DLLs" / f.name)
                count += 1

    # 3) tcl 目录（支撑首次启动引导进度窗）
    tcl_src = base_prefix / "tcl"
    if tcl_src.exists():
        for f in tcl_src.rglob("*"):
            if not f.is_file():
                continue
            parts_low = {p.lower() for p in f.relative_to(tcl_src).parts}
            if parts_low & {"demos", "tzdata", "msgs", "doc", "tests"}:
                continue
            link_or_copy(f, rt_dir / "tcl" / f.relative_to(tcl_src))
            count += 1

    # 4) Lib 标准库（剔除测试、IDLE、ensurepip、site-packages 与 __pycache__）
    lib_src = base_prefix / "Lib"
    skip_lib_dirs = {
        "site-packages", "test", "tests", "idlelib", "ensurepip",
        "turtledemo", "pydoc_data", "lib2to3", "__pycache__",
    }
    if lib_src.exists():
        for f in lib_src.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(lib_src)
            if any(p in skip_lib_dirs for p in rel.parts):
                continue
            if f.suffix.lower() in (".pyc", ".pyo", ".exe", ".lib"):
                continue
            link_or_copy(f, rt_dir / "Lib" / rel)
            count += 1

    # 5) 精简 PySide6 + shiboken6（仅保留 QtCore/QtGui/QtWidgets + 必需平台/样式/图片插件）
    sp_dst = rt_dir / "Lib" / "site-packages"
    for pkg_name in ("shiboken6", "PySide6"):
        spec = importlib.util.find_spec(pkg_name)
        if not spec or not spec.submodule_search_locations:
            raise RuntimeError(f"当前打包环境缺少 {pkg_name}，无法打包独立运行环境")
        pkg_src = Path(list(spec.submodule_search_locations)[0]).resolve()
        if pkg_name == "shiboken6":
            for f in pkg_src.rglob("*"):
                if not f.is_file():
                    continue
                rel = f.relative_to(pkg_src)
                if "__pycache__" in rel.parts or "docs" in rel.parts:
                    continue
                if f.suffix.lower() in (".pyc", ".pyo", ".pyi", ".lib", ".h", ".cmake"):
                    continue
                link_or_copy(f, sp_dst / "shiboken6" / rel)
                count += 1
        else:
            keep_top = {
                "__init__.py", "_config.py", "_git_pyside_version.py",
                "qtcore.pyd", "qtgui.pyd", "qtwidgets.pyd",
                "qt6core.dll", "qt6gui.dll", "qt6widgets.dll",
                "pyside6.abi3.dll", "pyside6.dll",
                "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
                "vcruntime140.dll", "vcruntime140_1.dll",
            }
            for f in pkg_src.iterdir():
                if f.is_file() and f.name.lower() in keep_top:
                    link_or_copy(f, sp_dst / "PySide6" / f.name)
                    count += 1
            # Qt 插件：仅保留 platforms/qwindows.dll + styles/ + imageformats/
            plugins_src = pkg_src / "plugins"
            for sub, allowed in (
                ("platforms", {"qwindows.dll"}),
                ("styles", None),
                ("imageformats", {"qico.dll", "qjpeg.dll", "qpng.dll", "qwebp.dll"}),
            ):
                d = plugins_src / sub
                if not d.exists():
                    continue
                for f in d.iterdir():
                    if not f.is_file() or f.suffix.lower() != ".dll":
                        continue
                    if allowed is not None and f.name.lower() not in allowed:
                        continue
                    link_or_copy(f, sp_dst / "PySide6" / "plugins" / sub / f.name)
                    count += 1

    # 6) 隔离自检：验证独立 runtime 不依赖外部环境即可加载 PySide6 + ssl + tkinter
    rt_py = rt_dir / "python.exe"
    env = os.environ.copy()
    env["PYTHONHOME"] = str(rt_dir)
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("PYTHONPATH", None)
    env["QT_PLUGIN_PATH"] = str(sp_dst / "PySide6" / "plugins")
    check = subprocess.run(
        [str(rt_py), "-I", "-c", "import PySide6.QtCore, PySide6.QtGui, PySide6.QtWidgets, ssl, zlib, ctypes; print('RUNTIME_OK')"],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
    )
    if check.returncode != 0 or "RUNTIME_OK" not in check.stdout:
        raise RuntimeError(f"独立 Python 运行环境自检失败:\n{check.stdout}\n{check.stderr}")
    return count


def _stage_tree(stage_dir: Path, include_skins: bool, include_runtime: bool = True, csc: Path | None = None) -> int:
    """将纯净发行文件复制到 staging 目录（优先用硬链接，秒级零额外磁盘占用）。"""
    def link_or_copy(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    count = 0
    # 1) 根目录必需文件（若提供了 csc，自动重新编译最新 dongxiuskin.exe）
    if csc is not None:
        _compile_launcher(csc, stage_dir / "dongxiuskin.exe")
        count += 1
        try:
            shutil.copy2(stage_dir / "dongxiuskin.exe", ROOT / "dongxiuskin.exe")
        except OSError:
            pass
    elif (ROOT / "dongxiuskin.exe").exists():
        link_or_copy(ROOT / "dongxiuskin.exe", stage_dir / "dongxiuskin.exe")
        count += 1

    root_files = [
        "main.py", "config.json", "version.json",
        "run.bat", "build_exe.bat", "README.md", "README_NativeUI.md",
        "DISCLAIMER.md", "LICENSE",
    ]
    for name in root_files:
        p = ROOT / name
        if p.exists():
            link_or_copy(p, stage_dir / name)
            count += 1

    # 2) 纯净源码、工具、资源（不打包 tests 测试用例）
    for rel_dir in ("assets", "bin", "dongxiuskin", "launcher", "tools"):
        src_dir = ROOT / rel_dir
        if not src_dir.exists():
            continue
        for f in src_dir.rglob("*"):
            if not f.is_file():
                continue
            if "__pycache__" in f.parts or f.suffix.lower() in (".pyc", ".pyo"):
                continue
            if rel_dir == "tools" and f.name == "build_installer.py":
                continue
            link_or_copy(f, stage_dir / f.relative_to(ROOT))
            count += 1

    # 3) pengu（仅 core.dll 与 plugins/，剔除本机运行态 config.ini / datastore）
    pengu_src = ROOT / "pengu"
    if (pengu_src / "core.dll").exists():
        link_or_copy(pengu_src / "core.dll", stage_dir / "pengu" / "core.dll")
        count += 1
    if (pengu_src / "plugins").exists():
        for f in (pengu_src / "plugins").rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                link_or_copy(f, stage_dir / f.relative_to(ROOT))
                count += 1

    # 4) data（两份核心皮肤索引 + 海克斯大乱斗数据库与图标，剔除 overlay-engine 缓存与日志）
    for name in ("dongxiuskin-library.json", "dongxiuskin-zh-cn.json"):
        p = ROOT / "data" / name
        if p.exists():
            link_or_copy(p, stage_dir / "data" / name)
            count += 1
    mayhem_src = ROOT / "data" / "mayhem"
    if mayhem_src.exists():
        for f in mayhem_src.rglob("*"):
            if not f.is_file():
                continue
            if f.suffix.lower() in (".tmp", ".bak", ".log"):
                continue
            link_or_copy(f, stage_dir / f.relative_to(ROOT))
            count += 1

    # 5) 内置精简 Python + PySide6 独立运行环境（无 Python 电脑免装环境直接运行）
    if include_runtime:
        print("      正在封装独立 Python + PySide6 运行环境并执行隔离自检...", flush=True)
        rt_count = _stage_runtime(stage_dir, link_or_copy)
        print(f"      独立运行环境就绪（{rt_count:,} 个文件，自检通过）", flush=True)
        count += rt_count

    # 6) 可选 skins 皮肤库
    if include_skins and (ROOT / "skins").exists():
        for f in (ROOT / "skins").rglob("*"):
            if f.is_file():
                link_or_copy(f, stage_dir / f.relative_to(ROOT))
                count += 1

    return count


def build_installer(include_skins: bool = True, level: int = 6, out_name: str = "", include_runtime: bool = True) -> Path:
    t0 = time.perf_counter()
    ver = "1.0.0"
    vf = ROOT / "version.json"
    if vf.exists():
        try:
            ver = str(json.loads(vf.read_text(encoding="utf-8")).get("version") or ver)
        except Exception:
            pass

    dist_dir = ROOT / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    if out_name:
        out_exe = dist_dir / out_name
    else:
        out_exe = dist_dir / (f"DongxiuSkin_Setup_v{ver}.exe" if include_skins else f"DongxiuSkin_Online_Setup_v{ver}.exe")

    csc = _find_csc()
    setup_cs = ROOT / "installer" / "dongxiuskin_setup.cs"
    ico = ROOT / "assets" / "dongxiuskin.ico"

    tmp = Path(tempfile.mkdtemp(prefix="dxs_pkg_"))
    try:
        stage = tmp / "stage"
        stage.mkdir()
        print("[1/3] 整理纯净发行文件...", flush=True)
        nfiles = _stage_tree(stage, include_skins=include_skins, include_runtime=include_runtime, csc=csc)
        raw_bytes = sum(f.stat().st_size for f in stage.rglob("*") if f.is_file())
        print(f"      已收集 {nfiles:,} 个文件，未压缩体积 {raw_bytes / 1048576:.2f} MB", flush=True)

        print(f"[2/3] LZMA2 多线程固实压缩 (level={level})...", flush=True)
        tar_xz = tmp / "payload.tar.xz"
        tar_cmd = [
            "tar", "-cJf", str(tar_xz),
            f"--options", f"xz:compression-level={level},xz:threads=0",
            "-C", str(stage), ".",
        ]
        proc = subprocess.run(tar_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise RuntimeError(f"tar 压缩失败: {proc.stderr or proc.stdout}")
        xz_bytes = tar_xz.stat().st_size
        print(f"      压缩完成：{xz_bytes / 1048576:.2f} MB（压缩率 {xz_bytes * 100 / max(1, raw_bytes):.1f}%）", flush=True)

        print("[3/3] 编译原生 WinForms 安装向导并封装单文件 EXE...", flush=True)
        stub_exe = tmp / "setup_stub.exe"
        csc_cmd = [
            str(csc), "/nologo", "/optimize+", "/target:winexe",
            f"/out:{stub_exe}",
            "/r:System.Windows.Forms.dll",
            "/r:System.Drawing.dll",
            "/r:Microsoft.CSharp.dll",
        ]
        if ico.exists():
            csc_cmd.append(f"/win32icon:{ico}")
        csc_cmd.append(str(setup_cs))
        proc2 = subprocess.run(csc_cmd, capture_output=True, text=True, encoding="gbk", errors="replace")
        if proc2.returncode != 0:
            raise RuntimeError(f"csc 编译失败:\n{proc2.stdout}\n{proc2.stderr}")

        # 拼接 stub + payload.tar.xz + 24B footer (DXSINST1 + offset + length)
        stub_size = stub_exe.stat().st_size
        with out_exe.open("wb") as out_f:
            with stub_exe.open("rb") as sf:
                shutil.copyfileobj(sf, out_f, 1024 * 1024)
            with tar_xz.open("rb") as pf:
                shutil.copyfileobj(pf, out_f, 1024 * 1024)
            out_f.write(b"DXSINST1" + struct.pack("<QQ", stub_size, xz_bytes))

        dt = time.perf_counter() - t0
        final_mb = out_exe.stat().st_size / 1048576.0
        print(f"完成！产物：{out_exe} ({final_mb:.2f} MB，耗时 {dt:.1f}s)", flush=True)
        return out_exe
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--online", "--lite", dest="online", action="store_true", help="生成按需在线皮肤库安装包（内置独立 Python + PySide6 环境）")
    ap.add_argument("--no-runtime", dest="no_runtime", action="store_true", help="不打包内置 Python 运行环境（仅限已装 Python+PySide6 的机器）")
    ap.add_argument("--level", type=int, default=6, help="LZMA2 压缩级别 (1-9，默认 6)")
    ap.add_argument("--out", type=str, default="", help="自定义输出文件名")
    args = ap.parse_args()
    build_installer(include_skins=not args.online, level=args.level, out_name=args.out, include_runtime=not args.no_runtime)
