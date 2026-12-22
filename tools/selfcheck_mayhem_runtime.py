from __future__ import annotations

import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_engine import DongxiuSkinMayhemEngine
from dongxiuskin.core.mayhem_ocr import DongxiuSkinMayhemOCR
from dongxiuskin.core.mayhem_tracker import DongxiuSkinMayhemTracker
from dongxiuskin.core.mayhem_video_extractor import (
    discover_local_gemini_config,
    has_video_extractor_runtime,
)
from dongxiuskin.gui.mayhem_overlay import DynamicBuildBarOverlay
from dongxiuskin.gui.mayhem_page import MayhemExplorerPage


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    store = DongxiuSkinMayhemDataStore(ROOT / "data" / "mayhem")
    engine = DongxiuSkinMayhemEngine(store)

    # 1. Champion recognition & LCU / game process
    procs = subprocess.check_output(["tasklist", "/FO", "CSV", "/NH"], text=True, errors="ignore")
    lcu_running = "LeagueClientUx.exe" in procs
    game_running = "League of Legends.exe" in procs
    tracker = DongxiuSkinMayhemTracker(store)
    live_state = None
    try:
        live_state = tracker.poll() if hasattr(tracker, "poll") else "no_poll"
    except Exception as exc:
        live_state = f"ERR:{exc}"

    # 2. Augment recognition (OCR backends + fuzzy matcher)
    ocr_info: dict[str, object] = {
        "has_winrt_ps1": (ROOT / "dongxiuskin" / "core" / "winrt_ocr_bridge.ps1").exists(),
    }
    try:
        import rapidocr_onnxruntime  # noqa: F401
        ocr_info["rapidocr_pkg"] = True
    except Exception as exc:
        ocr_info["rapidocr_pkg"] = f"ERR:{exc}"
    try:
        import mss  # noqa: F401
        ocr_info["mss_pkg"] = True
    except Exception as exc:
        ocr_info["mss_pkg"] = f"ERR:{exc}"
    try:
        scanner = DongxiuSkinMayhemOCR(engine)
        ocr_info["scanner_init"] = True
        ocr_info["ocr_backend"] = getattr(scanner, "backend_name", type(scanner).__name__)
        ocr_info["available"] = getattr(scanner, "available", None)
    except Exception as exc:
        ocr_info["scanner_init"] = f"ERR:{exc}"

    samples = ["老练狙神", "老练狙申", "珠光护手", "珠光护干", "升级：无尽之刃"]
    match_res = []
    for s in samples:
        m = engine.match_augment_text(s)
        match_res.append({"input": s, "matched": m.name if m else None, "conf": round(m.confidence, 3) if m else 0})

    # 3. Overlay display (real desktop show)
    ov = DynamicBuildBarOverlay(store)
    advice_unv = engine.recommend_build("222", picked_ids=[])
    ov.update_build(advice_unv, 0, len(advice_unv.playstyles))
    ov.show()
    app.processEvents()
    ov_info = {
        "visible": ov.isVisible(),
        "size": [ov.width(), ov.height()],
        "champ_lbl": ov.lbl_champ.text(),
        "sit_lbl": ov.lbl_situational.text(),
        "items_count": len(advice_unv.items),
        "user_verified": advice_unv.user_verified,
    }
    ov.close()

    # 4. MayhemExplorerPage real desktop render
    page = MayhemExplorerPage(
        store,
        True,
        on_toggle_overlay=lambda _v: None,
        on_check_update=lambda: None,
        on_install_ocr=lambda: None,
        on_preview_overlay=lambda _cid: None,
        get_current_champion_id=lambda: 222,
    )
    page.show()
    app.processEvents()
    page_info = {"visible": page.isVisible(), "size": [page.width(), page.height()]}
    page.close()
    app.processEvents()

    # 5. Video dialog runtime deps
    rt = has_video_extractor_runtime()
    llm_cfg = discover_local_gemini_config()

    out = {
        "store": {
            "champions": len(store.champions),
            "augments": len(store.augments),
            "items": len(store.items),
            "trending_champs": len(store.trending_playstyles),
            "trending_routes": sum(len(v) for v in store.trending_playstyles.values()),
            "custom_routes": sum(len(v) for v in store.custom_playstyles.values()),
        },
        "champion_recog": {
            "lcu_running": lcu_running,
            "game_running": game_running,
            "live_state": str(live_state)[:140],
        },
        "augment_recog": {
            "ocr": ocr_info,
            "matcher_samples": match_res,
        },
        "overlay": ov_info,
        "mayhem_page": page_info,
        "video_dialog_rt": rt,
        "local_llm_cfg": {
            "found": bool(llm_cfg),
            "model": (llm_cfg or {}).get("model"),
            "url": (llm_cfg or {}).get("api_url"),
        },
    }
    print(json.dumps(out, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
