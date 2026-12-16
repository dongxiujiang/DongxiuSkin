"""dongxiuskin 首次启动图形化加载与依赖安装进度窗（白色清爽风格，无黑框）。"""
from __future__ import annotations

import importlib.util
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Callable


CN_PYPI_MIRRORS: tuple[tuple[str, str], ...] = (
    ("清华源", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("阿里云源", "https://mirrors.aliyun.com/pypi/simple/"),
    ("腾讯云源", "https://mirrors.cloud.tencent.com/pypi/simple"),
    ("中科大源", "https://pypi.mirrors.ustc.edu.cn/simple/"),
    ("官方源", "https://pypi.org/simple"),
)


def _has_pyside6() -> bool:
    return importlib.util.find_spec("PySide6") is not None


def _missing_mayhem_pkgs() -> list[str]:
    missing: list[str] = []
    if importlib.util.find_spec("rapidocr_onnxruntime") is None:
        missing.append("rapidocr-onnxruntime")
    if importlib.util.find_spec("mss") is None:
        missing.append("mss")
    return missing


def _pip_install_cn(
    pkgs: list[str],
    on_line: Callable[[str, str], None] | None = None,
    no_deps: bool = False,
) -> bool:
    """按国内高速 PyPI 镜像源顺序自动安装依赖（失败自动切换下一个源）。"""
    if not pkgs:
        return True
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    extra = ["--no-deps"] if no_deps else []
    for mirror_name, index_url in CN_PYPI_MIRRORS:
        host = index_url.split("://", 1)[-1].split("/", 1)[0]
        if on_line:
            on_line(mirror_name, f"正在连接{mirror_name}下载 {' / '.join(pkgs)} ...")
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "pip", "install",
                *extra,
                "--disable-pip-version-check",
                "--default-timeout", "30",
                "-i", index_url,
                "--trusted-host", host,
                *pkgs,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        if proc.stdout is not None:
            for raw in proc.stdout:
                line = raw.strip()
                if line and on_line:
                    on_line(mirror_name, line)
        if proc.wait() == 0:
            return True
    return False


def run_with_splash(init_app_fn: Callable[[], Any]) -> tuple[Any, bool]:
    """显示白色图形化进度窗：自动通过国内源静默安装缺失组件（PySide6 / OCR）并加载皮肤与海克斯数据。

    返回 (app_instance, pyside6_ready)。
    """
    need_install = not _has_pyside6()
    need_mayhem_pkgs = _missing_mayhem_pkgs()
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception:
        # 极端环境无 tkinter 时退回静默执行（同样走国内镜像源）
        to_install = (["PySide6"] if need_install else []) + need_mayhem_pkgs
        if to_install:
            _pip_install_cn(to_install)
        return init_app_fn(), _has_pyside6()

    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DongxiuSkin.Launcher.1")
        except Exception:
            pass

    root = tk.Tk()
    root.title("DongxiuSkin")
    try:
        from pathlib import Path
        ico = Path(__file__).resolve().parents[2] / "assets" / "dongxiuskin.ico"
        if ico.exists():
            root.iconbitmap(str(ico))
    except Exception:
        pass
    root.overrideredirect(False)
    root.resizable(False, False)
    w, h = 500, 225
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
    root.configure(bg="#ffffff")

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure(
        "Dongxiu.Horizontal.TProgressbar",
        troughcolor="#e2e8f0",
        background="#0284c7",
        bordercolor="#e2e8f0",
        lightcolor="#0284c7",
        darkcolor="#0284c7",
        thickness=10,
    )

    frame = tk.Frame(root, bg="#ffffff", padx=28, pady=24)
    frame.pack(fill="both", expand=True)

    tk.Label(
        frame, text="dongxiuskin 换肤助手", bg="#ffffff", fg="#0f172a",
        font=("Microsoft YaHei UI", 16, "bold"), anchor="w",
    ).pack(fill="x")

    lbl_step = tk.Label(
        frame, text="正在检查运行环境...", bg="#ffffff", fg="#334155",
        font=("Microsoft YaHei UI", 10), anchor="w", pady=8,
    )
    lbl_step.pack(fill="x")

    pbar = ttk.Progressbar(
        frame, style="Dongxiu.Horizontal.TProgressbar",
        orient="horizontal", mode="determinate", maximum=100, value=10,
    )
    pbar.pack(fill="x", pady=(6, 8))

    lbl_detail = tk.Label(
        frame, text="请稍候，马上就好", bg="#ffffff", fg="#64748b",
        font=("Microsoft YaHei UI", 9), anchor="w",
    )
    lbl_detail.pack(fill="x")

    msg_q: queue.Queue[tuple[str, Any]] = queue.Queue()
    result: dict[str, Any] = {"app": None, "ok": False, "error": "", "cancelled": False}
    active_sync: dict[str, Any] = {"obj": None}

    def _on_close() -> None:
        result["cancelled"] = True
        if active_sync["obj"] is not None:
            active_sync["obj"].stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)

    def _worker() -> None:
        try:
            if need_install:
                msg_q.put(("step", ("首次使用：正在通过国内镜像源安装界面组件...", 14, "正在连接国内高速源下载 PySide6，请保持网络畅通")))
                pct = [18]

                def _on_ui_line(mname: str, line: str) -> None:
                    low = line.lower()
                    if "downloading" in low:
                        pct[0] = min(48, pct[0] + 6)
                        msg_q.put(("step", (f"正在下载界面组件（{mname}）...", pct[0], line[:58])))
                    elif "installing collected" in low:
                        pct[0] = 54
                        msg_q.put(("step", ("正在安装界面组件...", pct[0], "即将完成安装，请稍候...")))
                    elif "successfully installed" in low:
                        pct[0] = 58
                        msg_q.put(("step", ("界面组件安装完成！", pct[0], "准备检查海克斯识别组件...")))

                _pip_install_cn(["PySide6"], on_line=_on_ui_line)

            if need_mayhem_pkgs and not result["cancelled"]:
                msg_q.put(("step", ("首次使用：正在通过国内镜像源下载海克斯 OCR 识别组件...", 60, f"自动下载 {' / '.join(need_mayhem_pkgs)}（仅需一次）")))
                pct_m = [62]

                def _on_ocr_line(mname: str, line: str) -> None:
                    low = line.lower()
                    if "downloading" in low:
                        pct_m[0] = min(78, pct_m[0] + 4)
                        msg_q.put(("step", (f"正在下载海克斯 OCR 组件（{mname}）...", pct_m[0], line[:58])))
                    elif "installing collected" in low:
                        pct_m[0] = 82
                        msg_q.put(("step", ("正在安装海克斯 OCR 组件...", pct_m[0], "即将完成安装，请稍候...")))
                    elif "successfully installed" in low:
                        pct_m[0] = 86
                        msg_q.put(("step", ("海克斯 OCR 组件安装完成！", pct_m[0], "正在加载本地资源...")))

                has_subdeps = all(
                    importlib.util.find_spec(m) is not None
                    for m in ("cv2", "onnxruntime", "pyclipper", "shapely", "yaml", "PIL", "numpy")
                )
                _pip_install_cn(need_mayhem_pkgs, on_line=_on_ocr_line, no_deps=has_subdeps)

            if not need_install and not need_mayhem_pkgs:
                msg_q.put(("step", ("正在启动主程序...", 20, "运行环境已就绪")))

            msg_q.put(("step", ("正在检查本地皮肤与海克斯资源...", 30, "读取皮肤库索引")))
            app = init_app_fn()

            # 若本地尚无海克斯大乱斗数据包，首次启动自动通过国内多镜像拉取最新版本
            if not result["cancelled"]:
                from ..core.mayhem_data import DongxiuSkinMayhemDataStore
                m_store = DongxiuSkinMayhemDataStore(
                    data_dir=app.config.resolve("data/mayhem"),
                    data_repo=app.config.mayhem_data_repo,
                    logger=app.logger,
                )
                if not m_store.loaded:
                    msg_q.put(("step", ("首次启动：正在通过国内镜像下载海克斯大乱斗数据包...", 88, "拉取最新海克斯胜率与动态出装数据...")))
                    m_store.check_and_update(force=True)

            # 在线版首次启动：多线程下载全部缺失皮肤资源，完成后再进入主界面
            from ..core.skinfetch import DongxiuSkinBulkSync, dongxiuskin_missing_skins
            missing = dongxiuskin_missing_skins(app.library.skins, app.library.root)
            if missing and not result["cancelled"]:
                msg_q.put((
                    "step",
                    (f"首次启动：正在多线程下载全部皮肤资源（共 {len(missing):,} 款）...", 1, "正在连接高速镜像通道，请稍候..."),
                ))
                sync_done = threading.Event()
                sync = DongxiuSkinBulkSync(
                    skins=app.library.skins,
                    skins_root=app.library.root,
                    on_progress=lambda p, txt: msg_q.put((
                        "step",
                        (f"首次启动：正在多线程下载皮肤资源 ({p}%)", p, txt),
                    )),
                    on_done=lambda _ok, _msg: sync_done.set(),
                    logger=app.logger,
                    workers=16,
                )
                active_sync["obj"] = sync
                sync.start()
                while not sync_done.wait(timeout=0.2):
                    if result["cancelled"]:
                        sync.stop()
                        break
                active_sync["obj"] = None

            if result["cancelled"]:
                return

            result["app"] = app
            result["ok"] = _has_pyside6()
            msg_q.put(("step", ("全部资源已就绪，正在打开主界面...", 100, "准备就绪")))
            time.sleep(0.18)
            msg_q.put(("done", None))
        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc)
            msg_q.put(("done", None))

    def _poll() -> None:
        try:
            while True:
                kind, payload = msg_q.get_nowait()
                if kind == "step":
                    step_txt, pct, detail = payload
                    lbl_step.config(text=step_txt)
                    pbar["value"] = pct
                    lbl_detail.config(text=detail)
                elif kind == "done":
                    root.destroy()
                    return
        except queue.Empty:
            pass
        root.after(60, _poll)

    threading.Thread(target=_worker, daemon=True, name="DongxiuskinBootstrap").start()
    root.after(60, _poll)
    root.mainloop()

    if result["cancelled"]:
        raise SystemExit(0)
    if result["error"]:
        raise RuntimeError(result["error"])
    return result["app"], bool(result["ok"])
