from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_video_extractor import (
    DongxiuSkinMayhemVideoExtractor,
    build_creator_playstyle_entries,
    evaluate_extraction_stability,
)


def _load_llm_config() -> dict[str, str]:
    cfg_p = ROOT / "config.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
    if cfg.get("mayhem_llm_api_key") and cfg.get("mayhem_llm_api_url"):
        return {
            "provider": str(cfg.get("mayhem_llm_provider") or "gemini"),
            "api_url": str(cfg.get("mayhem_llm_api_url") or ""),
            "api_key": str(cfg.get("mayhem_llm_api_key") or ""),
            "model": str(cfg.get("mayhem_llm_model") or "gemini-3.8-flash"),
        }
    return {
        "provider": "gemini",
        "api_url": "http://127.0.0.1:8081/v1",
        "api_key": "local-gemini",
        "model": "gemini-3.8-flash",
    }


def main() -> None:
    out_p = ROOT / "data" / "mayhem" / "candidates" / "v5_regression_out.json"
    out_p.parent.mkdir(parents=True, exist_ok=True)
    store = DongxiuSkinMayhemDataStore(ROOT / "data" / "mayhem")
    store.load_local()
    extractor = DongxiuSkinMayhemVideoExtractor(store)
    llm_cfg = _load_llm_config()

    report: dict = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "llm_model": llm_cfg.get("model"), "videos": {}}

    for bvid, pub_date in [("BV1QJUYzEEgJ", "2026-12-18"), ("BV1r8xt62E8h", "2026-12-15")]:
        cache_p = ROOT / "data" / "mayhem" / "media_evidence_cache" / f"{bvid}.json"
        if not cache_p.exists():
            report["videos"][bvid] = {"error": f"cache not found: {cache_p}"}
            continue
        ev = json.loads(cache_p.read_text(encoding="utf-8"))
        runs = []
        cards_per_run = []
        for r_idx in (1, 2):
            res = extractor.analyze_text(
                title=str(ev.get("title") or ""),
                transcript=str(ev.get("spoken_transcript") or ev.get("transcript_text") or ""),
                description=str(ev.get("description") or ""),
                author_notes=str(ev.get("author_notes") or ""),
                spoken_transcript=str(ev.get("spoken_transcript") or ""),
                transcribed_duration_sec=float(ev.get("transcribed_duration_sec") or 0.0),
                champion_id_hint=str(ev.get("champion_id") or ""),
                source_url=str(ev.get("source_url") or f"https://www.bilibili.com/video/{bvid}"),
                platform=str(ev.get("platform") or "B站视频实证"),
                video_id=bvid,
                author=str(ev.get("author") or ""),
                creator_fans=int(ev.get("creator_fans") or 0),
                views=int(ev.get("views") or 0),
                duration_sec=int(ev.get("duration_sec") or 0),
                transcript_source=str(ev.get("transcript_source") or "asr"),
                burned_in_ocr=str(ev.get("burned_in_ocr") or ""),
                published_date=pub_date,
                llm_config=llm_cfg,
            )
            entries = build_creator_playstyle_entries([res]) if res.ok else []
            cards_per_run.append(entries)
            runs.append({
                "run": r_idx,
                "ok": res.ok,
                "error": res.error,
                "error_code": res.error_code,
                "planned_routes": res.planned_routes,
                "isolated_short_builds": res.isolated_short_builds,
                "route_discrepancy_log": res.route_discrepancy_log,
                "entries": [
                    {
                        "name": e.get("name"),
                        "timeRange": e.get("timeRange"),
                        "coreAugments": e.get("coreAugments"),
                        "requiredAugmentGroups": e.get("requiredAugmentGroups"),
                        "augmentConditionText": e.get("augmentConditionText"),
                        "routeCondition": e.get("routeCondition"),
                        "isUniversalRoute": e.get("isUniversalRoute"),
                        "coreItems": e.get("coreItems"),
                        "coreSlotChoices": e.get("coreSlotChoices"),
                        "situationalOptions": e.get("situationalOptions"),
                        "skillOrder": e.get("skillOrder"),
                        "publishDate": e.get("publishDate"),
                    }
                    for e in entries
                ],
            })
        stab = evaluate_extraction_stability(cards_per_run[0], cards_per_run[1]) if (cards_per_run[0] or cards_per_run[1]) else {"stable": False, "reason": "both_rejected"}
        report["videos"][bvid] = {"runs": runs, "stability": stab}

    out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("DONE", out_p)


if __name__ == "__main__":
    main()
