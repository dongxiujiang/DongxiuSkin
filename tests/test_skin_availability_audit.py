"""启动期皮肤可用性检查、客户端可见过滤与大体积皮肤提醒单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dongxiuskin.core.app import DongxiuSkinApp, DongxiuSkinAppState
from dongxiuskin.core.library import DongxiuSkinLibrary


class TestSkinAvailabilityAudit(unittest.TestCase):
    def test_audit_filters_missing_empty_and_flags_large_skins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            normal_file = root / "normal.fantome"
            large_file = root / "large.fantome"
            empty_file = root / "empty.fantome"
            missing_file = root / "missing.fantome"
            normal_file.write_bytes(b"a" * 1024)
            large_file.write_bytes(b"b" * 4096)
            empty_file.write_bytes(b"")

            lib = DongxiuSkinLibrary(root, index_path=root / "idx.json")
            lib.skins = [
                {"skin_id": 103001, "name": "普通阿狸", "path": str(normal_file)},
                {"skin_id": 103002, "name": "超大阿狸", "path": str(large_file)},
                {"skin_id": 103003, "name": "空文件阿狸", "path": str(empty_file)},
                {"skin_id": 103004, "name": "缺失阿狸", "path": str(missing_file)},
            ]
            rep = lib.audit_availability(large_threshold_bytes=2048)

            self.assertEqual(rep["total"], 4)
            self.assertEqual(rep["available_count"], 2)
            self.assertEqual(rep["unavailable_count"], 2)
            self.assertEqual(rep["available_skin_ids"], [103001, 103002])
            self.assertEqual(rep["large_skin_ids"], [103002])
            self.assertEqual(len(lib.usable_skins()), 2)
            self.assertEqual(lib.skins[2]["unavailable_reason"], "empty_file")
            self.assertEqual(lib.skins[3]["unavailable_reason"], "file_missing")

    def test_bridge_state_exposes_only_usable_skins_and_large_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ok_file = root / "ok.fantome"
            big_file = root / "big.fantome"
            ok_file.write_bytes(b"x" * 100)
            big_file.write_bytes(b"y" * (52 * 1024 * 1024))

            app = DongxiuSkinApp.__new__(DongxiuSkinApp)
            app.library = DongxiuSkinLibrary(root, index_path=root / "idx.json")
            app.library.skins = [
                {"skin_id": 157001, "name": "可用亚索", "path": str(ok_file)},
                {"skin_id": 157002, "name": "大体积亚索", "path": str(big_file)},
                {"skin_id": 157003, "name": "缺失亚索", "path": str(root / "nope.fantome")},
            ]
            app.state = DongxiuSkinAppState()
            app.lcu = type("FakeLcu", (), {"connected": False})()
            app.logger = type("FakeLog", (), {"info": lambda *a, **k: None, "emit": lambda *a, **k: None})()

            app.dongxiuskin_audit_skins()
            bridge = app.dongxiuskin_bridge_state()

            self.assertEqual(bridge["available_skin_count"], 2)
            self.assertEqual(bridge["available_skin_ids"], [157001, 157002])
            self.assertEqual(bridge["large_skin_ids"], [157002])
            self.assertIn("大体积皮肤", bridge["large_skin_warning"])
            self.assertIn("大体积亚索", bridge["large_skin_warning"])


if __name__ == "__main__":
    unittest.main()
