"""MayhemAuthLoginDialog - B站 / 抖音极简纯二维码扫码登录弹窗与过期态管理。

核心交互体验：
  1. B站：直连官方原生二维码接口 + OpenCV QRCodeEncoder 渲染，零网页加载，弹出即见清晰二维码；
     自动轮询扫码/确认/过期状态并保存完整 Set-Cookie 凭证。
  2. 抖音：后台静音隐藏 QWebEnginePage 加载官方登录框并仅抽取二维码图像，前台只展示干净的二维码卡片
     （绝不展示首页视频流、侧边栏与广告）；若触发安全滑块验证，提供底部小字入口供手动完成验证。
  3. 管理弹窗：清晰区分「有效 / 即将过期(<24h) / 已过期 / 未登录」，支持实时联网验活与一键续期。
"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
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
    format_remaining_duration,
    generate_bilibili_qrcode,
    get_auth_cookie_path,
    get_auth_status,
    load_douyin_local_storage,
    load_netscape_cookies,
    merge_cookies,
    parse_raw_cookie_header,
    poll_bilibili_qrcode,
    render_qr_matrix,
    save_douyin_local_storage,
    verify_auth_online,
)

PLATFORM_META = {
    "bilibili": {
        "title": "📱 B站扫码登录",
        "app_name": "B站手机 App",
        "accent": "#0284c7",
        "login_url": "https://passport.bilibili.com/login",
        "domain_key": "bilibili.com",
        "success_cookies": {"SESSDATA"},
        "hint": "打开 B站手机 App → 扫一扫下方二维码（仅展示二维码，扫码后自动关闭）",
    },
    "douyin": {
        "title": "🎵 抖音扫码登录",
        "app_name": "抖音手机 App",
        "accent": "#e11d48",
        "login_url": "https://www.douyin.com/",
        "domain_key": "douyin.com",
        "success_cookies": {"sessionid", "sessionid_ss", "sid_tt"},
        "hint": "打开 抖音手机 App → 扫一扫下方二维码（仅展示二维码，扫码后自动关闭）",
    },
}

_DOUYIN_QR_PROBE_JS = r"""
(() => {
  try {
    document.querySelectorAll('video').forEach(v => { try { v.muted = true; v.pause(); } catch (e) {} });

    // 1) 优先直取抖音官方扫码容器 #douyin_login_comp_scan_code_qrcode 内的二维码图
    const qrBox = document.querySelector('#douyin_login_comp_scan_code_qrcode');
    if (qrBox) {
      const qimg = qrBox.querySelector('img[aria-label="二维码"], img[src^="data:image/"], img');
      if (qimg) {
        const src = (qimg.getAttribute('src') || qimg.src || '').trim();
        if (src.startsWith('data:image/') && src.length > 200) {
          return JSON.stringify({ status: 'qr', data_url: src });
        }
        if (src.startsWith('http')) {
          return JSON.stringify({ status: 'qr_url', url: src });
        }
      }
    }

    // 2) 检查是否弹出滑块/安全验证
    const captchaEl = document.querySelector(
      'iframe[src*="verify"], iframe[src*="captcha"], #captcha_container, .captcha_verify_container, [class*="secsdk-captcha"]'
    );
    if (captchaEl) {
      const r = captchaEl.getBoundingClientRect();
      if (r.width > 80 && r.height > 80) {
        return JSON.stringify({ status: 'captcha' });
      }
    }

    // 3) 检查二维码状态文案
    const bodyTxt = (document.body && document.body.innerText) || '';
    if (bodyTxt.includes('二维码已失效') || bodyTxt.includes('二维码过期')) {
      const refreshBtn = Array.from(document.querySelectorAll('button, div, span')).find(
        el => el.children.length === 0 && /刷新|点击刷新|重新获取/.test((el.textContent || '').trim())
      );
      if (refreshBtn) {
        try { refreshBtn.click(); } catch (e) {}
      }
      return JSON.stringify({ status: 'expired' });
    }
    if (bodyTxt.includes('扫描成功') || bodyTxt.includes('请在手机上确认')) {
      return JSON.stringify({ status: 'scanned' });
    }

    // 4) 兜底按 aria-label="二维码" 匹配
    const ariaQr = document.querySelector('img[aria-label="二维码"]');
    if (ariaQr) {
      const src = (ariaQr.getAttribute('src') || ariaQr.src || '').trim();
      if (src.startsWith('data:image/') && src.length > 200) {
        return JSON.stringify({ status: 'qr', data_url: src });
      }
    }

    // 5) 若登录弹窗未自动弹出，主动点一次右上角“登录”按钮
    const hasModal = bodyTxt.includes('扫码登录');
    if (!hasModal) {
      const loginBtn = Array.from(document.querySelectorAll('button')).find(
        b => (b.innerText || '').trim() === '登录'
      );
      if (loginBtn) {
        try { loginBtn.click(); } catch (e) {}
        return JSON.stringify({ status: 'opening_modal' });
      }
    }
    return JSON.stringify({ status: 'loading' });
  } catch (e) {
    return JSON.stringify({ status: 'err', msg: String(e) });
  }
})();
"""


def _matrix_to_qpixmap(mat, target_px: int = 220) -> QPixmap:
    """将 OpenCV 二值灰度矩阵 (uint8 0/255) 转为清晰锐利的等比放大 QPixmap。"""
    import numpy as np

    arr = np.ascontiguousarray(mat, dtype=np.uint8)
    h, w = arr.shape[:2]
    qimg = QImage(arr.data, w, h, w, QImage.Format.Format_Grayscale8).copy()
    pm = QPixmap.fromImage(qimg)
    return pm.scaled(target_px, target_px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)


class MayhemQrLoginDialog(QDialog):
    """极简纯二维码扫码登录窗口（仅展示二维码，绝不展示无关网页内容）。"""

    _sig_bili_qr_ready = Signal(str, str, str)   # qr_url, qr_key, error
    _sig_bili_poll_res = Signal(int, str, object)  # code, msg, cookies_list
    _sig_dy_qr_bytes = Signal(bytes)

    def __init__(self, data_dir: Path | str, platform: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.platform = platform if platform in PLATFORM_META else "bilibili"
        self._meta = PLATFORM_META[self.platform]
        self._captured: dict[tuple[str, str, str], AuthCookieItem] = {}
        self._logged_in = False
        self._closed = False

        # B站轮询状态
        self._bili_qr_key = ""
        self._bili_poll_busy = False
        self._bili_timer = QTimer(self)
        self._bili_timer.setInterval(1600)
        self._bili_timer.timeout.connect(self._poll_bili_once)

        # 抖音后台隐藏提取状态
        self._dy_timer = QTimer(self)
        self._dy_timer.setInterval(750)
        self._dy_timer.timeout.connect(self._probe_douyin_qr)
        self._dy_last_qr_sig = ""
        self._dy_expanded = False
        self._web = None
        self._page = None
        self._profile = None

        self._sig_bili_qr_ready.connect(self._on_bili_qr_ready)
        self._sig_bili_poll_res.connect(self._on_bili_poll_res)
        self._sig_dy_qr_bytes.connect(self._on_dy_qr_bytes)

        self.setWindowTitle(self._meta["title"])
        self.setFixedWidth(372)
        self._build_ui()
        self._start_qr_flow()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        lbl_head = QLabel(self._meta["title"], self)
        lbl_head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_head.setStyleSheet(f"font-size: 15px; font-weight: 800; color: {self._meta['accent']};")
        lay.addWidget(lbl_head)

        self.lbl_tip = QLabel(self._meta["hint"], self)
        self.lbl_tip.setWordWrap(True)
        self.lbl_tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_tip.setStyleSheet("color: #475569; font-size: 11px;")
        lay.addWidget(self.lbl_tip)

        # 纯净居中白色二维码卡片（固定尺寸，绝不混入任何网页元素）
        qr_card = QFrame(self)
        qr_card.setFixedSize(252, 252)
        qr_card.setStyleSheet(
            "QFrame { background: #ffffff; border: 1.5px solid rgba(148,163,184,110); border-radius: 12px; }"
        )
        qr_lay = QVBoxLayout(qr_card)
        qr_lay.setContentsMargins(14, 14, 14, 14)
        qr_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_qr = QLabel("正在获取二维码…", qr_card)
        self.lbl_qr.setFixedSize(222, 222)
        self.lbl_qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_qr.setWordWrap(True)
        self.lbl_qr.setStyleSheet("border: none; background: #ffffff; color: #64748b; font-size: 12px; font-weight: 600;")
        qr_lay.addWidget(self.lbl_qr)
        lay.addWidget(qr_card, 0, Qt.AlignmentFlag.AlignCenter)

        self.lbl_status = QLabel(f"⏳ 正在生成 {self._meta['app_name']} 专属二维码…", self)
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(
            "color: #0369a1; background: rgba(14,165,233,18); border-radius: 6px; "
            "padding: 6px 10px; font-size: 11.5px; font-weight: 700;"
        )
        lay.addWidget(self.lbl_status)

        # 抖音隐藏静音 WebEngine 容器（默认完全隐藏，仅用户主动处理滑块验证时展开）
        self._web_wrap = QWidget(self)
        self._web_wrap_lay = QVBoxLayout(self._web_wrap)
        self._web_wrap_lay.setContentsMargins(0, 0, 0, 0)
        self._web_wrap.hide()
        lay.addWidget(self._web_wrap)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_refresh = QPushButton("🔄 刷新二维码", self)
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self._refresh_qr)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_refresh, 1)
        btn_row.addWidget(btn_cancel)
        lay.addLayout(btn_row)

        if self.platform == "douyin":
            self.btn_toggle_captcha = QPushButton("遇到安全滑块验证？点此展开验证页", self)
            self.btn_toggle_captcha.setFlat(True)
            self.btn_toggle_captcha.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_toggle_captcha.setStyleSheet("QPushButton { color: #64748b; font-size: 10.5px; text-decoration: underline; }")
            self.btn_toggle_captcha.clicked.connect(self._toggle_douyin_verify_view)
            lay.addWidget(self.btn_toggle_captcha, 0, Qt.AlignmentFlag.AlignCenter)

    def _set_status(self, text: str, level: str = "info") -> None:
        palette = {
            "info": ("#0369a1", "rgba(14,165,233,18)"),
            "warn": ("#b45309", "rgba(245,158,11,24)"),
            "ok": ("#047857", "rgba(16,185,129,22)"),
            "err": ("#b91c1c", "rgba(239,68,68,20)"),
        }
        fg, bg = palette.get(level, palette["info"])
        self.lbl_status.setText(text)
        self.lbl_status.setStyleSheet(
            f"color: {fg}; background: {bg}; border-radius: 6px; padding: 6px 10px; font-size: 11.5px; font-weight: 700;"
        )

    def _start_qr_flow(self) -> None:
        if self.platform == "bilibili":
            self._fetch_bili_qr()
        else:
            self._init_douyin_hidden_engine()

    def _refresh_qr(self) -> None:
        self._logged_in = False
        self.lbl_qr.setPixmap(QPixmap())
        self.lbl_qr.setText("正在刷新二维码…")
        if self.platform == "bilibili":
            self._bili_timer.stop()
            self._fetch_bili_qr()
        else:
            self._dy_last_qr_sig = ""
            self._set_status("⏳ 正在重新获取抖音登录二维码…", "info")
            if self._web is not None:
                self._web.setUrl(QUrl(self._meta["login_url"]))
            else:
                self._init_douyin_hidden_engine()

    # ---- B站纯原生 HTTP 二维码登录（零网页） ----

    def _fetch_bili_qr(self) -> None:
        self._set_status("⏳ 正在直连 B站生成二维码…", "info")
        self.btn_refresh.setEnabled(False)

        def _worker() -> None:
            try:
                res = generate_bilibili_qrcode(timeout=8.0)
                if not self._closed:
                    self._sig_bili_qr_ready.emit(res["url"], res["qrcode_key"], "")
            except Exception as exc:
                if not self._closed:
                    self._sig_bili_qr_ready.emit("", "", str(exc))

        threading.Thread(target=_worker, daemon=True, name="BiliQrGen").start()

    def _on_bili_qr_ready(self, qr_url: str, qr_key: str, error: str) -> None:
        self.btn_refresh.setEnabled(True)
        if error or not qr_url:
            self.lbl_qr.setText("获取失败")
            self._set_status(f"❌ 获取二维码失败：{error or '接口无返回'}", "err")
            return
        self._bili_qr_key = qr_key
        try:
            mat = render_qr_matrix(qr_url)
            if mat is None:
                raise RuntimeError("二维码编码返回空矩阵")
            self.lbl_qr.setPixmap(_matrix_to_qpixmap(mat, 220))
            self._set_status("📱 请打开 B站 App 扫一扫上方二维码", "info")
            self._bili_timer.start()
        except Exception as exc:
            self.lbl_qr.setText("渲染失败")
            self._set_status(f"❌ 二维码渲染失败：{exc}", "err")

    def _poll_bili_once(self) -> None:
        if self._closed or self._logged_in or self._bili_poll_busy or not self._bili_qr_key:
            return
        self._bili_poll_busy = True
        key = self._bili_qr_key

        def _worker() -> None:
            try:
                res = poll_bilibili_qrcode(key, timeout=8.0)
                if not self._closed:
                    self._sig_bili_poll_res.emit(res["code"], res["message"], res["cookies"])
            except Exception:
                pass
            finally:
                self._bili_poll_busy = False

        threading.Thread(target=_worker, daemon=True, name="BiliQrPoll").start()

    def _on_bili_poll_res(self, code: int, msg: str, cookies_obj: Any) -> None:
        if self._closed or self._logged_in:
            return
        if code == 86101:
            return  # 等待扫码
        if code == 86090:
            self._set_status("📲 已扫码！请在 B站手机端点击「确认登录」", "warn")
            return
        if code == 86038:
            self._bili_timer.stop()
            self._set_status("⏳ 二维码已过期，请点击下方「刷新二维码」", "err")
            return
        if code == 0:
            self._logged_in = True
            self._bili_timer.stop()
            items: list[AuthCookieItem] = list(cookies_obj or [])
            if items:
                merge_cookies(get_auth_cookie_path(self.data_dir), items)
                self._set_status("✅ B站登录成功！登录态已安全保存到本地", "ok")
                QTimer.singleShot(650, self.accept)
            else:
                self._logged_in = False
                self._set_status("⚠️ 扫码确认但未拿到会话凭证，请点击刷新重试", "err")

    # ---- 抖音静音隐藏 WebEngine 纯二维码抽取 ----

    def _init_douyin_hidden_engine(self) -> None:
        self._set_status("⏳ 正在后台加载抖音扫码二维码（已静音隐藏整页）…", "info")
        try:
            from PySide6.QtNetwork import QNetworkCookie, QNetworkProxyFactory
            from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript
            from PySide6.QtWebEngineWidgets import QWebEngineView

            QNetworkProxyFactory.setUseSystemConfiguration(False)
            self._profile = QWebEngineProfile(f"dxskin_qr_dy_{int(time.time())}", self)
            self._profile.setHttpUserAgent(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
            dy_saved_ls = (load_douyin_local_storage(self.data_dir).get("storage") or {})
            if dy_saved_ls:
                inj = QWebEngineScript()
                inj.setName("dxskin_dy_ls_restore")
                inj.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
                inj.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
                inj.setRunsOnSubFrames(False)
                inj.setSourceCode(
                    f"try {{ if (location.hostname.endsWith('douyin.com')) {{ const d = {json.dumps(dy_saved_ls, ensure_ascii=False)}; "
                    "for (const [k, v] of Object.entries(d)) { localStorage.setItem(k, v); } } } catch (e) {}"
                )
                self._profile.scripts().insert(inj)

            cookie_store = self._profile.cookieStore()
            ck_path = get_auth_cookie_path(self.data_dir)
            if ck_path.exists():
                for c in load_netscape_cookies(ck_path):
                    if "douyin.com" in c.domain.lower():
                        qc = QNetworkCookie(c.name.encode("utf-8"), c.value.encode("utf-8"))
                        qc.setDomain(c.domain)
                        qc.setPath(c.path or "/")
                        qc.setSecure(c.secure)
                        cookie_store.setCookie(qc, QUrl("https://www.douyin.com/"))
            cookie_store.cookieAdded.connect(self._on_douyin_cookie_added)
            cookie_store.loadAllCookies()

            # 使用 WA_DontShowOnScreen 离屏渲染完整布局（屏幕上完全不可见、静音），保证抖音 JS 正常生成二维码
            self._web = QWebEngineView()
            self._web.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            self._web.resize(1280, 800)
            self._page = QWebEnginePage(self._profile, self._web)
            self._page.setAudioMuted(True)
            self._web.setPage(self._page)
            self._web.show()
            self._web.setUrl(QUrl(self._meta["login_url"]))
            self._dy_timer.start()
        except Exception as exc:
            self.lbl_qr.setText("组件不可用")
            self._set_status(f"❌ 内置浏览器组件加载失败：{exc}", "err")

    def _toggle_douyin_verify_view(self) -> None:
        if self._web is None:
            return
        self._dy_expanded = not self._dy_expanded
        if self._dy_expanded:
            self._web.hide()
            self._web.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
            self._web.setParent(self._web_wrap)
            self._web.setFixedSize(760, 500)
            self._web_wrap_lay.addWidget(self._web)
            self._web.show()
            self.setFixedWidth(800)
            self._web_wrap.show()
            self.btn_toggle_captcha.setText("验证完成，收起网页仅看二维码")
        else:
            self._web_wrap_lay.removeWidget(self._web)
            self._web.hide()
            self._web.setParent(None)
            self._web.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            self._web.setMinimumSize(0, 0)
            self._web.setMaximumSize(16777215, 16777215)
            self._web.resize(1280, 800)
            self._web.show()
            self._web_wrap.hide()
            self.setFixedWidth(372)
            self.btn_toggle_captcha.setText("遇到安全滑块验证？点此展开验证页")
        self.adjustSize()

    def _probe_douyin_qr(self) -> None:
        if self._closed or self._logged_in or self._page is None:
            return
        self._page.runJavaScript(_DOUYIN_QR_PROBE_JS, self._on_douyin_js_result)

    def _on_douyin_js_result(self, raw_res: Any) -> None:
        if self._closed or self._logged_in:
            return
        if isinstance(raw_res, str):
            try:
                res = json.loads(raw_res)
            except Exception:
                return
        elif isinstance(raw_res, dict):
            res = raw_res
        else:
            return
        st = str(res.get("status") or "")
        if st == "captcha":
            self._set_status("⚠️ 抖音触发安全验证，请点击下方「展开验证页」手动完成", "warn")
            return
        if st == "scanned":
            self._set_status("📲 已扫码！请在抖音手机端点击「确认登录」", "warn")
            return
        if st == "expired":
            self._set_status("⏳ 二维码已过期，正在自动刷新…", "warn")
            return
        if st == "qr":
            durl = str(res.get("data_url") or "")
            if durl and durl != self._dy_last_qr_sig and "," in durl:
                self._dy_last_qr_sig = durl
                try:
                    raw = base64.b64decode(durl.split(",", 1)[1])
                    self._on_dy_qr_bytes(raw)
                except Exception:
                    pass
        elif st == "qr_url":
            qurl = str(res.get("url") or "")
            if qurl and qurl != self._dy_last_qr_sig:
                self._dy_last_qr_sig = qurl

                def _dl() -> None:
                    try:
                        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                        req = urllib.request.Request(
                            qurl,
                            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.douyin.com/"},
                        )
                        with opener.open(req, timeout=8.0) as resp:
                            raw = resp.read()
                        if raw and not self._closed:
                            self._sig_dy_qr_bytes.emit(raw)
                    except Exception:
                        pass

                threading.Thread(target=_dl, daemon=True, name="DyQrFetch").start()

    def _on_dy_qr_bytes(self, raw: bytes) -> None:
        if self._closed or not raw:
            return
        pm = QPixmap()
        if pm.loadFromData(raw) and not pm.isNull():
            scaled = pm.scaled(220, 220, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.lbl_qr.setPixmap(scaled)
            self._set_status("📱 请打开 抖音 App 扫一扫上方二维码", "info")

    def _on_douyin_cookie_added(self, qcookie) -> None:
        dom = bytes(qcookie.domain().encode("utf-8")).decode("utf-8", "replace").strip()
        if "douyin.com" not in dom.lower():
            return
        name = bytes(qcookie.name()).decode("utf-8", "replace").strip()
        val = bytes(qcookie.value()).decode("utf-8", "replace").strip()
        path = str(qcookie.path() or "/")
        exp_dt = qcookie.expirationDate()
        exp = int(exp_dt.toSecsSinceEpoch()) if exp_dt.isValid() else (int(time.time()) + 86400 * 60)
        self._captured[(dom.lower(), path, name)] = AuthCookieItem(
            domain=dom,
            include_subdomains=True,
            path=path,
            secure=bool(qcookie.isSecure()),
            expires=exp,
            name=name,
            value=val,
        )
        if name in self._meta["success_cookies"] and val and not self._logged_in:
            self._logged_in = True
            self._dy_timer.stop()
            self._set_status("✅ 抖音登录成功！正在保存本地凭证并关闭…", "ok")
            QTimer.singleShot(850, self._save_douyin_and_accept)

    def _save_douyin_and_accept(self) -> None:
        if self._captured:
            merge_cookies(get_auth_cookie_path(self.data_dir), self._captured.values())
        if self._page is not None and not self._closed:
            def _after_ls(raw_ls: Any) -> None:
                try:
                    kv = json.loads(raw_ls) if isinstance(raw_ls, str) else (raw_ls if isinstance(raw_ls, dict) else {})
                    if isinstance(kv, dict) and kv:
                        save_douyin_local_storage(self.data_dir, kv, verify_required=False)
                except Exception:
                    pass
                self.accept()

            self._page.runJavaScript(
                "(() => { try { const o = {}; for (let i = 0; i < localStorage.length; i++) { "
                "const k = localStorage.key(i); if (k) o[k] = localStorage.getItem(k); } return JSON.stringify(o); } "
                "catch (e) { return '{}'; } })()",
                _after_ls,
            )
            return
        self.accept()

    def _cleanup_hidden_web(self) -> None:
        self._closed = True
        self._bili_timer.stop()
        self._dy_timer.stop()
        if self._page is not None:
            try:
                self._page.setUrl(QUrl("about:blank"))
            except Exception:
                pass
        if self._web is not None:
            try:
                self._web.close()
                self._web.deleteLater()
            except Exception:
                pass
            self._web = None

    def closeEvent(self, event) -> None:
        self._cleanup_hidden_web()
        super().closeEvent(event)

    def accept(self) -> None:
        self._cleanup_hidden_web()
        super().accept()

    def reject(self) -> None:
        self._cleanup_hidden_web()
        super().reject()


# 向后兼容别名
MayhemWebLoginDialog = MayhemQrLoginDialog


class MayhemAuthManagerDialog(QDialog):
    """B站 / 抖音登录态一站式管理弹窗（纯二维码扫码 + 实时过期检测 + 导入/清除）。"""

    _sig_online_checked = Signal(object)

    def __init__(self, data_dir: Path | str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self._sig_online_checked.connect(self._apply_status_dict)
        self.setWindowTitle("🔑 B站 / 抖音登录态管理（本地存储，永不上传）")
        self.setMinimumWidth(580)
        self._build_ui()
        self._refresh_status(verify_online=True)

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

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_bili = QPushButton("📱 B站扫码登录（仅二维码）", self)
        btn_bili.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_bili.setStyleSheet(
            "QPushButton { background: #0284c7; color: #ffffff; border: 1px solid #0284c7; "
            "border-radius: 6px; padding: 7px 14px; font-weight: 700; }"
        )
        btn_bili.clicked.connect(lambda: self._open_qr_login("bilibili"))

        btn_dy = QPushButton("🎵 抖音扫码登录（仅二维码）", self)
        btn_dy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dy.setStyleSheet(
            "QPushButton { background: #e11d48; color: #ffffff; border: 1px solid #e11d48; "
            "border-radius: 6px; padding: 7px 14px; font-weight: 700; }"
        )
        btn_dy.clicked.connect(lambda: self._open_qr_login("douyin"))

        btn_dy_unlock = QPushButton("🔓 抖音滑块解锁（免重扫码）", self)
        btn_dy_unlock.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dy_unlock.setToolTip("若抖音已扫码但触发网页风控滑块，点此滑动一次即可持久化风控令牌（xmst/secsdk），无需重新掏手机扫码")
        btn_dy_unlock.clicked.connect(self._unlock_douyin_slider_once)

        btn_check = QPushButton("🔍 立即验活", self)
        btn_check.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_check.clicked.connect(lambda: self._refresh_status(verify_online=True))

        btn_import = QPushButton("📂 导入 cookies.txt", self)
        btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_import.clicked.connect(self._import_cookie_file)

        btn_row.addWidget(btn_bili, 1)
        btn_row.addWidget(btn_dy, 1)
        btn_row.addWidget(btn_dy_unlock)
        btn_row.addWidget(btn_check)
        btn_row.addWidget(btn_import)
        root.addLayout(btn_row)

        lbl_paste = QLabel("备选：也可直接粘贴浏览器复制的 Cookie 字符串（自动识别并保存）：", self)
        lbl_paste.setObjectName("MutedLabel")
        root.addWidget(lbl_paste)
        self.txt_cookie = QPlainTextEdit(self)
        self.txt_cookie.setMaximumHeight(80)
        self.txt_cookie.setPlaceholderText("如：SESSDATA=xxx; bili_jct=xxx; 或抖音 sessionid=xxx; sid_tt=xxx;")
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

    def _apply_status_dict(self, st: dict[str, Any]) -> None:
        b_state = str(st.get("bilibili_state") or "missing")
        d_state = str(st.get("douyin_state") or "missing")
        b_rem = format_remaining_duration(int(st.get("bilibili_remaining_sec") or 0))
        d_rem = format_remaining_duration(int(st.get("douyin_remaining_sec") or 0))
        uname = f" {st['bilibili_uname']}" if st.get("bilibili_uname") else ""
        uid_s = f" UID:{st['bilibili_uid']}" if st.get("bilibili_uid") else ""

        if b_state == "valid":
            b_txt = f"✅ 有效{uname}{uid_s}（剩余 {b_rem}）"
        elif b_state == "expiring_soon":
            b_txt = f"⏰ 即将过期{uname}{uid_s}（仅剩 {b_rem}，建议重新扫码续期）"
        elif b_state == "expired":
            b_txt = "❌ 登录已过期！请点击上方「B站扫码登录」重新扫码"
        else:
            b_txt = "未登录（可能触发 412 限流且无法拉取官方字幕）"

        if d_state == "valid":
            if st.get("douyin_verify_required"):
                d_txt = f"⚠️ 登录有效（剩余 {d_rem}），但待点上方「🔓 抖音滑块解锁」滑动1次解除网页风控（免重扫码）"
            elif st.get("douyin_antispider_ready"):
                d_txt = f"✅ 有效 · 已含风控令牌（剩余 {d_rem}）"
            else:
                d_txt = f"✅ 有效（剩余 {d_rem}）"
        elif d_state == "expiring_soon":
            d_txt = f"⏰ 即将过期（仅剩 {d_rem}，建议重新扫码续期）"
        elif d_state == "expired":
            d_txt = "❌ 登录已过期！请点击上方「抖音扫码登录」重新扫码"
        else:
            d_txt = "未登录（抖音博主主页抓取需登录态）"

        self.lbl_status.setText(f"📺 B站状态：{b_txt}\n🎵 抖音状态：{d_txt}")
        if st.get("alert_level") == "expired":
            self.lbl_status.setStyleSheet(
                "color: #b91c1c; background: rgba(239,68,68,18); border: 1px solid rgba(239,68,68,110); "
                "border-radius: 7px; padding: 8px 10px; font-size: 12px; font-weight: 700;"
            )
        elif st.get("alert_level") == "expiring_soon":
            self.lbl_status.setStyleSheet(
                "color: #b45309; background: rgba(245,158,11,22); border: 1px solid rgba(245,158,11,120); "
                "border-radius: 7px; padding: 8px 10px; font-size: 12px; font-weight: 700;"
            )
        else:
            self.lbl_status.setStyleSheet(
                "background: rgba(148,163,184,22); border-radius: 7px; padding: 8px 10px; font-size: 12px; font-weight: 600;"
            )

    def _refresh_status(self, verify_online: bool = False) -> None:
        self._apply_status_dict(get_auth_status(self.data_dir))
        if verify_online:
            def _bg() -> None:
                st = verify_auth_online(self.data_dir, timeout=6.0)
                try:
                    self._sig_online_checked.emit(st)
                except RuntimeError:
                    pass

            threading.Thread(target=_bg, daemon=True, name="AuthMgrVerify").start()

    def _open_qr_login(self, platform: str) -> None:
        dlg = MayhemQrLoginDialog(self.data_dir, platform, parent=self)
        dlg.exec()
        self._refresh_status(verify_online=True)

    def _unlock_douyin_slider_once(self) -> None:
        from ..core.mayhem_douyin_helper import unlock_douyin_verify_interactive

        self.lbl_status.setText("⏳ 正在打开抖音安全滑块解锁窗口（复用已有扫码登录态，滑动通过后自动保存并关闭）…")
        threading.Thread(
            target=lambda: (unlock_douyin_verify_interactive(self.data_dir), self._sig_online_checked.emit(verify_auth_online(self.data_dir))),
            daemon=True,
            name="DySliderUnlock",
        ).start()

    def _import_cookie_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 Netscape cookies.txt 文件", "", "Cookie 文件 (*.txt);;所有文件 (*.*)")
        if not path:
            return
        loaded = load_netscape_cookies(path)
        if loaded:
            merge_cookies(get_auth_cookie_path(self.data_dir), loaded)
            self._refresh_status(verify_online=True)

    def _save_pasted(self, domain: str) -> None:
        raw = self.txt_cookie.toPlainText().strip()
        if not raw:
            return
        items = parse_raw_cookie_header(raw, domain)
        if items:
            merge_cookies(get_auth_cookie_path(self.data_dir), items)
            self.txt_cookie.clear()
            self._refresh_status(verify_online=True)

    def _clear_all(self) -> None:
        clear_auth_cookies(self.data_dir, "all")
        self._refresh_status(verify_online=False)
