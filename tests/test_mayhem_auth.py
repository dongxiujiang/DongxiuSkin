"""B站 / 抖音登录态过期检测、纯二维码渲染与警示横幅回归单测。"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from dongxiuskin.core.mayhem_auth import (
    AuthCookieItem,
    _parse_set_cookie_headers,
    build_cookie_header_for_domain,
    get_auth_cookie_path,
    get_auth_status,
    render_qr_matrix,
    save_netscape_cookies,
)


class TestMayhemAuthExpiryAndQr(unittest.TestCase):
    def test_guest_ttwid_not_treated_as_logged_in(self) -> None:
        now = int(time.time())
        with tempfile.TemporaryDirectory() as td:
            save_netscape_cookies(
                get_auth_cookie_path(td),
                [
                    AuthCookieItem(".douyin.com", True, "/", True, now + 86400 * 90, "ttwid", "guest_val"),
                    AuthCookieItem(".douyin.com", True, "/", True, now + 86400 * 90, "passport_csrf_token", "csrf_val"),
                ],
            )
            st = get_auth_status(td, now_ts=now)
            self.assertFalse(st["douyin_logged_in"])
            self.assertEqual(st["douyin_state"], "missing")
            self.assertEqual(st["alert_level"], "")

    def test_valid_expiring_soon_and_expired_states(self) -> None:
        now = int(time.time())
        with tempfile.TemporaryDirectory() as td:
            p = get_auth_cookie_path(td)
            # 1) 有效 (>24h)
            save_netscape_cookies(
                p,
                [
                    AuthCookieItem(".bilibili.com", True, "/", True, now + 86400 * 30, "SESSDATA", "ok_sess"),
                    AuthCookieItem(".douyin.com", True, "/", True, now + 86400 * 30, "sessionid", "ok_dy"),
                ],
            )
            st_ok = get_auth_status(td, now_ts=now)
            self.assertEqual(st_ok["bilibili_state"], "valid")
            self.assertEqual(st_ok["douyin_state"], "valid")
            self.assertTrue(st_ok["bilibili_logged_in"])
            self.assertTrue(st_ok["douyin_logged_in"])
            self.assertEqual(st_ok["alert_level"], "")

            # 2) 即将过期 (<24h)
            save_netscape_cookies(
                p,
                [
                    AuthCookieItem(".bilibili.com", True, "/", True, now + 3600 * 6, "SESSDATA", "soon_sess"),
                    AuthCookieItem(".douyin.com", True, "/", True, now + 86400 * 30, "sessionid", "ok_dy"),
                ],
            )
            st_soon = get_auth_status(td, now_ts=now)
            self.assertEqual(st_soon["bilibili_state"], "expiring_soon")
            self.assertTrue(st_soon["bilibili_logged_in"])
            self.assertTrue(st_soon["bilibili_expiring_soon"])
            self.assertEqual(st_soon["alert_level"], "expiring_soon")
            self.assertEqual(st_soon["alert_platform"], "bilibili")
            self.assertIn("小时", st_soon["alert_message"])

            # 3) 已过期 (<= now)
            save_netscape_cookies(
                p,
                [
                    AuthCookieItem(".bilibili.com", True, "/", True, now - 120, "SESSDATA", "dead_sess"),
                    AuthCookieItem(".bilibili.com", True, "/", True, now + 3600, "DedeUserID", "12345"),
                    AuthCookieItem(".douyin.com", True, "/", True, now + 86400 * 30, "sessionid", "ok_dy"),
                ],
            )
            st_exp = get_auth_status(td, now_ts=now)
            self.assertEqual(st_exp["bilibili_state"], "expired")
            self.assertFalse(st_exp["bilibili_logged_in"])
            self.assertTrue(st_exp["bilibili_expired"])
            self.assertEqual(st_exp["alert_level"], "expired")
            self.assertEqual(st_exp["alert_platform"], "bilibili")
            # build_cookie_header_for_domain 必须自动跳过已过期的 SESSDATA
            hdr = build_cookie_header_for_domain(td, "bilibili.com")
            self.assertNotIn("SESSDATA=dead_sess", hdr)

    def test_qr_matrix_and_set_cookie_parser(self) -> None:
        mat = render_qr_matrix("https://passport.bilibili.com/h5-app/passport/login/scan?qrcode_key=unit_test_123")
        self.assertIsNotNone(mat)
        self.assertEqual(mat.ndim, 2)
        self.assertEqual(mat.shape[0], mat.shape[1])
        self.assertGreaterEqual(mat.shape[0], 25)
        # 校验四周 2 格白边静区
        self.assertEqual(int(mat[0, 0]), 255)
        self.assertEqual(int(mat[-1, -1]), 255)

        parsed = _parse_set_cookie_headers([
            "SESSDATA=abc123; Domain=.bilibili.com; Path=/; Max-Age=15552000; HttpOnly; Secure",
            "DedeUserID=999888; Domain=.bilibili.com; Path=/; Expires=Wed, 21 Oct 2035 07:28:00 GMT",
        ])
        by_name = {c.name: c for c in parsed}
        self.assertIn("SESSDATA", by_name)
        self.assertIn("DedeUserID", by_name)
        self.assertGreater(by_name["SESSDATA"].expires, int(time.time()) + 86400 * 100)

    def test_gui_auth_alert_banner_and_qr_dialog_geometry(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
        from dongxiuskin.gui.mayhem_auth_dialog import MayhemQrLoginDialog
        from dongxiuskin.gui.mayhem_page import MayhemExplorerPage

        app = QApplication.instance() or QApplication([])
        data_dir = Path(__file__).resolve().parents[1] / "data" / "mayhem"
        store = DongxiuSkinMayhemDataStore(data_dir)
        page = MayhemExplorerPage(
            store=store,
            initial_enabled=False,
            on_toggle_overlay=lambda _v: None,
            on_check_update=lambda: None,
            on_install_ocr=lambda: None,
            on_preview_overlay=lambda _c: None,
            get_current_champion_id=lambda: 0,
        )
        # 模拟 B站已过期 -> 警示条与红色按钮均应显示
        page._apply_platform_auth_status({
            "bilibili_state": "expired",
            "bilibili_logged_in": False,
            "bilibili_expired": True,
            "bilibili_expiring_soon": False,
            "douyin_state": "valid",
            "douyin_logged_in": True,
            "douyin_expired": False,
            "douyin_expiring_soon": False,
            "alert_level": "expired",
            "alert_platform": "bilibili",
            "alert_message": "B站登录已过期，请重新扫码",
        })
        app.processEvents()
        self.assertFalse(page.auth_alert_bar.isHidden())
        self.assertIn("已过期", page.btn_platform_auth.text())
        page._dismiss_auth_alert()
        self.assertTrue(page.auth_alert_bar.isHidden())

        # 纯二维码弹窗默认宽度锁定 372px 且绝不展开网页容器
        dlg = MayhemQrLoginDialog(data_dir, "bilibili")
        app.processEvents()
        self.assertEqual(dlg.width(), 372)
        self.assertTrue(dlg._web_wrap.isHidden())
        dlg.close()
        page.shutdown()


if __name__ == "__main__":
    unittest.main()
