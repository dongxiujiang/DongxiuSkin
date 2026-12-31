"""流派置信度评分、规则完整性守卫与多英雄合集路由分发单元测试。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from dongxiuskin.core.mayhem_build_audit import (
    audit_synergy_rules_integrity,
    dispatch_compilation_builds,
    score_build_confidence,
    sort_and_tag_playstyles,
    summarize_playstyle_grades,
)

ROOT = Path(__file__).resolve().parents[1]


class TestMayhemBuildAudit(unittest.TestCase):
    def test_live_synergy_rules_integrity(self) -> None:
        data = json.loads((ROOT / "data" / "mayhem" / "synergy_rules.json").read_text(encoding="utf-8"))
        issues = audit_synergy_rules_integrity(data)
        self.assertEqual(issues, [], f"线上 synergy_rules.json 完整性校验失败: {issues}")

    def test_integrity_guard_catches_missing_conflict_rules(self) -> None:
        broken = {"rules": [{}, {}, {}, {}, {}], "tag_keywords": {"a": [], "b": [], "c": [], "d": []}}
        issues = audit_synergy_rules_integrity(broken)
        self.assertTrue(any("conflict_rules" in x for x in issues))

    def test_score_build_confidence_grades(self) -> None:
        full_build = {
            "core_item_ids": ["3118", "4629", "4645", "3089", "3135"],
            "core_augments": ["珠光护手"],
            "evidence_quotes": ["[00:12] 必拿珠光护手，先出残疫"],
            "source_url": "https://www.bilibili.com/video/BV1abc",
        }
        rep = score_build_confidence(full_build)
        self.assertEqual(rep.score, 100)
        self.assertEqual(rep.grade, "A")

        weak_build = {
            "core_item_ids": ["3118", "4629"],
            "swap_conflict_trimmed": True,
            "order_incomplete": True,
        }
        rep_w = score_build_confidence(weak_build)
        self.assertLess(rep_w.score, 50)
        self.assertEqual(rep_w.grade, "D")
        self.assertGreaterEqual(len(rep_w.reasons), 4)

    def test_dispatch_compilation_builds_routes_and_dedups(self) -> None:
        alias = {"猴子": "62", "狗熊": "106", "塞拉斯": "517"}
        builds = [
            {
                "style_name": "软辅通用",
                "role": "enchanter",
                "core_item_ids": ["6617", "3107", "3222"],
                "core_augments": ["迷人的蝴蝶"],
                "evidence_quotes": ["[00:10] 软辅通用"],
            },
            {
                "style_name": "猴子大招流",
                "champion_name": "猴子",
                "core_item_ids": ["6696", "3161", "6610"],
                "core_augments": ["终极刷新"],
                "evidence_quotes": ["[01:10] 猴子出公理圆弧"],
            },
            # 重复条目应去重
            {
                "style_name": "猴子大招流",
                "champion_name": "猴子",
                "core_item_ids": ["6696", "3161", "6610"],
                "core_augments": ["终极刷新"],
                "evidence_quotes": ["[01:10] 猴子出公理圆弧"],
            },
            {
                "style_name": "回退英雄",
                "core_item_ids": ["3157", "4645", "3089"],
                "core_augments": ["大法师"],
                "evidence_quotes": ["[02:00] 回退"],
            },
        ]
        routed = dispatch_compilation_builds(builds, "517", lambda name: alias.get(name, ""))
        self.assertEqual(set(routed.keys()), {"role:enchanter", "62", "517"})
        self.assertEqual(len(routed["62"]), 1)
        self.assertTrue(routed["role:enchanter"][0]["is_universal_route"])
        self.assertEqual(routed["role:enchanter"][0]["confidence"], 90)

    def test_sort_and_tag_playstyles_surfaces_ab_before_cd(self) -> None:
        raw = [
            {
                "id": "weak_c",
                "name": "残缺套路",
                "coreItemIds": ["3118", "4629"],
                "coreAugments": ["大法师"],
                "evidenceQuotes": ["原文"],
                "sourceUrl": "https://www.bilibili.com/video/BV1weak",
            },
            {
                "id": "full_a",
                "name": "完整实锤套路",
                "coreItemIds": ["3118", "4629", "4645", "3089", "3135"],
                "coreAugments": ["珠光护手"],
                "evidenceQuotes": ["先出残疫再出影焰"],
                "sourceUrl": "https://www.bilibili.com/video/BV1full",
            },
            {
                "id": "mid_b",
                "name": "基本完整套路",
                "coreItemIds": ["3118", "4629", "4645"],
                "coreAugments": ["大法师"],
                "evidenceQuotes": ["三件核心"],
                "sourceUrl": "https://www.bilibili.com/video/BV1mid",
            },
        ]
        sorted_list = sort_and_tag_playstyles(raw)
        self.assertEqual([x["id"] for x in sorted_list], ["full_a", "mid_b", "weak_c"])
        self.assertFalse(sorted_list[0]["lowConfidence"])
        self.assertEqual(sorted_list[0]["confidenceGrade"], "A")
        self.assertFalse(sorted_list[1]["lowConfidence"])
        self.assertEqual(sorted_list[1]["confidenceGrade"], "A")
        self.assertTrue(sorted_list[2]["lowConfidence"])
        self.assertEqual(sorted_list[2]["confidenceGrade"], "C")

        stats = summarize_playstyle_grades({"157": sorted_list})
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["low_confidence_count"], 1)
        self.assertEqual(stats["grades"]["C"], 1)


if __name__ == "__main__":
    unittest.main()
