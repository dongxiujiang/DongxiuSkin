"""DongxiuSkin 性能与进程管家（PySide6 原生窗口，支持在主软件内打开或独立运行）。

核心功能：
1. 按软件聚合展示运行中进程（提交内存 / 物理内存 / CPU / 进程数 / 游戏优化建议）；
2. 单软件与批量：彻底关闭（含托盘与子进程）、性能限流（Win11 EcoQoS 效率模式 + 降优先级 + 锁末尾小核 + 清理工作集）、恢复正常、仅释放内存；
3. 一键「游戏加速」与一键「恢复全部限流」；
4. 开机自启管理：基于 Windows 原生 StartupApproved\\Run 开关，100% 可逆、不删原注册表。
"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.process_manager import (
    ProcessGroupInfo,
    ProcessManager,
    StartupItem,
    is_admin,
)


_STYLE_SHEET = """
QDialog {
    background: #f8fafc;
    color: #0f172a;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 12.5px;
}
QFrame#BannerCard {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
}
QTabWidget::pane {
    border: 1px solid #e2e8f0;
    border-radius: 8px;
    background: #ffffff;
    top: -1px;
}
QTabBar::tab {
    background: #e2e8f0;
    color: #334155;
    padding: 7px 18px;
    margin-right: 4px;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background: #ffffff;
    color: #0f172a;
    border: 1px solid #e2e8f0;
    border-bottom: 1px solid #ffffff;
}
QTableWidget {
    background: #ffffff;
    border: none;
    gridline-color: #f1f5f9;
    selection-background-color: #eff6ff;
    selection-color: #0f172a;
}
QHeaderView::section {
    background: #f1f5f9;
    color: #334155;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #e2e8f0;
    font-weight: 600;
    font-size: 12px;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 5px 12px;
    color: #0f172a;
    font-weight: 500;
}
QPushButton:hover {
    background: #f1f5f9;
    border-color: #94a3b8;
}
QPushButton#PrimaryBtn {
    background: #2563eb;
    border: 1px solid #1d4ed8;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background: #1d4ed8;
}
QPushButton#DangerBtn {
    background: #fef2f2;
    border: 1px solid #fca5a5;
    color: #b91c1c;
    font-weight: 600;
}
QPushButton#DangerBtn:hover {
    background: #fee2e2;
}
QPushButton#WarnBtn {
    background: #fffbeb;
    border: 1px solid #fcd34d;
    color: #b45309;
    font-weight: 600;
}
QPushButton#WarnBtn:hover {
    background: #fef3c7;
}
QPushButton#SuccessBtn {
    background: #ecfdf5;
    border: 1px solid #6ee7b7;
    color: #047857;
    font-weight: 600;
}
QPushButton#SuccessBtn:hover {
    background: #d1fae5;
}
QLineEdit, QComboBox {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 4px 8px;
}
"""


class PerfManagerDialog(QDialog):
    """性能与进程管家主窗口。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DongxiuSkin · 性能与进程管家")
        self.resize(1040, 680)
        self.setMinimumSize(880, 560)
        self.setStyleSheet(_STYLE_SHEET)

        self.pm = ProcessManager()
        self._groups: List[ProcessGroupInfo] = []
        self._group_by_key: Dict[str, ProcessGroupInfo] = {}
        self._startups: List[StartupItem] = []

        self._build_ui()
        self.refresh_all()

        # 轻量化 5 秒仅刷新顶部系统指标，不打断表格点击操作
        self._stat_timer = QTimer(self)
        self._stat_timer.setInterval(5000)
        self._stat_timer.timeout.connect(self._refresh_banner)
        self._stat_timer.start()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # ── 顶部系统状态条 ────────────────────────────────────────────
        banner = QFrame(self)
        banner.setObjectName("BannerCard")
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(14, 10, 14, 10)
        b_lay.setSpacing(16)

        self.lbl_ram = QLabel("内存：读取中…", banner)
        self.lbl_ram.setStyleSheet("font-weight: 700; font-size: 13.5px;")
        self.lbl_swap = QLabel("虚拟内存：--", banner)
        self.lbl_swap.setStyleSheet("color: #475569; font-weight: 600;")
        self.lbl_cpu = QLabel("CPU：--", banner)
        self.lbl_cpu.setStyleSheet("color: #475569; font-weight: 600;")

        b_lay.addWidget(self.lbl_ram)
        b_lay.addWidget(self.lbl_swap)
        b_lay.addWidget(self.lbl_cpu)
        b_lay.addStretch(1)

        admin_ok = is_admin()
        self.lbl_admin = QLabel("管理员权限" if admin_ok else "普通权限（部分系统项需提权）", banner)
        self.lbl_admin.setStyleSheet(
            "color: #047857; background: #ecfdf5; border: 1px solid #a7f3d0; "
            "border-radius: 5px; padding: 2px 8px; font-size: 11.5px; font-weight: 600;"
            if admin_ok
            else "color: #b45309; background: #fffbeb; border: 1px solid #fde68a; "
            "border-radius: 5px; padding: 2px 8px; font-size: 11.5px; font-weight: 600;"
        )
        b_lay.addWidget(self.lbl_admin)

        if not admin_ok and sys.platform == "win32":
            btn_uac = QPushButton("以管理员重启", banner)
            btn_uac.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_uac.clicked.connect(self._relaunch_as_admin)
            b_lay.addWidget(btn_uac)

        root.addWidget(banner)

        # ── 顶部快捷控制栏 ────────────────────────────────────────────
        bar = QHBoxLayout()
        bar.setSpacing(8)

        self.btn_boost = QPushButton("⚡ 一键游戏加速", self)
        self.btn_boost.setObjectName("PrimaryBtn")
        self.btn_boost.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_boost.setToolTip("对建议关闭的后台软件彻底退出，并对浏览器/聊天软件执行限核+效率模式+释放内存")
        self.btn_boost.clicked.connect(self._on_one_click_boost)

        self.btn_trim_all = QPushButton("🧹 一键释放后台内存", self)
        self.btn_trim_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_trim_all.setToolTip("不关闭任何软件，立即压出所有非游戏软件的空闲物理内存")
        self.btn_trim_all.clicked.connect(self._on_trim_all)

        self.btn_restore_all = QPushButton("↻ 恢复全部限流", self)
        self.btn_restore_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restore_all.clicked.connect(self._on_restore_all)

        self.combo_limit_preset = QComboBox(self)
        self.combo_limit_preset.addItem("限流档位：Eco 效率模式 + 限 2 小核", (2, False))
        self.combo_limit_preset.addItem("限流档位：极低 Idle + 限 1 小核（强力）", (1, True))
        self.combo_limit_preset.addItem("限流档位：Eco 效率模式 + 限 4 小核（温和）", (4, False))

        self.btn_refresh = QPushButton("🔄 刷新列表", self)
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.refresh_all)

        bar.addWidget(self.btn_boost)
        bar.addWidget(self.btn_trim_all)
        bar.addWidget(self.btn_restore_all)
        bar.addStretch(1)
        bar.addWidget(self.combo_limit_preset)
        bar.addWidget(self.btn_refresh)
        root.addLayout(bar)

        # ── 主标签页：进程管理 / 开机自启 ────────────────────────────
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_process_tab(), "运行中软件（关闭 / 性能限制）")
        self.tabs.addTab(self._build_startup_tab(), "开机自启管理（可逆开关）")
        root.addWidget(self.tabs, 1)

        # ── 底部执行反馈栏 ────────────────────────────────────────────
        self.lbl_status = QLabel("就绪：内置系统核心与英雄联盟保护白名单，不会误杀关键进程。", self)
        self.lbl_status.setStyleSheet("color: #334155; font-size: 12px; padding: 2px 4px;")
        root.addWidget(self.lbl_status)

    def _build_process_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        flt = QHBoxLayout()
        self.txt_search = QLineEdit(w)
        self.txt_search.setPlaceholderText("搜索软件名或进程名（如 QQBrowser / 微信 / AweSun）…")
        self.txt_search.textChanged.connect(self._render_process_table)

        self.chk_only_advice = QCheckBox("仅看建议清理/限流软件", w)
        self.chk_only_advice.stateChanged.connect(self._render_process_table)

        flt.addWidget(self.txt_search, 1)
        flt.addWidget(self.chk_only_advice)
        lay.addLayout(flt)

        self.tbl_proc = QTableWidget(0, 7, w)
        self.tbl_proc.setHorizontalHeaderLabels(
            ["软件名称", "进程数", "提交内存", "物理内存", "CPU", "状态与建议", "操作"]
        )
        self.tbl_proc.setAlternatingRowColors(True)
        self.tbl_proc.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_proc.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_proc.verticalHeader().setVisible(False)
        self.tbl_proc.verticalHeader().setDefaultSectionSize(38)

        hdr = self.tbl_proc.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.tbl_proc.setColumnWidth(0, 185)
        self.tbl_proc.setColumnWidth(6, 225)

        lay.addWidget(self.tbl_proc, 1)
        return w

    def _build_startup_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        top = QHBoxLayout()
        tip = QLabel(
            "采用 Windows 原生 StartupApproved 机制（与任务管理器同步），禁用后不删原项，随时可一键重新启用。",
            w,
        )
        tip.setStyleSheet("color: #475569; font-size: 12px;")
        btn_disable_rec = QPushButton("一键禁用全部「建议禁用」项", w)
        btn_disable_rec.setObjectName("WarnBtn")
        btn_disable_rec.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_disable_rec.clicked.connect(self._on_disable_recommended_startups)
        top.addWidget(tip, 1)
        top.addWidget(btn_disable_rec)
        lay.addLayout(top)

        self.tbl_startup = QTableWidget(0, 5, w)
        self.tbl_startup.setHorizontalHeaderLabels(
            ["启动项名称", "范围", "状态", "建议 / 命令行", "操作"]
        )
        self.tbl_startup.setAlternatingRowColors(True)
        self.tbl_startup.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_startup.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_startup.verticalHeader().setVisible(False)
        self.tbl_startup.verticalHeader().setDefaultSectionSize(38)

        hdr = self.tbl_startup.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_startup.setColumnWidth(0, 190)
        self.tbl_startup.setColumnWidth(4, 110)

        lay.addWidget(self.tbl_startup, 1)
        return w

    # ── 数据刷新与渲染 ────────────────────────────────────────────────
    def refresh_all(self) -> None:
        self._refresh_banner()
        self._groups = self.pm.scan_process_groups(min_commit_mb=20.0)
        self._group_by_key = {g.group_key: g for g in self._groups}
        self._render_process_table()
        self._startups = self.pm.list_startup_items()
        self._render_startup_table()

    def _refresh_banner(self) -> None:
        s = self.pm.system_summary()
        ram_pct = s["ram_pct"]
        color = "#dc2626" if ram_pct >= 88 else ("#d97706" if ram_pct >= 78 else "#047857")
        self.lbl_ram.setText(
            f"物理内存：{s['ram_used_gb']:.2f} / {s['ram_total_gb']:.2f} GB ({ram_pct:.1f}%)"
        )
        self.lbl_ram.setStyleSheet(f"font-weight: 700; font-size: 13.5px; color: {color};")
        self.lbl_swap.setText(f"虚拟内存占用：{s['swap_used_gb']:.2f} GB")
        self.lbl_cpu.setText(f"CPU：{s['cpu_pct']:.1f}% ({int(s['logical_cpus'])} 线程)")

    def _render_process_table(self) -> None:
        kw = self.txt_search.text().strip().lower()
        only_adv = self.chk_only_advice.isChecked()

        rows = []
        for g in self._groups:
            if only_adv and g.advice_level not in ("close", "limit") and not g.is_limited:
                continue
            if kw:
                hay = f"{g.display_name} {' '.join(g.exe_names)} {g.advice_note}".lower()
                if kw not in hay:
                    continue
            rows.append(g)

        self.tbl_proc.setRowCount(len(rows))
        for r, g in enumerate(rows):
            name_item = QTableWidgetItem(g.display_name)
            name_item.setToolTip(f"进程文件：{', '.join(g.exe_names)}\nPIDs: {g.pids[:12]}")
            if g.advice_level == "close":
                name_item.setForeground(QColor("#b91c1c"))
                f = QFont()
                f.setBold(True)
                name_item.setFont(f)
            elif g.advice_level == "limit":
                name_item.setForeground(QColor("#b45309"))
                f = QFont()
                f.setBold(True)
                name_item.setFont(f)
            self.tbl_proc.setItem(r, 0, name_item)

            cnt_item = QTableWidgetItem(str(g.proc_count))
            cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_proc.setItem(r, 1, cnt_item)

            commit_item = QTableWidgetItem(f"{g.commit_mb:.0f} MB")
            commit_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if g.commit_mb >= 500:
                commit_item.setForeground(QColor("#b91c1c"))
            self.tbl_proc.setItem(r, 2, commit_item)

            rss_item = QTableWidgetItem(f"{g.rss_mb:.0f} MB")
            rss_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tbl_proc.setItem(r, 3, rss_item)

            cpu_item = QTableWidgetItem(f"{g.cpu_pct:.1f}%")
            cpu_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tbl_proc.setItem(r, 4, cpu_item)

            if g.is_limited:
                note_txt = f"[已限流: {g.limit_desc}] {g.advice_note}"
            elif g.advice_level == "close":
                note_txt = f"[建议关闭] {g.advice_note}"
            elif g.advice_level == "limit":
                note_txt = f"[建议限流] {g.advice_note}"
            else:
                note_txt = g.advice_note or ", ".join(g.exe_names[:2])
            note_item = QTableWidgetItem(note_txt)
            note_item.setToolTip(note_txt)
            if g.is_limited:
                note_item.setForeground(QColor("#047857"))
            self.tbl_proc.setItem(r, 5, note_item)

            # 操作按钮区
            cell = QWidget(self.tbl_proc)
            h = QHBoxLayout(cell)
            h.setContentsMargins(4, 3, 4, 3)
            h.setSpacing(4)

            if g.is_limited:
                b_lim = QPushButton("恢复", cell)
                b_lim.setObjectName("SuccessBtn")
                b_lim.clicked.connect(lambda _=False, k=g.group_key: self._act_restore(k))
            else:
                b_lim = QPushButton("限流", cell)
                b_lim.setObjectName("WarnBtn")
                b_lim.setToolTip("降低 CPU 优先级 + 开启 Win11 效率模式 + 锁定小核 + 释放物理内存")
                b_lim.clicked.connect(lambda _=False, k=g.group_key: self._act_limit(k))
            b_lim.setCursor(Qt.CursorShape.PointingHandCursor)
            b_lim.setFixedHeight(27)

            b_trim = QPushButton("清内存", cell)
            b_trim.setCursor(Qt.CursorShape.PointingHandCursor)
            b_trim.setToolTip("不关闭也不降速，仅清理空闲物理内存")
            b_trim.setFixedHeight(27)
            b_trim.clicked.connect(lambda _=False, k=g.group_key: self._act_trim(k))

            b_kill = QPushButton("关闭", cell)
            b_kill.setObjectName("DangerBtn")
            b_kill.setCursor(Qt.CursorShape.PointingHandCursor)
            b_kill.setToolTip("彻底结束该软件的全部进程与后台托盘进程")
            b_kill.setFixedHeight(27)
            b_kill.clicked.connect(lambda _=False, k=g.group_key: self._act_kill(k))

            h.addWidget(b_lim)
            h.addWidget(b_trim)
            h.addWidget(b_kill)
            self.tbl_proc.setCellWidget(r, 6, cell)

    def _render_startup_table(self) -> None:
        self.tbl_startup.setRowCount(len(self._startups))
        for r, item in enumerate(self._startups):
            n_it = QTableWidgetItem(item.name)
            if item.recommend_disable and item.enabled:
                n_it.setForeground(QColor("#b45309"))
                f = QFont()
                f.setBold(True)
                n_it.setFont(f)
            self.tbl_startup.setItem(r, 0, n_it)

            h_it = QTableWidgetItem(item.hive)
            h_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_startup.setItem(r, 1, h_it)

            st_it = QTableWidgetItem("已启用" if item.enabled else "已禁用")
            st_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            st_it.setForeground(QColor("#047857" if item.enabled else "#64748b"))
            self.tbl_startup.setItem(r, 2, st_it)

            desc = f"[建议禁用] {item.note}" if item.recommend_disable else item.command
            d_it = QTableWidgetItem(desc)
            d_it.setToolTip(f"{item.note}\n命令：{item.command}" if item.note else item.command)
            self.tbl_startup.setItem(r, 3, d_it)

            cell = QWidget(self.tbl_startup)
            h = QHBoxLayout(cell)
            h.setContentsMargins(6, 3, 6, 3)
            btn = QPushButton("禁用自启" if item.enabled else "恢复启用", cell)
            btn.setObjectName("WarnBtn" if item.enabled else "SuccessBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(27)
            btn.clicked.connect(
                lambda _=False, it=item, target=(not item.enabled): self._act_toggle_startup(it, target)
            )
            h.addWidget(btn)
            self.tbl_startup.setCellWidget(r, 4, cell)

    # ── 交互操作 ──────────────────────────────────────────────────────
    def _current_limit_params(self) -> tuple[int, bool]:
        data = self.combo_limit_preset.currentData()
        if isinstance(data, tuple) and len(data) == 2:
            return int(data[0]), bool(data[1])
        return 2, False

    def _act_limit(self, key: str) -> None:
        g = self._group_by_key.get(key)
        if not g:
            return
        max_cores, strict_idle = self._current_limit_params()
        res = self.pm.limit_group(g, max_cores=max_cores, strict_idle=strict_idle, trim_memory=True)
        self.lbl_status.setText(res.message)
        self.refresh_all()

    def _act_restore(self, key: str) -> None:
        g = self._group_by_key.get(key)
        if not g:
            return
        res = self.pm.restore_group(g)
        self.lbl_status.setText(res.message)
        self.refresh_all()

    def _act_trim(self, key: str) -> None:
        g = self._group_by_key.get(key)
        if not g:
            return
        res = self.pm.trim_group_memory(g)
        self.lbl_status.setText(res.message)
        self.refresh_all()

    def _act_kill(self, key: str) -> None:
        g = self._group_by_key.get(key)
        if not g:
            return
        reply = QMessageBox.question(
            self,
            "确认彻底关闭",
            f"确定要彻底关闭「{g.display_name}」（共 {g.proc_count} 个进程，占 {g.commit_mb:.0f} MB 提交内存）吗？\n"
            f"请确保其中没有未保存的内容。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        res = self.pm.terminate_group(g)
        self.lbl_status.setText(res.message)
        self.refresh_all()

    def _on_one_click_boost(self) -> None:
        close_targets = [g for g in self._groups if g.advice_level == "close"]
        limit_targets = [g for g in self._groups if g.advice_level == "limit" and g.group_key != "lol_client"]
        if not close_targets and not limit_targets:
            self.lbl_status.setText("当前没有发现需要清理或限流的后台高耗软件。")
            return

        lines = []
        if close_targets:
            names = "、".join(f"{g.display_name}({g.commit_mb:.0f}MB)" for g in close_targets)
            lines.append(f"• 将彻底关闭：{names}")
        if limit_targets:
            names = "、".join(f"{g.display_name}({g.commit_mb:.0f}MB)" for g in limit_targets)
            lines.append(f"• 将限核 + Eco效率模式 + 释放内存：{names}")
        lines.append("\n（LOL 游戏本体与系统关键进程受白名单保护，不会被操作）")

        reply = QMessageBox.question(
            self,
            "确认一键游戏加速",
            "\n".join(lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        max_cores, strict_idle = self._current_limit_params()
        closed_n = 0
        limited_n = 0
        freed_rss = 0.0
        freed_commit = 0.0
        for g in close_targets:
            r = self.pm.terminate_group(g)
            closed_n += r.ok_count
            freed_rss += r.freed_rss_mb
            freed_commit += r.freed_commit_mb
        for g in limit_targets:
            r = self.pm.limit_group(g, max_cores=max_cores, strict_idle=strict_idle, trim_memory=True)
            limited_n += r.ok_count
            freed_rss += r.freed_rss_mb

        self.lbl_status.setText(
            f"⚡ 一键游戏加速完成：关闭 {closed_n} 个进程，限流 {limited_n} 个进程，"
            f"共释放约 {freed_rss:.0f} MB 物理内存 / {freed_commit:.0f} MB 提交内存。"
        )
        self.refresh_all()

    def _on_trim_all(self) -> None:
        total_rss = 0.0
        total_ok = 0
        for g in self._groups:
            if g.protected:
                continue
            r = self.pm.trim_group_memory(g)
            total_rss += r.freed_rss_mb
            total_ok += r.ok_count
        self.lbl_status.setText(f"🧹 已扫描并清理 {total_ok} 个后台进程空闲工作集，共释放物理内存约 {total_rss:.0f} MB。")
        self.refresh_all()

    def _on_restore_all(self) -> None:
        restored = 0
        for g in self._groups:
            if g.is_limited:
                r = self.pm.restore_group(g)
                restored += r.ok_count
        self.lbl_status.setText(
            f"↻ 已恢复 {restored} 个进程的正常 CPU 优先级与全核调度。"
            if restored
            else "当前没有处于限流状态的软件。"
        )
        self.refresh_all()

    def _act_toggle_startup(self, item: StartupItem, enable: bool) -> None:
        ok, msg = self.pm.set_startup_enabled(item, enable)
        self.lbl_status.setText(msg)
        if not ok:
            QMessageBox.warning(self, "修改自启项失败", msg)
        self.refresh_all()

    def _on_disable_recommended_startups(self) -> None:
        targets = [it for it in self._startups if it.recommend_disable and it.enabled]
        if not targets:
            self.lbl_status.setText("所有建议禁用的开机自启项均已处于禁用状态。")
            return
        names = "\n".join(f"• {it.name} ({it.hive}) — {it.note}" for it in targets)
        reply = QMessageBox.question(
            self,
            "确认禁用建议项",
            f"将禁用以下 {len(targets)} 个开机自启项（100% 可逆，随时可一键恢复）：\n\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        ok_n = 0
        errs = []
        for it in targets:
            ok, msg = self.pm.set_startup_enabled(it, False)
            if ok:
                ok_n += 1
            else:
                errs.append(msg)
        summary = f"已禁用 {ok_n}/{len(targets)} 个建议自启项（下次开机生效）。"
        if errs:
            summary += " 部分需管理员权限：" + "；".join(errs[:2])
        self.lbl_status.setText(summary)
        self.refresh_all()

    def _relaunch_as_admin(self) -> None:
        if sys.platform != "win32":
            return
        script = str(Path(__file__).resolve().parents[2] / "性能与进程管家.pyw")
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            pw = Path(exe).with_name("pythonw.exe")
            if pw.exists():
                exe = str(pw)
        ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, f'"{script}"', None, 1)
        self.close()


def run_standalone_manager() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    dlg = PerfManagerDialog()
    dlg.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_standalone_manager())
