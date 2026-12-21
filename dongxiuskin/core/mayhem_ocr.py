"""DongxiuSkinMayhemOCR - 高性能低开销海克斯识别引擎（WinRT 原生 OCR 优先 + RapidOCR 兜底）。

设计原则：
  1. 纯游戏外零注入：仅通过 Win32 API 获取窗口坐标 + mss/PIL 局部截屏；
  2. 极致低开销：优先复用 Windows 原生 WinRT OCR（常驻轻量 BelowNormal 桥接，空闲自动回收，单次 ~8-20ms）；
     无 WinRT 语言包时无缝回退至单线程 RapidOCR；未弹窗时 0 次 OCR 推理；
  3. 多比例自适应：同时兼容 16:9（1080P/2K/4K）、16:10（2560x1600）与 21:9 宽屏；
  4. 头像左侧 4 海克斯悬停扫描：按热键后以光标为锚点动态追焦 Tooltip 标题区，双级置信度防抖录入。
"""
from __future__ import annotations

import base64
import ctypes
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .mayhem_engine import AugmentMatch, DongxiuSkinMayhemEngine


@dataclass(frozen=True)
class ScreenRect:
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom


@dataclass
class AugmentCardLayout:
    slot_index: int
    card_rect: ScreenRect   # 卡片主体点击区域（排除底部重随按钮）
    title_rect: ScreenRect  # 标题文字 OCR 区域
    banner_rect: ScreenRect # 推荐评级条绘制位置（卡片正上方）


CN_PYPI_MIRRORS: tuple[tuple[str, str], ...] = (
    ("清华源", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("阿里云源", "https://mirrors.aliyun.com/pypi/simple/"),
    ("腾讯云源", "https://mirrors.cloud.tencent.com/pypi/simple"),
    ("中科大源", "https://pypi.mirrors.ustc.edu.cn/simple/"),
    ("官方源", "https://pypi.org/simple"),
)

DEFAULT_MAYHEM_HOTKEYS: dict[str, str] = {
    "scan_picked": "f6",
    "next_style": "f7",
    "scan_cards": "f10",
    "toggle_overlay": "f11",
}

_MOD_VK_MAP: dict[str, int] = {
    "alt": 0x12,
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
}

_KEY_VK_MAP: dict[str, int] = {
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{str(i): 0x30 + i for i in range(10)},
    **{chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)},
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "tab": 0x09,
    "space": 0x20,
}

_WINRT_BRIDGE_SCRIPT = Path(__file__).resolve().parent / "winrt_ocr_bridge.ps1"
_WINRT_AVAILABLE_CACHE: bool | None = None


def parse_hotkey_spec(spec: str, fallback: str = "") -> tuple[tuple[int, ...], int]:
    """将 'f6' / 'alt+1' / 'ctrl+f10' 解析为 (修饰键VK元组, 主键VK)。"""
    raw = (spec or fallback or "").strip().lower()
    if not raw:
        return (), 0
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    mods: list[int] = []
    main_vk = 0
    for part in parts:
        if part in _MOD_VK_MAP:
            vk = _MOD_VK_MAP[part]
            if vk not in mods:
                mods.append(vk)
        elif part in _KEY_VK_MAP:
            main_vk = _KEY_VK_MAP[part]
    if main_vk == 0 and fallback and fallback.strip().lower() != raw:
        return parse_hotkey_spec(fallback, "")
    return tuple(mods), main_vk


def format_hotkey_label(spec: str) -> str:
    parts = [p.strip() for p in (spec or "").split("+") if p.strip()]
    return "+".join(p.upper() if p.startswith("f") and p[1:].isdigit() else p.capitalize() for p in parts)


def is_hotkey_pressed(spec: str, fallback: str = "") -> bool:
    mods, main_vk = parse_hotkey_spec(spec, fallback)
    if main_vk <= 0 or not is_vk_pressed(main_vk):
        return False
    for mvk in mods:
        if not is_vk_pressed(mvk):
            return False
    # 纯单键热键（如 F6/F7/F10/F11）在按住 Ctrl/Alt 时不误触发
    if not mods:
        if is_vk_pressed(0x11) or is_vk_pressed(0x12):
            return False
    return True


def has_rapidocr_runtime() -> bool:
    return importlib.util.find_spec("rapidocr_onnxruntime") is not None


def has_winrt_ocr_runtime() -> bool:
    global _WINRT_AVAILABLE_CACHE
    if _WINRT_AVAILABLE_CACHE is not None:
        return _WINRT_AVAILABLE_CACHE
    if os.name != "nt" or not _WINRT_BRIDGE_SCRIPT.exists():
        _WINRT_AVAILABLE_CACHE = False
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell", "-NoProfile", "-NonInteractive", "-Command",
                "[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null; "
                "$l = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | Where-Object { $_.LanguageTag -like 'zh*' }; "
                "if ($l) { 'OK' } else { 'NO' }",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            creationflags=flags,
            timeout=5,
        )
        _WINRT_AVAILABLE_CACHE = proc.returncode == 0 and "OK" in (proc.stdout or "")
    except Exception:
        _WINRT_AVAILABLE_CACHE = False
    return _WINRT_AVAILABLE_CACHE


