"""换肤 Overlay 防空注入、防双注入器抢 hook、句柄泄漏与防越界解压稳定性测试。"""
from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from dongxiuskin.core.logger import DongxiuSkinLogger
from dongxiuskin.core.overlay import DongxiuSkinOverlay


class TestSkinOverlayStability(unittest.TestCase):
    def _make_overlay(self, root: Path) -> DongxiuSkinOverlay:
        game_dir = root / "game"
        tools_dir = root / "tools"
        work_dir = root / "work"
        game_dir.mkdir(parents=True, exist_ok=True)
        tools_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        (tools_dir / "mod-tools.exe").write_bytes(b"fake")
        logger = DongxiuSkinLogger(root / "logs")
        return DongxiuSkinOverlay(game_dir, tools_dir, work_dir, logger, elevate=False)

    def test_inject_blocks_empty_overlay_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ov = self._make_overlay(Path(td))
            ov.overlay_dir.mkdir(parents=True, exist_ok=True)
            res = ov.dongxiuskin_inject(use_ltk=False, wait_timeout=0.3)
            self.assertFalse(res.ok)
            self.assertIn(".wad.client", res.message)

    def test_inject_stops_previous_injector_and_closes_log_on_popen_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ov = self._make_overlay(Path(td))
            wad = ov.overlay_dir / "DATA" / "FINAL" / "Champions" / "Ahri.wad.client"
            wad.parent.mkdir(parents=True, exist_ok=True)
            wad.write_bytes(b"wad")

            old_proc = MagicMock()
            old_proc.poll.return_value = None
            old_proc.pid = 12345
            ov._injector = old_proc

            with patch("dongxiuskin.core.overlay.subprocess.Popen", side_effect=OSError("spawn blocked")):
                res = ov.dongxiuskin_inject(use_ltk=False, wait_timeout=0.3)

            self.assertFalse(res.ok)
            self.assertIn("注入器启动失败", res.message)
            old_proc.terminate.assert_called_once()
            self.assertIsNone(ov._inject_log)
            self.assertIsNone(ov._injector)

    def test_stop_injector_also_cancels_prewarm_proc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ov = self._make_overlay(Path(td))
            prewarm = MagicMock()
            prewarm.poll.return_value = None
            ov._prewarm_proc = prewarm
            ov.dongxiuskin_stop_injector()
            prewarm.terminate.assert_called_once()

    def test_prepare_mod_blocks_zip_slip_entries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ov = self._make_overlay(root)
            zpath = root / "test.fantome"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("WAD/Ahri.wad.client", b"okwad")
                zf.writestr("../escape.txt", b"bad")
            pack = SimpleNamespace(
                path=zpath,
                meta=SimpleNamespace(skin_id=103001, name="AhriTest", author="a", description="d", version="1.0"),
            )
            target = ov.dongxiuskin_prepare_mod(pack)
            self.assertTrue((target / "WAD" / "Ahri.wad.client").exists())
            self.assertFalse((target.parent / "escape.txt").exists())


if __name__ == "__main__":
    unittest.main()
