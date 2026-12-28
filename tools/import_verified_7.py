from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]


def main() -> None:
    tp_path = ROOT / "data" / "mayhem" / "trending_playstyles.json"
    champs = json.loads((ROOT / "data" / "mayhem" / "champions.json").read_text("utf-8"))
    name_to_cid = {str(v.get("name")): str(k) for k, v in champs.items()}

    raw_before = tp_path.read_bytes()
    sha_before = hashlib.sha256(raw_before.replace(b"\r\n", b"\n")).hexdigest()[:16]
    ts = time.strftime("%Y%m%d_%H%M%S")
    bak_path = ROOT / "data" / "mayhem" / "candidates" / f"trending_playstyles_live_backup_{ts}.json"
    bak_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(tp_path, bak_path)

    tp: dict[str, list[dict[str, Any]]] = json.loads(raw_before.decode("utf-8"))
    total_before = sum(len(v) for v in tp.values())

    sp = ROOT / "data" / "mayhem" / "candidates" / "staged_pipeline"
    sources = [
        ("rand5", sp / "rand5_BV1bbygzuEyR.json"),
        ("rand10", sp / "_dialog_replay_archive_DO_NOT_IMPORT" / "rand10_BV1XCak6REWU.json"),
        ("rand10", sp / "_dialog_replay_archive_DO_NOT_IMPORT" / "rand10_BV1CbTv6dEoq.json"),
        ("rand10", sp / "_dialog_replay_archive_DO_NOT_IMPORT" / "rand10_BV1pqY16nEJ6.json"),
        ("rand10", sp / "_dialog_replay_archive_DO_NOT_IMPORT" / "rand10_BV1nbgb6GEbd.json"),
        ("rand10", sp / "_dialog_replay_archive_DO_NOT_IMPORT" / "rand10_BV1gUnf6TE3Q.json"),
    ]

    report: list[dict[str, Any]] = []
    for batch, f in sources:
        d = json.loads(f.read_text("utf-8"))
        bvid = str(d["video_id"])
        cname = str(d["champion_name"])
        cid = name_to_cid[cname]
        author = str(d.get("author") or "")
        src_url = f"https://www.bilibili.com/video/{bvid}"
        rts = [
            r
            for r in ((d.get("stage5_route_extractions_final") or {}).get("routes") or [])
            if r.get("status") == "passed"
        ]
        lst = tp.setdefault(cid, [])
        for r in rts:
            rid = int(r.get("route_id") or 1)
            style_title = str(r.get("style_title") or r.get("catalog_title") or d.get("title") or bvid).strip()

            existing = None
            for item in lst:
                urls = str(item.get("sourceUrl") or "") + " " + " ".join(str(u) for u in (item.get("sourceUrls") or []))
                if bvid in urls:
                    if len(rts) == 1 or item.get("id") == f"bili_verified_{bvid}_r{rid}" or item.get("name") == style_title:
                        existing = item
                        break

            if existing is not None:
                existing["userVerified"] = True
                report.append(
                    {
                        "action": "UPDATED_FLAG_ONLY",
                        "batch": batch,
                        "bvid": bvid,
                        "cid": cid,
                        "champion": cname,
                        "id": existing.get("id"),
                        "name": existing.get("name"),
                        "coreItems": existing.get("coreItems") or [],
                        "coreAugments": existing.get("coreAugments") or [],
                    }
                )
                continue

            core_items_raw = r.get("core_items") or []
            core_ids = [str(x.get("item_id")) for x in core_items_raw if isinstance(x, dict) and x.get("item_id")]
            core_names = [str(x.get("name")) for x in core_items_raw if isinstance(x, dict) and x.get("name")]

            req_augs: list[str] = []
            for grp in (r.get("required_augment_groups_names") or []):
                for a in (grp if isinstance(grp, list) else [grp]):
                    if a and str(a) not in req_augs:
                        req_augs.append(str(a))

            sit_opts: list[dict[str, str]] = []
            sit_ids: list[str] = []
            for o in (r.get("situational_options") or []):
                if isinstance(o, dict) and o.get("item_id"):
                    oid = str(o["item_id"])
                    sit_ids.append(oid)
                    sit_opts.append(
                        {
                            "itemId": oid,
                            "name": str(o.get("name") or ""),
                            "condition": str(o.get("condition") or ""),
                        }
                    )

            slot_choices: list[dict[str, Any]] = []
            for sc in (r.get("core_slot_choices") or []):
                if isinstance(sc, dict):
                    slot_choices.append(
                        {
                            "slotIndex": int(sc.get("slot_index", sc.get("slotIndex", 0))),
                            "altItemId": str(sc.get("alt_item_id") or sc.get("altItemId") or ""),
                            "altName": str(sc.get("alt_name") or sc.get("altName") or ""),
                            "condition": str(sc.get("condition") or ""),
                        }
                    )

            rc_raw = r.get("route_condition")
            if isinstance(rc_raw, dict):
                rc_text = str(rc_raw.get("text") or "").strip()
            else:
                rc_text = str(rc_raw or "").strip()
            aug_cond = str(r.get("augment_condition_text") or "").strip()
            summary_txt = rc_text or aug_cond or style_title

            entry_id = f"bili_verified_{bvid}_r{rid}" if len(rts) > 1 else f"bili_verified_{bvid}"
            entry = {
                "id": entry_id,
                "name": style_title,
                "platform": "B站实证",
                "hotTag": "已核对套路",
                "summary": summary_txt,
                "coreAugments": req_augs,
                "optionalAugments": [],
                "coreItemIds": core_ids,
                "coreItems": core_names,
                "coreSlotChoices": slot_choices,
                "coreStageNote": str(r.get("core_stage_note") or ""),
                "situationalItemIds": sit_ids,
                "situationalOptions": sit_opts,
                "skillOrder": str(r.get("skill_order") or ""),
                "skillTip": "",
                "whenToUse": rc_text or aug_cond,
                "whenNotToUse": "",
                "sourceUrl": src_url,
                "sourceUrls": [src_url],
                "creator": author,
                "creators": [author] if author else [],
                "creatorCount": 1 if author else 0,
                "timeRange": str(r.get("time_range") or ""),
                "orderIncomplete": bool(r.get("build_incomplete")),
                "prerequisiteTags": [aug_cond] if aug_cond else [],
                "userVerified": True,
            }
            lst.insert(0, entry)
            report.append(
                {
                    "action": "IMPORTED_NEW",
                    "batch": batch,
                    "bvid": bvid,
                    "cid": cid,
                    "champion": cname,
                    "id": entry_id,
                    "name": style_title,
                    "coreItems": core_names,
                    "coreAugments": req_augs,
                }
            )

    tp_path.write_text(json.dumps(tp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sha_after = hashlib.sha256(tp_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]
    total_after = sum(len(v) for v in tp.values())
    verified_count = sum(1 for v in tp.values() for x in v if x.get("userVerified") is True)
    out = {
        "backup": str(bak_path.relative_to(ROOT)),
        "sha_before": sha_before,
        "sha_after": sha_after,
        "total_before": total_before,
        "total_after": total_after,
        "verified_count": verified_count,
        "items": report,
    }
    rep_p = ROOT / "data" / "mayhem" / "candidates" / "verified_import_report.json"
    rep_p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
