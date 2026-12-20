"""DongxiuSkin 30 轮深度优化专项回归测试（UI 几何、性能基准、多词搜索、快捷键、动态版本与线程清理）。"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from dongxiuskin.core.app import DongxiuSkinApp
from dongxiuskin.core.config import DongxiuSkinConfig
from dongxiuskin.core.library import DongxiuSkinLibrary
from dongxiuskin.gui.mayhem_page import _HeroCard
from dongxiuskin.gui.native_window import DongxiuSkinNativeWindow
from dongxiuskin.gui.widgets import SkinTableModel

ROOT = Path(__file__).resolve().parents[1]


class TestDongxiuSkinOptimizations(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_multi_token_search_and_o1_mark_downloaded(self) -> None:
        model = SkinTableModel()
        model.load_skins([
            {"skin_id": 157009, "name": "Nightbringer Yasuo", "champion": "Yasuo", "patch": "16.24", "size": 20480, "path": ""},
            {"skin_id": 99006, "name": "Star Guardian Lux", "champion": "Lux", "patch": "16.23", "size": 5600, "path": ""},
        ])
        # 空格分隔多关键词 AND 搜索
        n1, _ = model.apply_filter(keyword="yasuo nightbringer")
        self.assertEqual(n1, 1)
        self.assertEqual(model.skin_at(0)["skin_id"], 157009)
        n2, _ = model.apply_filter(keyword="lux 99006")
        self.assertEqual(n2, 1)
        # O(1) mark_downloaded 状态更新
        self.assertFalse(model.find_by_id(99006)["downloaded"])
        model.mark_downloaded(99006, True)
        self.assertTrue(model.find_by_id(99006)["downloaded"])
        # 主题切换同步刷新预缓存画刷
        model.set_theme("dark")
        self.assertIn("gold", model._brushes)

    def test_library_load_index_fast_path_performance(self) -> None:
        idx_path = ROOT / "data" / "dongxiuskin-library.json"
        if not idx_path.exists():
            self.skipTest("local index not present")
        lib = DongxiuSkinLibrary(ROOT / "skins", idx_path)
        t0 = time.perf_counter()
        skins = lib.load_index()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertGreater(len(skins), 1000)
        # 放宽上限防止 CI 抖动，但远优于未优化前的 76ms+ 路径构造瓶颈
        self.assertLess(elapsed_ms, 250.0)

    def test_native_window_shortcuts_reset_filter_dynamic_patches_and_mayhem_grid_geometry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dxs_opt_") as td:
            cfg = DongxiuSkinConfig.load()
            cfg.log_path = str(Path(td) / "opt.log")
            app = DongxiuSkinApp(config=cfg)
            app.library.skins = [
                {"skin_id": 157009, "name": "Nightbringer Yasuo", "champion": "Yasuo", "patch": "16.25", "size": 20480, "path": ""},
                {"skin_id": 99006, "name": "Star Guardian Lux", "champion": "Lux", "patch": "16.22", "size": 5600, "path": ""},
            ]
            win = DongxiuSkinNativeWindow(app)
            win._poll_timer.stop()
            win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            win.show()
            self._app.processEvents()
            try:
                # 1. 搜索框清除按钮与动态版本下拉
                self.assertTrue(win.edt_search.isClearButtonEnabled())
                patch_items = [win.cmb_patch.itemData(i) for i in range(win.cmb_patch.count())]
                self.assertIn("16.25", patch_items)
                self.assertEqual(patch_items[1], "16.25")  # 最新版本排第一

                # 2. 一键重置筛选
                win.edt_search.setText("nonexistent_xyz")
                win._apply_skin_filter()
                self.assertIn("重置筛选", win.lbl_skin_perf.text())
                win._reset_skin_filters()
                self.assertEqual(win.edt_search.text(), "")
                self.assertEqual(win.skin_model.rowCount(), 2)

                # 3. 快捷键焦点切换
                win._focus_active_search()
                self.assertEqual(win.stack.currentIndex(), 1)

                # 4. 海克斯英雄网格防抖与零纵向挤压校验
                self.assertEqual(win.mayhem_page._hero_search_timer.interval(), 120)
                self.assertEqual(win.mayhem_page._aug_search_timer.interval(), 80)
                self.assertNotIn("rgba(241,245,249,220)", win.mayhem_page.tbl_augs.styleSheet())
                win._switch_page(2)
                self._app.processEvents()
                cards = win.mayhem_page._grid_container.findChildren(_HeroCard)
                self.assertGreater(len(cards), 0)
                for card in cards[:14]:
                    self.assertEqual(card.height(), 132)
                    self.assertEqual(card.width(), 112)
                self.assertGreaterEqual(win.mayhem_page._grid_container.height(), 160)

                # 5. 运行记录页 deque 有界队列、过滤按钮高亮、搜索清除与防抖、Ctrl+F 聚焦
                self.assertEqual(win._log_entries.maxlen, 1000)
                self.assertTrue(win.edt_log_kw.isClearButtonEnabled())
                self.assertEqual(win._log_search_timer.interval(), 80)
                win._switch_page(3)
                win._set_log_filter("err")
                self.assertEqual(win._log_filter_btns["err"].property("active"), "true")
                self.assertEqual(win._log_filter_btns["all"].property("active"), "false")
                win._focus_active_search()
                self.assertEqual(win.stack.currentIndex(), 3)
            finally:
                win.close()

    def test_diagnostics_module_and_sona_switch_atomic_backup(self) -> None:
        from dongxiuskin.core.diagnostics import (
            collect_diagnostics,
            format_clean_target_label,
            format_diagnostics_text,
        )
        from dongxiuskin.core.sona_switch import DongxiuSkinSonaSwitch

        with tempfile.TemporaryDirectory(prefix="dxs_diag_") as td:
            root = Path(td)
            outside = Path("C:/Windows/Temp/fake_cache")
            self.assertEqual(format_clean_target_label(outside, root), str(outside))
            inside = root / "data" / "tmp.log"
            self.assertEqual(format_clean_target_label(inside, root), str(Path("data") / "tmp.log"))

            cfg = DongxiuSkinConfig(skin_library=str(root / "skins"), game_dir=str(root), log_path=str(root / "run.log"))
            app = DongxiuSkinApp(config=cfg)
            items = collect_diagnostics(app, (True, True, "ok"))
            self.assertEqual(len(items), 6)
            txt = format_diagnostics_text([i.as_tuple() for i in items])
            self.assertIn("管理员权限", txt)

            idx_js = root / "index.js"
            idx_js.write_text("const Rs={autoAcceptMatch:!0,benchNoCooldown:!0};", encoding="utf-8")
            sw = DongxiuSkinSonaSwitch(idx_js)
            ok, _ = sw.dongxiuskin_set("autoAcceptMatch", False)
            self.assertTrue(ok)
            self.assertTrue(sw.backup.exists())
            self.assertFalse(sw.dongxiuskin_read()["autoAcceptMatch"])
            self.assertTrue(sw.dongxiuskin_read()["benchNoCooldown"])

    def test_concurrent_atomic_write_and_logger_rotation_stress(self) -> None:
        import concurrent.futures
        import json
        from dongxiuskin.core.fsutil import atomic_write_json
        from dongxiuskin.core.logger import DongxiuSkinLogger

        with tempfile.TemporaryDirectory(prefix="dxs_stress_") as td:
            target = Path(td) / "shared.json"

            def _writer(wid: int) -> None:
                for step in range(10):
                    atomic_write_json(target, {"worker": wid, "step": step})

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(_writer, i) for i in range(6)]
                for f in futs:
                    f.result()
            final_obj = json.loads(target.read_text(encoding="utf-8"))
            self.assertIn("worker", final_obj)
            self.assertIn("step", final_obj)
            # 无残留 .tmp 临时文件
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

            logger = DongxiuSkinLogger(Path(td) / "stress.log", max_bytes=300, backup_count=2)
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                futs = [ex.submit(lambda i=i: [logger.info(f"t{i}-{j}-payload") for j in range(15)]) for i in range(4)]
                for f in futs:
                    f.result()
            self.assertTrue((Path(td) / "stress.log").exists())


if __name__ == "__main__":
    unittest.main()
