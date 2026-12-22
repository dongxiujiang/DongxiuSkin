from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_staged_extractor import StagedMayhemVideoPipeline
from dongxiuskin.core.mayhem_video_extractor import discover_local_gemini_config

TARGETS = [
    ("BV1QJUYzEEgJ", "2026-12-18"),
    ("BV1ga1az6ELj", "2026-12-12"),
    ("BV1r8xt62E8h", "2026-11-02"),
]


def _load_llm_config() -> dict[str, str]:
    cfg = discover_local_gemini_config()
    if cfg and cfg.get("api_url") and cfg.get("api_key"):
        return cfg
    return {
        "provider": "gemini",
        "api_url": "http://127.0.0.1:8081",
        "api_key": "local-gemini",
        "model": "gemini-3.8-flash",
    }


def _find_cached_publish_date(bvid: str, fallback: str) -> str:
    cand_dir = ROOT / "data" / "mayhem" / "candidates"
    for p in cand_dir.glob("*.json"):
        try:
            txt = p.read_text(encoding="utf-8")
            if bvid not in txt:
                continue
            obj = json.loads(txt)
            # Walk shallowly for matching bvid + publishDate
            stack = [obj]
            while stack:
                cur = stack.pop()
                if isinstance(cur, dict):
                    vid = str(cur.get("video_id") or cur.get("bvid") or cur.get("sourceUrl") or "")
                    if bvid in vid and cur.get("publishDate"):
                        return str(cur["publishDate"])
                    for v in cur.values():
                        if isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(cur, list):
                    stack.extend(cur)
        except Exception:
            continue
    return fallback


def _file_sha256_lf(p: Path) -> str:
    data = p.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()[:16]


def main() -> None:
    out_dir = ROOT / "data" / "mayhem" / "candidates" / "staged_pipeline"
    out_dir.mkdir(parents=True, exist_ok=True)
    log_p = out_dir / "run.log"

    def log(msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        with log_p.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    log_p.write_text("", encoding="utf-8")
    live_p = ROOT / "data" / "mayhem" / "trending_playstyles.json"
    sha_before = _file_sha256_lf(live_p)
    log(f"START live_sha_before={sha_before}")

    store = DongxiuSkinMayhemDataStore(ROOT / "data" / "mayhem")
    store.load_local()
    llm_cfg = _load_llm_config()
    pipeline = StagedMayhemVideoPipeline(store, llm_cfg)

    summary: dict = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "llm_model": llm_cfg.get("model"),
        "live_sha_before": sha_before,
        "results": {},
    }

    for bvid, fb_date in TARGETS:
        cache_p = ROOT / "data" / "mayhem" / "media_evidence_cache" / f"{bvid}.json"
        if not cache_p.exists():
            log(f"MISSING cache for {bvid}")
            summary["results"][bvid] = {"error": "cache_missing"}
            continue
        ev = json.loads(cache_p.read_text(encoding="utf-8"))
        pub_date = _find_cached_publish_date(bvid, fb_date)
        log(f"RUNNING {bvid} (pub_date={pub_date}, title={ev.get('title','')[:40]})")
        save_p = out_dir / f"{bvid}.json"
        res = pipeline.run_on_cached_evidence(ev, publish_date=pub_date, save_path=save_p)
        log(
            f"DONE {bvid} elapsed={res['elapsed_sec']}s admitted={res['stage2_admission']['admitted']} "
            f"cat={res['stage2_admission']['category']}"
        )
        s5f = res.get("stage5_route_extractions_final") or {}
        s6f = (res.get("stage6_omission_audit_final") or {}).get("llm_audit") or {}
        summary["results"][bvid] = {
            "saved_path": str(save_p.relative_to(ROOT)),
            "elapsed_sec": res["elapsed_sec"],
            "publish_date": res["publish_date"],
            "admitted": res["stage2_admission"]["admitted"],
            "category": res["stage2_admission"]["category"],
            "node_count": (res["stage3_timeline_nodes"] or {}).get("node_count", 0),
            "catalog_route_count": (res["stage4_route_catalog"] or {}).get("route_count", 0),
            "passed_count": s5f.get("passed_count", 0),
            "incomplete_passed_count": s5f.get("incomplete_passed_count", 0),
            "isolated_count": s5f.get("isolated_count", 0),
            "rejected_count": s5f.get("rejected_count", 0),
            "repair_triggered": bool((res.get("stage6_repair_round") or {}).get("triggered")),
            "final_audit_pass": s6f.get("audit_pass"),
        }

    sha_after = _file_sha256_lf(live_p)
    summary["live_sha_after"] = sha_after
    summary["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (out_dir / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"ALL_DONE live_sha_after={sha_after}")


if __name__ == "__main__":
    main()
