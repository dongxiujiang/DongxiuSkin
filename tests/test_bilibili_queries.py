"""B站海克斯大乱斗精准搜索词生成规则单元测试。"""
from __future__ import annotations

import unittest

from dongxiuskin.core.mayhem_bilibili_sync import (
    BILI_VIDEO_QUERIES,
    GAMECHANGING_SILVER_AUGMENTS,
    SILVER_AUGMENTS_BY_ROLE,
    build_hero_augment_queries,
    explain_hero_augment_queries,
    format_query_plan_lines,
    get_role_matched_silvers,
)


class TestBilibiliQueries(unittest.TestCase):
    def test_douyin_keyword_removed_from_generic_queries(self) -> None:
        self.assertTrue(all("抖音" not in q for q in BILI_VIDEO_QUERIES))
        self.assertIn("海克斯大乱斗 出装推荐", BILI_VIDEO_QUERIES)

    def test_hero_gold_prismatic_and_gamechanging_silver_queries(self) -> None:
        champs = {
            "157": {
                "name": "亚索",
                "roles": ["fighter", "assassin"],
                "win_rate": 0.50,
                "pick_rate": 0.25,
                "augments": {
                    "1": {"swr": 0.62, "g": 20000, "t": "S", "low": False},  # 棱彩
                    "2": {"swr": 0.60, "g": 20000, "t": "S", "low": False},  # 金色
                    "3": {"swr": 0.58, "g": 15000, "t": "S", "low": False},  # 质变银色（战士/刺客匹配）
                    "4": {"swr": 0.50, "g": 15000, "t": "C", "low": False},  # 普通银色（应排除）
                    "5": {"swr": 0.51, "g": 15000, "t": "B", "low": False},  # 坦克银色（无异常增益且不匹配职业，应排除）
                },
            }
        }
        augs = {
            "1": {"name": "珠光护手", "rarity": "prismatic"},
            "2": {"name": "大法师", "rarity": "gold"},
            "3": {"name": "唯快不破", "rarity": "silver"},
            "4": {"name": "普通小符文", "rarity": "silver"},
            "5": {"name": "坚不可破", "rarity": "silver"},
        }
        queries = build_hero_augment_queries(champs, augs, max_heroes=5, max_augs_per_hero=4, max_total=30)

        self.assertIn("亚索海克斯大乱斗套路", queries)
        self.assertIn("亚索 珠光护手 出装推荐", queries)
        self.assertIn("亚索 珠光护手", queries)
        self.assertIn("亚索 大法师 出装推荐", queries)
        self.assertIn("亚索 唯快不破 出装推荐", queries)
        self.assertFalse(any("普通小符文" in q for q in queries))
        self.assertFalse(any("坚不可破" in q for q in queries))
        self.assertIn("纯粹主义者 - 术师", GAMECHANGING_SILVER_AUGMENTS)

    def test_value_driven_ranking_promotes_outlier_silver_without_rigid_quota(self) -> None:
        # 1) 艾希场景：非角色池银色只要实测 S 级/高胜率增益且样本充足，也能自然压过普通棱彩进入前列
        champs_outlier = {
            "22": {
                "name": "艾希",
                "roles": ["marksman", "support"],
                "win_rate": 0.44,
                "pick_rate": 0.30,
                "augments": {
                    "1": {"swr": 0.61, "g": 80000, "t": "S", "low": False},   # 强棱彩 (+17%)
                    "2": {"swr": 0.49, "g": 70000, "t": "S", "low": False},   # 质变银色 (+5%)
                    "3": {"swr": 0.45, "g": 50000, "t": "B", "low": False},   # 平庸棱彩 (+1%)
                    "4": {"swr": 0.52, "g": 20, "t": "D", "low": True},       # 小样本假高银色（应排除）
                },
            }
        }
        augs = {
            "1": {"name": "大法师", "rarity": "prismatic"},
            "2": {"name": "家园卫士", "rarity": "silver"},
            "3": {"name": "平庸棱彩", "rarity": "prismatic"},
            "4": {"name": "普通小符文", "rarity": "silver"},
        }
        q_outlier = build_hero_augment_queries(
            champs_outlier, augs, max_heroes=5, max_augs_per_hero=2, max_total=20
        )
        self.assertIn("艾希 大法师 出装推荐", q_outlier)
        self.assertIn("艾希 家园卫士 出装推荐", q_outlier)
        self.assertFalse(any("平庸棱彩" in q for q in q_outlier))
        self.assertFalse(any("普通小符文" in q for q in q_outlier))

        # 2) 卢锡安场景：金/彩全面领先时，不死板硬塞银色名额
        champs_gold_dom = {
            "236": {
                "name": "卢锡安",
                "roles": ["marksman", "assassin"],
                "win_rate": 0.52,
                "pick_rate": 0.28,
                "augments": {
                    "1": {"swr": 0.59, "g": 90000, "t": "S", "low": False},
                    "2": {"swr": 0.58, "g": 90000, "t": "S", "low": False},
                    "3": {"swr": 0.53, "g": 80000, "t": "B", "low": False},  # 角色池银色但增益仅 +1%
                },
            }
        }
        augs_dom = {
            "1": {"name": "珠光护手", "rarity": "prismatic"},
            "2": {"name": "强力金牌", "rarity": "gold"},
            "3": {"name": "台风", "rarity": "silver"},
        }
        q_dom = build_hero_augment_queries(
            champs_gold_dom, augs_dom, max_heroes=5, max_augs_per_hero=2, max_total=20
        )
        self.assertIn("卢锡安 珠光护手 出装推荐", q_dom)
        self.assertIn("卢锡安 强力金牌 出装推荐", q_dom)
        self.assertFalse(any("台风" in q for q in q_dom))

    def test_role_matched_silver_augments_per_archetype(self) -> None:
        mage_s = get_role_matched_silvers(["mage"])
        self.assertIn("纯粹主义者 - 术师", mage_s)
        self.assertIn("冰寒", mage_s)
        self.assertIn("巫师式思考", mage_s)
        self.assertNotIn("台风", mage_s)
        self.assertNotIn("坚不可破", mage_s)

        adc_s = get_role_matched_silvers(["marksman"])
        self.assertIn("台风", adc_s)
        self.assertIn("灵巧", adc_s)
        self.assertIn("升级：收集者", adc_s)
        self.assertNotIn("坚不可破", adc_s)

        tank_s = get_role_matched_silvers(["tank"])
        self.assertIn("坚不可破", tank_s)
        self.assertIn("冰霜幽灵", tank_s)
        self.assertIn("折磨者", tank_s)
        self.assertNotIn("台风", tank_s)

        fighter_s = get_role_matched_silvers(["fighter"])
        self.assertIn("唯快不破", fighter_s)
        self.assertIn("暗影疾奔", fighter_s)
        self.assertIn("旋转至胜", fighter_s)

        assassin_s = get_role_matched_silvers(["assassin"])
        self.assertIn("唯快不破", assassin_s)
        self.assertIn("杀意翻涌", assassin_s)

        support_s = get_role_matched_silvers(["support"])
        self.assertIn("主玩辅助", support_s)
        self.assertIn("急救用具", support_s)
        self.assertIn("加固护盾", support_s)

        fallback_s = get_role_matched_silvers([])
        self.assertIn("下雪天", fallback_s)
        self.assertIn("大师铸就", fallback_s)

    def test_gamechanging_silver_list_matches_live_rarities(self) -> None:
        import json
        from pathlib import Path

        aug_path = Path(__file__).resolve().parents[1] / "data" / "mayhem" / "augments.json"
        augs = json.loads(aug_path.read_text(encoding="utf-8"))
        for role, names in SILVER_AUGMENTS_BY_ROLE.items():
            for name in names:
                hits = [v for v in augs.values() if str(v.get("name") or "") == name]
                self.assertTrue(hits, f"[{role}] 银色海克斯在 augments.json 中未找到: {name}")
                self.assertTrue(
                    all(str(v.get("rarity") or "").lower() == "silver" for v in hits),
                    f"[{role}] {name} 实际不是 silver，不应混入银色名单",
                )

    def test_query_budget_and_dedup(self) -> None:
        champs = {
            str(i): {"name": f"英雄{i}", "pick_rate": 0.5 - i * 0.01, "augments": {"1": {"swr": 0.6}}}
            for i in range(10)
        }
        augs = {"1": {"name": "珠光护手", "rarity": "prismatic"}}
        queries = build_hero_augment_queries(champs, augs, max_heroes=10, max_augs_per_hero=2, max_total=8)
        self.assertEqual(len(queries), 8)
        self.assertEqual(len(queries), len(set(queries)))

    def test_explain_hero_augment_queries_matches_builder(self) -> None:
        champs = {
            "22": {
                "name": "艾希",
                "roles": ["marksman", "support"],
                "win_rate": 0.44,
                "pick_rate": 0.30,
                "augments": {
                    "1": {"swr": 0.61, "g": 80000, "t": "S", "low": False},
                    "2": {"swr": 0.49, "g": 70000, "t": "S", "low": False},
                },
            }
        }
        augs = {
            "1": {"name": "大法师", "rarity": "prismatic"},
            "2": {"name": "家园卫士", "rarity": "silver"},
        }
        plan = explain_hero_augment_queries(champs, augs, max_heroes=5, max_augs_per_hero=2, max_total=10)
        queries = build_hero_augment_queries(champs, augs, max_heroes=5, max_augs_per_hero=2, max_total=10)
        self.assertEqual([x["query"] for x in plan], queries)
        outlier_items = [x for x in plan if x["augment"] == "家园卫士"]
        self.assertTrue(outlier_items)
        self.assertEqual(outlier_items[0]["source"], "outlier_silver")
        self.assertGreater(outlier_items[0]["delta_wr"], 0.04)
        lines = format_query_plan_lines(plan)
        self.assertEqual(len(lines), len(plan))
        self.assertTrue(any("银色质变" in ln and "家园卫士" in ln for ln in lines))


if __name__ == "__main__":
    unittest.main()
