from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_engine import DongxiuSkinMayhemEngine
from dongxiuskin.core.mayhem_video_extractor import VideoExtractionResult

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "mayhem"


def _make_temp_store(tmp_path: Path) -> DongxiuSkinMayhemDataStore:
    dst = tmp_path / "mayhem"
    dst.mkdir(parents=True, exist_ok=True)
    for fname in (
        "manifest.json",
        "augments.json",
        "items.json",
        "champions.json",
        "augment_items.json",
        "playstyles.json",
        "trending_playstyles.json",
        "synergy_rules.json",
    ):
        src = DATA_DIR / fname
        if src.exists():
            shutil.copy2(src, dst / fname)
    (dst / "custom_playstyles.json").write_text("{}", encoding="utf-8")
    return DongxiuSkinMayhemDataStore(dst)


def test_trending_playstyles_all_have_user_verified_flag() -> None:
    tp = json.loads((DATA_DIR / "trending_playstyles.json").read_text(encoding="utf-8"))
    total = 0
    for cid, routes in tp.items():
        assert isinstance(routes, list), f"champion {cid} routes should be list"
        for r in routes:
            total += 1
            assert "userVerified" in r, f"missing userVerified on {cid}:{r.get('name')}"
            assert isinstance(r["userVerified"], bool)
    assert total >= 290


def test_user_verified_playstyle_prioritized_in_sorting(tmp_path: Path) -> None:
    store = _make_temp_store(tmp_path)
    engine = DongxiuSkinMayhemEngine(store)
    cid = "157"  # 亚索（主库当前均为未核对）

    # Default trending routes for this champion are all userVerified=False
    before = engine.recommend_playstyles(cid, picked_ids=[])
    assert before and all(not s.user_verified for s in before)

    # Add a user-verified custom route
    store.add_custom_playstyle(
        cid,
        {
            "name": "我核对过的亚索路线",
            "coreAugments": ["老练狙神"],
            "coreItemIds": ["6676", "3031"],
            "coreItems": ["收集者", "无尽之刃"],
            "sourceUrl": "https://www.bilibili.com/video/BV1XCak6REWU",
            "userVerified": True,
        },
    )

    # 1) Without picked augments: user_verified must be first
    after_empty = engine.recommend_playstyles(cid, picked_ids=[])
    assert after_empty[0].user_verified is True
    assert after_empty[0].title == "我核对过的亚索路线"

    # 2) Even when picked augments match an unverified route, user_verified still ranks ahead
    any_aug_id = next(iter(store.augments.keys()))
    after_picked = engine.recommend_playstyles(cid, picked_ids=[any_aug_id])
    assert after_picked[0].user_verified is True
    assert after_picked[0].title == "我核对过的亚索路线"

    # 3) recommend_build active_style must pick user_verified route
    advice = engine.recommend_build(cid, picked_ids=[])
    assert advice.user_verified is True
    assert advice.archetype_label == "我核对过的亚索路线"

    # 4) Live library champion with imported verified routes (金克丝 222) also puts all verified first
    jinx_routes = engine.recommend_playstyles("222", picked_ids=[])
    seen_unverified = False
    verified_n = 0
    for s in jinx_routes:
        if s.user_verified:
            assert not seen_unverified, "user_verified route appeared after unverified route"
            verified_n += 1
        else:
            seen_unverified = True
    assert verified_n >= 3


def test_video_dialog_timeout_prompt_and_edit_save(tmp_path: Path) -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    store = _make_temp_store(tmp_path)
    engine = DongxiuSkinMayhemEngine(store)

    from dongxiuskin.gui.mayhem_video_dialog import MayhemVideoExtractDialog

    dlg = MayhemVideoExtractDialog(store, engine, "222")
    try:
        # 1) Timeout / LLM unavailable prompt keeps transcript and allows manual edit & save
        timeout_res = VideoExtractionResult(
            ok=False,
            source_url="https://www.bilibili.com/video/BV1XCak6REWU",
            title="老练狙神无限W金克丝",
            transcript_text="第一件傲岸，第二件大穿甲。",
            error="LLM 不可用或返回为空，已拒收并标记为可重试（禁止静默降级到正则）",
            error_code="llm_unavailable",
            retryable=True,
        )
        dlg._on_extracted(timeout_res)
        assert "90 秒" in dlg.lbl_status.text()
        assert "重试" in dlg.lbl_status.text()
        assert "第一件傲岸" in dlg.txt_transcript.toPlainText()
        assert dlg.btn_save.isEnabled() is True

        # 2) Unrecognized item typo must warn instead of silently dropping
        dlg.ed_name.setText("手动核对测试路线")
        dlg.ed_augs.setText("老练狙神")
        dlg.ed_items.setText("不存在的假装备XYZ")
        dlg._save_and_close()
        assert "未识别装备" in dlg.lbl_status.text()
        assert not (store.custom_playstyles.get("222") or [])

        # 3) Valid edited items & augments save cleanly with userVerified=True
        dlg.ed_augs.setText("老练狙神")
        dlg.ed_items.setText("收集者、无尽之刃")
        dlg._save_and_close()
        saved = store.custom_playstyles.get("222") or []
        assert len(saved) == 1
        assert saved[0]["userVerified"] is True
        assert saved[0]["name"] == "手动核对测试路线"
        assert len(saved[0]["coreItemIds"]) == 2
        assert saved[0]["coreAugments"] == ["老练狙神"]
    finally:
        dlg.close()
        app.processEvents()
