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

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QPixmap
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
    format_situational_short_tag,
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
    """单张海克斯卡片四周的透明镂空发光边框（红=首选、金=推荐、白=一般，始终鼠标穿透）。"""

    _PALETTES: dict[str, dict[str, Any]] = {
        "red": {
            "glow": QColor(239, 68, 68, 125),
            "core": QColor(255, 59, 48, 248),
            "corner": QColor(254, 202, 202, 250),
            "pill_bg": QColor(220, 38, 38, 232),
            "pill_fg": QColor(255, 255, 255),
            "width": 4.0,
            "tag": "★ 首选",
        },
        "gold": {
            "glow": QColor(251, 191, 36, 115),
            "core": QColor(251, 191, 36, 242),
            "corner": QColor(254, 240, 138, 245),
            "pill_bg": QColor(245, 158, 11, 228),
            "pill_fg": QColor(15, 23, 42),
            "width": 3.5,
            "tag": "推荐",
        },
        "white": {
            "glow": QColor(248, 250, 252, 75),
            "core": QColor(248, 250, 252, 225),
            "corner": QColor(255, 255, 255, 235),
            "pill_bg": QColor(241, 245, 249, 215),
            "pill_fg": QColor(15, 23, 42),
            "width": 2.5,
            "tag": "一般",
        },
    }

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
        self._level: str = "white"
        self._badge_text: str = ""

    def show_advice(self, rect: ScreenRect, adv: AugmentCardAdvice, level: str = "") -> None:
        if adv.conflict_warning:
            self._level = "white"
        elif adv.matches_locked_style:
            self._level = "red"
        elif adv.reroll_suggested:
            self._level = "white"
        elif level in self._PALETTES:
            self._level = level
        elif adv.recommended:
            self._level = "red"
        elif adv.tier in ("S", "A", "B"):
            self._level = "gold"
        else:
            self._level = "white"

        pal = self._PALETTES[self._level]
        if adv.conflict_warning:
            self._badge_text = "⚠️ 避坑 · 冲突"
        elif adv.matches_locked_style:
            self._badge_text = f"🎯 核心必拿 · {adv.tier}"
        elif adv.reroll_suggested:
            self._badge_text = f"🔄 建议刷新 · {adv.tier}"
        else:
            self._badge_text = f"{pal['tag']} · {adv.tier}"

        # 物理像素 -> Qt 逻辑像素，四周外扩 8px 留给外发光与顶部角标
        dpr = max(1.0, float(self.devicePixelRatioF()))
        pad = 8
        lx = int(round(rect.left / dpr)) - pad
        ly = int(round(rect.top / dpr)) - pad
        lw = max(160, int(round(rect.width / dpr))) + pad * 2
        lh = max(180, int(round(rect.height / dpr))) + pad * 2
        self.setGeometry(lx, ly, lw, lh)
        self.update()
        self.show()
        _set_win32_click_through(self, True)

    def paintEvent(self, event) -> None:
        pal = self._PALETTES.get(self._level, self._PALETTES["white"])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pad = 8.0
        frame = QRectF(pad, pad, max(10.0, self.width() - pad * 2), max(10.0, self.height() - pad * 2))
        radius = 12.0

        # 1) 外层柔和光晕（完全镂空，不填充内部）
        glow_pen = QPen(pal["glow"], pal["width"] + 5.0)
        glow_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(glow_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(frame, radius, radius)

        # 2) 主发光边框（红 / 金 / 白）
        core_pen = QPen(pal["core"], pal["width"])
        core_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(core_pen)
        p.drawRoundedRect(frame, radius, radius)

        # 3) 四角高光折线（增强游戏内视觉辨识度）
        c_pen = QPen(pal["corner"], 2.2)
        c_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(c_pen)
        clen = 18.0
        l, t, r, b = frame.left(), frame.top(), frame.right(), frame.bottom()
        p.drawLine(QPoint(int(l + 6), int(t)), QPoint(int(l + 6 + clen), int(t)))
        p.drawLine(QPoint(int(l), int(t + 6)), QPoint(int(l), int(t + 6 + clen)))
        p.drawLine(QPoint(int(r - 6 - clen), int(t)), QPoint(int(r - 6), int(t)))
        p.drawLine(QPoint(int(r), int(t + 6)), QPoint(int(r), int(t + 6 + clen)))
        p.drawLine(QPoint(int(l + 6), int(b)), QPoint(int(l + 6 + clen), int(b)))
        p.drawLine(QPoint(int(l), int(b - 6 - clen)), QPoint(int(l), int(b - 6)))
        p.drawLine(QPoint(int(r - 6 - clen), int(b)), QPoint(int(r - 6), int(b)))
        p.drawLine(QPoint(int(r), int(b - 6 - clen)), QPoint(int(r), int(b - 6)))

        # 4) 顶边居中极简角标（贴合上边框，不挡图标也不挡上方提示）
        if self._badge_text:
            font = QFont("Microsoft YaHei UI", 9, QFont.Weight.Bold)
            p.setFont(font)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(self._badge_text)
            pill_w = tw + 16
            pill_h = 20
            pill_rect = QRectF((self.width() - pill_w) / 2.0, 0.0, pill_w, pill_h)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pal["pill_bg"])
            p.drawRoundedRect(pill_rect, 9.0, 9.0)
            p.setPen(pal["pill_fg"])
            p.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._badge_text)
        p.end()


