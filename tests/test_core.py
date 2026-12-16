"""DongxiuSkin 核心单元测试（皮肤包 / 皮肤库 / 日志 / WAD 音频哈希 / 中文映射）。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.audio import dongxiuskin_wad_path_hash
from dongxiuskin.core.i18n import (
    dongxiuskin_search_haystack,
    dongxiuskin_zh_champion,
    dongxiuskin_zh_skin,
)
from dongxiuskin.core.library import DongxiuSkinLibrary
from dongxiuskin.core.logger import DongxiuSkinLogger
from dongxiuskin.core.skinpack import DongxiuSkinPack


def _make_fantome(path: Path, name: str, wad_name: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META/info.json", json.dumps({"Name": name, "Author": "test", "Version": "1.0"}))
        zf.writestr(f"WAD/{wad_name}", b"RW\x03\x04fakewad")
    return path


class DongxiuSkinTestSkinPack(unittest.TestCase):
    def test_open_pack_and_extract_wads(self):
        with tempfile.TemporaryDirectory() as td:
            fp = _make_fantome(Path(td) / "157009.fantome", "Nightbringer Yasuo", "Yasuo.wad.client")
            pack = DongxiuSkinPack.open(fp)
            self.assertEqual(pack.meta.skin_id, 157009)
            self.assertEqual(pack.meta.champion, "Yasuo")
            out = pack.extract_wads(Path(td) / "out")
            self.assertEqual(len(out), 1)
            self.assertTrue(out[0].exists())


class DongxiuSkinTestLibrary(unittest.TestCase):
    def test_build_index(self):
        with tempfile.TemporaryDirectory() as td:
            _make_fantome(Path(td) / "157" / "157009.fantome", "Nightbringer Yasuo", "Yasuo.wad.client")
            lib = DongxiuSkinLibrary(td, index_path=Path(td) / "idx.json")
            skins = lib.scan()
            self.assertEqual(len(skins), 1)
            lib.save_index()
            loaded = lib.load_index()
            self.assertEqual(loaded[0]["skin_id"], 157009)
            self.assertEqual(loaded[0]["champion"], "Yasuo")

    def test_normalize_champion(self):
        self.assertEqual(DongxiuSkinLibrary.normalize_champion("KaiSa"), "Kaisa")
        self.assertEqual(DongxiuSkinLibrary.normalize_champion("Ahri"), "Ahri")


class DongxiuSkinTestLogger(unittest.TestCase):
    def test_emit(self):
        with tempfile.TemporaryDirectory() as td:
            log = DongxiuSkinLogger(Path(td) / "run.log")
            line = log.emit("game_detected", step=-1, state=0, code=0)
            self.assertIn("event=game_detected", line)
            self.assertEqual(len(log.tail()), 1)


class DongxiuSkinTestAudio(unittest.TestCase):
    def test_wad_path_hash_matches_riot_xxh64(self):
        self.assertEqual(
            f"{dongxiuskin_wad_path_hash('ASSETS/Sounds/Wwise2016/SFX/Characters/Yasuo/Skins/Base/Yasuo_Base_SFX_audio.bnk'):016x}",
            "27f4a7883928c597",
        )
        self.assertEqual(
            f"{dongxiuskin_wad_path_hash('ASSETS/Sounds/Wwise2016/VO/en_US/Characters/Yasuo/Skins/Skin09/Yasuo_Skin09_VO_audio.wpk'):016x}",
            "63fc900c382904ce",
        )


class DongxiuSkinTestI18n(unittest.TestCase):
    def test_zh_cn_mapping_readonly(self):
        self.assertEqual(dongxiuskin_zh_champion("Yasuo"), "亚索")
        self.assertEqual(dongxiuskin_zh_champion("Jinx.en_US"), "金克丝")
        self.assertEqual(dongxiuskin_zh_skin(157009, "Nightbringer Yasuo"), "黑夜使者 亚索")
        hay = dongxiuskin_search_haystack(157009, "Nightbringer Yasuo", "Yasuo")
        self.assertIn("黑夜使者", hay)
        self.assertIn("疾风剑豪", hay)
        self.assertIn("yasuo", hay)
        self.assertIn("157009", hay)


if __name__ == "__main__":
    unittest.main()
