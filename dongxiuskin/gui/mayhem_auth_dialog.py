"""MayhemAuthLoginDialog - 内嵌 B站 / 抖音一键扫码登录弹窗（零复制、零 DPAPI 报错）。

利用内置 QtWebEngineView 直接打开官方登录页，手机扫码成功后自动捕获登录 Cookie
并落盘至本地 gitignored auth_cookies.txt，同时提供「手动粘贴/导入 cookies.txt」兜底。
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.mayhem_auth import (
    AuthCookieItem,
    clear_auth_cookies,
    get_auth_cookie_path,
    get_auth_status,
    load_netscape_cookies,
    merge_cookies,
    parse_raw_cookie_header,
)

PLATFORM_META = {
    "bilibili": {
        "title": "📱 B站一键扫码登录（解锁无 412 限流 + 官方字幕）",
        "login_url": "https://passport.bilibili.com/login",
        "domain_key": "bilibili.com",
        "success_cookies": {"SESSDATA"},
        "hint": "用 B 站手机 App 扫描下方二维码（或账号密码登录），登录成功后系统将自动捕获登录态并提示完成。",
    },
    "douyin": {
        "title": "🎵 抖音一键扫码登录（解锁抖音视频与头部主播抓取）",
        "login_url": "https://www.douyin.com/",
        "domain_key": "douyin.com",
        "success_cookies": {"sessionid", "sessionid_ss", "sid_tt"},
        "hint": "在下方抖音页面点击登录并用抖音 App 扫码，登录完成后系统将自动保存本地登录态（也可点「我已登录完成」手动确认）。",
    },
}


class MayhemWebLoginDialog(QDialog):
    """内置浏览器一键扫码登录窗口，自动捕获目标平台 Cookie。"""

    def __init__(self, data_dir: Path | str, platform: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.platform = platform if platform in PLATFORM_META else "bilibili"
        self._meta = PLATFORM_META[self.platform]
        self._captured: dict[tuple[str, str, str], AuthCookieItem] = {}
        self._logged_in = False

        self.setWindowTitle(self._meta["title"])
        self.resize(860, 640)
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(8)

        self.lbl_tip = QLabel(self._meta["hint"], self)
        self.lbl_tip.setWordWrap(True)
        self.lbl_tip.setStyleSheet(
            "color: #0369a1; background: rgba(14,165,233,18); border-radius: 6px; "
            "padding: 6px 10px; font-size: 11px; font-weight: 600;"
        )
        lay.addWidget(self.lbl_tip)

        try:
            from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
            from PySide6.QtWebEngineWidgets import QWebEngineView

            self._profile = QWebEngineProfile(f"dxskin_auth_{self.platform}_{int(time.time())}", self)
            self._profile.setHttpUserAgent(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            )
            self._cookie_store = self._profile.cookieStore()
            self._cookie_store.cookieAdded.connect(self._on_cookie_added)
            self._cookie_store.loadAllCookies()

            self._web = QWebEngineView(self)
            self._page = QWebEnginePage(self._profile, self._web)
            self._web.setPage(self._page)
            self._web.setUrl(QUrl(self._meta["login_url"]))
            lay.addWidget(self._web, 1)
        except Exception as exc:
            err = QLabel(f"内置浏览器组件加载失败：{exc}\n请改用「导入 cookies.txt / 粘贴 Cookie」方式。", self)
            err.setWordWrap(True)
            lay.addWidget(err, 1)

        row = QHBoxLayout()
        self.lbl_count = QLabel("已捕获 Cookie：0 条（等待扫码登录...）", self)
        self.lbl_count.setObjectName("MutedLabel")
        self.btn_done = QPushButton("✓ 我已登录完成并保存", self)
        self.btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_done.setStyleSheet(
            "QPushButton { background: #059669; color: #ffffff; border: 1px solid #059669; "
            "border-radius: 6px; padding: 5px 12px; font-weight: 700; }"
        )
        self.btn_done.clicked.connect(self._save_and_accept)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(self.lbl_count, 1)
        row.addWidget(self.btn_done)
        row.addWidget(btn_cancel)
        lay.addLayout(row)

    def _on_cookie_added(self, qcookie) -> None:
        dom = bytes(qcookie.domain().encode("utf-8")).decode("utf-8", "replace").strip()
        if self._meta["domain_key"] not in dom.lower():
            return
        name = bytes(qcookie.name()).decode("utf-8", "replace").strip()
        val = bytes(qcookie.value()).decode("utf-8", "replace").strip()
        path = str(qcookie.path() or "/")
        exp_dt = qcookie.expirationDate()
        exp = int(exp_dt.toSecsSinceEpoch()) if exp_dt.isValid() else (int(time.time()) + 86400 * 180)
        item = AuthCookieItem(
            domain=dom,
            include_subdomains=True,
            path=path,
            secure=bool(qcookie.isSecure()),
            expires=exp,
            name=name,
            value=val,
        )
        self._captured[(dom.lower(), path, name)] = item
        self.lbl_count.setText(f"已捕获 {self._meta['domain_key']} Cookie：{len(self._captured)} 条")

        if name in self._meta["success_cookies"] and not self._logged_in:
            self._logged_in = True
            self.lbl_tip.setText(f"✅ 检测到登录成功（{name} 已就绪）！正在自动保存到本地并关闭...")
            self.lbl_tip.setStyleSheet(
                "color: #047857; background: rgba(16,185,129,22); border-radius: 6px; "
                "padding: 6px 10px; font-size: 11px; font-weight: 700;"
            )
            # 稍微延迟 800ms 等同批剩余 Cookie 落齐后自动保存退出
            from PySide6.QtCore import QTimer

            QTimer.singleShot(800, self._save_and_accept)

    def _save_and_accept(self) -> None:
        if self._captured:
            merge_cookies(get_auth_cookie_path(self.data_dir), self._captured.values())
            self.accept()
        else:
            self.lbl_tip.setText("⚠️ 暂未捕获到有效登录 Cookie，请先完成扫码登录。")


class MayhemAuthManagerDialog(QDialog):
    """B站 / 抖音登录态一站式管理弹窗（一键扫码登录 + 导入 cookies.txt + 一键清除）。"""

    def __init__(self, data_dir: Path | str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.setWindowTitle("🔑 B站 / 抖音登录态管理（本地存储，永不上传）")
        self.setMinimumWidth(600)
        self._build_ui()
        self._refresh_status()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(
            "background: rgba(148,163,184,22); border-radius: 7px; padding: 8px 10px; font-size: 12px; font-weight: 600;"
        )
        root.addWidget(self.lbl_status)

        # 一键扫码登录按钮组
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_bili = QPushButton("📱 B站一键扫码登录", self)
        btn_bili.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_bili.setStyleSheet(
            "QPushButton { background: #0284c7; color: #ffffff; border: 1px solid #0284c7; "
            "border-radius: 6px; padding: 7px 14px; font-weight: 700; }"
        )
        btn_bili.clicked.connect(lambda: self._open_web_login("bilibili"))

        btn_dy = QPushButton("🎵 抖音一键扫码登录", self)
        btn_dy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dy.setStyleSheet(
            "QPushButton { background: #e11d48; color: #ffffff; border: 1px solid #e11d48; "
            "border-radius: 6px; padding: 7px 14px; font-weight: 700; }"
        )
        btn_dy.clicked.connect(lambda: self._open_web_login("douyin"))

        btn_import = QPushButton("📂 导入 cookies.txt", self)
        btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_import.clicked.connect(self._import_cookie_file)

        btn_row.addWidget(btn_bili, 1)
        btn_row.addWidget(btn_dy, 1)
        btn_row.addWidget(btn_import)
        root.addLayout(btn_row)

        # 备选：直接粘贴 Cookie 字符串
        lbl_paste = QLabel("备选：也可直接粘贴浏览器复制的 Cookie 字符串（自动识别并保存）：", self)
        lbl_paste.setObjectName("MutedLabel")
        root.addWidget(lbl_paste)
        self.txt_cookie = QPlainTextEdit(self)
        self.txt_cookie.setMaximumHeight(85)
        self.txt_cookie.setPlaceholderText("如：SESSDATA=xxx; bili_jct=xxx; 或抖音 sessionid=xxx; ttwid=xxx;")
        root.addWidget(self.txt_cookie)

        p_row = QHBoxLayout()
        btn_save_bili = QPushButton("存为 B站 Cookie", self)
        btn_save_bili.clicked.connect(lambda: self._save_pasted("bilibili.com"))
        btn_save_dy = QPushButton("存为 抖音 Cookie", self)
        btn_save_dy.clicked.connect(lambda: self._save_pasted("douyin.com"))
        btn_clear = QPushButton("🗑 清除登录态", self)
        btn_clear.setStyleSheet("QPushButton { color: #dc2626; }")
        btn_clear.clicked.connect(self._clear_all)
        btn_close = QPushButton("完成", self)
        btn_close.clicked.connect(self.accept)
        p_row.addWidget(btn_save_bili)
        p_row.addWidget(btn_save_dy)
        p_row.addStretch(1)
        p_row.addWidget(btn_clear)
        p_row.addWidget(btn_close)
        root.addLayout(p_row)

    def _refresh_status(self) -> None:
        st = get_auth_status(self.data_dir)
        b_txt = f"✓ 已登录 (UID: {st['bilibili_uid']})" if st["bilibili_logged_in"] else "未登录（可能触发 412 限流）"
        d_txt = f"✓ 已登录 ({st['douyin_cookie_count']} 项凭证)" if st["douyin_logged_in"] else "未登录（抖音链接需登录态）"
        self.lbl_status.setText(f"📺 B站状态：{b_txt}\n🎵 抖音状态：{d_txt}")

    def _open_web_login(self, platform: str) -> None:
        dlg = MayhemWebLoginDialog(self.data_dir, platform, parent=self)
        dlg.exec()
        self._refresh_status()

    def _import_cookie_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 Netscape cookies.txt 文件", "", "Cookie 文件 (*.txt);;所有文件 (*.*)")
        if not path:
            return
        loaded = load_netscape_cookies(path)
        if loaded:
            merge_cookies(get_auth_cookie_path(self.data_dir), loaded)
            self._refresh_status()

    def _save_pasted(self, domain: str) -> None:
        raw = self.txt_cookie.toPlainText().strip()
        if not raw:
            return
        items = parse_raw_cookie_header(raw, domain)
        if items:
            merge_cookies(get_auth_cookie_path(self.data_dir), items)
            self.txt_cookie.clear()
            self._refresh_status()

    def _clear_all(self) -> None:
        clear_auth_cookies(self.data_dir, "all")
        self._refresh_status()
