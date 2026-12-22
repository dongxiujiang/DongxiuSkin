"""L3 自动化全库完整性校验与 10 英雄口播原话对照审计门禁。

用法:
  python tests/verify_library_integrity.py [--path data/mayhem/trending_playstyles.json] [--strict-v2]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore  # noqa: E402
from dongxiuskin.core.mayhem_video_extractor import (  # noqa: E402
    _BANNED_NON_TEACH_AUTHORS,
    _ENTERTAINMENT_AUTHOR_BAN_RE,
    _MULTI_OVERVIEW_BAN_RE,
    _PRO_CLIP_TITLE_BAN_RE,
    _STARTER_GUARDIAN_ITEMS,
    is_item_available_in_aram_mayhem,
)

RANDOMIZER_AUGS = {"质变：棱彩阶", "质变：黄金阶", "质变：混沌", "潘多拉的盒子"}
AUDIT_HERO_IDS = ("157", "145", "23", "41", "22", "30", "222", "17", "81", "54")


def audit_library(tp_path: Path, strict_v2: bool = False) -> tuple[bool, dict[str, int], str]:
    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    if not tp_path.exists():
        return False, {"missing_file": 1}, f"❌ 文件不存在: {tp_path}"

    tp: dict[str, list[dict]] = json.loads(tp_path.read_text(encoding="utf-8"))
    violations = {
        "arena_items": 0,
        "starter_in_core": 0,
        "core_sit_overlap": 0,
        "cap0_without_rush": 0,
        "dup_names": 0,
        "randomizer_augs": 0,
        "banned_title_or_author": 0,
        "invalid_item_id": 0,
        "truncated_audio": 0,
    }
    detail_errors: list[str] = []
    total_cards = 0
    cards_with_sit = 0
    cards_with_stage = 0

    for cid, cards in tp.items():
        seen_names: set[str] = set()
        for c in (cards or []):
            total_cards += 1
            nm = str(c.get("name") or "").strip()
            if nm in seen_names:
                violations["dup_names"] += 1
                detail_errors.append(f"[dup_names] cid={cid} name={nm}")
            seen_names.add(nm)

            creator = str(c.get("creator") or "").strip()
            if creator in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(creator):
                violations["banned_title_or_author"] += 1
                detail_errors.append(f"[banned_author] cid={cid} creator={creator}")
            if _MULTI_OVERVIEW_BAN_RE.search(nm) or _PRO_CLIP_TITLE_BAN_RE.search(nm):
                violations["banned_title_or_author"] += 1
                detail_errors.append(f"[banned_title] cid={cid} name={nm}")

            augs = [str(a) for a in (c.get("coreAugments") or [])]
            if any(a in RANDOMIZER_AUGS for a in augs):
                violations["randomizer_augs"] += 1
                detail_errors.append(f"[randomizer_augs] cid={cid} name={nm} augs={augs}")

            core_ids = [str(i) for i in (c.get("coreItemIds") or [])]
            for iid in core_ids:
                if iid not in store.items:
                    violations["invalid_item_id"] += 1
                    detail_errors.append(f"[invalid_item_id] cid={cid} iid={iid}")
                    continue
                iname = str(store.items[iid].get("name") or "")
                if not is_item_available_in_aram_mayhem(store.items[iid]):
                    violations["arena_items"] += 1
                    detail_errors.append(f"[arena_items] cid={cid} item={iname}({iid})")
                if iid in _STARTER_GUARDIAN_ITEMS:
                    violations["starter_in_core"] += 1
                    detail_errors.append(f"[starter_in_core] cid={cid} item={iname}")

            sit_ids = {str(i) for i in (c.get("situationalItemIds") or [])}
            for opt in (c.get("situationalOptions") or []):
                if isinstance(opt, dict) and opt.get("itemId"):
                    sit_ids.add(str(opt["itemId"]))
            if sit_ids:
                cards_with_sit += 1
            if str(c.get("coreStageNote") or "").strip():
                cards_with_stage += 1

            overlap = set(core_ids) & sit_ids
            if overlap:
                violations["core_sit_overlap"] += 1
                detail_errors.append(f"[core_sit_overlap] cid={cid} name={nm} overlap={overlap}")

            if core_ids and core_ids[0] in ("3089", "3135") and any(i not in ("3089", "3135") for i in core_ids):
                ev_blob = " ".join([nm, str(c.get("coreStageNote") or "")] + [str(x) for x in (c.get("evidenceQuotes") or [])])
                if not re.search(r"(?:第一件|先出|裸出?|起手)[^，,。；;]{0,10}(?:帽子|大帽|死亡之帽|法穿|虚空之杖)", ev_blob):
                    violations["cap0_without_rush"] += 1
                    detail_errors.append(f"[cap0_without_rush] cid={cid} name={nm} core={core_ids}")

            if strict_v2:
                dur = float(c.get("durationSec") or 0)
                tdur = float(c.get("transcribedDurationSec") or 0)
                tsrc = str(c.get("transcriptSource") or "")
                # 允许片尾最长 28 秒纯音乐/黑屏无口播尾帧，但严禁 150s 一刀切截断（如 >180s 视频只转写 <=152s）
                if "asr" in tsrc and dur > 185 and 0 < tdur <= 153:
                    violations["truncated_audio"] += 1
                    detail_errors.append(f"[truncated_audio] cid={cid} name={nm} tdur={tdur}/{dur}s")

    lines = [
        f"# L3 方案库全量完整性与 10 英雄口播对照审计 ({tp_path.name})",
        f"- 覆盖英雄：`{len(tp)}/{len(store.champions)}` | 实证卡片总数：`{total_cards}` | 含看阵容可选装专区：`{cards_with_sit}` | 含出门/卖鞋节奏条：`{cards_with_stage}`",
        f"- 违规项统计：`{json.dumps(violations, ensure_ascii=False)}`",
    ]
    if detail_errors:
        lines.append("\n## 违规明细")
        lines.extend(f"- {e}" for e in detail_errors[:30])

    lines.extend([
        "\n## 10 大代表英雄（含亚索）固定必出 vs 看阵容可选 对照抽检表",
        "| 英雄 | 博主与平台 | 方案标题 | 出门/节奏 | ①~⑥ 固定必出成装 | 🔄 看阵容可选补装 | 加点 | 证据句摘要 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ])
    for cid in AUDIT_HERO_IDS:
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        for c in (tp.get(cid) or [])[:3]:
            core_names = [
                f"{idx+1}.{store.items.get(str(i), {}).get('name', i)}"
                for idx, i in enumerate(c.get("coreItemIds") or [])
            ]
            sit_txts = [
                f"{o.get('name')}({o.get('condition')})"
                for o in (c.get("situationalOptions") or [])
                if isinstance(o, dict)
            ]
            ev = "；".join(str(q) for q in (c.get("evidenceQuotes") or [])[:1])[:68]
            lines.append(
                f"| {cname}({cid}) | {c.get('platform','')}·{c.get('creator','')} | {c.get('name','')} | "
                f"{c.get('coreStageNote') or '-'} | {' → '.join(core_names)} | "
                f"{' / '.join(sit_txts) or '-'} | {c.get('skillOrder') or '(未提)'} | {ev} |"
            )

    from dongxiuskin.core.mayhem_engine import compute_hero_augment_coverage

    cov = compute_hero_augment_coverage(store, tp, top_n=12)
    yasuo_cov = (cov.get("per_hero") or {}).get("157") or {}
    lines.extend([
        "",
        "## 热门海克斯实证覆盖率（Top-12 S/A 口径 · 精确匹配）",
        f"- 英雄维度覆盖率：**{cov['heroes_with_cards']} / {cov['total_heroes']}**（{cov['hero_coverage_ratio']*100:.1f}%）",
        f"- 全英雄平均 Top-12 匹配率：仅必需符文 **{cov['avg_hot_augment_coverage_required_only_all']*100:.1f}%** | 含可选符文 **{cov['avg_hot_augment_coverage_with_optional_all']*100:.1f}%**",
        f"- 已有实证英雄平均 Top-12 匹配率：仅必需符文 **{cov['avg_hot_augment_coverage_required_only_covered']*100:.1f}%** | 含可选符文 **{cov['avg_hot_augment_coverage_with_optional_covered']*100:.1f}%**",
        f"- 亚索(157) Top-12 匹配：仅必需符文 **{yasuo_cov.get('matched_hot_required_count', 0)} / {yasuo_cov.get('top_hot_count', 12)}**（{yasuo_cov.get('hot_augment_coverage_required_only', 0.0)*100:.1f}%：{', '.join(yasuo_cov.get('matched_hot_required_augments') or []) or '无'}） | 含可选符文 **{yasuo_cov.get('matched_hot_count', 0)} / {yasuo_cov.get('top_hot_count', 12)}**（{yasuo_cov.get('hot_augment_coverage_with_optional', 0.0)*100:.1f}%：{', '.join(yasuo_cov.get('matched_hot_augments') or []) or '无'}）",
    ])

    ok = all(v == 0 for v in violations.values()) and total_cards > 0
    return ok, violations, "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", type=str, default=str(ROOT / "data" / "mayhem" / "trending_playstyles.json"))
    ap.add_argument("--strict-v2", action="store_true")
    args = ap.parse_args()

    ok, violations, report = audit_library(Path(args.path), strict_v2=args.strict_v2)
    print(report)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
