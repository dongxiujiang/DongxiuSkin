"""dongxiuskin 自定义高性能原生 Qt 控件与虚拟列表模型。"""
from __future__ import annotations

import os
import time
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QEasingCurve,
    QModelIndex,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Property,
)
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFrame, QHBoxLayout, QLabel, QWidget

from ..core.i18n import (
    dongxiuskin_zh_champion,
    dongxiuskin_zh_champion_title,
    dongxiuskin_zh_skin,
)
from .theme import get_theme


class StatusDot(QWidget):
    """抗锯齿发光状态圆点。"""

    def __init__(self, state: str = "muted", size: int = 10, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._size = size
        self.setFixedSize(size + 6, size + 6)

    def set_state(self, state: str) -> None:
        if self._state != state:
            self._state = state
            self.update()

    def paintEvent(self, _event) -> None:
        colors = {
            "ok": QColor("#34d399"),
            "teal": QColor("#0ac8b9"),
            "warn": QColor("#f59e0b"),
            "err": QColor("#f87171"),
            "muted": QColor("#64748b"),
        }
        c = colors.get(self._state, colors["muted"])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._state in ("ok", "teal"):
            glow = QColor(c)
            glow.setAlpha(70)
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(1, 1, self._size + 4, self._size + 4)
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(3, 3, self._size, self._size)


class ToggleSwitch(QAbstractButton):
    """带 60fps 平滑动画的原生胶囊开关。"""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(42, 24)
        self._offset = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._start_anim)

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = float(value)
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def _start_anim(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def sizeHint(self) -> QSize:
        return QSize(42, 24)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track_rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        if self.isChecked():
            track_bg = QColor("#0284c7")
            track_border = QColor("#0284c7")
            knob_color = QColor("#ffffff")
        else:
            dark_mode = self.palette().window().color().lightness() < 128
            track_bg = QColor("#334155" if dark_mode else "#cbd5e1")
            track_border = QColor("#475569" if dark_mode else "#94a3b8")
            knob_color = QColor("#f8fafc" if dark_mode else "#ffffff")
        p.setBrush(track_bg)
        p.setPen(QPen(track_border, 1.2))
        p.drawRoundedRect(track_rect, 11, 11)

        knob_d = 16.0
        x = 4.0 + self._offset * (self.width() - knob_d - 8.0)
        y = (self.height() - knob_d) / 2.0
        p.setBrush(knob_color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(x, y, knob_d, knob_d))


class ToastOverlay(QFrame):
    """右下角非阻塞悬浮提示条。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("HeroCard")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(8)
        self._dot = StatusDot("ok", 8, self)
        self._lbl = QLabel("", self)
        self._lbl.setStyleSheet("font-size: 12.5px; font-weight: 600;")
        lay.addWidget(self._dot)
        lay.addWidget(self._lbl)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, kind: str = "ok", duration_ms: int = 2600) -> None:
        self._dot.set_state(kind)
        self._lbl.setText(text)
        self.adjustSize()
        pw = self.parentWidget()
        if pw:
            x = max(16, pw.width() - self.width() - 22)
            y = max(16, pw.height() - self.height() - 22)
            self.move(x, y)
        self.raise_()
        self.show()
        self._timer.start(duration_ms)


class SkinTableModel(QAbstractTableModel):
    """面向 11,051+ 款皮肤的零卡顿 C++ Model-View 虚拟数据模型。"""

    HEADERS = ("Skin ID", "皮肤名称", "英雄", "版本", "体积", "状态")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._all: list[dict[str, Any]] = []
        self._rows: list[dict[str, Any]] = []
        self._by_id: dict[int, dict[str, Any]] = {}
        self._by_champ: dict[str, list[dict[str, Any]]] = {}
        self._default_skin_id: int = 0
        self._theme_name: str = "light"
        self._mono_font = QFont("Consolas", 10)
        self._bold_font = QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold)
        self._brushes: dict[str, QBrush] = {}
        self._rebuild_brushes()

    def _rebuild_brushes(self) -> None:
        t = get_theme(self._theme_name)
        is_light = self._theme_name == "light"
        self._brushes = {
            "gold": QBrush(QColor(t["gold_bright"])),
            "gold_bg": QBrush(QColor(t["gold_dim"])),
            "teal": QBrush(QColor(t["teal"])),
            "text2": QBrush(QColor(t["text2"])),
            "dl_ok": QBrush(QColor("#059669" if is_light else "#34d399")),
            "dl_no": QBrush(QColor("#d97706" if is_light else "#fbbf24")),
        }

    def set_theme(self, theme_name: str) -> None:
        self._theme_name = theme_name
        self._rebuild_brushes()
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 5))

    def set_default_skin_id(self, skin_id: int) -> None:
        self._default_skin_id = int(skin_id)
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 5))

    def load_skins(self, skins: list[dict[str, Any]]) -> list[str]:
        prepared: list[dict[str, Any]] = []
        by_id: dict[int, dict[str, Any]] = {}
        by_champ: dict[str, list[dict[str, Any]]] = {}
        champ_cache: dict[str, tuple[str, str]] = {}
        path_exists = os.path.exists
        zh_skin_fn = dongxiuskin_zh_skin
        zh_champ_fn = dongxiuskin_zh_champion
        zh_title_fn = dongxiuskin_zh_champion_title
        for s in skins:
            sid = int(s.get("skin_id", 0) or 0)
            name = str(s.get("name", ""))
            champ = str(s.get("champion", ""))
            patch = str(s.get("patch", ""))
            size = int(s.get("size", 0) or 0)
            zh_name = zh_skin_fn(sid, name)
            cc = champ_cache.get(champ)
            if cc is None:
                cc = (zh_champ_fn(champ), zh_title_fn(champ))
                champ_cache[champ] = cc
            zh_champ, zh_title = cc
            p_str = str(s.get("path", ""))
            dl = bool(p_str and path_exists(p_str))
            kb = size / 1024.0
            size_str = f"{kb:.0f} KB" if kb >= 10 else f"{kb:.1f} KB"
            zh_lower = zh_name.lower()
            rec = {
                "skin_id": sid,
                "name": name,
                "zh_name": zh_name,
                "_zh_name_lower": zh_lower,
                "champion": champ,
                "zh_champion": zh_champ,
                "patch": patch,
                "size": size,
                "_size_str": size_str,
                "path": p_str,
                "rel_path": str(s.get("rel_path", "")),
                "downloaded": dl,
                "_hay": f"{sid} {zh_lower} {zh_champ} {zh_title} {name} {champ}".lower(),
            }
            prepared.append(rec)
            by_id.setdefault(sid, rec)
            if champ:
                by_champ.setdefault(champ, []).append(rec)
        self._all = prepared
        self._by_id = by_id
        self._by_champ = by_champ
        self.apply_filter()
        return sorted(by_champ)

    def mark_downloaded(self, skin_id: int, downloaded: bool = True) -> None:
        sid = int(skin_id)
        rec = self._by_id.get(sid)
        if rec is None or rec.get("downloaded") == downloaded:
            return
        rec["downloaded"] = downloaded
        if self._rows:
            self.dataChanged.emit(self.index(0, 5), self.index(len(self._rows) - 1, 5))

    def refresh_downloaded_flags(self) -> None:
        path_exists = os.path.exists
        changed = False
        for rec in self._all:
            p = rec.get("path", "")
            dl = bool(p and path_exists(p))
            if rec.get("downloaded") != dl:
                rec["downloaded"] = dl
                changed = True
        if changed and self._rows:
            self.dataChanged.emit(self.index(0, 5), self.index(len(self._rows) - 1, 5))

    def apply_filter(
        self,
        keyword: str = "",
        champion: str = "",
        patch: str = "",
        sort_mode: str = "default",
        dl_state: str = "",
    ) -> tuple[int, float]:
        t0 = time.perf_counter()
        tokens = [tok for tok in keyword.strip().lower().split() if tok]
        pool = self._by_champ.get(champion, []) if champion else self._all
        if tokens or patch or dl_state:
            if len(tokens) == 1:
                t_only = tokens[0]
                out = [
                    s for s in pool
                    if (not patch or s["patch"] == patch)
                    and (not dl_state or (dl_state == "downloaded" and s["downloaded"]) or (dl_state == "undownloaded" and not s["downloaded"]))
                    and (t_only in s["_hay"])
                ]
            else:
                out = [
                    s for s in pool
                    if (not patch or s["patch"] == patch)
                    and (not dl_state or (dl_state == "downloaded" and s["downloaded"]) or (dl_state == "undownloaded" and not s["downloaded"]))
                    and (not tokens or all(tok in s["_hay"] for tok in tokens))
                ]
        else:
            out = list(pool)

        if sort_mode == "id-asc":
            out.sort(key=lambda x: x["skin_id"])
        elif sort_mode == "size-desc":
            out.sort(key=lambda x: x["size"], reverse=True)
        elif sort_mode == "name-asc":
            out.sort(key=lambda x: x["_zh_name_lower"])

        self.beginResetModel()
        self._rows = out
        self.endResetModel()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return len(out), elapsed_ms

    def skin_at(self, row: int) -> dict[str, Any] | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def find_by_id(self, skin_id: int) -> dict[str, Any] | None:
        return self._by_id.get(int(skin_id))

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        is_def = row["skin_id"] == self._default_skin_id

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return f"★ {row['skin_id']}" if is_def else str(row["skin_id"])
            if col == 1:
                return row["zh_name"]
            if col == 2:
                return row["zh_champion"] or "-"
            if col == 3:
                return row["patch"] or "-"
            if col == 4:
                return row["_size_str"]
            if col == 5:
                if is_def:
                    return "默认皮肤"
                return "已下载" if row.get("downloaded") else "未下载"

        if role == Qt.ItemDataRole.ToolTipRole:
            if col == 1:
                return f"{row['zh_name']} ({row['name']})" if row["zh_name"] != row["name"] else row["name"]
            if col == 2:
                return f"{row['zh_champion']} ({row['champion']})" if row["zh_champion"] != row["champion"] else row["champion"]

        if role == Qt.ItemDataRole.FontRole:
            if col in (0, 3, 4):
                return self._mono_font
            if col == 1 and is_def:
                return self._bold_font

        if role == Qt.ItemDataRole.ForegroundRole:
            if col == 0 or is_def:
                return self._brushes["gold"]
            if col == 3:
                return self._brushes["teal"]
            if col == 4:
                return self._brushes["text2"]
            if col == 5:
                return self._brushes["dl_ok"] if row.get("downloaded") else self._brushes["dl_no"]

        if role == Qt.ItemDataRole.BackgroundRole and is_def:
            return self._brushes["gold_bg"]

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col == 4:
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if col in (3, 5):
                return int(Qt.AlignmentFlag.AlignCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        return None
