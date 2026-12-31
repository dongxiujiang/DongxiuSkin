"""dongxiuskin 原生 Windows 高性能界面（默认清爽亮白配色 + 新手 3 步引导）。"""
from __future__ import annotations

import collections
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QProcess, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..core.app import DongxiuSkinApp
from ..core.diagnostics import collect_diagnostics, format_clean_target_label, format_diagnostics_text
from ..core.i18n import dongxiuskin_zh_champion_label
from ..core.ifeo import _debugger_value, dongxiuskin_ifeo_install, dongxiuskin_ifeo_remove, dongxiuskin_ifeo_status
from ..core.mayhem_data import DongxiuSkinMayhemDataStore
from ..core.mayhem_ocr import has_ocr_runtime, install_ocr_dependencies
from ..core.pengu import DongxiuSkinPengu
from ..core.perf_monitor import PerfMonitor
from ..core.skinfetch import DongxiuSkinBulkSync, dongxiuskin_ensure_skin_pack
from .mayhem_overlay import MayhemOverlayController
from .mayhem_page import MayhemExplorerPage
from .theme import apply_windows_titlebar_theme, build_qss, get_theme
from .widgets import SkinTableModel, StatusDot, ToastOverlay, ToggleSwitch

ROOT = Path(__file__).resolve().parents[2]