def has_ocr_runtime() -> bool:
    return has_winrt_ocr_runtime() or has_rapidocr_runtime()


def get_ocr_backend_label() -> str:
    if has_winrt_ocr_runtime():
        return "WinRT 原生OCR就绪"
    if has_rapidocr_runtime():
        return "RapidOCR就绪"
    return "需装OCR"


def has_mss_runtime() -> bool:
    return importlib.util.find_spec("mss") is not None


def _has_ocr_subdeps() -> bool:
    return all(
        importlib.util.find_spec(m) is not None
        for m in ("cv2", "onnxruntime", "pyclipper", "shapely", "yaml", "PIL", "numpy")
    )


def install_ocr_dependencies(on_status: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """通过国内高速 PyPI 镜像源自动静默安装 rapidocr-onnxruntime 与 mss。"""
    pkgs: list[str] = []
    if not has_rapidocr_runtime():
        pkgs.append("rapidocr-onnxruntime")
    if not has_mss_runtime():
        pkgs.append("mss")
    if not pkgs:
        return True, "OCR 与截屏依赖已就绪"

    no_deps_flag = ["--no-deps"] if _has_ocr_subdeps() else []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    last_err = ""
    for mirror_name, index_url in CN_PYPI_MIRRORS:
        host = index_url.split("://", 1)[-1].split("/", 1)[0]
        if on_status:
            on_status(f"正在通过{mirror_name}下载 {' / '.join(pkgs)} ...")
        cmd = [
            sys.executable, "-m", "pip", "install",
            *no_deps_flag,
            "--disable-pip-version-check",
            "--default-timeout", "30",
            "-i", index_url,
            "--trusted-host", host,
            *pkgs,
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=flags,
                timeout=360,
            )
            if proc.returncode == 0 and has_ocr_runtime():
                return True, f"OCR 识别组件已通过{mirror_name}安装成功"
            last_err = proc.stderr.decode("utf-8", "replace").strip()[:180]
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
    return False, f"所有国内镜像源均安装失败: {last_err}"


# ---- Win32 窗口与键鼠状态工具（纯 ctypes，无第三方依赖）----

class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def get_lol_game_window_rect() -> ScreenRect | None:
    """获取英雄联盟对局窗口（League of Legends (TM) Client）客户区的屏幕绝对坐标。"""
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW("RiotWindowClass", None)
        if not hwnd:
            for title in (
                "League of Legends (TM) Client",
                "英雄联盟 (TM) 客户端",
                "英雄联盟",
            ):
                hwnd = user32.FindWindowW(None, title)
                if hwnd:
                    break
        if not hwnd or not user32.IsWindowVisible(hwnd):
            return None
        rect = _RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w < 640 or h < 480:
            return None
        pt = _POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
            return None
        return ScreenRect(int(pt.x), int(pt.y), w, h)
    except Exception:
        return None


def get_cursor_pos() -> tuple[int, int] | None:
    if os.name != "nt":
        return None
    try:
        pt = _POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def is_vk_pressed(vk_code: int) -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk_code) & 0x8000)
    except Exception:
        return False


def _compute_ui_safe_box(win: ScreenRect) -> tuple[int, int, int, int]:
    """计算英雄联盟局内 16:9 居中安全 UI 框（兼容 16:9 / 16:10 2560x1600 / 21:9 宽屏）。"""
    if win.width * 9 >= win.height * 16:
        # 16:9 或 21:9：以高度为基准水平居中
        ui_h = win.height
        ui_w = min(win.width, int(round(ui_h * 16.0 / 9.0)))
    else:
        # 16:10（如 2560x1600）：以宽度为基准垂直居中，避免卡片纵坐标偏移
        ui_w = win.width
        ui_h = min(win.height, int(round(ui_w * 9.0 / 16.0)))
    ui_x = win.left + (win.width - ui_w) // 2
    ui_y = win.top + (win.height - ui_h) // 2
    return ui_x, ui_y, ui_w, ui_h


