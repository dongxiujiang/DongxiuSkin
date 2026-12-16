"""MayhemOverlay - 海克斯大乱斗游戏外透明置顶浮层与局内控制器（PySide6）。

组成：
  1. AugmentBannersOverlay：三选一时精准贴合在 3 张海克斯卡片正上方的评级/胜率标注条（完全鼠标穿透）；
  2. DynamicBuildBarOverlay：常驻屏幕边缘的迷你动态出装条（默认鼠标穿透，按住 Alt 键临时解锁拖动与手动修正已选海克斯）；
  3. MayhemOverlayController：后台线程驱动 Live Client 2999 感知 + 区域截屏 OCR + 鼠标落点无感记录 + F8/F9 全局快捷键。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.mayhem_data import DongxiuSkinMayhemDataStore
from ..core.mayhem_engine import (
    AugmentCardAdvice,
    DongxiuSkinMayhemEngine,
    DynamicBuildAdvice,
)
from ..core.mayhem_ocr import (
    AugmentCardLayout,
    DEFAULT_MAYHEM_HOTKEYS,
    DongxiuSkinMayhemOCR,
    ScreenRect,
    compute_augment_card_layouts,
    format_hotkey_label,
    get_cursor_pos,
    get_lol_game_window_rect,
    is_hotkey_pressed,
    is_vk_pressed,
)
from ..core.mayhem_tracker import DongxiuSkinMayhemTracker, MayhemGameSnapshot

VK_LBUTTON = 0x01
VK_MENU = 0x12   # Alt（专注用于临时解锁浮层拖动/手动点击，与 F6/F7/F10/F11 完全解耦）

TIER_COLORS: dict[str, str] = {
    "S": "#f59e0b",
    "A": "#38bdf8",
    "B": "#34d399",
    "C": "#94a3b8",
    "D": "#64748b",
}

RARITY_COLORS: dict[str, str] = {
    "prismatic": "#c084fc",
    "gold": "#fbbf24",
    "silver": "#cbd5e1",
}


def _set_win32_click_through(widget: QWidget, enabled: bool) -> None:
    """在 Windows 上动态切换 WS_EX_TRANSPARENT，实现无闪烁的鼠标穿透开关（带样式缓存防无效 DWM 重绘）。"""
    if os.name != "nt":
        return
    try:
        hwnd = int(widget.winId())
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        new_style = (style | WS_EX_LAYERED | WS_EX_TRANSPARENT) if enabled else ((style | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT)
        if new_style != style:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
        setattr(widget, "_last_click_through", enabled)
    except Exception:
        pass


class _SingleCardBanner(QWidget):
    """单张海克斯卡片正上方的透明置顶评级横幅（始终鼠标穿透）。"""

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._card = QFrame(self)
        self._card.setObjectName("AugBanner")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._card)

        inner = QHBoxLayout(self._card)
        inner.setContentsMargins(10, 6, 10, 6)
        inner.setSpacing(8)

        self.lbl_tier = QLabel("S", self._card)
        self.lbl_tier.setFixedSize(28, 28)
        self.lbl_tier.setAlignment(Qt.AlignmentFlag.AlignCenter)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(1)
        self.lbl_title = QLabel("", self._card)
        self.lbl_reason = QLabel("", self._card)
        txt_col.addWidget(self.lbl_title)
        txt_col.addWidget(self.lbl_reason)

        inner.addWidget(self.lbl_tier)
        inner.addLayout(txt_col, 1)

    def show_advice(self, rect: ScreenRect, adv: AugmentCardAdvice) -> None:
        tcolor = TIER_COLORS.get(adv.tier, "#94a3b8")
        border = "#fbbf24" if adv.recommended else tcolor
        bg = "rgba(15, 23, 42, 228)" if adv.recommended else "rgba(15, 23, 42, 204)"
        self._card.setStyleSheet(
            f"#AugBanner {{ background: {bg}; border: 2px solid {border}; border-radius: 10px; }}"
        )
        self.lbl_tier.setText(adv.tier)
        self.lbl_tier.setStyleSheet(
            f"background: {tcolor}; color: #0f172a; font-weight: 800; font-size: 14px; border-radius: 6px;"
        )
        star = "★ 推荐  " if adv.recommended else ""
        self.lbl_title.setText(f"{star}{adv.name}")
        self.lbl_title.setStyleSheet(
            f"color: {'#fde68a' if adv.recommended else '#f8fafc'}; font-weight: 700; font-size: 12px;"
        )
        self.lbl_reason.setText(adv.reason)
        self.lbl_reason.setStyleSheet("color: #cbd5e1; font-size: 11px;")

        # 物理像素 -> Qt 逻辑像素换算（修复 Windows 125%/150%/200% DPI 缩放下横幅画偏）
        dpr = max(1.0, float(self.devicePixelRatioF()))
        lx = int(round(rect.left / dpr))
        ly = int(round(rect.top / dpr))
        lw = max(190, int(round(rect.width / dpr)))
        lh = max(48, int(round(rect.height / dpr)))
        self.setGeometry(lx, ly, lw, lh)
        self.show()
        _set_win32_click_through(self, True)


class DynamicBuildBarOverlay(QWidget):
    """常驻屏幕边缘的动态出装浮层（默认鼠标穿透，按住 Alt 可拖动或点击修正已选海克斯）。"""

    sig_remove_augment = Signal(str)
    sig_add_augment = Signal(str)
    sig_clear_augments = Signal()
    sig_next_style = Signal()

    def __init__(
        self,
        store: DongxiuSkinMayhemDataStore,
        hotkeys: dict[str, str] | None = None,
    ) -> None:
        super().__init__(None)
        self.store = store
        self.hotkeys = {**DEFAULT_MAYHEM_HOTKEYS, **(hotkeys or {})}
        self._click_through = True
        self._modal_open = False
        self._dragging = False
        self._drag_offset = QPoint(0, 0)
        self._current_advice: DynamicBuildAdvice | None = None
        self._pixmap_cache: dict[str, QPixmap] = {}

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(0, 0, 0, 0)

        self._panel = QFrame(self)
        self._panel.setObjectName("BuildBar")
        root_lay.addWidget(self._panel)

        p_lay = QVBoxLayout(self._panel)
        p_lay.setContentsMargins(10, 7, 10, 8)
        p_lay.setSpacing(5)

        # 极简第 1 行：英雄 · 方案名 (1/N) + 已选海克斯迷你胶囊 + 「+」 + 紧凑热键提示
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.lbl_champ = QLabel("海克斯大乱斗", self._panel)
        self.lbl_champ.setStyleSheet("color: #f8fafc; font-weight: 700; font-size: 12px;")
        self.lbl_archetype = QLabel("等待对局", self._panel)
        self.lbl_archetype.setStyleSheet(
            "color: #38bdf8; background: rgba(56,189,248,28); padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 600;"
        )
        hk_pick = format_hotkey_label(self.hotkeys["scan_picked"])
        hk_next = format_hotkey_label(self.hotkeys["next_style"])
        hk_cards = format_hotkey_label(self.hotkeys["scan_cards"])
        hk_toggle = format_hotkey_label(self.hotkeys["toggle_overlay"])
        self.btn_next_style = QPushButton("1/1 ▸", self._panel)
        self.btn_next_style.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next_style.setStyleSheet(
            "QPushButton { color: #fde68a; background: rgba(245,158,11,34); border: 1px solid rgba(251,191,36,130); "
            "border-radius: 5px; padding: 1px 6px; font-size: 10px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(245,158,11,72); }"
        )
        self.btn_next_style.clicked.connect(self.sig_next_style.emit)
        self.btn_next_style.hide()

        self.aug_chips_lay = QHBoxLayout()
        self.aug_chips_lay.setSpacing(4)

        self.lbl_hint = QLabel(f"{hk_pick}扫 / {hk_next}切 / {hk_toggle}隐", self._panel)
        self.lbl_hint.setStyleSheet("color: #94a3b8; font-size: 10px;")
        self.lbl_hint.setToolTip(f"{hk_pick}扫已选 · {hk_next}切方案 · {hk_cards}重扫三选一 · {hk_toggle}隐藏 · 按住Alt拖动")

        hdr.addWidget(self.lbl_champ)
        hdr.addWidget(self.lbl_archetype)
        hdr.addWidget(self.btn_next_style)
        hdr.addLayout(self.aug_chips_lay)
        hdr.addStretch(1)
        hdr.addWidget(self.lbl_hint)
        p_lay.addLayout(hdr)

        # 左侧 4 海克斯悬停扫描实时进度条（平时隐藏）
        self.lbl_scan_status = QLabel("", self._panel)
        self.lbl_scan_status.setStyleSheet(
            "color: #fef08a; background: rgba(234, 179, 8, 36); border: 1px solid rgba(250, 204, 21, 140); "
            "border-radius: 6px; padding: 2px 7px; font-size: 10px; font-weight: 600;"
        )
        self.lbl_scan_status.hide()
        p_lay.addWidget(self.lbl_scan_status)

        # 极简第 2 行：紧凑 6 件套装备图标与短名
        self.items_row = QHBoxLayout()
        self.items_row.setSpacing(6)
        p_lay.addLayout(self.items_row)

        self._apply_panel_style(interactive=False)
        self.move(24, 24)

    def _apply_panel_style(self, interactive: bool) -> None:
        border = "#38bdf8" if interactive else "rgba(148, 163, 184, 90)"
        self._panel.setStyleSheet(
            f"#BuildBar {{ background: rgba(15, 23, 42, 218); border: 1.5px solid {border}; border-radius: 12px; }}"
        )

    def set_click_through(self, enabled: bool) -> None:
        if self._modal_open:
            enabled = False
        if self._click_through == enabled:
            return
        self._click_through = enabled
        self._apply_panel_style(interactive=not enabled)
        _set_win32_click_through(self, enabled)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _set_win32_click_through(self, self._click_through)

    def mousePressEvent(self, event) -> None:
        if not self._click_through and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and not self._click_through:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False
        super().mouseReleaseEvent(event)

    @staticmethod
    def _clear_layout(lay: QHBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _get_item_pixmap(self, item_id: str) -> QPixmap | None:
        if item_id in self._pixmap_cache:
            return self._pixmap_cache[item_id]
        p = self.store.get_item_icon_path(item_id, fetch_if_missing=True)
        if p and p.exists():
            pm = QPixmap(str(p))
            if not pm.isNull():
                pm = pm.scaled(32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self._pixmap_cache[item_id] = pm
                return pm
        return None

    def _prompt_add_augment(self) -> None:
        names = sorted({str(v.get("name") or "") for v in self.store.augments.values() if v.get("name")})
        if not names:
            return
        self._modal_open = True
        self.set_click_through(False)
        try:
            dlg = QInputDialog(self)
            dlg.setWindowTitle("手动添加已选海克斯")
            dlg.setLabelText("选择或输入海克斯强化名称：")
            dlg.setComboBoxItems(names)
            dlg.setComboBoxEditable(True)
            dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            # 停靠在浮层正下方，绝不与上方方案卡片重叠
            geo = self.frameGeometry()
            dlg.adjustSize()
            dlg.move(geo.left(), geo.bottom() + 8)
            if dlg.exec() == QInputDialog.DialogCode.Accepted:
                name = dlg.textValue().strip()
                if name:
                    for aid, info in self.store.augments.items():
                        if info.get("name") == name or name in str(info.get("name") or ""):
                            self.sig_add_augment.emit(str(aid))
                            break
        finally:
            self._modal_open = False

    def set_picked_scan_status(self, text: str) -> None:
        if text:
            self.lbl_scan_status.setText(text)
            self.lbl_scan_status.show()
        else:
            self.lbl_scan_status.clear()
            self.lbl_scan_status.hide()
        self.adjustSize()

    def update_build(self, advice: DynamicBuildAdvice, style_idx: int = 0, style_total: int = 1) -> None:
        self._current_advice = advice
        self.lbl_champ.setText(advice.champion_name or f"英雄 #{advice.champion_id}")
        raw_arch = advice.archetype_label or ""
        short_arch = raw_arch[:10] + ("…" if len(raw_arch) > 10 else "")
        self.lbl_archetype.setText(short_arch)
        self.lbl_archetype.setToolTip(raw_arch)
        if style_total > 1:
            self.btn_next_style.setText(f"{style_idx + 1}/{style_total} ▸")
            self.btn_next_style.setToolTip(f"按 {format_hotkey_label(self.hotkeys['next_style'])} 切换下一套方案")
            self.btn_next_style.show()
        else:
            self.btn_next_style.hide()

        # 顶栏内联已选海克斯迷你胶囊 + 「+」按钮
        self._clear_layout(self.aug_chips_lay)
        for aug in advice.picked_augments:
            aid = aug["id"]
            color = RARITY_COLORS.get(aug.get("rarity", "silver"), "#cbd5e1")
            aname = str(aug.get("name") or "")
            short_a = aname[:5] + ("…" if len(aname) > 5 else "")
            btn = QPushButton(f"{short_a} ×", self._panel)
            desc_o = str((self.store.augments.get(aid) or {}).get("desc") or "").strip()
            btn.setToolTip(f"【{aname}】\n{desc_o}\n（按住 Alt 点击移除）" if desc_o else f"{aname}（按住 Alt 点击移除）")
            btn.setStyleSheet(
                f"QPushButton {{ color: {color}; background: rgba(30,41,59,200); "
                f"border: 1px solid {color}; border-radius: 5px; padding: 1px 5px; font-size: 10px; }}"
                f"QPushButton:hover {{ background: rgba(239,68,68,80); }}"
            )
            btn.clicked.connect(lambda _=False, x=aid: self.sig_remove_augment.emit(x))
            self.aug_chips_lay.addWidget(btn)

        btn_add = QPushButton("+", self._panel)
        btn_add.setFixedSize(20, 20)
        btn_add.setToolTip("按住 Alt 点击手动添加已选海克斯")
        btn_add.setStyleSheet(
            "QPushButton { color: #94a3b8; background: rgba(30,41,59,160); border: 1px dashed #475569; "
            "border-radius: 5px; padding: 0px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { color: #f8fafc; border-color: #38bdf8; }"
        )
        btn_add.clicked.connect(self._prompt_add_augment)
        self.aug_chips_lay.addWidget(btn_add)

        # 渲染紧凑 6 件套（仅图标 + 短名，边框颜色区分下一件/已出/联动，悬停看详情）
        self._clear_layout(self.items_row)
        for it in advice.items:
            cell = QFrame(self._panel)
            c_lay = QVBoxLayout(cell)
            c_lay.setContentsMargins(3, 4, 3, 4)
            c_lay.setSpacing(2)
            c_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

            if it.owned:
                border_css = "1.5px solid #22c55e"
                bg_css = "rgba(34, 197, 94, 36)"
            elif it.is_next:
                border_css = "2px solid #f59e0b"
                bg_css = "rgba(245, 158, 11, 42)"
            elif it.synergy_reason:
                border_css = "1.5px solid #c084fc"
                bg_css = "rgba(192, 132, 252, 28)"
            else:
                border_css = "1px solid rgba(148,163,184,65)"
                bg_css = "rgba(30, 41, 59, 175)"

            cell.setStyleSheet(f"QFrame {{ background: {bg_css}; border: {border_css}; border-radius: 7px; }}")
            cell.setFixedWidth(58)

            ico_lbl = QLabel(cell)
            ico_lbl.setFixedSize(32, 32)
            ico_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pm = self._get_item_pixmap(it.item_id)
            if pm is not None:
                ico_lbl.setPixmap(pm)
            else:
                ico_lbl.setText(it.name[:2])
                ico_lbl.setStyleSheet("color: #f8fafc; font-weight: 700; font-size: 11px; border: none; background: transparent;")

            short_name = it.name[:4] + ("…" if len(it.name) > 4 else "")
            name_lbl = QLabel(short_name, cell)
            name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            name_lbl.setStyleSheet("color: #e2e8f0; font-size: 10px; border: none; background: transparent;")

            tip_lines = [it.name]
            if it.owned:
                tip_lines.append("✓ 已拥有")
            elif it.is_next:
                tip_lines.append("▶ 建议下一件")
            if it.synergy_reason:
                tip_lines.append(f"★ {it.synergy_reason}")
            cell.setToolTip("\n".join(tip_lines))

            c_lay.addWidget(ico_lbl, 0, Qt.AlignmentFlag.AlignCenter)
            c_lay.addWidget(name_lbl)
            self.items_row.addWidget(cell)

        self.items_row.addStretch(1)
        self.adjustSize()


class MayhemOverlayController(QObject):
    """海克斯大乱斗浮层总控：串联状态感知、OCR 识别、鼠标落点记录与透明绘制。"""

    sig_build_ready = Signal(object)       # DynamicBuildAdvice
    sig_cards_ready = Signal(list, list)   # list[AugmentCardLayout], list[AugmentCardAdvice]
    sig_cards_hide = Signal()
    sig_build_hide = Signal()
    sig_champion_detected = Signal(int)    # 选人或局内检测到英雄变化时发射
    sig_status_changed = Signal(str)
    sig_picked_scan_status = Signal(str)

    def __init__(
        self,
        store: DongxiuSkinMayhemDataStore,
        lcu_provider: Any | None = None,
        hotkeys: dict[str, str] | None = None,
        parent: QObject | None = None,
        bridge_provider: Any | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self._lcu_provider = lcu_provider
        self._bridge_provider = bridge_provider
        self.hotkeys = {**DEFAULT_MAYHEM_HOTKEYS, **(hotkeys or {})}
        self.engine = DongxiuSkinMayhemEngine(store)
        self.tracker = DongxiuSkinMayhemTracker(store)
        self.ocr = DongxiuSkinMayhemOCR(self.engine)

        self.build_bar = DynamicBuildBarOverlay(store, hotkeys=self.hotkeys)
        self.card_banners = [_SingleCardBanner(), _SingleCardBanner(), _SingleCardBanner()]

        self._enabled = False
        self._user_hidden = False
        self._demo_preview = False
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._force_scan_flag = threading.Event()

        self._fallback_champion_id: int = 0
        self._current_champion_id: int = 0
        self._last_emitted_champ_id: int = 0
        self._owned_items: list[str] = []
        self._picked_augment_ids: list[str] = []
        self._manual_style_id: str = ""
        self._style_cycle_ids: list[str] = []
        self._style_cycle_idx: int = 0

        # 当前正在显示的三选一卡片上下文（用于鼠标落点无感记录）
        self._active_layouts: list[AugmentCardLayout] = []
        self._active_advices: list[AugmentCardAdvice] = []
        self._pending_pick_aid: str = ""
        self._prev_lbutton = False
        self._prev_hk_pick = False
        self._prev_hk_next = False
        self._prev_hk_cards = False
        self._prev_hk_toggle = False

        # 头像左侧 4 海克斯悬停扫描状态（F6 开关，12s 超时或满 4 个自动结束）
        self._picked_scan_lock = threading.Lock()
        self._picked_scan_active = False
        self._picked_scan_deadline = 0.0
        self._picked_scan_found: list[tuple[str, str]] = []  # [(aid, name), ...]
        self._picked_scan_candidate: tuple[str, int] = ("", 0)

        # 信号绑定到主线程渲染
        self.sig_build_ready.connect(self._on_build_ready)
        self.sig_cards_ready.connect(self._on_cards_ready)
        self.sig_cards_hide.connect(self._on_cards_hide)
        self.sig_build_hide.connect(self._on_build_hide)
        self.sig_picked_scan_status.connect(self.build_bar.set_picked_scan_status)

        self.build_bar.sig_remove_augment.connect(self._on_remove_augment)
        self.build_bar.sig_add_augment.connect(self._on_add_augment)
        self.build_bar.sig_clear_augments.connect(self._on_clear_augments)
        self.build_bar.sig_next_style.connect(self._cycle_next_style)

        # 60ms 轻量主线程定时器：处理 Alt 穿透切换、F8/F9 热键与左键落点追踪
        self._input_timer = QTimer(self)
        self._input_timer.setInterval(60)
        self._input_timer.timeout.connect(self._poll_input)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_fallback_champion_id(self, champion_id: int) -> None:
        if champion_id > 0:
            self._fallback_champion_id = int(champion_id)

    def notify_champ_select_champion(self, champion_id: int) -> None:
        """选人阶段外部识别到英雄变化时立即联动查询页并弹出悬浮 UI。"""
        cid = int(champion_id or 0)
        if cid <= 0 or not self.store.loaded:
            return
        self._fallback_champion_id = cid
        if cid != self._last_emitted_champ_id:
            self._last_emitted_champ_id = cid
            self.sig_champion_detected.emit(cid)
        if self._enabled:
            self._demo_preview = False
            self._current_champion_id = cid
            adv = self.engine.recommend_build(cid, self._picked_augment_ids, self._owned_items)
            self.sig_build_ready.emit(adv)

    def start(self) -> None:
        if self._enabled:
            return
        self._enabled = True
        self._user_hidden = False
        self._demo_preview = False
        self._stop_event.clear()
        self._input_timer.start()
        self._worker_thread = threading.Thread(target=self._background_loop, daemon=True, name="MayhemOverlayWorker")
        self._worker_thread.start()
        hk_pick = format_hotkey_label(self.hotkeys["scan_picked"])
        hk_cards = format_hotkey_label(self.hotkeys["scan_cards"])
        hk_toggle = format_hotkey_label(self.hotkeys["toggle_overlay"])
        self.sig_status_changed.emit(
            f"海克斯助手已开启（{hk_pick}扫已选 / {hk_cards}重扫三选一 / {hk_toggle}隐藏）"
        )

    def stop(self) -> None:
        self._enabled = False
        self._demo_preview = False
        self._stop_event.set()
        self._force_scan_flag.set()
        self._input_timer.stop()
        with self._picked_scan_lock:
            self._picked_scan_active = False
            self._picked_scan_found.clear()
            self._picked_scan_candidate = ("", 0)
        self.build_bar.set_picked_scan_status("")
        self.build_bar.hide()
        for b in self.card_banners:
            b.hide()
        self._active_layouts = []
        self._active_advices = []
        self._pending_pick_aid = ""
        self.ocr.close()
        self.sig_status_changed.emit("海克斯助手已关闭")

    def _toggle_picked_scan(self) -> None:
        with self._picked_scan_lock:
            currently_active = self._picked_scan_active
        if currently_active:
            self._finish_picked_scan(commit=True)
            return
        with self._picked_scan_lock:
            self._picked_scan_active = True
            self._picked_scan_deadline = time.monotonic() + 12.0
            self._picked_scan_found = []
            self._picked_scan_candidate = ("", 0)
        hk_pick = format_hotkey_label(self.hotkeys["scan_picked"])
        self._user_hidden = False
        if self._current_champion_id > 0:
            self.build_bar.show()
        self.sig_picked_scan_status.emit(f"🔍 请依次悬停头像左侧已选海克斯 (0/4) · 再按 {hk_pick} 结束")
        self._force_scan_flag.set()

    def _finish_picked_scan(self, commit: bool = True) -> None:
        with self._picked_scan_lock:
            if not self._picked_scan_active:
                return
            self._picked_scan_active = False
            found = list(self._picked_scan_found)
            self._picked_scan_found.clear()
            self._picked_scan_candidate = ("", 0)
        self.sig_picked_scan_status.emit("")
        # 有效结果覆写同步；若本次 1 个都没扫到则保留原记录，防止误清空
        if commit and found:
            self._picked_augment_ids = [aid for aid, _ in found[:4]]
            self._manual_style_id = ""
            self._refresh_build_now()

    def _sync_style_pool(self, advice: DynamicBuildAdvice) -> tuple[int, int]:
        """提取当前可按 F7 循环切换的流派列表（优先全部匹配流派，否则全部流派）。"""
        matched = [ps.style_id for ps in advice.playstyles if ps.matched_augments]
        pool = matched if len(matched) >= 2 else [ps.style_id for ps in advice.playstyles]
        if pool != self._style_cycle_ids:
            self._style_cycle_ids = pool
            self._style_cycle_idx = 0
        if advice.active_style_id in self._style_cycle_ids:
            self._style_cycle_idx = self._style_cycle_ids.index(advice.active_style_id)
        return self._style_cycle_idx, max(1, len(self._style_cycle_ids))

    def apply_manual_build(
        self,
        champion_id: int,
        style_id: str,
        picked_ids: list[str] | None = None,
    ) -> None:
        """从主界面手动应用指定方案到游戏内悬浮出装条。"""
        cid = int(champion_id or 0)
        if cid <= 0 or not self.store.loaded:
            return
        self._current_champion_id = cid
        self._fallback_champion_id = cid
        self._manual_style_id = style_id or ""
        if picked_ids is not None:
            self._picked_augment_ids = list(picked_ids)
        self._user_hidden = False
        self._demo_preview = True
        adv = self.engine.recommend_build(
            cid,
            self._picked_augment_ids,
            self._owned_items,
            preferred_style_id=self._manual_style_id,
        )
        idx, total = self._sync_style_pool(adv)
        self.build_bar.update_build(adv, idx, total)
        self.build_bar.show()
        if not self._input_timer.isActive():
            self._input_timer.start()

    def _cycle_next_style(self) -> None:
        if self._current_champion_id <= 0 or not self.store.loaded or len(self._style_cycle_ids) <= 1:
            return
        self._style_cycle_idx = (self._style_cycle_idx + 1) % len(self._style_cycle_ids)
        target_sid = self._style_cycle_ids[self._style_cycle_idx]
        self._manual_style_id = target_sid
        adv = self.engine.recommend_build(
            self._current_champion_id,
            self._picked_augment_ids,
            self._owned_items,
            preferred_style_id=target_sid,
        )
        self.build_bar.update_build(adv, self._style_cycle_idx, len(self._style_cycle_ids))
        if (self._enabled or self._demo_preview) and not self._user_hidden:
            self.build_bar.show()

    def preview_demo(self, champion_id: int = 1) -> None:
        """在未进游戏时预览透明出装浮层与三选一效果，方便验证位置与样式。"""
        if not self.store.loaded:
            return
        self._demo_preview = True
        self._current_champion_id = champion_id
        jeweled = self.engine.match_augment_text("珠光护手")
        self._picked_augment_ids = [jeweled.augment_id] if jeweled else []
        self._style_cycle_ids = []
        self._style_cycle_idx = 0
        advice = self.engine.recommend_build(champion_id, self._picked_augment_ids, [])
        idx, total = self._sync_style_pool(advice)
        self._user_hidden = False
        self.build_bar.update_build(advice, idx, total)
        self.build_bar.show()
        if not self._input_timer.isActive():
            self._input_timer.start()

    def _on_build_hide(self) -> None:
        if not self._demo_preview:
            self.build_bar.hide()

    def _refresh_build_now(self) -> None:
        if self._current_champion_id > 0 and self.store.loaded:
            self._style_cycle_ids = []
            self._style_cycle_idx = 0
            adv = self.engine.recommend_build(
                self._current_champion_id,
                self._picked_augment_ids,
                self._owned_items,
            )
            self.sig_build_ready.emit(adv)

    def _on_remove_augment(self, aug_id: str) -> None:
        if aug_id in self._picked_augment_ids:
            self._picked_augment_ids.remove(aug_id)
            self._refresh_build_now()

    def _on_add_augment(self, aug_id: str) -> None:
        if aug_id and aug_id not in self._picked_augment_ids:
            self._picked_augment_ids.append(aug_id)
            self._refresh_build_now()

    def _on_clear_augments(self) -> None:
        self._picked_augment_ids.clear()
        self._refresh_build_now()

    def _on_build_ready(self, advice: DynamicBuildAdvice) -> None:
        idx, total = self._sync_style_pool(advice)
        self.build_bar.update_build(advice, idx, total)
        if self._enabled and not self._user_hidden:
            self.build_bar.show()

    def _on_cards_ready(self, layouts: list[AugmentCardLayout], advices: list[AugmentCardAdvice]) -> None:
        self._active_layouts = layouts
        self._active_advices = advices
        if not self._enabled or self._user_hidden:
            return
        for b in self.card_banners:
            b.hide()
        for adv in advices:
            idx = adv.slot_index
            if 0 <= idx < len(self.card_banners) and idx < len(layouts):
                self.card_banners[idx].show_advice(layouts[idx].banner_rect, adv)

    def _on_cards_hide(self) -> None:
        # 三选一弹窗消失时，若之前捕获到玩家点击了某张卡片，立即自动记为已选海克斯并刷新动态出装
        if self._pending_pick_aid:
            aid = self._pending_pick_aid
            self._pending_pick_aid = ""
            if aid not in self._picked_augment_ids:
                self._picked_augment_ids.append(aid)
                self._refresh_build_now()
        self._active_layouts = []
        self._active_advices = []
        for b in self.card_banners:
            b.hide()

    def _poll_input(self) -> None:
        # 1) Alt 键动态切换鼠标穿透（仅在浮层可见时检测，避免空闲期频繁触发）
        if self.build_bar.isVisible():
            alt_down = is_vk_pressed(VK_MENU)
            self.build_bar.set_click_through(not alt_down)

        # 2) 切换下一套推荐出装方案（默认 F7，预览和局内均可用）
        hk_next = is_hotkey_pressed(self.hotkeys["next_style"], "f7")
        if hk_next and not self._prev_hk_next and self.build_bar.isVisible():
            self._cycle_next_style()
        self._prev_hk_next = hk_next

        if not self._enabled:
            return

        # 3) 头像左侧 4 海克斯悬停扫描开关（默认 F6）
        hk_pick = is_hotkey_pressed(self.hotkeys["scan_picked"], "f6")
        if hk_pick and not self._prev_hk_pick:
            self._toggle_picked_scan()
        self._prev_hk_pick = hk_pick

        # 4) 手动强扫三选一海克斯卡片（默认 F10，避开游戏 F8 冲突）
        hk_cards = is_hotkey_pressed(self.hotkeys["scan_cards"], "f10")
        if hk_cards and not self._prev_hk_cards:
            self._force_scan_flag.set()
        self._prev_hk_cards = hk_cards

        # 5) 切换局内浮层显隐（默认 F11）
        hk_toggle = is_hotkey_pressed(self.hotkeys["toggle_overlay"], "f11")
        if hk_toggle and not self._prev_hk_toggle:
            self._user_hidden = not self._user_hidden
            if self._user_hidden:
                self.build_bar.hide()
                for b in self.card_banners:
                    b.hide()
            elif self._current_champion_id > 0:
                self.build_bar.show()
        self._prev_hk_toggle = hk_toggle

        # 4) 三选一激活时监听鼠标左键点击落点：
        #    - 点在卡片主体内 -> 立即记为已选并收起横幅
        #    - 点在卡片正下方刷新/重随按钮区 -> 等待 450ms 翻牌动画后自动重扫新卡片！
        lbtn = is_vk_pressed(VK_LBUTTON)
        if lbtn and not self._prev_lbutton and self._active_layouts and self._active_advices:
            pos = get_cursor_pos()
            if pos is not None:
                mx, my = pos
                hit_card = False
                for lay in self._active_layouts:
                    if lay.card_rect.contains(mx, my):
                        hit_card = True
                        for adv in self._active_advices:
                            if adv.slot_index == lay.slot_index:
                                self._pending_pick_aid = adv.augment_id
                                self._manual_style_id = ""
                                self.sig_cards_hide.emit()
                                break
                        break
                if not hit_card:
                    # 检查是否点击了任意一张卡片正下方的刷新/重随按钮区
                    for lay in self._active_layouts:
                        reroll_top = lay.card_rect.bottom
                        reroll_bottom = lay.card_rect.bottom + max(64, int(lay.card_rect.height * 0.48))
                        if (lay.card_rect.left - 16 <= mx <= lay.card_rect.right + 16) and (reroll_top <= my <= reroll_bottom):
                            QTimer.singleShot(450, self._force_scan_flag.set)
                            break
        self._prev_lbutton = lbtn

    @staticmethod
    def _expected_augment_count(level: int) -> int:
        """海克斯大乱斗标准海克斯节点：1 / 7 / 11 / 15 级各选 1 个。"""
        if level >= 15:
            return 4
        if level >= 11:
            return 3
        if level >= 7:
            return 2
        return 1

    def _emit_phase_change(self, phase: str) -> None:
        """通过本地 Bridge 向客户端 Pengu 插件广播游戏阶段变化（对局期休眠 / 局后重置）。"""
        if not self._bridge_provider or not phase:
            return
        try:
            br = self._bridge_provider()
            if br is not None and hasattr(br, "broadcast_phase"):
                br.broadcast_phase(phase)
        except Exception:
            pass

    def _poll_lcu_champ_select(self) -> int:
        if not self._lcu_provider:
            return 0
        try:
            lcu = self._lcu_provider()
            if lcu is not None and getattr(lcu, "connected", False):
                phase = ""
                try:
                    phase = lcu.dongxiuskin_game_phase()
                except Exception:
                    phase = ""
                if phase:
                    self._emit_phase_change(phase)
                if phase != "ChampSelect":
                    return 0
                return int(lcu.dongxiuskin_selected_champion_id() or 0)
        except Exception:
            pass
        return 0

    def _background_loop(self) -> None:
        was_in_game = False
        was_in_champ_select = False
        last_build_sig: tuple[Any, ...] = ()
        seen_aug_tier = 0
        auto_scan_until = 0.0
        prev_is_dead = False
        cards_shown_at = 0.0
        last_cards_verify = 0.0

        while not self._stop_event.is_set():
            snap: MayhemGameSnapshot = self.tracker.poll(fallback_champion_id=self._fallback_champion_id)
            if not snap.in_game:
                if was_in_game:
                    was_in_game = False
                    # 每局游戏结束后彻底重置全部局内状态并回收 OCR 桥接进程，同时通知客户端插件清空跨局缓存
                    self._current_champion_id = 0
                    self._fallback_champion_id = 0
                    self._last_emitted_champ_id = 0
                    self._owned_items = []
                    self._picked_augment_ids.clear()
                    self._pending_pick_aid = ""
                    self._manual_style_id = ""
                    self._style_cycle_ids.clear()
                    self._style_cycle_idx = 0
                    with self._picked_scan_lock:
                        self._picked_scan_active = False
                        self._picked_scan_found.clear()
                        self._picked_scan_candidate = ("", 0)
                    last_build_sig = ()
                    seen_aug_tier = 0
                    auto_scan_until = 0.0
                    prev_is_dead = False
                    cards_shown_at = 0.0
                    last_cards_verify = 0.0
                    self.ocr.close()
                    self._emit_phase_change("EndOfGame")
                    self.sig_cards_hide.emit()
                    self.sig_build_hide.emit()

                # 非对局时检查 LCU 选人阶段：选到或摇到英雄立即联动查询页并显示悬浮出装 UI
                cs_cid = self._poll_lcu_champ_select()
                if cs_cid > 0 and self.store.loaded:
                    was_in_champ_select = True
                    self._demo_preview = False
                    self._fallback_champion_id = cs_cid
                    self._current_champion_id = cs_cid
                    if cs_cid != self._last_emitted_champ_id:
                        self._last_emitted_champ_id = cs_cid
                        self.sig_champion_detected.emit(cs_cid)
                    sig = ("cs", cs_cid)
                    if sig != last_build_sig:
                        last_build_sig = sig
                        adv = self.engine.recommend_build(cs_cid, [], [])
                        self.sig_build_ready.emit(adv)
                elif was_in_champ_select:
                    was_in_champ_select = False
                    last_build_sig = ()
                    self.sig_build_hide.emit()

                self._stop_event.wait(1.5)
                continue

            cur_tier = self._expected_augment_count(snap.level)
            now_t = time.monotonic()
            if not was_in_game:
                was_in_game = True
                was_in_champ_select = False
                self._demo_preview = False
                self._picked_augment_ids.clear()
                self._pending_pick_aid = ""
                seen_aug_tier = cur_tier
                prev_is_dead = snap.is_dead
                self._emit_phase_change("InProgress")
                # 进入对局（含中途重开软件）开启 25 秒高频窗口，之后只要还有未选海克斯就持续低功耗监听
                auto_scan_until = now_t + 25.0
            else:
                if cur_tier > seen_aug_tier:
                    # 升到 7 / 11 / 15 级新节点：开启高频扫描窗口
                    seen_aug_tier = cur_tier
                    auto_scan_until = max(auto_scan_until, now_t + 25.0)
                if snap.is_dead != prev_is_dead:
                    # 海克斯大乱斗 7/11/15 级符文通常在阵亡回泉水时弹窗，阵亡/复活瞬间立即提速扫描
                    prev_is_dead = snap.is_dead
                    auto_scan_until = max(auto_scan_until, now_t + 25.0)

            cid = snap.champion_id or self._fallback_champion_id
            self._current_champion_id = cid
            self._owned_items = list(snap.owned_item_ids)
            if cid > 0 and cid != self._last_emitted_champ_id:
                self._last_emitted_champ_id = cid
                self.sig_champion_detected.emit(cid)

            force = self._force_scan_flag.is_set()
            if force:
                self._force_scan_flag.clear()

            if cid > 0 and self.store.loaded:
                sig = (cid, tuple(self._picked_augment_ids), tuple(self._owned_items), self._manual_style_id)
                if sig != last_build_sig:
                    last_build_sig = sig
                    adv = self.engine.recommend_build(
                        cid,
                        self._picked_augment_ids,
                        self._owned_items,
                        preferred_style_id=self._manual_style_id,
                    )
                    self.sig_build_ready.emit(adv)

                # 优先处理：头像左侧 4 海克斯悬停扫描模式（150ms 局部追焦）
                with self._picked_scan_lock:
                    pick_scan_on = self._picked_scan_active
                    pick_deadline = self._picked_scan_deadline

                if pick_scan_on:
                    now_p = time.monotonic()
                    if now_p >= pick_deadline:
                        self._finish_picked_scan(commit=True)
                    else:
                        win_rect = get_lol_game_window_rect()
                        if win_rect is not None:
                            m = self.ocr.scan_tooltip_at_cursor(win_rect=win_rect, min_confidence=0.68)
                            if m is not None:
                                should_add = False
                                with self._picked_scan_lock:
                                    seen_ids = {aid for aid, _ in self._picked_scan_found}
                                    if m.augment_id not in seen_ids:
                                        if m.confidence >= 0.82:
                                            should_add = True
                                            self._picked_scan_candidate = ("", 0)
                                        else:
                                            prev_id, prev_cnt = self._picked_scan_candidate
                                            if prev_id == m.augment_id:
                                                if prev_cnt + 1 >= 2:
                                                    should_add = True
                                                    self._picked_scan_candidate = ("", 0)
                                                else:
                                                    self._picked_scan_candidate = (m.augment_id, prev_cnt + 1)
                                            else:
                                                self._picked_scan_candidate = (m.augment_id, 1)
                                    if should_add:
                                        self._picked_scan_found.append((m.augment_id, m.name))
                                        # 每新识别一个海克斯，顺延 6 秒方便继续划过下一个图标
                                        self._picked_scan_deadline = max(self._picked_scan_deadline, time.monotonic() + 6.0)
                                        found_snap = list(self._picked_scan_found)
                                    else:
                                        found_snap = []
                                if should_add and found_snap:
                                    hk_pick = format_hotkey_label(self.hotkeys["scan_picked"])
                                    names_txt = "、".join(n for _, n in found_snap)
                                    self.sig_picked_scan_status.emit(
                                        f"🔍 已录已选海克斯 ({len(found_snap)}/4)：{names_txt} · 再按 {hk_pick} 结束"
                                    )
                                    if len(found_snap) >= 4:
                                        self._finish_picked_scan(commit=True)
                    self._force_scan_flag.wait(0.15)
                    continue

                cards_showing = bool(self._active_advices)
                now = time.monotonic()
                pending_pick = len(self._picked_augment_ids) < cur_tier
                need_auto_scan = (not cards_showing) and (pending_pick or now < auto_scan_until)
                need_cards_verify = (
                    cards_showing
                    and not force
                    and (now - cards_shown_at >= 3.0)
                    and (now - last_cards_verify >= 2.5)
                )

                if force or need_auto_scan:
                    win_rect = get_lol_game_window_rect()
                    if win_rect is not None:
                        layouts, matches = self.ocr.scan_three_cards(win_rect=win_rect, force=force)
                        valid_slots = [(i, m) for i, m in enumerate(matches) if m is not None]
                        if len(valid_slots) >= 2 or (force and len(valid_slots) >= 1):
                            auto_scan_until = 0.0
                            cards_shown_at = time.monotonic()
                            last_cards_verify = cards_shown_at
                            cand_ids = [m.augment_id for _, m in valid_slots]
                            recs = self.engine.recommend_augments(cid, cand_ids, self._picked_augment_ids)
                            for rec, (real_slot, _) in zip(recs, valid_slots):
                                rec.slot_index = real_slot
                            self.sig_cards_ready.emit(layouts, recs)
                        elif force and cards_showing:
                            self.sig_cards_hide.emit()
                elif need_cards_verify:
                    # 弹窗展示期间每 2.5s 轻检一次：若玩家已选完/关闭则自动收起；若重随换卡则自动更新推荐
                    last_cards_verify = now
                    win_rect = get_lol_game_window_rect()
                    if win_rect is not None:
                        layouts, matches = self.ocr.scan_three_cards(win_rect=win_rect, force=False)
                        valid_slots = [(i, m) for i, m in enumerate(matches) if m is not None]
                        if len(valid_slots) < 2:
                            self.sig_cards_hide.emit()
                        else:
                            new_ids = {m.augment_id for _, m in valid_slots}
                            old_ids = {a.augment_id for a in self._active_advices}
                            if new_ids != old_ids:
                                cards_shown_at = time.monotonic()
                                cand_ids = [m.augment_id for _, m in valid_slots]
                                recs = self.engine.recommend_augments(cid, cand_ids, self._picked_augment_ids)
                                for rec, (real_slot, _) in zip(recs, valid_slots):
                                    rec.slot_index = real_slot
                                self.sig_cards_ready.emit(layouts, recs)
                else:
                    self.ocr.maybe_recycle_idle()

            # 高频窗口/阵亡回泉水 1.0s，有未选符文低功耗监听 1.6s，已选齐完全静默 2.5s（按 F10 立即唤醒）
            now_w = time.monotonic()
            pending_w = len(self._picked_augment_ids) < cur_tier
            if (not self._active_advices) and (now_w < auto_scan_until or snap.is_dead):
                wait_sec = 1.0
            elif (not self._active_advices) and pending_w:
                wait_sec = 1.6
            else:
                wait_sec = 2.5
            self._force_scan_flag.wait(wait_sec)