class DynamicBuildBarOverlay(QWidget):
    """常驻屏幕边缘的动态出装浮层（默认鼠标穿透，按住 Alt 可拖动或点击修正已选海克斯）。"""

    sig_remove_augment = Signal(str)
    sig_add_augment = Signal(str)
    sig_clear_augments = Signal()
    sig_next_style = Signal()
    sig_toggle_lock = Signal()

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
        self._user_positioned = False
        self._anchor_bottom_y: int | None = None
        self._last_render_sig: Any = None
        self._pending_refit = False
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
        self._max_bar_width = 404
        self._panel.setFixedWidth(self._max_bar_width)
        self.setFixedWidth(self._max_bar_width)
        root_lay.addWidget(self._panel)

        p_lay = QVBoxLayout(self._panel)
        p_lay.setContentsMargins(10, 7, 10, 8)
        p_lay.setSpacing(5)

        # 第 1 行（固定紧凑顶栏）：英雄 · 方案名 (1/N) + 「+」 + 紧凑热键提示
        hdr = QHBoxLayout()
        hdr.setSpacing(5)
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
            "border-radius: 5px; padding: 1px 5px; font-size: 10px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(245,158,11,72); }"
        )
        self.btn_next_style.clicked.connect(self.sig_next_style.emit)
        self.btn_next_style.hide()

        self.btn_add_aug = QPushButton("+", self._panel)
        self.btn_add_aug.setFixedSize(19, 19)
        self.btn_add_aug.setToolTip("按住 Alt 点击手动添加已选海克斯")
        self.btn_add_aug.setStyleSheet(
            "QPushButton { color: #94a3b8; background: rgba(30,41,59,160); border: 1px dashed #475569; "
            "border-radius: 5px; padding: 0px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { color: #f8fafc; border-color: #38bdf8; }"
        )
        self.btn_add_aug.clicked.connect(self._prompt_add_augment)

        self.lbl_hint = QLabel(f"{hk_pick}扫/{hk_next}切/{hk_toggle}隐", self._panel)
        self.lbl_hint.setStyleSheet("color: #94a3b8; font-size: 9.5px;")
        self.lbl_hint.setToolTip(f"{hk_pick}扫已选 · {hk_next}切方案 · {hk_cards}重扫三选一 · {hk_toggle}隐藏 · 按住Alt拖动")

        hdr.addWidget(self.lbl_champ)
        hdr.addWidget(self.lbl_archetype)
        hdr.addWidget(self.btn_next_style)
        hdr.addWidget(self.btn_add_aug)
        hdr.addStretch(1)
        hdr.addWidget(self.lbl_hint)
        p_lay.addLayout(hdr)

        # 第 2 行（独立自动换行已选海克斯容器，宽度严控在 6 件套内绝不向右溢出遮挡 HUD）
        self.aug_chips_wrap = QWidget(self._panel)
        self.aug_chips_wrap.setStyleSheet("background: transparent;")
        self.aug_chips_lay = QVBoxLayout(self.aug_chips_wrap)
        self.aug_chips_lay.setContentsMargins(0, 0, 0, 0)
        self.aug_chips_lay.setSpacing(4)
        self.aug_chips_wrap.hide()
        p_lay.addWidget(self.aug_chips_wrap)

        # 关键前提标签行（⚡ 需纯粹主义者 / ✓ 无纯粹主义可用 / 🚫 回归基本功 / 🏠 居家办公 / 🔮 需法转物）
        self.prereq_wrap = QWidget(self._panel)
        self.prereq_wrap.setStyleSheet("background: transparent;")
        self.prereq_lay = QHBoxLayout(self.prereq_wrap)
        self.prereq_lay.setContentsMargins(0, 0, 0, 0)
        self.prereq_lay.setSpacing(4)
        self.prereq_wrap.hide()
        p_lay.addWidget(self.prereq_wrap)

        # 左侧 4 海克斯悬停扫描实时进度条（平时隐藏，强制自动换行绝不撑宽浮层）
        self.lbl_scan_status = QLabel("", self._panel)
        self.lbl_scan_status.setWordWrap(True)
        self.lbl_scan_status.setMaximumWidth(self._max_bar_width - 20)
        self.lbl_scan_status.setStyleSheet(
            "color: #fef08a; background: rgba(234, 179, 8, 36); border: 1px solid rgba(250, 204, 21, 140); "
            "border-radius: 6px; padding: 2px 7px; font-size: 10px; font-weight: 600;"
        )
        self.lbl_scan_status.hide()
        p_lay.addWidget(self.lbl_scan_status)

        # 技能加点 + 锁定赌套路开关 + 情境备选紧凑栏（严控在 404px 内绝不撑宽）
        self.meta_row_wrap = QWidget(self._panel)
        self.meta_row_wrap.setStyleSheet("background: transparent;")
        meta_row = QHBoxLayout(self.meta_row_wrap)
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(6)
        self.lbl_skill_order = QLabel("", self.meta_row_wrap)
        self.lbl_skill_order.setStyleSheet(
            "color: #34d399; background: rgba(16,185,129,24); border: 1px solid rgba(52,211,153,90); "
            "border-radius: 5px; padding: 1px 6px; font-size: 9.5px; font-weight: 700;"
        )
        self.lbl_situational = QLabel("", self.meta_row_wrap)
        self.lbl_situational.setStyleSheet("color: #94a3b8; font-size: 9.5px;")
        self.btn_lock_style = QPushButton("🔓 随缘", self.meta_row_wrap)
        self.btn_lock_style.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lock_style.setToolTip("按住 Alt 点击切换：锁定赌套路（死等目标海克斯） / 随缘顺应")
        self.btn_lock_style.setStyleSheet(
            "QPushButton { color: #cbd5e1; background: rgba(51,65,85,170); border: 1px solid rgba(148,163,184,90); "
            "border-radius: 5px; padding: 1px 6px; font-size: 9.5px; font-weight: 600; }"
            "QPushButton:hover { border-color: #f59e0b; color: #fde68a; }"
        )
        self.btn_lock_style.clicked.connect(self.sig_toggle_lock.emit)
        meta_row.addWidget(self.lbl_skill_order)
        meta_row.addWidget(self.lbl_situational, 1)
        meta_row.addWidget(self.btn_lock_style)
        self.meta_row_wrap.hide()
        p_lay.addWidget(self.meta_row_wrap)

        # 出门散件 / 卖鞋 / 前N件固定节奏提示条（严控在 404px 内自动换行，为空时隐藏）
        self.lbl_stage_bar = QLabel("", self._panel)
        self.lbl_stage_bar.setWordWrap(True)
        self.lbl_stage_bar.setMaximumWidth(self._max_bar_width - 20)
        self.lbl_stage_bar.setStyleSheet(
            "color: #bae6fd; background: rgba(14,165,233,36); border: 1px solid rgba(56,189,248,110); "
            "border-radius: 5px; padding: 2px 6px; font-size: 9.5px; font-weight: 600;"
        )
        self.lbl_stage_bar.hide()
        p_lay.addWidget(self.lbl_stage_bar)

        # 固定必出核心装行（①~⑥ 严格合成顺序）
        self.items_row = QHBoxLayout()
        self.items_row.setSpacing(6)
        p_lay.addLayout(self.items_row)

        # 看阵容 / 局势可选补装独立专区（严控在 404px 内自动换行，与必出装严格分离）
        self.lbl_sit_bar = QLabel("", self._panel)
        self.lbl_sit_bar.setWordWrap(True)
        self.lbl_sit_bar.setMaximumWidth(self._max_bar_width - 20)
        self.lbl_sit_bar.setStyleSheet(
            "color: #e0e7ff; background: rgba(67,56,202,44); border: 1px dashed rgba(129,140,248,130); "
            "border-radius: 6px; padding: 2px 6px; font-size: 9.5px; font-weight: 600;"
        )
        self.lbl_sit_bar.hide()
        p_lay.addWidget(self.lbl_sit_bar)

        self._apply_panel_style(interactive=False)
        self._position_bottom_left()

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

    def _repin_anchor(self, target_h: int | None = None) -> None:
        """按当前或目标高度幂等锁定底边锚点，确保窗口向上伸展、底边始终贴齐屏幕底部。"""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        full_geo = screen.geometry()
        h = target_h if (target_h and target_h > 0) else max(self.height(), self.sizeHint().height(), 44)
        if not self._user_positioned:
            x = full_geo.left()
            y = max(full_geo.top(), full_geo.bottom() - h + 1)
            if self.x() != x or self.y() != y:
                self.move(x, y)
            return
        in_lower_half = (self.y() + h / 2) > (full_geo.top() + full_geo.height() / 2)
        if in_lower_half and self._anchor_bottom_y is not None:
            new_y = self._anchor_bottom_y - h
        else:
            new_y = self.y()
        max_y = full_geo.bottom() - h + 1
        clamped_y = max(full_geo.top(), min(max_y, int(new_y)))
        if self.y() != clamped_y:
            self.move(self.x(), clamped_y)

    def _position_bottom_left(self, target_h: int | None = None) -> None:
        """默认紧贴全屏最左下角（基于 screen.geometry()，绝对坐标幂等定位，绝不漂移）。"""
        self._repin_anchor(target_h=target_h)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._repin_anchor(target_h=self.height())
        _set_win32_click_through(self, self._click_through)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self._dragging:
            self._repin_anchor(target_h=event.size().height())

    def mousePressEvent(self, event) -> None:
        if not self._click_through and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and not self._click_through:
            self._user_positioned = True
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging:
            self._dragging = False
            if self._user_positioned:
                self._anchor_bottom_y = self.y() + self.height()
        super().mouseReleaseEvent(event)

    @staticmethod
    def _clear_layout(lay: QHBoxLayout | QVBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                DynamicBuildBarOverlay._clear_layout(item.layout())

    def _run_deferred_refit(self) -> None:
        self._pending_refit = False
        self._fit_size_keep_anchor(schedule_follow_up=False)

    def _fit_size_keep_anchor(self, schedule_follow_up: bool = True) -> None:
        """同步重算紧凑高度并幂等锁定锚点，绝不漂移、绝不掉出屏幕底边。"""
        self.setFixedWidth(self._max_bar_width)
        self._panel.setFixedWidth(self._max_bar_width)
        self.aug_chips_lay.invalidate()
        self.aug_chips_lay.activate()
        self.aug_chips_wrap.updateGeometry()
        self.prereq_lay.invalidate()
        self.prereq_lay.activate()
        self.prereq_wrap.updateGeometry()
        self.lbl_stage_bar.updateGeometry()
        self.lbl_sit_bar.updateGeometry()
        panel_hfw = 0
        if self._panel.layout() is not None:
            self._panel.layout().invalidate()
            self._panel.layout().activate()
            if self._panel.layout().hasHeightForWidth():
                panel_hfw = int(self._panel.layout().heightForWidth(self._max_bar_width))
        self._panel.updateGeometry()
        if self.layout() is not None:
            self.layout().invalidate()
            self.layout().activate()
        min_h = 96 if self.items_row.count() > 0 else 44
        target_h = max(min_h, panel_hfw, int(self._panel.sizeHint().height()), int(self.sizeHint().height()))
        if self.height() != target_h:
            self.resize(self._max_bar_width, target_h)
        self._repin_anchor(target_h=self.height())
        if schedule_follow_up and not self._pending_refit:
            self._pending_refit = True
            QTimer.singleShot(0, self._run_deferred_refit)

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
            # 自动避让屏幕底边：浮层在下半区时弹出到浮层正上方，避免被任务栏遮挡
            geo = self.frameGeometry()
            dlg.adjustSize()
            screen = self.screen() or QGuiApplication.primaryScreen()
            dlg_y = geo.bottom() + 8
            if screen is not None:
                sgeo = screen.availableGeometry()
                if dlg_y + dlg.height() > sgeo.bottom():
                    dlg_y = max(sgeo.top() + 8, geo.top() - dlg.height() - 8)
            dlg.move(geo.left(), dlg_y)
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
        self._fit_size_keep_anchor()

    def update_build(self, advice: DynamicBuildAdvice, style_idx: int = 0, style_total: int = 1) -> None:
        prereq_tags = tuple(str(x).strip() for x in (getattr(advice, "prerequisite_tags", None) or ()) if str(x).strip())
        stage_note = str(getattr(advice, "core_stage_note", "") or "").strip()
        sit_sig = tuple((x.item_id, str(x.synergy_reason or "")) for x in (advice.situational_items or ()))
        sig = (
            advice.champion_id,
            advice.champion_name,
            advice.archetype_label,
            advice.skill_order,
            advice.locked_style_id,
            advice.creator_name,
            advice.platform,
            bool(getattr(advice, "user_verified", False)),
            advice.is_stat_fallback,
            prereq_tags,
            stage_note,
            sit_sig,
            style_idx,
            style_total,
            tuple(str(a.get("id") or "") for a in advice.picked_augments),
            tuple((it.item_id, bool(it.owned), bool(it.is_next), str(it.synergy_reason or "")) for it in advice.items),
        )
        if sig == self._last_render_sig:
            return
        self._last_render_sig = sig
        self._current_advice = advice
        self.lbl_champ.setText(advice.champion_name or f"英雄 #{advice.champion_id}")
        raw_arch = advice.archetype_label or ""
        short_arch = raw_arch[:8] + ("…" if len(raw_arch) > 8 else "")
        self.lbl_archetype.setText(short_arch)
        self.lbl_archetype.setToolTip(raw_arch)
        if style_total > 1:
            self.btn_next_style.setText(f"{style_idx + 1}/{style_total} ▸")
            self.btn_next_style.setToolTip(f"按 {format_hotkey_label(self.hotkeys['next_style'])} 切换下一套方案")
            self.btn_next_style.show()
        else:
            self.btn_next_style.hide()

        # 更新技能加点 + 博主来源/情境替换 + 锁定赌套路开关（始终显示 meta_row，保证玩家随时可切赌套路/随缘）
        if advice.skill_order:
            self.lbl_skill_order.setText(f"加点:{advice.skill_order}")
            self.lbl_skill_order.setToolTip(advice.skill_tip or advice.skill_order)
            self.lbl_skill_order.show()
        else:
            self.lbl_skill_order.hide()

        uv_prefix = "✓已核对·" if bool(getattr(advice, "user_verified", False)) else "未核对·"
        if advice.is_verified and advice.creator_name:
            plat_ico = "🎵" if "抖音" in (advice.platform or "") else "📺"
            short_cr = advice.creator_name[:10] + ("…" if len(advice.creator_name) > 10 else "")
            extra_slot = f" · 剩{6 - len(advice.items)}格自选" if (0 < len(advice.items) < 6 and not advice.skill_order) else ""
            self.lbl_situational.setText(f"{uv_prefix}{plat_ico}{short_cr}{extra_slot}")
            self.lbl_situational.setToolTip(
                f"{'✓ 已人工核对' if getattr(advice, 'user_verified', False) else '未核对（仅供参考）'} · {advice.platform or '博主实证'} · {advice.creator_name}\n"
                + (f"原视频：{advice.source_url}" if advice.source_url else "")
            )
        elif advice.situational_items:
            sit_txt = f"{uv_prefix}备:" + "/".join(x.name[:2] for x in advice.situational_items[:3])
            sit_tip = "情境替换装：\n" + "\n".join(
                f"• {x.name}（{x.synergy_reason or '情境'}）" for x in advice.situational_items
            )
            self.lbl_situational.setText(sit_txt)
            self.lbl_situational.setToolTip(sit_tip)
        elif advice.is_stat_fallback:
            self.lbl_situational.setText("📊 暂无实证·统计参考")
            self.lbl_situational.setToolTip("当前英雄暂无专职博主实证，临时展示 AramHex 统计参考")
        else:
            self.lbl_situational.setText("✓已核对" if bool(getattr(advice, "user_verified", False)) else "未核对")
            self.lbl_situational.setToolTip("你已人工核对并确认的套路" if getattr(advice, "user_verified", False) else "尚未人工核对")

        is_locked = bool(advice.locked_style_id)
        self.btn_lock_style.setText("🔒 赌套路" if is_locked else "🔓 随缘")
        if is_locked:
            self.btn_lock_style.setStyleSheet(
                "QPushButton { color: #fef3c7; background: rgba(217,119,6,185); border: 1px solid #fbbf24; "
                "border-radius: 5px; padding: 1px 6px; font-size: 9.5px; font-weight: 700; }"
            )
        else:
            self.btn_lock_style.setStyleSheet(
                "QPushButton { color: #cbd5e1; background: rgba(51,65,85,170); border: 1px solid rgba(148,163,184,90); "
                "border-radius: 5px; padding: 1px 6px; font-size: 9.5px; font-weight: 600; }"
            )
        self.meta_row_wrap.show()

        # 更新关键前提标签行（最多展示 3 个紧凑徽章，严控在 404px 宽度内不换行撑爆）
        self._clear_layout(self.prereq_lay)
        if prereq_tags:
            for tag in prereq_tags[:3]:
                if "需纯粹主义" in tag or "⚡" in tag:
                    fg, bg, bd = "#fde68a", "rgba(217,119,6,48)", "rgba(251,191,36,150)"
                elif "禁R" in tag or "回归基本功" in tag or "🚫" in tag:
                    fg, bg, bd = "#fda4af", "rgba(225,29,72,44)", "rgba(251,113,133,150)"
                elif "法转物" in tag or "物转法" in tag or "🔮" in tag:
                    fg, bg, bd = "#e9d5ff", "rgba(147,51,234,44)", "rgba(192,132,252,150)"
                elif "居家办公" in tag or "🏠" in tag:
                    fg, bg, bd = "#bae6fd", "rgba(2,132,199,44)", "rgba(56,189,248,150)"
                elif "无纯粹主义" in tag or "✓" in tag:
                    fg, bg, bd = "#a7f3d0", "rgba(5,150,105,36)", "rgba(52,211,153,130)"
                else:
                    fg, bg, bd = "#cbd5e1", "rgba(51,65,85,120)", "rgba(148,163,184,110)"
                lbl = QLabel(tag[:10] + ("…" if len(tag) > 10 else ""), self.prereq_wrap)
                lbl.setToolTip(tag)
                lbl.setStyleSheet(
                    f"color: {fg}; background: {bg}; border: 1px solid {bd}; "
                    f"border-radius: 5px; padding: 1px 5px; font-size: 9.5px; font-weight: 600;"
                )
                self.prereq_lay.addWidget(lbl)
            self.prereq_lay.addStretch(1)
            self.prereq_wrap.show()
        else:
            self.prereq_wrap.hide()

        # 独立换行已选海克斯行：按 384px 内容宽度自动折行，绝不横向撑宽遮挡游戏 HUD
        self._clear_layout(self.aug_chips_lay)
        if advice.picked_augments:
            max_row_w = self._max_bar_width - 24
            cur_row = QHBoxLayout()
            cur_row.setContentsMargins(0, 0, 0, 0)
            cur_row.setSpacing(4)
            cur_w = 0
            for aug in advice.picked_augments:
                aid = aug["id"]
                color = RARITY_COLORS.get(aug.get("rarity", "silver"), "#cbd5e1")
                aname = str(aug.get("name") or "")
                short_a = aname[:4] + ("…" if len(aname) > 4 else "")
                btn = QPushButton(f"{short_a} ×", self.aug_chips_wrap)
                desc_o = str((self.store.augments.get(aid) or {}).get("desc") or "").strip()
                btn.setToolTip(f"【{aname}】\n{desc_o}\n（按住 Alt 点击移除）" if desc_o else f"{aname}（按住 Alt 点击移除）")
                btn.setStyleSheet(
                    f"QPushButton {{ color: {color}; background: rgba(30,41,59,200); "
                    f"border: 1px solid {color}; border-radius: 5px; padding: 1px 5px; font-size: 9.5px; }}"
                    f"QPushButton:hover {{ background: rgba(239,68,68,80); }}"
                )
                btn.clicked.connect(lambda _=False, x=aid: self.sig_remove_augment.emit(x))
                chip_w = max(54, int(btn.sizeHint().width()))
                if cur_w > 0 and (cur_w + 4 + chip_w) > max_row_w:
                    cur_row.addStretch(1)
                    self.aug_chips_lay.addLayout(cur_row)
                    cur_row = QHBoxLayout()
                    cur_row.setContentsMargins(0, 0, 0, 0)
                    cur_row.setSpacing(4)
                    cur_w = 0
                cur_row.addWidget(btn)
                cur_w += (4 if cur_w > 0 else 0) + chip_w
            cur_row.addStretch(1)
            self.aug_chips_lay.addLayout(cur_row)
            self.aug_chips_wrap.show()
        else:
            self.aug_chips_wrap.hide()

        if stage_note:
            self.lbl_stage_bar.setText(f"🧭 {stage_note}")
            self.lbl_stage_bar.setToolTip(f"出门与合成节奏：{stage_note}")
            self.lbl_stage_bar.show()
        else:
            self.lbl_stage_bar.clear()
            self.lbl_stage_bar.hide()

        # 渲染固定必出核心装（标注 ①~⑥ 真实合成顺序，边框颜色区分下一件/已出/联动）
        _ord_syms = ("①", "②", "③", "④", "⑤", "⑥")
        self._clear_layout(self.items_row)
        for idx_it, it in enumerate(advice.items):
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

            ord_s = _ord_syms[idx_it] if idx_it < len(_ord_syms) else f"{idx_it + 1}"
            short_name = f"{ord_s}{it.name[:3]}" + ("…" if len(it.name) > 3 else "")
            name_lbl = QLabel(short_name, cell)
            name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            name_lbl.setStyleSheet("color: #e2e8f0; font-size: 9.5px; font-weight: 600; border: none; background: transparent;")

            tip_lines = [f"第{idx_it + 1}件必出：{it.name}"]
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

        # 紧跟在固定必出核心装后面：若右侧有空余格位（核心装 < 6 件），直接内联展示带图标的虚线可选补装格（选·AP多 / 选·暴击多 等）
        sit_all = list(advice.situational_items[:6])
        inline_cap = max(0, 6 - len(advice.items))
        inline_sits = sit_all[:inline_cap]
        overflow_sits = sit_all[inline_cap:]

        if inline_sits:
            sep_line = QFrame(self._panel)
            sep_line.setFixedWidth(2)
            sep_line.setMinimumHeight(42)
            sep_line.setStyleSheet("QFrame { background: rgba(129,140,248,150); border: none; border-radius: 1px; }")
            self.items_row.addWidget(sep_line)

            for sit_it in inline_sits:
                scell = QFrame(self._panel)
                sc_lay = QVBoxLayout(scell)
                sc_lay.setContentsMargins(2, 3, 2, 3)
                sc_lay.setSpacing(2)
                sc_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
                scell.setStyleSheet(
                    "QFrame { background: rgba(67,56,202,42); border: 1.5px dashed rgba(129,140,248,165); border-radius: 7px; }"
                )
                scell.setFixedWidth(56)

                s_ico = QLabel(scell)
                s_ico.setFixedSize(30, 30)
                s_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
                spm = self._get_item_pixmap(sit_it.item_id)
                if spm is not None:
                    s_ico.setPixmap(spm.scaled(30, 30, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                else:
                    s_ico.setText(sit_it.name[:2])
                    s_ico.setStyleSheet("color: #e0e7ff; font-weight: 700; font-size: 10px; border: none; background: transparent;")

                s_tag, _ = format_situational_short_tag(sit_it.synergy_reason, sit_it.name, compact=True)
                s_lbl = QLabel(s_tag[:5], scell)
                s_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                s_lbl.setStyleSheet("color: #c7d2fe; font-size: 8.5px; font-weight: 700; border: none; background: transparent;")
                scell.setToolTip(f"【可选补装】{sit_it.name}\n适用局势：{sit_it.synergy_reason or '按对面阵容选'}")

                sc_lay.addWidget(s_ico, 0, Qt.AlignmentFlag.AlignCenter)
                sc_lay.addWidget(s_lbl)
                self.items_row.addWidget(scell)

        self.items_row.addStretch(1)

        # 超出单行剩余格位的其余可选补装在下方紧凑区续展（全部带上清晰的可选场景标签）
        if overflow_sits:
            compact_parts: list[str] = []
            tip_parts: list[str] = ["其余看对面阵容 / 局势可选补装："]
            for sit_it in overflow_sits:
                s_tag, _ = format_situational_short_tag(sit_it.synergy_reason, sit_it.name, compact=False)
                sn_short = sit_it.name[:4] if len(sit_it.name) > 4 else sit_it.name
                compact_parts.append(f"{sn_short}({s_tag})")
                tip_parts.append(f"• {sit_it.name} —— {sit_it.synergy_reason or '按阵容选'}")
            self.lbl_sit_bar.setText("🔄 更多可选：" + " · ".join(compact_parts))
            self.lbl_sit_bar.setToolTip("\n".join(tip_parts))
            self.lbl_sit_bar.show()
        else:
            self.lbl_sit_bar.clear()
            self.lbl_sit_bar.hide()

        self._fit_size_keep_anchor()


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
        self._lock_style: bool = False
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

        # 头像左侧已选海克斯扫描状态（F6 一键自动全扫，未命中时平滑降级到悬停补扫）
        self._picked_scan_lock = threading.Lock()
        self._auto_picked_scan_pending = False
        self._picked_scan_toast_until = 0.0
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
        self.build_bar.sig_toggle_lock.connect(self._toggle_lock_style)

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
            auto_pending = self._auto_picked_scan_pending
        if currently_active:
            self._finish_picked_scan(commit=True)
            return
        if auto_pending:
            return
        with self._picked_scan_lock:
            self._auto_picked_scan_pending = True
            self._picked_scan_toast_until = 0.0
        self._user_hidden = False
        if self._current_champion_id > 0:
            self.build_bar.show()
        self.sig_picked_scan_status.emit("🔍 正在一键自动扫描全部已选符文...")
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
        # 合并新扫到的符文（保留已有不误删，最多 6 个）
        if commit and found:
            merged = list(self._picked_augment_ids)
            for aid, _ in found:
                if aid not in merged and len(merged) < 6:
                    merged.append(aid)
            self._picked_augment_ids = merged
            self._manual_style_id = ""
            self._refresh_build_now()

    def _sync_style_pool(self, advice: DynamicBuildAdvice) -> tuple[int, int]:
        """提取当前可按 F7 循环切换的流派列表（优先全部匹配流派，否则全部流派）。"""
        verified = [ps for ps in advice.playstyles if ps.source_url or ps.platform in ("B站实证", "抖音实证", "我的套路")]
        base = verified if verified else list(advice.playstyles)
        matched = [ps.style_id for ps in base if ps.matched_augments]
        pool = matched if len(matched) >= 2 else [ps.style_id for ps in base]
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
        lock_style: bool = True,
    ) -> None:
        """从主界面手动应用指定方案到游戏内悬浮出装条（默认锁定为赌套路模式，传入空 style_id 则解锁回随缘模式）。"""
        cid = int(champion_id or 0)
        if cid <= 0 or not self.store.loaded:
            return
        self._current_champion_id = cid
        self._fallback_champion_id = cid
        self._manual_style_id = style_id or ""
        self._lock_style = bool(lock_style and self._manual_style_id)
        if picked_ids is not None:
            self._picked_augment_ids = list(picked_ids)
        self._user_hidden = False
        self._demo_preview = True
        adv = self.engine.recommend_build(
            cid,
            self._picked_augment_ids,
            self._owned_items,
            preferred_style_id=self._manual_style_id,
            lock_style=self._lock_style,
        )
        idx, total = self._sync_style_pool(adv)
        self.build_bar.update_build(adv, idx, total)
        self.build_bar.show()
        if not self._input_timer.isActive():
            self._input_timer.start()

    def _toggle_lock_style(self) -> None:
        if self._current_champion_id <= 0 or not self.store.loaded:
            return
        if self._lock_style:
            self._lock_style = False
        else:
            cur_sid = self._manual_style_id
            if not cur_sid and self.build_bar._current_advice is not None:
                cur_sid = self.build_bar._current_advice.active_style_id
            if cur_sid:
                self._manual_style_id = cur_sid
                self._lock_style = True
        self._refresh_build_now()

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
            lock_style=self._lock_style,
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
                preferred_style_id=self._manual_style_id if self._lock_style else "",
                lock_style=self._lock_style,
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
        # 按推荐优先级映射三色边框：红=本轮首选、金=次选推荐、白=一般/过渡
        ranked = sorted(advices, key=lambda a: (1 if a.recommended else 0, float(a.score)), reverse=True)
        level_by_slot: dict[int, str] = {}
        for rank_i, adv in enumerate(ranked):
            if rank_i == 0:
                level_by_slot[adv.slot_index] = "red"
            elif rank_i == 1 and adv.tier != "D":
                level_by_slot[adv.slot_index] = "gold"
            else:
                level_by_slot[adv.slot_index] = "white"
        for adv in advices:
            idx = adv.slot_index
            if 0 <= idx < len(self.card_banners) and idx < len(layouts):
                self.card_banners[idx].show_advice(
                    layouts[idx].card_rect,
                    adv,
                    level=level_by_slot.get(idx, "white"),
                )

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
                                if not self._lock_style:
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
                    self._lock_style = False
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
                sig = (cid, tuple(self._picked_augment_ids), tuple(self._owned_items), self._manual_style_id, self._lock_style)
                if sig != last_build_sig:
                    last_build_sig = sig
                    adv = self.engine.recommend_build(
                        cid,
                        self._picked_augment_ids,
                        self._owned_items,
                        preferred_style_id=self._manual_style_id,
                        lock_style=self._lock_style,
                    )
                    self.sig_build_ready.emit(adv)

                # 优先处理：F6 一键自动全扫头像左侧 3×2 已选海克斯槽位
                with self._picked_scan_lock:
                    do_auto_pick = self._auto_picked_scan_pending
                    if do_auto_pick:
                        self._auto_picked_scan_pending = False
                    toast_until = self._picked_scan_toast_until

                if toast_until > 0.0 and time.monotonic() >= toast_until:
                    with self._picked_scan_lock:
                        self._picked_scan_toast_until = 0.0
                    self.sig_picked_scan_status.emit("")

                if do_auto_pick:
                    win_rect = get_lol_game_window_rect()
                    matches = (
                        self.ocr.scan_all_picked_augments_auto(win_rect=win_rect, min_confidence=0.66)
                        if win_rect is not None
                        else []
                    )
                    if matches:
                        self._picked_augment_ids = [m.augment_id for m in matches[:6]]
                        self._manual_style_id = ""
                        self._refresh_build_now()
                        short_names = "、".join(
                            (m.name[:4] + "…" if len(m.name) > 4 else m.name) for m in matches[:6]
                        )
                        self.sig_picked_scan_status.emit(f"✓ 已识别 {len(matches)} 个：{short_names}")
                        with self._picked_scan_lock:
                            self._picked_scan_toast_until = time.monotonic() + 2.6
                    else:
                        # 自动扫未命中（如自定义 HUD 缩放）时平滑降级为手动悬停补扫
                        hk_pick = format_hotkey_label(self.hotkeys["scan_picked"])
                        with self._picked_scan_lock:
                            self._picked_scan_active = True
                            self._picked_scan_deadline = time.monotonic() + 12.0
                            self._picked_scan_found = []
                            self._picked_scan_candidate = ("", 0)
                        self.sig_picked_scan_status.emit(f"🔍 鼠标划过左侧已选符文 · {hk_pick}结束")
                    self._force_scan_flag.wait(0.20)
                    continue

                # 降级路径：头像左侧海克斯实时划扫模式（140ms 局部追焦，扫到一个实时写入一个，最多 6 个）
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
                            m = self.ocr.scan_tooltip_at_cursor(win_rect=win_rect, min_confidence=0.62)
                            if m is not None:
                                should_add = False
                                with self._picked_scan_lock:
                                    seen_ids = {aid for aid, _ in self._picked_scan_found}
                                    if m.augment_id not in seen_ids:
                                        if m.confidence >= 0.78:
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
                                    # 实时合并写入左下角出装栏，划过即见无需等结束
                                    if m.augment_id not in self._picked_augment_ids and len(self._picked_augment_ids) < 6:
                                        self._picked_augment_ids.append(m.augment_id)
                                        self._manual_style_id = ""
                                        self._refresh_build_now()
                                    hk_pick = format_hotkey_label(self.hotkeys["scan_picked"])
                                    short_names = "、".join(
                                        (n[:4] + "…" if len(n) > 4 else n) for _, n in found_snap
                                    )
                                    self.sig_picked_scan_status.emit(
                                        f"🔍 已录({len(found_snap)}/6)：{short_names} · {hk_pick}结束"
                                    )
                                    if len(found_snap) >= 6:
                                        self._finish_picked_scan(commit=True)
                    self._force_scan_flag.wait(0.14)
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
                            locked_sid = self._manual_style_id if self._lock_style else ""
                            recs = self.engine.recommend_augments(
                                cid,
                                cand_ids,
                                self._picked_augment_ids,
                                locked_style_id=locked_sid,
                            )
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
                                locked_sid = self._manual_style_id if self._lock_style else ""
                                recs = self.engine.recommend_augments(
                                    cid,
                                    cand_ids,
                                    self._picked_augment_ids,
                                    locked_style_id=locked_sid,
                                )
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