def compute_augment_card_layouts(win: ScreenRect) -> list[AugmentCardLayout]:
    """根据游戏客户区计算 3 张海克斯卡片的自适应 ROI（兼容 16:9、16:10 与 21:9）。"""
    ui_x, ui_y, ui_w, ui_h = _compute_ui_safe_box(win)

    centers_x = (0.308, 0.500, 0.692)
    card_w = int(ui_w * 0.168)
    title_w = int(ui_w * 0.180)

    card_top = ui_y + int(ui_h * 0.197)
    card_h = int(ui_h * 0.467)  # 精准贴合三选一卡片外金框（避开上方提示与底部重随按钮）

    # 覆盖卡片中上部标题区（y: 0.27 ~ 0.56），兼容不同 HUD 缩放
    title_top = ui_y + int(ui_h * 0.270)
    title_h = int(ui_h * 0.290)

    banner_h = max(44, int(ui_h * 0.052))
    banner_top = max(win.top + 8, card_top - banner_h - 8)

    layouts: list[AugmentCardLayout] = []
    for idx, cx_ratio in enumerate(centers_x):
        cx = ui_x + int(ui_w * cx_ratio)
        layouts.append(
            AugmentCardLayout(
                slot_index=idx,
                card_rect=ScreenRect(cx - card_w // 2, card_top, card_w, card_h),
                title_rect=ScreenRect(cx - title_w // 2, title_top, title_w, title_h),
                banner_rect=ScreenRect(cx - card_w // 2, banner_top, card_w, banner_h),
            )
        )
    return layouts


def compute_cursor_tooltip_rect(cursor_pos: tuple[int, int], win: ScreenRect) -> ScreenRect:
    """以当前光标为锚点，计算头像左侧海克斯 Tooltip 标题自适应截取框（覆盖长描述高弹窗）。"""
    mx, my = cursor_pos
    _, _, ui_w, ui_h = _compute_ui_safe_box(win)
    # 头像左侧悬停时，长描述/任务类海克斯 Tooltip 高度可达 360~450px，框体取 28% 宽 x 44% 高确保绝不截断顶部标题
    box_w = max(300, int(ui_w * 0.28))
    box_h = max(240, int(ui_h * 0.44))

    left = mx - int(box_w * 0.14)
    top = my - box_h - max(6, int(ui_h * 0.010))

    # 自动钳制在游戏窗口内（兼容极端边缘位置）
    if top < win.top + 4:
        top = min(win.bottom - box_h - 4, my + 16)
    left = max(win.left + 4, min(left, win.right - box_w - 4))
    top = max(win.top + 4, min(top, win.bottom - box_h - 4))
    return ScreenRect(left, top, min(box_w, win.width - 8), min(box_h, win.height - 8))


def compute_picked_augment_slot_centers(win: ScreenRect) -> list[tuple[int, int]]:
    """计算头像左侧 3×2 已选海克斯图标槽位中心坐标（实机 1080p 校准，自适应不同分辨率）。"""
    ui_x, ui_y, ui_w, ui_h = _compute_ui_safe_box(win)
    cols = (0.286, 0.308, 0.330)
    rows = (0.930, 0.972)
    return [
        (ui_x + int(ui_w * cx), ui_y + int(ui_h * cy))
        for cy in rows
        for cx in cols
    ]


def set_cursor_pos(x: int, y: int) -> bool:
    """移动 Windows 鼠标指针并发送轻微移动事件，触发游戏内悬停 Tooltip。"""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        ok = bool(user32.SetCursorPos(int(x), int(y)))
        # 触发轻量相对移动事件，确保 DirectX/LoL 立即响应悬停
        user32.mouse_event(0x0001, 0, 0, 0, 0)
        return ok
    except Exception:
        return False


def _grab_region_rgb(rect: ScreenRect) -> np.ndarray | None:
    """截取指定屏幕区域并返回 RGB uint8 numpy 数组（优先 mss，降级 PIL.ImageGrab）。"""
    if rect.width <= 4 or rect.height <= 4:
        return None
    if has_mss_runtime():
        try:
            import mss  # type: ignore[import-not-found]
            with mss.mss() as sct:
                mon = {"left": rect.left, "top": rect.top, "width": rect.width, "height": rect.height}
                shot = sct.grab(mon)
                arr = np.asarray(shot, dtype=np.uint8)
                return arr[:, :, 2::-1].copy()
        except Exception:
            pass
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom))
        return np.asarray(img.convert("RGB"), dtype=np.uint8)
    except Exception:
        return None


def _guess_rarity_from_rgb(rgb: np.ndarray) -> str:
    """根据标题区域顶部边框色彩粗略推断银/金/棱彩层级，用于词典匹配消歧。"""
    if rgb is None or rgb.size == 0:
        return ""
    h = max(1, rgb.shape[0] // 4)
    sample = rgb[:h, :, :].astype(np.float32)
    r, g, b = sample[:, :, 0], sample[:, :, 1], sample[:, :, 2]
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    sat = np.zeros_like(max_c, dtype=np.float32)
    np.divide(max_c - min_c, max_c, out=sat, where=max_c > 1e-3)
    mean_sat = float(np.mean(sat))
    mean_r = float(np.mean(r))
    mean_g = float(np.mean(g))
    mean_b = float(np.mean(b))

    if mean_sat < 0.18:
        return "silver"
    if mean_r > 135 and mean_g > 95 and mean_b < 110:
        return "gold"
    if mean_b > 130 and (mean_r > 110 or mean_g > 130):
        return "prismatic"
    return ""


class _WinRtOcrWorker:
    """常驻轻量 Windows 原生 WinRT OCR 桥接进程（懒加载 + 空闲 45s 自动回收）。"""

    IDLE_TIMEOUT_SEC = 45.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._unavailable = False
        self._last_used = 0.0

    def _start_locked(self) -> bool:
        if self._unavailable:
            return False
        if self._proc is not None and self._proc.poll() is None:
            return True
        if os.name != "nt" or not _WINRT_BRIDGE_SCRIPT.exists():
            self._unavailable = True
            return False
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                [
                    "powershell", "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass",
                    "-File", str(_WINRT_BRIDGE_SCRIPT),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
            ready = proc.stdout.readline().strip() if proc.stdout else ""
            if ready != "READY":
                try:
                    proc.terminate()
                except Exception:
                    pass
                self._unavailable = True
                return False
            self._proc = proc
            self._last_used = time.monotonic()
            return True
        except Exception:
            self._unavailable = True
            return False

    def recognize(self, rgb: np.ndarray) -> list[Any] | None:
        """返回与 RapidOCR 兼容的 [(box4pts, text, score), ...] 列表；不可用时返回 None。"""
        with self._lock:
            if not self._start_locked():
                return None
            assert self._proc is not None
            try:
                # 优先 JPEG 编码（~8-25KB，避免大图 PNG Base64 超过 Windows 匿名管道缓冲区引发阻塞）
                raw_bytes: bytes | None = None
                try:
                    import cv2  # type: ignore[import-not-found]
                    h_im, w_im = rgb.shape[:2]
                    use_jpg = (h_im * w_im) > 90000
                    if use_jpg:
                        ok, encoded = cv2.imencode(
                            ".jpg",
                            rgb[:, :, ::-1],
                            [int(cv2.IMWRITE_JPEG_QUALITY), 88],
                        )
                    else:
                        ok, encoded = cv2.imencode(
                            ".png",
                            rgb[:, :, ::-1],
                            [int(cv2.IMWRITE_PNG_COMPRESSION), 3],
                        )
                    if ok:
                        raw_bytes = encoded.tobytes()
                except Exception:
                    raw_bytes = None
                if raw_bytes is None:
                    from PIL import Image
                    buf = io.BytesIO()
                    Image.fromarray(rgb).save(buf, format="PNG", compress_level=1)
                    raw_bytes = buf.getvalue()

                if self._proc.stdin is None or self._proc.stdout is None:
                    self.close_locked()
                    return None
                b64_line = base64.b64encode(raw_bytes).decode("ascii")
                self._proc.stdin.write("B64:" + b64_line + "\n")
                self._proc.stdin.flush()
                raw = self._proc.stdout.readline().strip()
                self._last_used = time.monotonic()
                if not raw:
                    self.close_locked()
                    return None
                data = json.loads(raw)
                if isinstance(data, dict):
                    data = [data]
                items: list[Any] = []
                for entry in (data or []):
                    if not isinstance(entry, dict):
                        continue
                    txt = str(entry.get("text") or "").strip()
                    box = entry.get("box") or []
                    if not txt or len(box) != 4:
                        continue
                    x1, y1, x2, y2 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
                    quad = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
                    items.append((quad, txt, 0.96))
                return items
            except Exception:
                self.close_locked()
                return None

    def maybe_recycle_idle(self) -> None:
        with self._lock:
            if self._proc is not None and (time.monotonic() - self._last_used) >= self.IDLE_TIMEOUT_SEC:
                self.close_locked()

    def close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.write("EXIT\n")
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            try:
                if proc.stdout and not proc.stdout.closed:
                    proc.stdout.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self.close_locked()


class DongxiuSkinMayhemOCR:
    """海克斯三选一与头像左侧 Tooltip 识别器（WinRT 原生 OCR 优先 + 单线程 RapidOCR 兜底）。"""

    def __init__(self, engine: DongxiuSkinMayhemEngine) -> None:
        self.engine = engine
        self._winrt = _WinRtOcrWorker()
        self._rapid_ocr: Any | None = None
        self._rapid_init_failed = False
        self.last_raw_lines: list[list[str]] = []
        self.last_backend: str = ""
        self.last_infer_ms: float = 0.0

    def close(self) -> None:
        self._winrt.close()

    def maybe_recycle_idle(self) -> None:
        self._winrt.maybe_recycle_idle()

    def _ensure_rapidocr(self) -> Any | None:
        if self._rapid_ocr is not None:
            return self._rapid_ocr
        if self._rapid_init_failed:
            return None
        try:
            import onnxruntime as ort  # type: ignore[import-not-found]
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]

            # 强制锁定单线程，绝不抢占游戏多核帧数
            orig_inf = ort.InferenceSession

            def _single_thread_session(path_or_bytes, sess_options=None, *args, **kwargs):
                opts = sess_options if sess_options is not None else ort.SessionOptions()
                opts.intra_op_num_threads = 1
                opts.inter_op_num_threads = 1
                return orig_inf(path_or_bytes, sess_options=opts, *args, **kwargs)

            ort.InferenceSession = _single_thread_session  # type: ignore[misc]
            try:
                import rapidocr_onnxruntime.utils as _rutils  # type: ignore[import-not-found]
                orig_r_inf = getattr(_rutils, "InferenceSession", None)
                if orig_r_inf is not None:
                    _rutils.InferenceSession = _single_thread_session  # type: ignore[attr-defined]
            except Exception:
                _rutils = None
                orig_r_inf = None
            try:
                self._rapid_ocr = RapidOCR(use_angle_cls=False)
            finally:
                ort.InferenceSession = orig_inf  # type: ignore[misc]
                if _rutils is not None and orig_r_inf is not None:
                    _rutils.InferenceSession = orig_r_inf  # type: ignore[attr-defined]
            return self._rapid_ocr
        except Exception:
            self._rapid_init_failed = True
            return None

    def reset_runtime_flag(self) -> None:
        self._rapid_init_failed = False

    @staticmethod
    def _looks_like_text_box(rgb: np.ndarray) -> bool:
        """像素特征快筛：排除纯黑/纯白/极低对比度画面，避免未弹窗时误触发 OCR。"""
        if rgb is None or rgb.size == 0:
            return False
        std_val = float(np.std(rgb))
        if std_val < 10.0:
            return False
        # 检查是否存在亮色文字像素（海克斯标题均为高亮度白/浅金字）与卡片暗蓝底色
        # 嚎哭深渊雪地背景偏亮，dark_ratio 阈值设为 0.10（luma < 110）防止误过滤真弹窗
        luma = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
        bright_ratio = float(np.mean(luma > 165.0))
        dark_ratio = float(np.mean(luma < 110.0))
        return bright_ratio >= 0.0015 and dark_ratio >= 0.10

    @staticmethod
    def _strip_borders_for_winrt(rgb: np.ndarray) -> np.ndarray | None:
        """去除卡片发光边框线并将深底亮字转为白底黑字，避免 WinRT 布局检测被高亮矩形框干扰。"""
        try:
            import cv2  # type: ignore[import-not-found]
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            _, bw = cv2.threshold(gray, 165, 255, cv2.THRESH_BINARY)
            h_len = max(48, min(96, rgb.shape[1] // 14))
            v_len = max(48, min(96, rgb.shape[0] // 4))
            hl = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1)))
            vl = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len)))
            cleaned = cv2.subtract(bw, cv2.bitwise_or(hl, vl))
            return cv2.cvtColor(255 - cleaned, cv2.COLOR_GRAY2RGB)
        except Exception:
            return None

    def _run_ocr(self, rgb: np.ndarray, prefer_winrt: bool = True) -> list[Any]:
        """执行单次 OCR 推理：优先 WinRT 原生 OCR（~10-35ms），边框干扰空结果时自动去框重试，不可用回退 RapidOCR。"""
        t0 = time.perf_counter()
        if prefer_winrt:
            winrt_res = self._winrt.recognize(rgb)
            if winrt_res is not None:
                if not winrt_res:
                    cleaned = self._strip_borders_for_winrt(rgb)
                    if cleaned is not None:
                        retry_res = self._winrt.recognize(cleaned)
                        if retry_res:
                            winrt_res = retry_res
                self.last_backend = "winrt"
                self.last_infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return winrt_res

        ocr = self._ensure_rapidocr()
        if ocr is None:
            self.last_backend = "none"
            self.last_infer_ms = 0.0
            return []

        # RapidOCR 兜底：保留清晰字高（仅超过 1400px 宽时轻度缩放至 1280，避免 800px 压糊小字）
        infer_img = rgb
        scale = 1.0
        h_c, w_c = rgb.shape[:2]
        if w_c > 1400:
            scale = 1280.0 / float(w_c)
            new_w = 1280
            new_h = max(128, int(round(h_c * scale)))
            try:
                import cv2  # type: ignore[import-not-found]
                infer_img = cv2.resize(rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
            except Exception:
                scale = 1.0
                infer_img = rgb

        try:
            res, _ = ocr(infer_img)
        except Exception:
            self.last_backend = "rapidocr_err"
            self.last_infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return []

        if res and scale != 1.0:
            inv = 1.0 / scale
            res = [
                ([[pt[0] * inv, pt[1] * inv] for pt in item[0]], item[1], item[2] if len(item) > 2 else 1.0)
                for item in res
                if isinstance(item, (list, tuple)) and len(item) >= 2
            ]
        self.last_backend = "rapidocr"
        self.last_infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return res or []

    def _build_layout_from_box(
        self,
        slot_index: int,
        box: Any,
        scan_rect: ScreenRect,
        win: ScreenRect,
    ) -> AugmentCardLayout:
        """根据 OCR 返回的文字包围框动态反推出卡片点击区与横幅位置（无视分辨率与 UI 缩放）。"""
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        tx1 = scan_rect.left + int(min(xs))
        ty1 = scan_rect.top + int(min(ys))
        tx2 = scan_rect.left + int(max(xs))
        ty2 = scan_rect.top + int(max(ys))
        cx = (tx1 + tx2) // 2

        _, _, ui_w, ui_h = _compute_ui_safe_box(win)
        card_w = max(tx2 - tx1 + 36, int(ui_w * 0.168))
        card_top = max(win.top + 8, ty1 - int(ui_h * 0.243))
        card_bottom = min(win.bottom - 8, ty2 + int(ui_h * 0.196))
        card_h = max(120, card_bottom - card_top)

        banner_h = max(44, int(ui_h * 0.052))
        banner_top = max(win.top + 8, ty1 - banner_h - max(10, int(ui_h * 0.014)))

        return AugmentCardLayout(
            slot_index=slot_index,
            card_rect=ScreenRect(cx - card_w // 2, card_top, card_w, card_h),
            title_rect=ScreenRect(tx1, ty1, max(10, tx2 - tx1), max(10, ty2 - ty1)),
            banner_rect=ScreenRect(cx - card_w // 2, banner_top, card_w, banner_h),
        )

    def match_ocr_results(
        self,
        ocr_items: list[Any],
        scan_rect: ScreenRect,
        win: ScreenRect,
        crop_rgb: np.ndarray | None = None,
        force: bool = False,
    ) -> tuple[list[AugmentCardLayout], list[AugmentMatch | None]]:
        """从单次 OCR 结果中提取海克斯文字与精确位置，按从左到右定位卡片。"""
        hits: list[tuple[int, int, AugmentMatch, Any]] = []
        self.last_raw_lines = []

        for item in (ocr_items or []):
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            box = item[0]
            txt = str(item[1] or "").strip()
            if not txt:
                continue
            compact_txt = "".join(txt.split())
            self.last_raw_lines.append([compact_txt])
            if not (1 <= len(compact_txt) <= 16):
                continue
            if len(compact_txt) == 1 and "!" not in txt and "！" not in txt:
                continue

            hint_rarity = ""
            if crop_rgb is not None and box:
                try:
                    xs = [int(pt[0]) for pt in box]
                    ys = [int(pt[1]) for pt in box]
                    x1 = max(0, min(xs))
                    x2 = min(crop_rgb.shape[1], max(xs))
                    y1 = max(0, min(ys) - 18)
                    y2 = min(crop_rgb.shape[0], max(ys))
                    if x2 > x1 + 4 and y2 > y1 + 4:
                        hint_rarity = _guess_rarity_from_rgb(crop_rgb[y1:y2, x1:x2])
                except Exception:
                    pass

            m = self.engine.match_augment_text(compact_txt, hint_rarity=hint_rarity, min_confidence=0.66)
            if m is None:
                continue
            try:
                cx = scan_rect.left + int(sum(float(pt[0]) for pt in box) / len(box))
                cy = scan_rect.top + int(sum(float(pt[1]) for pt in box) / len(box))
            except Exception:
                continue
            hits.append((cx, cy, m, box))

        if not hits:
            return [], [None, None, None]

        # 按 augment_id 去重（保留置信度最高的命中）
        best_by_id: dict[str, tuple[int, int, AugmentMatch, Any]] = {}
        for h in hits:
            aid = h[2].augment_id
            if aid not in best_by_id or h[2].confidence > best_by_id[aid][2].confidence:
                best_by_id[aid] = h
        deduped = list(best_by_id.values())

        # 行一致性聚类：三选一的海克斯标题大致在同一水平行（y 差值 < 16% 屏高）
        max_y_gap = max(60, int(win.height * 0.16))
        best_cluster: list[tuple[int, int, AugmentMatch, Any]] = []
        for anchor in deduped:
            ay = anchor[1]
            cluster = [h for h in deduped if abs(h[1] - ay) <= max_y_gap]
            cluster.sort(key=lambda h: (-h[2].confidence, h[0]))
            spaced: list[tuple[int, int, AugmentMatch, Any]] = []
            min_x_gap = max(90, int(win.width * 0.10))
            for h in cluster:
                if all(abs(h[0] - s[0]) >= min_x_gap for s in spaced):
                    spaced.append(h)
            if len(spaced) > len(best_cluster) or (
                len(spaced) == len(best_cluster)
                and sum(x[2].confidence for x in spaced) > sum(x[2].confidence for x in best_cluster)
            ):
                best_cluster = spaced

        if len(best_cluster) < 2 and not force:
            return [], [None, None, None]

        best_cluster.sort(key=lambda h: h[0])
        selected = best_cluster[:3]

        layouts: list[AugmentCardLayout] = []
        matches: list[AugmentMatch | None] = []
        for idx, (_cx, _cy, m, box) in enumerate(selected):
            layouts.append(self._build_layout_from_box(idx, box, scan_rect, win))
            matches.append(m)
        while len(matches) < 3:
            matches.append(None)
        return layouts, matches

    def _rescue_missing_card_slots(
        self,
        crop: np.ndarray,
        base_res: list[Any],
        scan_rect: ScreenRect,
        win: ScreenRect,
        layouts: list[AugmentCardLayout],
    ) -> list[Any]:
        """仅当首轮漏掉个别 2 字短海克斯卡片时，对空缺槽位局部去框放大补扫（0 额外开销于正常 3/3 面板）。"""
        w = int(crop.shape[1])
        h = int(crop.shape[0])
        if w < 120 or h < 40:
            return base_res

        third_w = w / 3.0
        covered = [False, False, False]
        for lay in layouts:
            rel_cx = (lay.title_rect.left + lay.title_rect.width * 0.5) - scan_rect.left
            slot = max(0, min(2, int(rel_cx / max(third_w, 1.0))))
            covered[slot] = True

        if all(covered):
            return base_res

        merged = list(base_res)
        for slot in range(3):
            if covered[slot]:
                continue
            sx1 = max(0, int(w * (slot / 3.0)) - 24)
            sx2 = min(w, int(w * ((slot + 1) / 3.0)) + 24)
            sub = crop[:, sx1:sx2]
            if not self._looks_like_text_box(sub):
                continue
            cleaned = self._strip_borders_for_winrt(sub)
            target_img = cleaned if cleaned is not None else sub
            scale = 1.0
            try:
                import cv2  # type: ignore[import-not-found]
                if target_img.shape[1] < 900:
                    scale = 2.0
                    target_img = cv2.resize(
                        target_img,
                        (target_img.shape[1] * 2, target_img.shape[0] * 2),
                        interpolation=cv2.INTER_CUBIC,
                    )
            except Exception:
                scale = 1.0
            sub_res = self._winrt.recognize(target_img) if self.last_backend == "winrt" else self._run_ocr(target_img, prefer_winrt=False)
            if not sub_res:
                continue
            inv = 1.0 / scale
            for item in sub_res:
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue
                box = item[0]
                mapped_box = [[pt[0] * inv + sx1, pt[1] * inv] for pt in box]
                merged.append((mapped_box, item[1], item[2] if len(item) > 2 else 0.95))
        return merged

    def scan_three_cards_from_image(
        self,
        crop: np.ndarray,
        scan_rect: ScreenRect,
        win: ScreenRect,
        force: bool = False,
    ) -> tuple[list[AugmentCardLayout], list[AugmentMatch | None]]:
        """对给定图像直接执行三选一卡片识别（供实机截屏与自动化回归测试共用）。"""
        if crop is None or (not force and not self._looks_like_text_box(crop)):
            return [], [None, None, None]
        res = self._run_ocr(crop)
        layouts, matches = self.match_ocr_results(res, scan_rect, win, crop_rgb=crop, force=force)
        hit_cnt = sum(1 for m in matches if m is not None)
        if 0 < hit_cnt < 3:
            merged_res = self._rescue_missing_card_slots(crop, res, scan_rect, win, layouts)
            if len(merged_res) > len(res):
                layouts, matches = self.match_ocr_results(merged_res, scan_rect, win, crop_rgb=crop, force=force)
        return layouts, matches

    def scan_three_cards(
        self,
        win_rect: ScreenRect | None = None,
        force: bool = False,
    ) -> tuple[list[AugmentCardLayout], list[AugmentMatch | None]]:
        """对游戏中央海克斯标题带执行单次高精度低开销 OCR（兼容 16:9 / 16:10 / 21:9）。"""
        win = win_rect or get_lol_game_window_rect()
        if win is None:
            return [], [None, None, None]

        ui_x, ui_y, ui_w, ui_h = _compute_ui_safe_box(win)
        # 覆盖三张海克斯卡片全标题带（宽 80% x 高 48%，纵坐标 20%~68%），避免不同分辨率/缩放截断偏下标题
        scan_rect = ScreenRect(
            left=max(win.left, ui_x + int(ui_w * 0.10)),
            top=max(win.top, ui_y + int(ui_h * 0.20)),
            width=min(win.width, int(ui_w * 0.80)),
            height=min(win.height, int(ui_h * 0.48)),
        )
        crop = _grab_region_rgb(scan_rect)
        if crop is None:
            return [], [None, None, None]
        return self.scan_three_cards_from_image(crop, scan_rect, win, force=force)

    def _match_tooltip_ocr_lines(
        self,
        res: list[Any],
        crop: np.ndarray,
        min_confidence: float,
    ) -> AugmentMatch | None:
        """从 Tooltip OCR 结果中遍历全部候选行匹配海克斯标题（避免上方战场/聊天文字挤占前 3 行导致漏识）。"""
        if not res:
            return None
        _SKIP_LABELS = {
            "棱彩强化", "黄金强化", "白银强化", "棱彩", "黄金", "白银",
            "海克斯强化", "强化", "冷却时间", "已拥有",
        }
        ordered: list[tuple[float, str, Any]] = []
        for item in res:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            box, txt = item[0], str(item[1] or "").strip()
            compact = "".join(txt.split())
            if not (1 <= len(compact) <= 24):
                continue
            try:
                y_top = min(float(pt[1]) for pt in box)
            except Exception:
                y_top = 9999.0
            ordered.append((y_top, compact, box))

        ordered.sort(key=lambda x: x[0])
        best_match: AugmentMatch | None = None
        for _y, text, box in ordered[:14]:
            if text in _SKIP_LABELS:
                continue
            hint_rarity = ""
            try:
                xs = [int(pt[0]) for pt in box]
                ys = [int(pt[1]) for pt in box]
                x1, x2 = max(0, min(xs)), min(crop.shape[1], max(xs))
                y1, y2 = max(0, min(ys) - 10), min(crop.shape[0], max(ys) + 4)
                if x2 > x1 + 4 and y2 > y1 + 4:
                    hint_rarity = _guess_rarity_from_rgb(crop[y1:y2, x1:x2])
            except Exception:
                pass
            # 同时尝试原文本与剥离常见前缀/后缀后的文本
            candidates = [text]
            for prefix in ("棱彩强化", "黄金强化", "白银强化", "海克斯强化", "棱彩", "黄金", "白银"):
                if text.startswith(prefix) and len(text) > len(prefix) + 1:
                    candidates.append(text[len(prefix):].lstrip(":：·- "))
                elif text.endswith(prefix) and len(text) > len(prefix) + 1:
                    candidates.append(text[:-len(prefix)].rstrip(":：·- "))
            for cand in candidates:
                m = self.engine.match_augment_text(cand, hint_rarity=hint_rarity, min_confidence=min_confidence)
                if m is not None and (best_match is None or m.confidence > best_match.confidence):
                    best_match = m
                    if m.confidence >= 0.90:
                        return best_match
        return best_match

    def match_tooltip_image(
        self,
        crop: np.ndarray,
        min_confidence: float = 0.62,
    ) -> AugmentMatch | None:
        """从头像左侧悬停弹出的 Tooltip 小图中识别海克斯标题（首轮未命中时自动 2× 放大补扫小字体）。"""
        if crop is None or not self._looks_like_text_box(crop):
            return None
        res = self._run_ocr(crop)
        m = self._match_tooltip_ocr_lines(res or [], crop, min_confidence=min_confidence)
        if m is not None:
            return m
        # 2× 放大补扫：显著提升 WinRT 对 1080p 小号中文标题（2~4 字）的召回率
        try:
            import cv2  # type: ignore[import-not-found]
            if crop.shape[1] < 960 and crop.shape[0] < 960:
                up = cv2.resize(crop, (crop.shape[1] * 2, crop.shape[0] * 2), interpolation=cv2.INTER_CUBIC)
                res2 = self._run_ocr(up)
                return self._match_tooltip_ocr_lines(res2 or [], up, min_confidence=min_confidence)
        except Exception:
            pass
        return None

    def scan_tooltip_at_cursor(
        self,
        cursor_pos: tuple[int, int] | None = None,
        win_rect: ScreenRect | None = None,
        min_confidence: float = 0.68,
    ) -> AugmentMatch | None:
        """截取当前鼠标光标上方的海克斯 Tooltip 小框并识别海克斯名称。"""
        win = win_rect or get_lol_game_window_rect()
        pos = cursor_pos or get_cursor_pos()
        if win is None or pos is None:
            return None
        if not win.contains(pos[0], pos[1]):
            return None
        tip_rect = compute_cursor_tooltip_rect(pos, win)
        crop = _grab_region_rgb(tip_rect)
        if crop is None:
            return None
        return self.match_tooltip_image(crop, min_confidence=min_confidence)

    def scan_all_picked_augments_auto(
        self,
        win_rect: ScreenRect | None = None,
        min_confidence: float = 0.66,
    ) -> list[AugmentMatch]:
        """一键自动扫过头像左侧 3×2 已选海克斯槽位（跳过空槽），全部识别后瞬间归位鼠标。"""
        win = win_rect or get_lol_game_window_rect()
        if win is None:
            return []
        slots = compute_picked_augment_slot_centers(win)
        if not slots:
            return []

        # 先截一次 3×2 槽位区域，只对有图标像素的非空槽位触发悬停
        ui_x, ui_y, ui_w, ui_h = _compute_ui_safe_box(win)
        tray_rect = ScreenRect(
            left=max(win.left, ui_x + int(ui_w * 0.270)),
            top=max(win.top, ui_y + int(ui_h * 0.905)),
            width=max(20, int(ui_w * 0.078)),
            height=max(20, int(ui_h * 0.090)),
        )
        tray_rgb = _grab_region_rgb(tray_rect)
        active_slots: list[tuple[int, int]] = []
        if tray_rgb is not None and tray_rgb.size > 0:
            th, tw = tray_rgb.shape[:2]
            patch_r = max(6, int(min(ui_w, ui_h) * 0.008))
            for sx, sy in slots:
                rx = sx - tray_rect.left
                ry = sy - tray_rect.top
                x1, x2 = max(0, rx - patch_r), min(tw, rx + patch_r)
                y1, y2 = max(0, ry - patch_r), min(th, ry + patch_r)
                if x2 > x1 + 2 and y2 > y1 + 2:
                    patch = tray_rgb[y1:y2, x1:x2].astype(np.float32)
                    luma = 0.299 * patch[:, :, 0] + 0.587 * patch[:, :, 1] + 0.114 * patch[:, :, 2]
                    if float(np.max(luma)) >= 85.0 and float(np.std(luma)) >= 12.0:
                        active_slots.append((sx, sy))
        if not active_slots:
            # 兜底：若 HUD 缩放偏移导致亮度预检未命中，扫描前 4 个常见槽位
            active_slots = slots[:4]

        orig_pos = get_cursor_pos()
        found: list[AugmentMatch] = []
        seen_ids: set[str] = set()
        try:
            for idx, (sx, sy) in enumerate(active_slots):
                if not set_cursor_pos(sx, sy):
                    # 游戏以管理员/反作弊权限运行时 Windows UIPI 会拦截 SetCursorPos，立即退出并交由实时划扫接管
                    if idx == 0:
                        return []
                    continue
                if idx == 0:
                    cur_after = get_cursor_pos()
                    if cur_after is None or abs(cur_after[0] - sx) > 18 or abs(cur_after[1] - sy) > 18:
                        return []
                time.sleep(0.16)
                m = self.scan_tooltip_at_cursor(
                    cursor_pos=(sx, sy), win_rect=win, min_confidence=min_confidence
                )
                if m is None:
                    time.sleep(0.09)
                    m = self.scan_tooltip_at_cursor(
                        cursor_pos=(sx, sy), win_rect=win, min_confidence=min_confidence
                    )
                if m is not None and m.augment_id not in seen_ids:
                    seen_ids.add(m.augment_id)
                    found.append(m)
        finally:
            if orig_pos is not None:
                set_cursor_pos(orig_pos[0], orig_pos[1])
        return found
