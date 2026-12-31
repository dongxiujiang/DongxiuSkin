"""海克斯大乱斗流派质量置信度评分、规则完整性守卫与多英雄合集路由分发模块。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


VALID_ROLE_KEYS = frozenset({
    "role:enchanter",
    "role:support",
    "role:tank",
    "role:bruiser",
    "role:adc",
    "role:mage",
    "role:assassin",
})


@dataclass(slots=True)
class BuildConfidenceReport:
    score: int
    grade: str
    reasons: list[str] = field(default_factory=list)


def score_build_confidence(build: dict[str, Any]) -> BuildConfidenceReport:
    """基于可核验证据对单条流派计算 0-100 确定性置信度评分。"""
    score = 100
    reasons: list[str] = []

    core_items = list(build.get("core_item_ids") or build.get("coreItemIds") or [])
    if len(core_items) < 3:
        score -= 40
        reasons.append(f"核心装不足3件({len(core_items)})")
    elif len(core_items) < 5:
        score -= 10
        reasons.append(f"核心装偏少({len(core_items)})")

    ev_quotes = [q for q in (build.get("evidence_quotes") or build.get("evidenceQuotes") or []) if str(q).strip()]
    if not ev_quotes:
        score -= 20
        reasons.append("缺少原文证据引用")

    core_augs = list(build.get("core_augments") or build.get("coreAugments") or [])
    if not core_augs:
        score -= 10
        reasons.append("缺少核心海克斯标注")

    if bool(build.get("swap_conflict_trimmed")):
        score -= 12
        reasons.append("曾触发换装冲突剔除")

    if bool(build.get("order_incomplete") or build.get("orderIncomplete")):
        score -= 8
        reasons.append("出装顺序不完整")

    surl = str(build.get("source_url") or build.get("sourceUrl") or "").strip()
    if surl and ("bilibili.com" not in surl and "douyin.com" not in surl):
        score -= 10
        reasons.append("来源链接非B站/抖音")

    role_val = str(build.get("role") or "").strip().lower()
    if role_val:
        norm_role = role_val if role_val.startswith("role:") else f"role:{role_val}"
        if norm_role not in VALID_ROLE_KEYS:
            score -= 8
            reasons.append(f"未知定位标签:{role_val}")

    score = max(0, min(100, score))
    if score >= 85:
        grade = "A"
    elif score >= 70:
        grade = "B"
    elif score >= 50:
        grade = "C"
    else:
        grade = "D"
    return BuildConfidenceReport(score=score, grade=grade, reasons=reasons)


def audit_synergy_rules_integrity(rules_data: dict[str, Any]) -> list[str]:
    """校验 synergy_rules.json 关键区块完整性，防止自动同步脚本误删冲突规则。"""
    issues: list[str] = []
    if not isinstance(rules_data, dict):
        return ["synergy_rules 根节点必须为 dict"]

    conflict_rules = rules_data.get("conflict_rules")
    if not isinstance(conflict_rules, list) or len(conflict_rules) == 0:
        issues.append("conflict_rules 缺失或为空")
    else:
        has_basic_lock = any("回归基本功" in str(r.get("augment") or "") for r in conflict_rules if isinstance(r, dict))
        if not has_basic_lock:
            issues.append("conflict_rules 缺少【回归基本功】禁R互斥规则")

    rules = rules_data.get("rules")
    if not isinstance(rules, list) or len(rules) < 5:
        issues.append(f"rules 数量异常({len(rules) if isinstance(rules, list) else 'missing'})")

    tag_kw = rules_data.get("tag_keywords")
    if not isinstance(tag_kw, dict) or len(tag_kw) < 4:
        issues.append("tag_keywords 缺失或覆盖过少")

    return issues


def dispatch_compilation_builds(
    builds: list[dict[str, Any]],
    fallback_target: str,
    resolve_champion_id: Callable[[str], str],
) -> dict[str, list[dict[str, Any]]]:
    """将多英雄合集/通用定位流派按 champion_name / role 分发到各自目标键，并做签名去重。"""
    routed: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str, tuple[str, ...]]] = set()

    for b in builds:
        if not isinstance(b, dict):
            continue
        raw_role = str(b.get("role") or "").strip().lower()
        raw_champ = str(b.get("champion_name") or "").strip()

        target = ""
        is_universal = bool(b.get("is_universal_route"))
        if raw_role:
            cand_role = raw_role if raw_role.startswith("role:") else f"role:{raw_role}"
            if cand_role in VALID_ROLE_KEYS:
                target = cand_role
                is_universal = True
        if not target and raw_champ:
            cid = str(resolve_champion_id(raw_champ) or "").strip()
            if cid:
                target = cid
        if not target:
            target = str(fallback_target or "").strip()
        if not target:
            continue

        title = str(b.get("style_name") or b.get("name") or "").strip()
        item_sig = tuple(str(x) for x in (b.get("core_item_ids") or b.get("coreItemIds") or []))
        dedup_key = (target, title, item_sig)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        entry = dict(b)
        entry["target_key"] = target
        if is_universal:
            entry["is_universal_route"] = True
        entry["confidence"] = score_build_confidence(entry).score
        routed.setdefault(target, []).append(entry)

    return routed