class WorkerThread(QThread):
    finished_ok = Signal(object)
    finished_err = Signal(str)

    def __init__(self, fn: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.finished_ok.emit(self._fn())
        except Exception as exc:  # noqa: BLE001
            self.finished_err.emit(str(exc))


class DongxiuSkinNativeWindow(QMainWindow):
    _sig_server_line = Signal(str)
    _sig_server_exit = Signal(int)
    _sig_sync_progress = Signal(int, str)
    _sig_sync_done = Signal(bool, str)
    _sig_lcu_probed = Signal(bool, int)
    _sig_mayhem_updated = Signal(bool, bool, str, bool)  # ok, updated, message, is_manual
    _sig_mayhem_progress = Signal(str)
    _sig_mayhem_auth_checked = Signal(object)

    def __init__(self, app: DongxiuSkinApp) -> None:
        super().__init__()
        self.app = app
        self.theme_name = "dark" if app.config.theme == "dark" else "light"
        self._workers: list[WorkerThread] = []
        self._log_entries: collections.deque[tuple[str, str, str]] = collections.deque(maxlen=1000)
        self._log_filter = "all"
        self._log_paused = False
        self._log_filter_btns: dict[str, QPushButton] = {}
        self._log_search_timer = QTimer(self)
        self._log_search_timer.setSingleShot(True)
        self._log_search_timer.setInterval(80)
        self._log_search_timer.timeout.connect(self._rerender_logs)
        self._clean_targets: list[tuple[Path, float]] = []
        self._diag_rows: list[tuple[str, str, str]] = []

        self._server_proc: subprocess.Popen | None = None
        self._bulk_sync: DongxiuSkinBulkSync | None = None
        self._lcu_probing = False
        self._sig_server_line.connect(self._on_server_line)
        self._sig_server_exit.connect(self._on_server_finished)
        self._sig_sync_progress.connect(self._on_skin_sync_progress)
        self._sig_sync_done.connect(self._on_skin_sync_done)
        self._sig_lcu_probed.connect(self._on_lcu_probed)
        self._sig_mayhem_updated.connect(self._on_mayhem_updated)
        self._sig_mayhem_progress.connect(self._on_mayhem_progress)
        self._sig_mayhem_auth_checked.connect(self._on_mayhem_auth_checked)

        self.mayhem_store = DongxiuSkinMayhemDataStore(
            data_dir=app.config.resolve("data/mayhem"),
            data_repo=app.config.mayhem_data_repo,
            logger=app.logger,
        )
        self.mayhem_ctrl = MayhemOverlayController(
            self.mayhem_store,
            lcu_provider=lambda: self.app.lcu,
            hotkeys=app.config.mayhem_hotkeys,
            parent=self,
            bridge_provider=lambda: self.app.bridge,
        )
        self.mayhem_ctrl.sig_champion_detected.connect(self._on_mayhem_champion_detected)

        self.setWindowTitle("dongxiuskin · 英雄联盟换肤助手")
        self.resize(1140, 740)
        self.setMinimumSize(1080, 680)

        self._server_lcu_port: int = 0
        self._last_running_ui_state: bool | None = None
        self._last_lcu_probe_ts: float = 0.0
        self.perf_monitor = PerfMonitor()
        self._build_ui()
        self.toast = ToastOverlay(self)
        self._setup_shortcuts()
        self._apply_theme(self.theme_name)

        champs = self.skin_model.load_skins(self.app.library.skins)
        self.cmb_champ.clear()
        self.cmb_champ.addItem(f"全部英雄 ({len(champs)})", "")
        for c in champs:
            self.cmb_champ.addItem(dongxiuskin_zh_champion_label(c), c)
        self._populate_patch_combo()
        self.btn_nav_skins.setText(f"  皮肤列表 ({len(self.app.library.skins):,})")
        self.skin_model.set_default_skin_id(int(self.app.config.extra.get("default_skin_id", 0)))

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(50)
        self._search_timer.timeout.connect(self._apply_skin_filter)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2500)
        self._poll_timer.timeout.connect(self._refresh_dashboard)
        self._poll_timer.start()

        self._append_log("ok", f"dongxiuskin 已就绪 · 已加载 {len(self.app.library.skins):,} 款皮肤")
        if getattr(self.app.state, "unavailable_skin_count", 0) > 0:
            self._append_log(
                "warn",
                f"可用性检查：可用 {self.app.state.available_skin_count:,} 款 · 已屏蔽不可用 {self.app.state.unavailable_skin_count:,} 款（仅可用皮肤显示在游戏客户端）",
            )
        if getattr(self.app.state, "large_skin_warning", ""):
            self._append_log("warn", self.app.state.large_skin_warning)
        self._refresh_dashboard()
        self._run_diagnostics()
        self._clean_scanned = False
        self._refresh_mayhem_status()
        if self.app.config.mayhem_enabled:
            self.mayhem_ctrl.start()
        # 默认打开软件自动检查并更新一次海克斯数据（后台异步不卡界面）
        self.mayhem_page.btn_update.setEnabled(False)
        self.mayhem_page.btn_update.setText("启动更新检查中...")
        self.mayhem_store.check_and_update_async(
            on_done=lambda res: self._sig_mayhem_updated.emit(res.ok, res.updated, res.message, False),
            force=False,
        )
        # 启动后后台异步验活 B站 / 抖音 登录态，若已过期或 24h 内即将过期主动提醒
        QTimer.singleShot(1200, self._check_mayhem_auth_async)

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("RootCanvas")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Left Sidebar
        sidebar = QFrame(root)
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(220)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(14, 18, 14, 14)
        sb_lay.setSpacing(8)

        brand = QFrame(sidebar)
        b_lay = QVBoxLayout(brand)
        b_lay.setContentsMargins(6, 2, 6, 10)
        b_lay.setSpacing(2)
        lbl_b = QLabel("dongxiuskin", brand)
        lbl_b.setObjectName("BrandTitle")
        self.lbl_brand_sub = QLabel(f"v{self.app.state.version} · 游戏版本 {self.app.config.game_patch}", brand)
        self.lbl_brand_sub.setObjectName("BrandSub")
        b_lay.addWidget(lbl_b)
        b_lay.addWidget(self.lbl_brand_sub)
        sb_lay.addWidget(brand)

        self.btn_nav_dash = self._make_nav_btn("  开始使用", 0)
        self.btn_nav_skins = self._make_nav_btn("  皮肤列表", 1)
        self.btn_nav_mayhem = self._make_nav_btn("  海克斯大乱斗", 2)
        self.btn_nav_logs = self._make_nav_btn("  运行记录", 3)
        self.btn_nav_maint = self._make_nav_btn("  工具与设置", 4)
        self._nav_btns = [
            self.btn_nav_dash,
            self.btn_nav_skins,
            self.btn_nav_mayhem,
            self.btn_nav_logs,
            self.btn_nav_maint,
        ]
        for b in self._nav_btns:
            sb_lay.addWidget(b)
        sb_lay.addStretch(1)

        mini = QFrame(sidebar)
        mini.setObjectName("SubCard")
        m_lay = QHBoxLayout(mini)
        m_lay.setContentsMargins(10, 8, 10, 8)
        m_lay.setSpacing(8)
        self.mini_dot = StatusDot("muted", 8, mini)
        self.lbl_mini_status = QLabel("换肤未开启", mini)
        m_lay.addWidget(self.mini_dot)
        m_lay.addWidget(self.lbl_mini_status, 1)
        sb_lay.addWidget(mini)

        perf_card = QFrame(sidebar)
        perf_card.setObjectName("SubCard")
        pf_lay = QHBoxLayout(perf_card)
        pf_lay.setContentsMargins(10, 6, 10, 6)
        pf_lay.setSpacing(8)
        self.perf_dot = StatusDot("ok", 8, perf_card)
        pf_txt = QVBoxLayout()
        pf_txt.setContentsMargins(0, 0, 0, 0)
        pf_txt.setSpacing(1)
        self.lbl_perf_app = QLabel("本软件 --% · --MB", perf_card)
        self.lbl_perf_app.setStyleSheet("font-size: 11px; font-weight: 600;")
        self.lbl_perf_sys = QLabel("系统采样中…", perf_card)
        self.lbl_perf_sys.setStyleSheet("font-size: 10.5px; color: #64748b;")
        pf_txt.addWidget(self.lbl_perf_app)
        pf_txt.addWidget(self.lbl_perf_sys)
        pf_lay.addWidget(self.perf_dot)
        pf_lay.addLayout(pf_txt, 1)
        self.btn_perf_mgr = QPushButton("管家", perf_card)
        self.btn_perf_mgr.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_perf_mgr.setFixedSize(40, 24)
        self.btn_perf_mgr.setStyleSheet("font-size: 11px; padding: 0px 4px; border-radius: 5px;")
        self.btn_perf_mgr.setToolTip("打开性能与进程管家（彻底关闭后台软件 / 限核限流 / 开机自启管理）")
        self.btn_perf_mgr.clicked.connect(self._open_perf_manager)
        pf_lay.addWidget(self.btn_perf_mgr)
        self.perf_card = perf_card
        sb_lay.addWidget(perf_card)

        self.btn_theme = QPushButton("外观：清爽亮白", sidebar)
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.clicked.connect(self._toggle_theme)
        sb_lay.addWidget(self.btn_theme)

        self.btn_restart = QPushButton("↻  重启软件", sidebar)
        self.btn_restart.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restart.setToolTip("安全关闭后台换肤服务并重新启动 DongxiuSkin（不影响英雄联盟客户端）")
        self.btn_restart.clicked.connect(self._restart_app)
        sb_lay.addWidget(self.btn_restart)
        outer.addWidget(sidebar)

        # Right Main Stage
        stage = QWidget(root)
        st_lay = QVBoxLayout(stage)
        st_lay.setContentsMargins(0, 0, 0, 0)
        st_lay.setSpacing(0)

        topbar = QFrame(stage)
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(54)
        tb_lay = QHBoxLayout(topbar)
        tb_lay.setContentsMargins(20, 0, 20, 0)
        self.lbl_top_title = QLabel("开始使用 · 3 步轻松换肤", topbar)
        self.lbl_top_title.setObjectName("TopTitle")
        btn_help = QPushButton("? 新手使用教程", topbar)
        btn_help.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_help.clicked.connect(self._show_help_dialog)
        tb_lay.addWidget(self.lbl_top_title)
        tb_lay.addStretch(1)
        tb_lay.addWidget(btn_help)
        st_lay.addWidget(topbar)

        self.stack = QStackedWidget(stage)
        self.stack.addWidget(self._build_dashboard_page())
        self.stack.addWidget(self._build_skins_page())
        self.mayhem_page = MayhemExplorerPage(
            store=self.mayhem_store,
            initial_enabled=bool(self.app.config.mayhem_enabled),
            on_toggle_overlay=self._on_toggle_mayhem,
            on_check_update=self._on_mayhem_check_update,
            on_install_ocr=self._on_mayhem_install_ocr,
            on_preview_overlay=self._on_mayhem_preview,
            get_current_champion_id=self._get_selected_champion_id,
            on_apply_playstyle=self._on_mayhem_apply_playstyle,
            parent=self.stack,
        )
        self.stack.addWidget(self.mayhem_page)
        self.stack.addWidget(self._build_logs_page())
        self.stack.addWidget(self._build_maintenance_page())
        st_lay.addWidget(self.stack, 1)
        outer.addWidget(stage, 1)
        self._switch_page(0)

    def _make_nav_btn(self, text: str, idx: int) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("nav", "true")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda: self._switch_page(idx))
        return btn

    def _switch_page(self, idx: int) -> None:
        titles = (
            "开始使用 · 3 步轻松换肤",
            "皮肤列表 · 秒搜 11,051 款皮肤",
            "海克斯大乱斗 · 英雄符文搜索与动态出装推荐",
            "运行记录 · 查看实时换肤日志",
            "工具与设置 · 检测 / 清理缓存 / 游戏路径",
        )
        self.stack.setCurrentIndex(idx)
        self.lbl_top_title.setText(titles[idx])
        if idx == 4 and not getattr(self, "_clean_scanned", False):
            self._clean_scanned = True
            self._scan_clean_targets()
        for i, b in enumerate(self._nav_btns):
            b.setProperty("active", "true" if i == idx else "false")
            b.style().unpolish(b)
            b.style().polish(b)

    def _show_help_dialog(self) -> None:
        QMessageBox.information(
            self,
            "dongxiuskin 新手 3 步教程",
            "第一次使用只需跟着做 3 步：\n\n"
            "【第 1 步】点击「① 首次开启换肤插件」\n"
            "  只需点一次。如果英雄联盟已经开着，再点一下「重启英雄联盟客户端」。\n\n"
            "【第 2 步】点击蓝色大按钮「▶ 开始换肤」\n"
            "  玩游戏时保持本软件开着（可以最小化，不要关掉）。\n\n"
            "【第 3 步】进游戏选人界面挑皮肤\n"
            "  选好英雄和想要的皮肤后，点「锁定」，手离开鼠标等 2 秒，进对局即可生效！\n\n"
            "【不想用时怎么办？】\n"
            "  点「■ 停止换肤」→ 再点「恢复纯净原版游戏」，重启客户端即完全还原，不会修改游戏原文件。",
        )

    # ---- Page 1: Beginner-Friendly Home ----
    def _build_dashboard_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 18, 20, 20)
        lay.setSpacing(14)

        # Hero Card
        hero = QFrame(page)
        hero.setObjectName("HeroCard")
        h_lay = QVBoxLayout(hero)
        h_lay.setContentsMargins(20, 18, 20, 18)
        h_lay.setSpacing(14)

        top_row = QHBoxLayout()
        info_col = QVBoxLayout()
        info_col.setSpacing(5)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.hero_dot = StatusDot("warn", 10, hero)
        self.lbl_hero_title = QLabel("换肤功能未开启", hero)
        self.lbl_hero_title.setStyleSheet("font-size: 17px; font-weight: 700;")
        title_row.addWidget(self.hero_dot)
        title_row.addWidget(self.lbl_hero_title)
        title_row.addStretch(1)
        self.lbl_hero_desc = QLabel(
            "使用口诀：先点右侧「开始换肤」→ 再打开游戏 → 选人界面挑好皮肤并锁定，停 2 秒进对局即可生效。",
            hero,
        )
        self.lbl_hero_desc.setObjectName("MutedLabel")
        self.lbl_hero_desc.setWordWrap(True)
        info_col.addLayout(title_row)
        info_col.addWidget(self.lbl_hero_desc)

        self.btn_server = QPushButton("▶  开始换肤（保持开启）", hero)
        self.btn_server.setObjectName("PrimaryBtn")
        self.btn_server.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_server.clicked.connect(self._toggle_server)

        top_row.addLayout(info_col, 1)
        top_row.addSpacing(12)
        top_row.addWidget(self.btn_server)
        h_lay.addLayout(top_row)

        # 3-Step Visual Guide
        pipe = QHBoxLayout()
        pipe.setSpacing(10)
        self.step1_card, self.lbl_step1 = self._make_step_card("第 1 步 · 准备游戏插件", "首次使用点下方「开启换肤插件」")
        self.step2_card, self.lbl_step2 = self._make_step_card("第 2 步 · 点击「开始换肤」", "玩游戏时保持本窗口开启")
        self.step3_card, self.lbl_step3 = self._make_step_card("第 3 步 · 进游戏锁皮肤", "锁定英雄后停 2 秒自动生效")
        pipe.addWidget(self.step1_card, 1)
        pipe.addWidget(self.step2_card, 1)
        pipe.addWidget(self.step3_card, 1)
        h_lay.addLayout(pipe)
        lay.addWidget(hero)

        # 4 Status Cards
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self.kpi_lcu_dot, self.lbl_kpi_lcu, self.lbl_kpi_lcu_sub = self._add_kpi(kpi_row, "英雄联盟客户端", "未检测到游戏", "从 WeGame 打开游戏自动识别")
        self.kpi_br_dot, self.lbl_kpi_br, self.lbl_kpi_br_sub = self._add_kpi(kpi_row, "换肤插件状态", "待检测", "首次使用需点一次开启")
        self.kpi_def_dot, self.lbl_kpi_def, self.lbl_kpi_def_sub = self._add_kpi(kpi_row, "默认皮肤", "-", "可在「皮肤列表」自由更换")
        self.kpi_ov_dot, self.lbl_kpi_ov, self.lbl_kpi_ov_sub = self._add_kpi(kpi_row, "当前换肤状态", "待机中", "不修改游戏原文件，安全可还原")
        lay.addLayout(kpi_row)

        # Lower 2-Column Section
        lower = QHBoxLayout()
        lower.setSpacing(14)

        ctrl_card = QFrame(page)
        ctrl_card.setObjectName("Card")
        c_lay = QVBoxLayout(ctrl_card)
        c_lay.setContentsMargins(16, 14, 16, 16)
        c_lay.setSpacing(12)
        ch = QHBoxLayout()
        t1 = QLabel("游戏客户端操作（首次使用看这里）", ctrl_card)
        t1.setObjectName("SectionTitle")
        self.lbl_ifeo_state = QLabel("插件未开启", ctrl_card)
        self.lbl_ifeo_state.setObjectName("MutedLabel")
        ch.addWidget(t1)
        ch.addStretch(1)
        ch.addWidget(self.lbl_ifeo_state)
        c_lay.addLayout(ch)

        grid = QGridLayout()
        grid.setSpacing(10)
        grid.addWidget(self._make_tile("① 首次开启换肤插件", "第一次使用点一次，让游戏里能选全部皮肤", self._on_activate_ifeo), 0, 0)
        grid.addWidget(self._make_tile("重启英雄联盟客户端", "开启插件或恢复原版后点这里立即生效", self._on_restart_client), 0, 1)
        grid.addWidget(self._make_tile("恢复纯净原版游戏", "不想换肤时点这里，彻底还原不留痕迹", self._on_restore_ifeo), 1, 0)
        grid.addWidget(self._make_tile("打开英雄联盟客户端", "还没开游戏？点这里直接启动客户端", self._on_start_client), 1, 1)
        c_lay.addLayout(grid)
        lower.addWidget(ctrl_card, 13)

        sw_card = QFrame(page)
        sw_card.setObjectName("Card")
        s_lay = QVBoxLayout(sw_card)
        s_lay.setContentsMargins(16, 14, 16, 16)
        s_lay.setSpacing(10)
        t2 = QLabel("实用辅助开关（修改后重启游戏生效）", sw_card)
        t2.setObjectName("SectionTitle")
        s_lay.addWidget(t2)

        sw = self.app.sona_switch.dongxiuskin_read()
        self.sw_auto_accept = self._add_switch_row(
            s_lay, "自动接受对局", "匹配到对局时自动帮您点「接受」，不怕错过",
            bool(sw.get("autoAcceptMatch", True)),
            lambda v: self._on_switch("autoAcceptMatch", v, "自动接受对局"),
        )
        self.sw_bench_cd = self._add_switch_row(
            s_lay, "大乱斗无冷却换英雄", "大乱斗选人时可随时换共享池英雄，无需等待",
            bool(sw.get("benchNoCooldown", True)),
            lambda v: self._on_switch("benchNoCooldown", v, "大乱斗无冷却换英雄"),
        )
        self.sw_elevate = self._add_switch_row(
            s_lay, "自动使用管理员权限", "保证进游戏时皮肤正常加载（建议保持开启）",
            bool(self.app.config.injector_elevate),
            lambda v: self._on_switch("injectorElevate", v, "自动使用管理员权限"),
        )
        s_lay.addStretch(1)
        lower.addWidget(sw_card, 10)

        lay.addLayout(lower)
        lay.addStretch(1)
        scroll.setWidget(page)
        return scroll

    def _make_step_card(self, title: str, desc: str) -> tuple[QFrame, QLabel]:
        f = QFrame()
        f.setObjectName("SubCard")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(3)
        lt = QLabel(title, f)
        lt.setStyleSheet("font-size: 13px; font-weight: 700;")
        ld = QLabel(desc, f)
        ld.setObjectName("MutedLabel")
        ld.setWordWrap(True)
        lay.addWidget(lt)
        lay.addWidget(ld)
        return f, ld

    def _add_kpi(self, parent_lay: QHBoxLayout, label: str, val: str, foot: str) -> tuple[StatusDot, QLabel, QLabel]:
        card = QFrame()
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(4)
        top = QHBoxLayout()
        ll = QLabel(label, card)
        ll.setObjectName("MutedLabel")
        dot = StatusDot("muted", 8, card)
        top.addWidget(ll)
        top.addStretch(1)
        top.addWidget(dot)
        lv = QLabel(val, card)
        lv.setStyleSheet("font-size: 15px; font-weight: 700;")
        lf = QLabel(foot, card)
        lf.setObjectName("MutedLabel")
        lay.addLayout(top)
        lay.addWidget(lv)
        lay.addWidget(lf)
        parent_lay.addWidget(card, 1)
        return dot, lv, lf

    def _make_tile(self, title: str, desc: str, slot: Callable[[], None]) -> QPushButton:
        btn = QPushButton(f"{title}\n{desc}")
        btn.setObjectName("TileBtn")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setMinimumHeight(62)
        btn.clicked.connect(slot)
        return btn

    def _add_switch_row(
        self, parent_lay: QVBoxLayout, title: str, desc: str, checked: bool, on_change: Callable[[bool], None]
    ) -> ToggleSwitch:
        box = QFrame()
        box.setObjectName("SubCard")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(12, 9, 12, 9)
        txt = QVBoxLayout()
        txt.setSpacing(2)
        lt = QLabel(title, box)
        lt.setStyleSheet("font-size: 13px; font-weight: 600;")
        ld = QLabel(desc, box)
        ld.setObjectName("MutedLabel")
        ld.setWordWrap(True)
        txt.addWidget(lt)
        txt.addWidget(ld)
        sw = ToggleSwitch(checked, box)
        sw.toggled.connect(on_change)
        lay.addLayout(txt, 1)
        lay.addWidget(sw)
        parent_lay.addWidget(box)
        return sw

    # ---- Page 2: Skins List ----
    def _build_skins_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 18)
        lay.setSpacing(12)

        banner = QFrame(page)
        banner.setObjectName("DefaultBanner")
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(14, 10, 14, 10)
        self.lbl_default_banner = QLabel("★ 当前默认皮肤：-（双击下方任意皮肤可快速设为默认）", banner)
        self.lbl_default_banner.setStyleSheet("font-size: 12.5px; font-weight: 600;")
        self.lbl_skin_perf = QLabel("就绪", banner)
        self.lbl_skin_perf.setObjectName("MonoPill")
        b_lay.addWidget(self.lbl_default_banner, 1)
        b_lay.addWidget(self.lbl_skin_perf)
        lay.addWidget(banner)

        tb_filter = QHBoxLayout()
        tb_filter.setSpacing(8)
        self.edt_search = QLineEdit(page)
        self.edt_search.setMinimumWidth(220)
        self.edt_search.setClearButtonEnabled(True)
        self.edt_search.setPlaceholderText("输入中文/英文皮肤名、英雄名或编号（支持空格多词秒搜，Ctrl+F 聚焦）...")
        self.edt_search.textChanged.connect(lambda _: self._search_timer.start())
        self.edt_search.returnPressed.connect(lambda: self.tbl_skins.setFocus())

        self.cmb_champ = QComboBox(page)
        self.cmb_champ.setMinimumWidth(148)
        self.cmb_champ.currentIndexChanged.connect(self._apply_skin_filter)

        self.cmb_patch = QComboBox(page)
        self.cmb_patch.setMinimumWidth(96)
        self.cmb_patch.addItem("全部版本", "")
        for p in ("16.23", "16.22", "16.21", "16.20", "16.17"):
            self.cmb_patch.addItem(f"版本 {p}", p)
        self.cmb_patch.currentIndexChanged.connect(self._apply_skin_filter)

        self.cmb_sort = QComboBox(page)
        self.cmb_sort.setMinimumWidth(104)
        self.cmb_sort.addItem("默认排序", "default")
        self.cmb_sort.addItem("编号升序", "id-asc")
        self.cmb_sort.addItem("文件从大到小", "size-desc")
        self.cmb_sort.addItem("名称 A-Z", "name-asc")
        self.cmb_sort.currentIndexChanged.connect(self._apply_skin_filter)

        self.cmb_dl_state = QComboBox(page)
        self.cmb_dl_state.setMinimumWidth(92)
        self.cmb_dl_state.addItem("全部状态", "")
        self.cmb_dl_state.addItem("已下载", "downloaded")
        self.cmb_dl_state.addItem("未下载", "undownloaded")
        self.cmb_dl_state.currentIndexChanged.connect(self._apply_skin_filter)

        btn_def = QPushButton("设为默认皮肤", page)
        btn_def.setObjectName("GoldBtn")
        btn_def.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_def.clicked.connect(self._on_set_selected_default)

        btn_try = QPushButton("立即试用", page)
        btn_try.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_try.clicked.connect(self._on_try_selected_skin)

        self.btn_dl_skin = QPushButton("下载选中皮肤", page)
        self.btn_dl_skin.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dl_skin.setToolTip("手动下载当前选中的未下载皮肤（下载后游戏内即可解锁使用）")
        self.btn_dl_skin.clicked.connect(self._on_download_selected_skin)

        self.btn_sync_skins = QPushButton("同步更新皮肤", page)
        self.btn_sync_skins.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sync_skins.setToolTip("从云端同步最新小包皮肤，本地相同的自动跳过")
        self.btn_sync_skins.clicked.connect(self._on_sync_skins)

        tb_filter.addWidget(self.edt_search, 1)
        tb_filter.addWidget(self.cmb_champ)
        tb_filter.addWidget(self.cmb_patch)
        tb_filter.addWidget(self.cmb_dl_state)
        tb_filter.addWidget(self.cmb_sort)
        lay.addLayout(tb_filter)

        self.btn_reset_filter = QPushButton("重置筛选", page)
        self.btn_reset_filter.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_filter.setToolTip("一键清空搜索关键词与全部下拉筛选条件")
        self.btn_reset_filter.clicked.connect(self._reset_skin_filters)

        tb_actions = QHBoxLayout()
        tb_actions.setSpacing(8)
        tb_actions.addWidget(btn_def)
        tb_actions.addWidget(btn_try)
        tb_actions.addWidget(self.btn_dl_skin)
        tb_actions.addWidget(self.btn_reset_filter)
        tb_actions.addStretch(1)
        tb_actions.addWidget(self.btn_sync_skins)
        lay.addLayout(tb_actions)

        self.skin_model = SkinTableModel(self)
        self.tbl_skins = QTableView(page)
        self.tbl_skins.setModel(self.skin_model)
        self.tbl_skins.setAlternatingRowColors(True)
        self.tbl_skins.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_skins.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_skins.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_skins.verticalHeader().setVisible(False)
        self.tbl_skins.verticalHeader().setDefaultSectionSize(38)
        self.tbl_skins.setShowGrid(False)
        self.tbl_skins.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_skins.customContextMenuRequested.connect(self._on_skin_context_menu)
        self.tbl_skins.doubleClicked.connect(lambda _: self._on_set_selected_default())

        hdr = self.tbl_skins.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_skins.setColumnWidth(0, 96)
        self.tbl_skins.setColumnWidth(3, 80)
        self.tbl_skins.setColumnWidth(4, 86)
        self.tbl_skins.setColumnWidth(5, 86)

        lay.addWidget(self.tbl_skins, 1)
        return page

    # ---- Page 3: Logs ----
    def _build_logs_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 16, 20, 18)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._log_filter_btns.clear()
        for key, label in (("all", "全部记录"), ("lock", "换肤生效"), ("bridge", "插件通信"), ("err", "异常提示")):
            b = QPushButton(label, page)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("nav", "true")
            b.setProperty("active", "true" if key == self._log_filter else "false")
            b.clicked.connect(lambda _c=False, k=key: self._set_log_filter(k))
            self._log_filter_btns[key] = b
            bar.addWidget(b)

        self.edt_log_kw = QLineEdit(page)
        self.edt_log_kw.setClearButtonEnabled(True)
        self.edt_log_kw.setPlaceholderText("搜索记录内容（Ctrl+F 聚焦）...")
        self.edt_log_kw.textChanged.connect(lambda _: self._log_search_timer.start())

        self.btn_log_pause = QPushButton("暂停滚动", page)
        self.btn_log_pause.clicked.connect(self._toggle_log_pause)
        btn_copy = QPushButton("复制全部", page)
        btn_copy.clicked.connect(self._copy_logs)
        btn_clear = QPushButton("清空", page)
        btn_clear.setObjectName("DangerBtn")
        btn_clear.clicked.connect(self._clear_logs)

        bar.addWidget(self.edt_log_kw, 1)
        bar.addWidget(self.btn_log_pause)
        bar.addWidget(btn_copy)
        bar.addWidget(btn_clear)
        lay.addLayout(bar)

        self.txt_logs = QPlainTextEdit(page)
        self.txt_logs.setObjectName("LogTerminal")
        self.txt_logs.setReadOnly(True)
        self.txt_logs.setMaximumBlockCount(1000)
        lay.addWidget(self.txt_logs, 1)
        return page

    # ---- Page 4: Maintenance & Settings ----
    def _build_maintenance_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        lay.setContentsMargins(20, 16, 20, 20)
        lay.setSpacing(14)

        diag_card = QFrame(page)
        diag_card.setObjectName("Card")
        d_lay = QVBoxLayout(diag_card)
        d_lay.setContentsMargins(16, 14, 16, 16)
        d_lay.setSpacing(10)
        dh = QHBoxLayout()
        dt = QLabel("一键体检（换肤没生效时点这里排查）", diag_card)
        dt.setObjectName("SectionTitle")
        btn_diag = QPushButton("重新检测", diag_card)
        btn_diag.clicked.connect(self._run_diagnostics)
        btn_diag_copy = QPushButton("复制结果", diag_card)
        btn_diag_copy.clicked.connect(self._copy_diagnostics)
        dh.addWidget(dt)
        dh.addStretch(1)
        dh.addWidget(btn_diag)
        dh.addWidget(btn_diag_copy)
        d_lay.addLayout(dh)
        self.diag_box_lay = QVBoxLayout()
        self.diag_box_lay.setSpacing(7)
        d_lay.addLayout(self.diag_box_lay)
        lay.addWidget(diag_card)

        clean_card = QFrame(page)
        clean_card.setObjectName("Card")
        cl_lay = QVBoxLayout(clean_card)
        cl_lay.setContentsMargins(16, 14, 16, 16)
        cl_lay.setSpacing(10)
        ch = QHBoxLayout()
        ct = QLabel("清理临时缓存（释放硬盘空间）", clean_card)
        ct.setObjectName("SectionTitle")
        badge = QLabel("核心文件受保护", clean_card)
        badge.setObjectName("OkBadge")
        ch.addWidget(ct)
        ch.addStretch(1)
        ch.addWidget(badge)
        cl_lay.addLayout(ch)
        self.clean_box_lay = QVBoxLayout()
        self.clean_box_lay.setSpacing(7)
        cl_lay.addLayout(self.clean_box_lay)
        cf = QHBoxLayout()
        self.lbl_clean_sum = QLabel("打开本页后自动扫描...", clean_card)
        self.lbl_clean_sum.setObjectName("MutedLabel")
        btn_scan = QPushButton("重新扫描", clean_card)
        btn_scan.clicked.connect(self._scan_clean_targets)
        btn_clean = QPushButton("一键清理缓存", clean_card)
        btn_clean.setObjectName("DangerBtn")
        btn_clean.clicked.connect(self._apply_clean_targets)
        cf.addWidget(self.lbl_clean_sum, 1)
        cf.addWidget(btn_scan)
        cf.addWidget(btn_clean)
        cl_lay.addLayout(cf)
        lay.addWidget(clean_card)

        cfg_card = QFrame(page)
        cfg_card.setObjectName("Card")
        f_lay = QVBoxLayout(cfg_card)
        f_lay.setContentsMargins(16, 14, 16, 16)
        f_lay.setSpacing(12)
        fh = QHBoxLayout()
        ft = QLabel("游戏与路径设置", cfg_card)
        ft.setObjectName("SectionTitle")
        btn_save = QPushButton("保存设置", cfg_card)
        btn_save.setObjectName("GoldBtn")
        btn_save.clicked.connect(self._save_config)
        fh.addWidget(ft)
        fh.addStretch(1)
        fh.addWidget(btn_save)
        f_lay.addLayout(fh)

        fg = QGridLayout()
        fg.setSpacing(10)
        self.edt_patch = QLineEdit(self.app.config.game_patch)
        self.edt_port = QLineEdit(str(self.app.config.bridge_port))
        self.edt_game_dir = QLineEdit(self.app.config.game_dir)
        self.edt_lib_dir = QLineEdit(self.app.config.skin_library)
        fg.addWidget(QLabel("当前游戏版本号"), 0, 0)
        fg.addWidget(QLabel("本地通信端口（一般不用改）"), 0, 1)
        fg.addWidget(self.edt_patch, 1, 0)
        fg.addWidget(self.edt_port, 1, 1)
        fg.addWidget(QLabel("英雄联盟安装文件夹"), 2, 0, 1, 2)
        fg.addWidget(self.edt_game_dir, 3, 0, 1, 2)
        fg.addWidget(QLabel("皮肤资源文件夹"), 4, 0, 1, 2)
        fg.addWidget(self.edt_lib_dir, 5, 0, 1, 2)
        f_lay.addLayout(fg)
        lay.addWidget(cfg_card)
        lay.addStretch(1)

        scroll.setWidget(page)
        return scroll

    # ------------------------------------------------------------------
    # Theme & State Refresh
    # ------------------------------------------------------------------
    def _apply_theme(self, name: str) -> None:
        self.theme_name = name
        self.setStyleSheet(build_qss(name))
        self.skin_model.set_theme(name)
        self.btn_theme.setText("外观：清爽亮白" if name == "light" else "外观：深色护眼")
        apply_windows_titlebar_theme(int(self.winId()), dark=(name == "dark"))
        self._rerender_logs()

    def _open_perf_manager(self) -> None:
        from .perf_manager import PerfManagerDialog

        dlg = getattr(self, "_perf_mgr_dlg", None)
        if dlg is None or not dlg.isVisible():
            dlg = PerfManagerDialog(self)
            dlg.setModal(False)
            self._perf_mgr_dlg = dlg
            dlg.show()
        else:
            dlg.refresh_all()
            dlg.raise_()
            dlg.activateWindow()

    def _toggle_theme(self) -> None:
        nxt = "dark" if self.theme_name == "light" else "light"
        self.app.config.theme = nxt
        try:
            self.app.config.save()
        except OSError:
            pass
        self._apply_theme(nxt)

    def _is_server_running(self) -> bool:
        return self._server_proc is not None and self._server_proc.poll() is None

    def _ifeo_state(self) -> tuple[bool, bool, str]:
        """返回 (已配置IFEO, 指向当前目录core.dll, 当前注册表值)。"""
        ifeo_map = dongxiuskin_ifeo_status()
        cur = str(ifeo_map.get("LeagueClientUx.exe") or "")
        if not cur:
            return False, False, ""
        expected = _debugger_value(self.app.pengu.core_dll.resolve())
        matches = cur.strip().lower() == expected.strip().lower()
        return True, matches, cur

    def _probe_lcu_bg(self, force: bool = False) -> None:
        """后台非阻塞重扫运行中的英雄联盟客户端（带 10s 退避冷却，防高频建线程与 PowerShell WMI 轰炸）。"""
        if self._lcu_probing:
            return
        now_ts = time.monotonic()
        if not force and (now_ts - self._last_lcu_probe_ts) < 10.0:
            return
        self._last_lcu_probe_ts = now_ts
        self._lcu_probing = True

        def _run() -> None:
            try:
                from dongxiuskin.core.lcu import DongxiuSkinLcuClient
                cur = self.app.lcu
                if cur.connected and cur.dongxiuskin_verify():
                    self._sig_lcu_probed.emit(True, cur.lock.port if cur.lock else 0)
                    return
                fresh = DongxiuSkinLcuClient.dongxiuskin_from_running_client(
                    pem_path=self.app.config.pem_path,
                    game_dir=self.app.config.game_path,
                )
                try:
                    cur.close()
                except Exception:
                    pass
                self.app.lcu = fresh
                self._sig_lcu_probed.emit(fresh.connected, fresh.lock.port if fresh.lock else 0)
            except Exception:
                pass
            finally:
                self._lcu_probing = False

        threading.Thread(target=_run, daemon=True, name="DongxiuLcuProbe").start()

    def _on_lcu_probed(self, connected: bool, port: int) -> None:
        self.app.state.lcu_connected = connected
        self.app.state.lcu_port = port
        running = self._is_server_running()
        lcu_ok = bool((running and self._server_lcu_port > 0) or connected)
        lcu_port = self._server_lcu_port if (running and self._server_lcu_port > 0) else port
        self.kpi_lcu_dot.set_state("ok" if lcu_ok else "warn")
        self.lbl_kpi_lcu.setText("已连接游戏" if lcu_ok else "未检测到游戏")
        self.lbl_kpi_lcu_sub.setText(f"通信端口 {lcu_port}" if lcu_ok else "从 WeGame 打开游戏自动连接")

    def _refresh_dashboard(self) -> None:
        with self.perf_monitor.track_duration("dashboard_poll"):
            self._refresh_dashboard_inner()
        snap = self.perf_monitor.snapshot()
        l1, l2 = snap.sidebar_lines()
        self.perf_dot.set_state(snap.warning_level)
        self.lbl_perf_app.setText(l1)
        self.lbl_perf_sys.setText(l2)
        if snap.warning_level == "err":
            self.lbl_perf_sys.setStyleSheet("font-size: 10.5px; color: #ef4444; font-weight: 600;")
        elif snap.warning_level == "warn":
            self.lbl_perf_sys.setStyleSheet("font-size: 10.5px; color: #d97706; font-weight: 600;")
        else:
            self.lbl_perf_sys.setStyleSheet("font-size: 10.5px; color: #64748b;")
        self.perf_card.setToolTip(snap.tooltip_text())

    def _refresh_dashboard_inner(self) -> None:
        self.app.dongxiuskin_sync_state()
        running = self._is_server_running()
        if not running or self._server_lcu_port <= 0:
            self._probe_lcu_bg()
        ifeo_set, ifeo_current, _ = self._ifeo_state()
        hijacked = ifeo_set and ifeo_current

        self.hero_dot.set_state("ok" if running else "warn")
        self.mini_dot.set_state("ok" if running else "muted")
        self.lbl_mini_status.setText("换肤运行中" if running else "换肤未开启")
        self.lbl_hero_title.setText("换肤已开启 · 进游戏选人锁定即可生效" if running else "换肤功能未开启")
        if self._last_running_ui_state != running:
            self._last_running_ui_state = running
            self.btn_server.setText("■  停止换肤" if running else "▶  开始换肤（保持开启）")
            self.btn_server.setProperty("running", "true" if running else "false")
            self.btn_server.style().unpolish(self.btn_server)
            self.btn_server.style().polish(self.btn_server)

        self._set_card_state(self.step1_card, "done" if hijacked else "active")
        self.lbl_step1.setText(
            "已完成 ✓ 游戏插件已就绪"
            if hijacked
            else ("目录已移动：请重按「① 首次开启换肤插件」刷新路径" if ifeo_set else "下一步：点下方「① 首次开启换肤插件」")
        )
        self._set_card_state(self.step2_card, "done" if running else ("active" if hijacked else ""))
        self.lbl_step2.setText("已完成 ✓ 换肤服务正在运行" if running else "下一步：点右上角蓝色「开始换肤」按钮")
        sid = self.app.state.selected_skin_id
        self._set_card_state(self.step3_card, "done" if sid else ("active" if running else ""))
        self.lbl_step3.setText(f"已生效 ✓ 当前皮肤 #{sid}" if sid else ("现在进游戏选皮肤并锁定即可" if running else "完成前两步后进游戏选皮肤"))

        lcu_ok = bool((running and self._server_lcu_port > 0) or self.app.state.lcu_connected)
        lcu_port = self._server_lcu_port if (running and self._server_lcu_port > 0) else self.app.state.lcu_port
        self.kpi_lcu_dot.set_state("ok" if lcu_ok else "warn")
        self.lbl_kpi_lcu.setText("已连接游戏" if lcu_ok else "未检测到游戏")
        self.lbl_kpi_lcu_sub.setText(f"通信端口 {lcu_port}" if lcu_ok else "从 WeGame 打开游戏自动连接")

        self.kpi_br_dot.set_state("ok" if hijacked else "warn")
        self.lbl_kpi_br.setText("已开启" if hijacked else ("路径需刷新" if ifeo_set else "未开启"))
        self.lbl_kpi_br_sub.setText(
            "选人界面全部皮肤可点"
            if hijacked
            else ("检测到旧目录路径，请点一次开启插件" if ifeo_set else "首次使用需点「① 首次开启换肤插件」")
        )

        def_id = int(self.app.config.extra.get("default_skin_id", 0))
        def_skin = self.skin_model.find_by_id(def_id)
        self.kpi_def_dot.set_state("ok" if def_id else "muted")
        self.lbl_kpi_def.setText(str(def_id) if def_id else "未设置")
        def_name = (
            f"{def_skin.get('zh_name') or def_skin['name']} ({def_skin.get('zh_champion') or def_skin['champion']})"
            if def_skin
            else "可在「皮肤列表」双击设置"
        )
        self.lbl_kpi_def_sub.setText(def_name)
        self.lbl_default_banner.setText(f"★ 当前默认皮肤：{def_name}  (#{def_id})  ·  双击下方任意一行可快速更换")

        ov = self.app.state.overlay_status
        self.kpi_ov_dot.set_state("ok" if ov == "ok" else ("err" if ov == "failed" else "muted"))
        self.lbl_kpi_ov.setText("皮肤已生效" if ov == "ok" else ("加载失败" if ov == "failed" else ("等待选人锁定" if running else "待机中")))
        self.lbl_kpi_ov_sub.setText(self.app.state.overlay_message or "不修改游戏原文件，安全可还原")
        self.lbl_ifeo_state.setText("状态：插件已开启 ✓" if hijacked else ("状态：路径已变更，需刷新" if ifeo_set else "状态：尚未开启"))

    @staticmethod
    def _set_card_state(card: QFrame, state: str) -> None:
        if card.property("state") != state:
            card.setProperty("state", state)
            card.style().unpolish(card)
            card.style().polish(card)

    def _toggle_server(self) -> None:
        if self._is_server_running():
            proc = self._server_proc
            self._server_proc = None
            self._server_lcu_port = 0
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            self.app.overlay.dongxiuskin_stop_injector()
            self._append_log("warn", "已停止换肤服务")
            self.toast.show_message("已停止换肤", "warn")
            self._refresh_dashboard()
            return

        script = ROOT / "tools" / "dongxiuskin_server.py"
        if not script.exists():
            self.toast.show_message(f"找不到核心脚本 {script.name}", "err")
            return
        try:
            self.app.bridge.dongxiuskin_stop()
        except Exception:
            pass
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        py_exe = Path(sys.executable)
        if py_exe.name.lower() == "pythonw.exe" and py_exe.with_name("python.exe").exists():
            py_exe = py_exe.with_name("python.exe")
        try:
            import os as _os
            child_env = _os.environ.copy()
            child_env["PYTHONUTF8"] = "1"
            child_env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.Popen(
                [str(py_exe), "-u", str(script)],
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=child_env,
                creationflags=flags,
            )
            self._server_proc = proc
            self._append_log("ok", "换肤服务已开启，现在可以打开游戏选皮肤了")
            self.toast.show_message("换肤已开启！现在进游戏选皮肤并锁定即可", "ok")

            def _pump() -> None:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    s = raw.strip()
                    if s:
                        self._sig_server_line.emit(s)
                self._sig_server_exit.emit(proc.wait())

            threading.Thread(target=_pump, daemon=True, name="DongxiuServerPump").start()
        except Exception as exc:  # noqa: BLE001
            self._append_log("err", f"启动失败: {exc}")
            self.toast.show_message("启动失败，请查看运行记录", "err")
        self._refresh_dashboard()

    def _on_server_line(self, s: str) -> None:
        low = s.lower()
        tag = (
            "lock" if "[lock]" in low
            else "apply" if "[apply]" in low or "[force-base]" in low
            else "bridge" if "[bridge]" in low or "[skin-map]" in low
            else "err" if "error" in low or "fail" in low
            else "ok"
        )
        m_port = re.search(r"LCU (?:ready|reconnected):\s*port=(\d+)", s)
        if m_port:
            self._server_lcu_port = int(m_port.group(1))
            self.app.state.lcu_connected = True
            self.app.state.lcu_port = self._server_lcu_port
            self._refresh_dashboard()
        m_apply = re.search(r"\[apply\].*->\s*skin\s+(\d+)", s)
        if m_apply:
            sid = int(m_apply.group(1))
            self.app.state.selected_skin_id = sid
            self.app.state.overlay_status = "ok"
            self.app.state.overlay_message = f"已挂载皮肤 #{sid}"
            if sid > 1000:
                self.mayhem_ctrl.notify_champ_select_champion(sid // 1000)
            self._refresh_dashboard()
        self._append_log(tag, s)

    def _on_server_finished(self, code: int) -> None:
        self._server_proc = None
        self._server_lcu_port = 0
        self._append_log("warn", f"换肤服务已停止 (code={code})")
        self._refresh_dashboard()

    def _run_bg(self, fn: Callable[[], Any], on_done: Callable[[Any], None]) -> None:
        w = WorkerThread(fn, self)
        self._workers.append(w)
        w.finished_ok.connect(lambda res: (on_done(res), self._prune_worker(w)))
        w.finished_err.connect(lambda err: (self._append_log("err", err), self.toast.show_message(err, "err"), self._prune_worker(w)))
        w.start()

    def _on_activate_ifeo(self) -> None:
        def _task():
            self.app.pengu._write_loader_config(disabled=False)
            dongxiuskin_ifeo_remove()
            return dongxiuskin_ifeo_install(self.app.pengu.core_dll)
        self._run_bg(_task, lambda r: (
            self._append_log("ok" if r.ok else "err", f"[开启插件] {r.message}"),
            self.toast.show_message("换肤插件已开启！如果游戏正开着请点「重启客户端」" if r.ok else r.message, "ok" if r.ok else "err"),
            self._refresh_dashboard(),
            self._run_diagnostics(),
        ))

    def _on_restore_ifeo(self) -> None:
        ans = QMessageBox.question(
            self, "恢复纯净原版游戏",
            "将清除所有换肤插件配置（IFEO 与残留 DLL）并还原为纯净原版客户端，不会改动游戏本体文件。确认恢复吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        def _do_restore():
            r1 = dongxiuskin_ifeo_remove()
            try:
                if self.app.pengu.target_dll.exists():
                    self.app.pengu.dongxiuskin_restore()
            except Exception:
                pass
            return r1
        self._run_bg(_do_restore, lambda r: (
            self._append_log("warn" if r.ok else "err", f"[恢复原版] {r.message}"),
            self.toast.show_message("已彻底恢复原版！现在可从 WeGame 正常启动游戏" if r.ok else r.message, "ok" if r.ok else "err"),
            self._refresh_dashboard(),
            self._run_diagnostics(),
        ))

    def _on_restart_client(self) -> None:
        def _do_hot_restart():
            if self.app.pengu.dongxiuskin_hot_restart_ux(self.app.config.pem_path):
                return True, "已热重启英雄联盟界面（无需重新登录 WeGame）"
            return False, "当前未检测到运行中的游戏客户端，请直接从 WeGame 打开英雄联盟"
        self._run_bg(_do_hot_restart, lambda res: (
            self._append_log("bridge", f"[刷新客户端] {res[1]}"),
            self.toast.show_message(res[1], "ok" if res[0] else "warn"),
            self._refresh_dashboard(),
        ))

    def _on_start_client(self) -> None:
        self._run_bg(self.app.pengu.dongxiuskin_start_client, lambda code: (
            self._append_log("ok" if code == 0 else "err", "[打开游戏] 已拉起英雄联盟客户端" if code == 0 else "[打开游戏] 启动失败"),
            self.toast.show_message("正在打开英雄联盟客户端..." if code == 0 else "启动失败，请手动从 WeGame 打开", "ok" if code == 0 else "err"),
        ))

    def _on_switch(self, key: str, val: bool, label: str) -> None:
        if key == "injectorElevate":
            self.app.config.injector_elevate = val
            self.app.config.save()
        else:
            self.app.sona_switch.dongxiuskin_set(key, val)
        self._append_log("bridge", f"[辅助开关] {label} -> {'开启' if val else '关闭'}")
        self.toast.show_message(f"{label}已{'开启' if val else '关闭'}（重启客户端生效）", "ok")

    def _apply_skin_filter(self) -> None:
        count, ms = self.skin_model.apply_filter(
            keyword=self.edt_search.text(),
            champion=str(self.cmb_champ.currentData() or ""),
            patch=str(self.cmb_patch.currentData() or ""),
            sort_mode=str(self.cmb_sort.currentData() or "default"),
            dl_state=str(self.cmb_dl_state.currentData() or ""),
        )
        if count == 0 and len(self.app.library.skins) > 0:
            self.lbl_skin_perf.setText(f"未找到匹配皮肤 · 可点「重置筛选」 · {ms:.1f} ms")
        else:
            self.lbl_skin_perf.setText(f"找到 {count:,} / {len(self.app.library.skins):,} 款 · {ms:.1f} ms")

    def _populate_patch_combo(self) -> None:
        """从实际皮肤索引动态生成版本号下拉项（最新版本号排最前），避免版本硬编码过时。"""
        def _ver_key(v: str) -> tuple[int, ...]:
            parts = []
            for seg in v.split("."):
                try:
                    parts.append(int(seg))
                except ValueError:
                    parts.append(0)
            return tuple(parts)

        patches = sorted(
            {str(s.get("patch") or "").strip() for s in self.app.library.skins if str(s.get("patch") or "").strip()},
            key=_ver_key,
            reverse=True,
        )
        if not patches:
            patches = ["16.23", "16.22", "16.21"]
        prev = str(self.cmb_patch.currentData() or "")
        self.cmb_patch.blockSignals(True)
        try:
            self.cmb_patch.clear()
            self.cmb_patch.addItem("全部版本", "")
            for p in patches:
                self.cmb_patch.addItem(f"版本 {p}", p)
            idx = self.cmb_patch.findData(prev)
            self.cmb_patch.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cmb_patch.blockSignals(False)

    def _selected_skin(self) -> dict[str, Any] | None:
        idx = self.tbl_skins.currentIndex()
        return self.skin_model.skin_at(idx.row()) if idx.isValid() else None

    def _on_set_selected_default(self) -> None:
        skin = self._selected_skin()
        if not skin:
            self.toast.show_message("请先在列表里点选一款皮肤", "warn")
            return
        ok = self.app.dongxiuskin_set_default_skin(int(skin["skin_id"]))
        disp = skin.get("zh_name") or skin["name"]
        if ok:
            self.skin_model.set_default_skin_id(int(skin["skin_id"]))
            self._append_log("ok", f"[默认皮肤] 已设为 {disp} ({skin['skin_id']})")
            self.toast.show_message(f"已设为默认皮肤：{disp}", "ok")
            self._refresh_dashboard()
        else:
            self.toast.show_message("设置失败，请查看运行记录", "err")

    def _on_try_selected_skin(self) -> None:
        skin = self._selected_skin()
        if not skin:
            self.toast.show_message("请先在列表里点选一款皮肤", "warn")
            return
        sid = int(skin["skin_id"])
        disp = skin.get("zh_name") or skin["name"]
        self.toast.show_message(f"正在准备皮肤：{disp}...", "ok")
        self._run_bg(
            lambda: self.app._dongxiuskin_apply_skin_pick({"skinId": sid}),
            lambda _: (
                self._append_log("apply", f"[立即试用] {disp} ({sid}) 已挂载"),
                self.toast.show_message(f"皮肤已准备就绪：{disp}", "ok"),
                self._refresh_dashboard(),
            ),
        )

    def _on_download_selected_skin(self) -> None:
        skin = self._selected_skin()
        if not skin:
            self.toast.show_message("请先在列表里点选一款皮肤", "warn")
            return
        sid = int(skin["skin_id"])
        disp = skin.get("zh_name") or skin["name"]
        if skin.get("downloaded"):
            self.toast.show_message(f"「{disp}」已下载在本地，无需重复下载", "ok")
            return
        self.toast.show_message(f"正在手动下载：{disp}...", "ok")
        self._append_log("bridge", f"[手动下载] 开始下载 {disp} ({sid})...")
        def _dl() -> tuple[bool, str]:
            try:
                fp = dongxiuskin_ensure_skin_pack(skin, self.app.library.root, self.app.logger)
                return True, f"下载完成：{disp} ({fp.stat().st_size / 1024:.0f} KB)"
            except Exception as exc:  # noqa: BLE001
                return False, f"下载失败：{exc}"
        def _done(res: tuple[bool, str]) -> None:
            ok, msg = res
            if ok:
                self.skin_model.mark_downloaded(sid, True)
                self._apply_skin_filter()
            self._append_log("ok" if ok else "err", f"[手动下载] {msg}")
            self.toast.show_message(msg, "ok" if ok else "err")
        self._run_bg(_dl, _done)

    def _on_sync_skins(self) -> None:
        if self._bulk_sync is not None and self._bulk_sync.running:
            self._bulk_sync.stop()
            self.btn_sync_skins.setEnabled(False)
            self.btn_sync_skins.setText("正在取消...")
            return
        self.btn_sync_skins.setText("取消同步")
        self.lbl_skin_perf.setText("正在连接云端皮肤库...")
        self._append_log("bridge", "[同步皮肤] 开始检查更新（相同文件自动跳过）...")
        self.toast.show_message("开始同步皮肤库（相同皮肤自动跳过）...", "ok")
        sync = DongxiuSkinBulkSync(
            skins=self.app.library.skins,
            skins_root=self.app.library.root,
            on_progress=lambda pct, txt: self._sig_sync_progress.emit(pct, txt),
            on_done=lambda ok, msg: self._sig_sync_done.emit(ok, msg),
            logger=self.app.logger,
            workers=16,
            update_existing=True,
        )
        self._bulk_sync = sync
        sync.start()

    def _on_skin_sync_progress(self, pct: int, msg: str) -> None:
        self.lbl_skin_perf.setText(f"[{pct}%] {msg}")

    def _on_skin_sync_done(self, ok: bool, msg: str) -> None:
        sync = self._bulk_sync
        changed = bool(sync and (sync.stats.get("added", 0) > 0 or sync.stats.get("updated", 0) > 0))
        self._bulk_sync = None
        self.btn_sync_skins.setEnabled(True)
        self.btn_sync_skins.setText("同步更新皮肤")
        self._append_log("ok" if ok else "warn", f"[同步皮肤] {msg}")
        self.toast.show_message(msg, "ok" if ok else "warn")
        if ok and changed:
            self.lbl_skin_perf.setText("正在刷新本地皮肤索引...")
            def _rebuild_idx() -> int:
                self.app.library.scan()
                self.app.library.save_index()
                return len(self.app.library.skins)
            def _after_idx(total: int) -> None:
                champs = self.skin_model.load_skins(self.app.library.skins)
                cur_c = str(self.cmb_champ.currentData() or "")
                self.cmb_champ.blockSignals(True)
                self.cmb_champ.clear()
                self.cmb_champ.addItem(f"全部英雄 ({len(champs)})", "")
                for c in champs:
                    self.cmb_champ.addItem(dongxiuskin_zh_champion_label(c), c)
                idx = self.cmb_champ.findData(cur_c)
                if idx >= 0:
                    self.cmb_champ.setCurrentIndex(idx)
                self.cmb_champ.blockSignals(False)
                self.btn_nav_skins.setText(f"  皮肤列表 ({total:,})")
                self._populate_patch_combo()
                self._apply_skin_filter()
                self._append_log("ok", f"[同步皮肤] 索引已刷新，共 {total:,} 款皮肤")
            self._run_bg(_rebuild_idx, _after_idx)
        else:
            self.skin_model.refresh_downloaded_flags()
            self._apply_skin_filter()

    def _on_skin_context_menu(self, pos) -> None:
        skin = self._selected_skin()
        if not skin:
            return
        menu = QMenu(self)
        a_def = QAction(f"设为默认皮肤 ({skin['skin_id']})", self)
        a_try = QAction("立即试用这款皮肤", self)
        a_dl = QAction("手动下载这款皮肤" if not skin.get("downloaded") else "已下载到本地", self)
        a_dl.setEnabled(not skin.get("downloaded"))
        a_copy = QAction("复制皮肤编号", self)
        a_copy_name = QAction("复制皮肤名称", self)
        a_filter_champ = QAction(f"只看「{skin.get('zh_champion') or skin.get('champion') or '该英雄'}」全部皮肤", self)
        a_def.triggered.connect(self._on_set_selected_default)
        a_try.triggered.connect(self._on_try_selected_skin)
        a_dl.triggered.connect(self._on_download_selected_skin)
        a_copy.triggered.connect(lambda: (QApplication.clipboard().setText(str(skin["skin_id"])), self.toast.show_message("已复制皮肤编号", "ok")))
        a_copy_name.triggered.connect(lambda: (QApplication.clipboard().setText(str(skin.get("zh_name") or skin.get("name") or "")), self.toast.show_message("已复制皮肤名称", "ok")))
        champ_en = str(skin.get("champion") or "")
        a_filter_champ.setEnabled(bool(champ_en))
        a_filter_champ.triggered.connect(lambda: self._filter_by_champion(champ_en))
        menu.addAction(a_def)
        menu.addAction(a_try)
        menu.addAction(a_dl)
        menu.addSeparator()
        menu.addAction(a_filter_champ)
        menu.addAction(a_copy)
        menu.addAction(a_copy_name)
        menu.exec(self.tbl_skins.viewport().mapToGlobal(pos))

    def _append_log(self, tag: str, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._log_entries.append((ts, tag, msg))
        self.btn_nav_logs.setText(f"  运行记录 ({len(self._log_entries)})")
        if self._matches_log_filter(tag, msg):
            self._insert_log_line(ts, tag, msg)

    def _matches_log_filter(self, tag: str, msg: str) -> bool:
        f = self._log_filter
        if f == "lock" and tag not in ("lock", "apply", "ok"):
            return False
        if f == "bridge" and tag != "bridge":
            return False
        if f == "err" and tag not in ("warn", "err"):
            return False
        kw = self.edt_log_kw.text().strip().lower() if hasattr(self, "edt_log_kw") else ""
        if kw and kw not in msg.lower() and kw not in tag:
            return False
        return True

    def _insert_log_line(self, ts: str, tag: str, msg: str, *, auto_scroll: bool = True) -> None:
        is_light = self.theme_name == "light"
        colors = {
            "lock": "#0284c7" if is_light else "#38bdf8",
            "apply": "#0d9488" if is_light else "#2dd4bf",
            "ok": "#059669" if is_light else "#34d399",
            "bridge": "#b45309" if is_light else "#e4c785",
            "warn": "#d97706" if is_light else "#fbbf24",
            "err": "#dc2626" if is_light else "#f87171",
        }
        cur = self.txt_logs.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        fmt_ts = QTextCharFormat()
        fmt_ts.setForeground(QColor("#64748b"))
        cur.insertText(f"{ts} ", fmt_ts)
        fmt_tag = QTextCharFormat()
        fmt_tag.setForeground(QColor(colors.get(tag, "#334155" if is_light else "#cbd5e1")))
        fmt_tag.setFontWeight(QFont.Weight.Bold)
        cur.insertText(f"[{tag.upper()}] ", fmt_tag)
        fmt_msg = QTextCharFormat()
        fmt_msg.setForeground(QColor("#1e293b" if is_light else "#e2e8f0"))
        cur.insertText(msg + "\n", fmt_msg)
        if auto_scroll and not self._log_paused:
            self.txt_logs.verticalScrollBar().setValue(self.txt_logs.verticalScrollBar().maximum())

    def _set_log_filter(self, key: str) -> None:
        self._log_filter = key
        for k, btn in self._log_filter_btns.items():
            btn.setProperty("active", "true" if k == key else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._rerender_logs()

    def _rerender_logs(self) -> None:
        if not hasattr(self, "txt_logs"):
            return
        self.txt_logs.setUpdatesEnabled(False)
        try:
            self.txt_logs.clear()
            for ts, tag, msg in self._log_entries:
                if self._matches_log_filter(tag, msg):
                    self._insert_log_line(ts, tag, msg, auto_scroll=False)
        finally:
            self.txt_logs.setUpdatesEnabled(True)
        if not self._log_paused:
            self.txt_logs.verticalScrollBar().setValue(self.txt_logs.verticalScrollBar().maximum())

    def _toggle_log_pause(self) -> None:
        self._log_paused = not self._log_paused
        self.btn_log_pause.setText("恢复滚动" if self._log_paused else "暂停滚动")

    def _copy_logs(self) -> None:
        txt = "\n".join(f"{ts} [{tag.upper()}] {msg}" for ts, tag, msg in self._log_entries)
        QApplication.clipboard().setText(txt)
        self.toast.show_message("运行记录已复制", "ok")

    def _clear_logs(self) -> None:
        self._log_entries.clear()
        self.txt_logs.clear()
        self.btn_nav_logs.setText("  运行记录")

    @staticmethod
    def _clear_layout(lay: QVBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def _run_diagnostics(self) -> None:
        self._diag_rows = [item.as_tuple() for item in collect_diagnostics(self.app, self._ifeo_state())]
        self._clear_layout(self.diag_box_lay)
        for name, level, detail in self._diag_rows:
            row = QFrame()
            row.setObjectName("SubCard")
            row.setMinimumHeight(52)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 8, 10, 8)
            col = QVBoxLayout()
            col.setSpacing(1)
            l1 = QLabel(name, row)
            l1.setStyleSheet("font-weight: 600; font-size: 12.5px;")
            l2 = QLabel(detail, row)
            l2.setObjectName("MutedLabel")
            col.addWidget(l1)
            col.addWidget(l2)
            badge = QLabel("正常" if level == "ok" else ("待操作" if level == "warn" else "异常"), row)
            badge.setObjectName("OkBadge" if level == "ok" else ("WarnBadge" if level == "warn" else "ErrBadge"))
            rl.addLayout(col, 1)
            rl.addWidget(badge)
            self.diag_box_lay.addWidget(row)

    def _copy_diagnostics(self) -> None:
        QApplication.clipboard().setText(format_diagnostics_text(self._diag_rows))
        self.toast.show_message("体检结果已复制", "ok")

    def _scan_clean_targets(self) -> None:
        from tools.dongxiuskin_clean import dongxiuskin_size, dongxiuskin_targets
        targets = dongxiuskin_targets()
        self._clean_targets = [(p, dongxiuskin_size(p) / (1024 * 1024)) for p in targets]
        self._clear_layout(self.clean_box_lay)
        if not self._clean_targets:
            row = QFrame()
            row.setObjectName("SubCard")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 8, 10, 8)
            rl.addWidget(QLabel("当前很干净，没有多余缓存需要清理", row))
            self.clean_box_lay.addWidget(row)
            self.lbl_clean_sum.setText("无需清理 · 核心文件完好")
            return
        total = sum(mb for _, mb in self._clean_targets)
        for p, mb in self._clean_targets[:6]:
            row = QFrame()
            row.setObjectName("SubCard")
            row.setMinimumHeight(38)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 7, 10, 7)
            lbl = QLabel(format_clean_target_label(p, ROOT), row)
            lbl.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
            sz = QLabel(f"{mb:.1f} MB", row)
            sz.setObjectName("WarnBadge")
            rl.addWidget(lbl, 1)
            rl.addWidget(sz)
            self.clean_box_lay.addWidget(row)
        extra = len(self._clean_targets) - 6
        suffix = f"（其余 {extra} 项未展开）" if extra > 0 else ""
        self.lbl_clean_sum.setText(f"共 {len(self._clean_targets)} 项临时缓存 · 可释放 {total:.1f} MB{suffix}")

    def _apply_clean_targets(self) -> None:
        if not self._clean_targets:
            self.toast.show_message("当前没有需要清理的缓存", "ok")
            return
        if self._is_server_running():
            self.toast.show_message("请先回首页点「停止换肤」，再清理缓存", "warn")
            return
        ans = QMessageBox.question(
            self, "确认清理缓存",
            "只会删除临时换肤缓存和旧日志，绝不会删除程序和皮肤库。确认清理？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        removed = 0
        for p, _ in self._clean_targets:
            try:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
        self._append_log("ok", f"[清理缓存] 已安全释放 {removed} 项临时文件")
        self.toast.show_message(f"已清理 {removed} 项缓存", "ok")
        self._scan_clean_targets()

    def _save_config(self) -> None:
        try:
            port = int(self.edt_port.text().strip())
        except ValueError:
            self.toast.show_message("端口号必须填写数字", "err")
            return
        self.app.config.game_patch = self.edt_patch.text().strip() or "16.23"
        self.app.config.bridge_port = port
        self.app.config.game_dir = self.edt_game_dir.text().strip()
        self.app.config.skin_library = self.edt_lib_dir.text().strip() or "skins"
        self.app.config.theme = self.theme_name
        self.app.config.save()
        # 实时同步运行时对象路径
        self.app.pengu = DongxiuSkinPengu(self.app.config.pengu_dir, self.app.config.game_path)
        self.app.overlay.game_dir = self.app.config.game_path
        self.app.library.root = self.app.config.library_dir
        self.lbl_brand_sub.setText(f"v{self.app.state.version} · 游戏版本 {self.app.config.game_patch}")
        self._append_log("ok", f"[设置] 已保存 (版本={self.app.config.game_patch}, 端口={port})")
        self.toast.show_message("设置已保存", "ok")
        self._run_diagnostics()

    def _stop_all_background(self) -> None:
        if self._bulk_sync is not None and self._bulk_sync.running:
            self._bulk_sync.stop()
        if self._is_server_running() and self._server_proc is not None:
            proc = self._server_proc
            self._server_proc = None
            self._server_lcu_port = 0
            proc.terminate()
            try:
                proc.wait(timeout=2.5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.app.dongxiuskin_stop()

    def _restart_app(self) -> None:
        """安全释放 50000 端口与子进程后重启 DongxiuSkin（继承当前权限与内置 runtime，免二次 UAC）。"""
        self.btn_restart.setEnabled(False)
        self.btn_restart.setText("正在重启...")
        QApplication.processEvents()
        self._stop_all_background()
        py = Path(sys.executable)
        if py.name.lower() == "python.exe" and py.with_name("pythonw.exe").exists():
            py = py.with_name("pythonw.exe")
        main_py = ROOT / "main.py"
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        try:
            subprocess.Popen(
                [str(py), str(main_py)],
                cwd=str(ROOT),
                creationflags=flags,
                close_fds=True,
            )
            QApplication.quit()
        except Exception as exc:  # noqa: BLE001
            self.btn_restart.setEnabled(True)
            self.btn_restart.setText("↻  重启软件")
            self.toast.show_message(f"重启失败：{exc}", "err")

    # ---- 海克斯大乱斗浮层助手交互 ----
    def _on_mayhem_champion_detected(self, champion_id: int) -> None:
        if champion_id > 0:
            self.mayhem_page.ed_champ_search.clear()
            self.mayhem_page.select_champion_by_id(champion_id)

    def _get_selected_champion_id(self) -> int:
        sid = int(getattr(self.app.state, "selected_skin_id", 0) or 0)
        return (sid // 1000) if sid > 1000 else 0

    def _refresh_mayhem_status(self) -> None:
        self.mayhem_page.refresh_status()
        cid = self._get_selected_champion_id()
        if cid > 0:
            self.mayhem_ctrl.set_fallback_champion_id(cid)

    def _on_toggle_mayhem(self, enabled: bool) -> None:
        self.app.config.mayhem_enabled = bool(enabled)
        try:
            self.app.config.save()
        except OSError:
            pass
        if enabled:
            self.mayhem_ctrl.start()
            if not has_ocr_runtime():
                self.toast.show_message("海克斯浮层已开启；建议点击「安装 OCR 识别组件」以启用自动识卡", "warn")
            else:
                self.toast.show_message("海克斯局内推荐浮层已开启（进局自动显示）", "ok")
        else:
            self.mayhem_ctrl.stop()
            self.toast.show_message("海克斯局内推荐浮层已关闭", "info")

    def _check_mayhem_auth_async(self) -> None:
        from ..core.mayhem_auth import verify_auth_online

        def _bg() -> None:
            st = verify_auth_online(self.mayhem_store.data_dir, timeout=6.0)
            try:
                self._sig_mayhem_auth_checked.emit(st)
            except RuntimeError:
                pass

        threading.Thread(target=_bg, daemon=True, name="StartupAuthVerify").start()

    def _on_mayhem_auth_checked(self, st: object) -> None:
        if not isinstance(st, dict):
            return
        self.mayhem_page._apply_platform_auth_status(st)
        level = str(st.get("alert_level") or "")
        msg = str(st.get("alert_message") or "")
        if level == "expired" and msg:
            self.toast.show_message(f"❌ {msg}", "err")
            self._append_log("warn", f"平台登录过期提醒：{msg}")
        elif level == "expiring_soon" and msg:
            self.toast.show_message(f"⏰ {msg}", "info")
            self._append_log("info", f"平台登录即将过期：{msg}")

    def _on_mayhem_progress(self, msg: str) -> None:
        if msg:
            self.mayhem_page.btn_update.setText(msg[:14])

    def _on_mayhem_check_update(self) -> None:
        auth_st = self.mayhem_page.check_auth_expiration_banner(force_show=True)
        if auth_st.get("alert_level") == "expired":
            self.toast.show_message(f"⚠️ {auth_st.get('alert_message')}", "err")
            self._append_log("warn", f"海克斯登录态过期：{auth_st.get('alert_message')}")
        elif auth_st.get("alert_level") == "expiring_soon":
            self.toast.show_message(f"⏰ {auth_st.get('alert_message')}", "info")
        self.mayhem_page.btn_update.setEnabled(False)
        self.mayhem_page.btn_update.setText("手动更新中...")
        self.mayhem_store.check_and_update_async(
            on_done=lambda res: self._sig_mayhem_updated.emit(res.ok, res.updated, res.message, True),
            force=True,
            on_progress=lambda msg: self._sig_mayhem_progress.emit(msg),
        )

    def _on_mayhem_updated(self, ok: bool, updated: bool, message: str, is_manual: bool = False) -> None:
        self.mayhem_page.btn_update.setEnabled(True)
        self.mayhem_page.btn_update.setText("手动更新数据")
        if ok and (updated or is_manual):
            self.mayhem_page.reload_data()
            self.toast.show_message(f"海克斯数据：{message}", "ok")
            self._append_log("ok", f"海克斯大乱斗数据：{message}")
        elif ok:
            self._refresh_mayhem_status()
            self._append_log("info", f"海克斯大乱斗启动检查：{message}")
        else:
            self._refresh_mayhem_status()
            self._append_log("warn", f"海克斯数据更新失败：{message}")
            if is_manual:
                self.toast.show_message(f"海克斯数据更新失败：{message}", "err")

    def _on_mayhem_install_ocr(self) -> None:
        self.mayhem_page.btn_install_ocr.setEnabled(False)
        self.mayhem_page.btn_install_ocr.setText("正在安装 OCR...")

        def _do_install() -> tuple[bool, str]:
            return install_ocr_dependencies()

        w = WorkerThread(_do_install, self)
        def _done(res: tuple[bool, str]) -> None:
            ok, msg = res
            self.mayhem_page.btn_install_ocr.setEnabled(True)
            self.mayhem_page.btn_install_ocr.setText("安装 OCR 识别组件")
            self.mayhem_ctrl.ocr.reset_runtime_flag()
            self._refresh_mayhem_status()
            self.toast.show_message(msg, "ok" if ok else "err")

        w.finished_ok.connect(lambda res: (_done(res), self._prune_worker(w)))
        w.finished_err.connect(lambda err: (_done((False, err)), self._prune_worker(w)))
        self._workers.append(w)
        w.start()

    def _on_mayhem_apply_playstyle(self, champion_id: int, style_id: str, picked_ids: list[str]) -> None:
        self.mayhem_ctrl.apply_manual_build(champion_id, style_id, picked_ids)
        self.mayhem_page.btn_preview.setText("关闭浮层预览")
        self.toast.show_message("已将该方案应用到游戏内悬浮出装条（局内按 F7 可继续切换）", "ok")

    def _on_mayhem_preview(self, champion_id: int = 0) -> None:
        if self.mayhem_ctrl.build_bar.isVisible():
            self.mayhem_ctrl.build_bar.hide()
            self.mayhem_page.btn_preview.setText("预览局内浮层")
        else:
            cid = champion_id if champion_id > 0 else (self._get_selected_champion_id() or 1)
            self.mayhem_ctrl.preview_demo(champion_id=cid)
            self.mayhem_page.btn_preview.setText("关闭浮层预览")
            self.toast.show_message("已显示浮层预览（按住 Alt 键可拖动位置或点击修正海克斯）", "info")

    def _prune_worker(self, w: WorkerThread) -> None:
        try:
            self._workers.remove(w)
        except ValueError:
            pass

    def _setup_shortcuts(self) -> None:
        self._shortcuts: list[QShortcut] = []
        for idx in range(5):
            sc = QShortcut(QKeySequence(f"Ctrl+{idx + 1}"), self)
            sc.activated.connect(lambda i=idx: self._switch_page(i))
            self._shortcuts.append(sc)
        sc_find = QShortcut(QKeySequence("Ctrl+F"), self)
        sc_find.activated.connect(self._focus_active_search)
        self._shortcuts.append(sc_find)
        sc_esc = QShortcut(QKeySequence("Escape"), self)
        sc_esc.activated.connect(self._on_escape_shortcut)
        self._shortcuts.append(sc_esc)

    def _focus_active_search(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 2:
            if self.mayhem_page.inner_stack.currentIndex() == 0:
                self.mayhem_page.ed_champ_search.setFocus()
                self.mayhem_page.ed_champ_search.selectAll()
            else:
                self.mayhem_page.ed_aug_search.setFocus()
                self.mayhem_page.ed_aug_search.selectAll()
            return
        if idx == 3:
            self.edt_log_kw.setFocus()
            self.edt_log_kw.selectAll()
            return
        if idx != 1:
            self._switch_page(1)
        self.edt_search.setFocus()
        self.edt_search.selectAll()

    def _on_escape_shortcut(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 1 and self.edt_search.text():
            self.edt_search.clear()
        elif idx == 2:
            if self.mayhem_page.inner_stack.currentIndex() == 1:
                if self.mayhem_page.ed_aug_search.text():
                    self.mayhem_page.ed_aug_search.clear()
                else:
                    self.mayhem_page.inner_stack.setCurrentIndex(0)
            elif self.mayhem_page.ed_champ_search.text():
                self.mayhem_page.ed_champ_search.clear()
        elif idx == 3 and self.edt_log_kw.text():
            self.edt_log_kw.clear()

    def _reset_skin_filters(self) -> None:
        self.edt_search.blockSignals(True)
        self.cmb_champ.blockSignals(True)
        self.cmb_patch.blockSignals(True)
        self.cmb_dl_state.blockSignals(True)
        self.cmb_sort.blockSignals(True)
        try:
            self.edt_search.clear()
            self.cmb_champ.setCurrentIndex(0)
            self.cmb_patch.setCurrentIndex(0)
            self.cmb_dl_state.setCurrentIndex(0)
            self.cmb_sort.setCurrentIndex(0)
        finally:
            self.edt_search.blockSignals(False)
            self.cmb_champ.blockSignals(False)
            self.cmb_patch.blockSignals(False)
            self.cmb_dl_state.blockSignals(False)
            self.cmb_sort.blockSignals(False)
        self._apply_skin_filter()
        self.toast.show_message("已重置全部皮肤筛选条件", "info")

    def _filter_by_champion(self, champ_en: str) -> None:
        idx = self.cmb_champ.findData(champ_en)
        if idx >= 0:
            self.cmb_champ.setCurrentIndex(idx)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "toast") and self.toast.isVisible():
            x = max(16, self.width() - self.toast.width() - 22)
            y = max(16, self.height() - self.toast.height() - 22)
            self.toast.move(x, y)

    def closeEvent(self, event) -> None:
        try:
            self.mayhem_ctrl.stop()
        except Exception:
            pass
        try:
            self.mayhem_page.shutdown()
        except Exception:
            pass
        self._stop_all_background()
        super().closeEvent(event)


def _load_app_icon() -> QIcon:
    ico = ROOT / "assets" / "dongxiuskin.ico"
    png = ROOT / "assets" / "dongxiuskin.png"
    if ico.exists():
        return QIcon(str(ico))
    if png.exists():
        return QIcon(str(png))
    return QIcon()


def _set_windows_app_id() -> None:
    """设置独立 Windows AppUserModelID，确保任务栏显示自定义图标而非 pythonw 默认图标。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DongxiuSkin.Launcher.1")
    except Exception:
        pass


def run_native_ui(app: DongxiuSkinApp) -> int:
    _set_windows_app_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    qt_app = QApplication(sys.argv)
    qt_app.setApplicationName("DongxiuSkin")
    icon = _load_app_icon()
    if not icon.isNull():
        qt_app.setWindowIcon(icon)
    win = DongxiuSkinNativeWindow(app)
    if not icon.isNull():
        win.setWindowIcon(icon)
    win.show()
    return qt_app.exec()
