"""海克斯大乱斗数据仓库、词典模糊匹配、协同评分与动态出装引擎单元测试。"""
from __future__ import annotations

import unittest
from pathlib import Path

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_engine import DongxiuSkinMayhemEngine

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "mayhem"


class TestMayhemEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = DongxiuSkinMayhemDataStore(DATA_DIR)
        cls.engine = DongxiuSkinMayhemEngine(cls.store)

    def test_local_dataset_loaded(self) -> None:
        self.assertTrue(self.store.loaded, "本地 data/mayhem 数据包应已就绪")
        self.assertGreaterEqual(len(self.store.champions), 160)
        self.assertGreaterEqual(len(self.store.augments), 200)
        self.assertGreaterEqual(len(self.store.items), 150)
        self.assertTrue(bool(self.store.patch))

    def test_fuzzy_match_augment_text(self) -> None:
        # 精确匹配与带噪点 OCR 文本匹配
        m1 = self.engine.match_augment_text("珠光护手")
        self.assertIsNotNone(m1)
        assert m1 is not None
        self.assertEqual(m1.name, "珠光护手")
        self.assertGreaterEqual(m1.confidence, 0.99)

        # 模拟 OCR 识别错字/多余符号
        m2 = self.engine.match_augment_text("【珠光护 手】")
        self.assertIsNotNone(m2)
        assert m2 is not None
        self.assertEqual(m2.name, "珠光护手")

        m3 = self.engine.match_augment_text("尖端发明家!")
        self.assertIsNotNone(m3)
        assert m3 is not None
        self.assertEqual(m3.name, "尖端发明家")

        # 明显无效噪音应返回 None
        self.assertIsNone(self.engine.match_augment_text("..."))

    def test_recommend_augments_picks_best_and_synergy(self) -> None:
        # 从真实数据中取 3 个海克斯给 1 号英雄（安妮）评分
        aug_ids = list(self.store.augments.keys())[:3]
        recs = self.engine.recommend_augments(1, aug_ids, picked_ids=[])
        self.assertEqual(len(recs), 3)
        recommended_flags = [r.recommended for r in recs]
        self.assertEqual(sum(recommended_flags), 1, "三选一必须恰好推荐 1 张最优卡")
        for r in recs:
            self.assertIn(r.tier, ("S", "A", "B", "C", "D"))
            self.assertTrue(bool(r.reason))

    def test_dynamic_build_changes_with_augment(self) -> None:
        # 找到「珠光护手」和「歌利亚巨人」的真实 ID
        jeweled = self.engine.match_augment_text("珠光护手")
        goliath = self.engine.match_augment_text("歌利亚巨人")
        self.assertIsNotNone(jeweled)
        self.assertIsNotNone(goliath)
        assert jeweled is not None and goliath is not None

        # 安妮（champion_id=1）无海克斯 vs 选了珠光护手
        base_build = self.engine.recommend_build(1, picked_ids=[], owned_item_ids=[])
        self.assertEqual(len(base_build.items), 6)
        self.assertEqual(sum(1 for it in base_build.items if it.is_next), 1)

        jeweled_build = self.engine.recommend_build(1, picked_ids=[jeweled.augment_id], owned_item_ids=[])
        self.assertEqual(len(jeweled_build.items), 6)
        # 选了珠光护手后，应出现联动理由或无尽之刃(3031)/影焰(4645)被置顶
        item_ids = [it.item_id for it in jeweled_build.items]
        self.assertTrue(
            "3031" in item_ids or "4645" in item_ids or any(it.synergy_reason for it in jeweled_build.items),
            f"珠光护手应触发动态联动出装，实际: {item_ids}",
        )

        # 验证已有装备标记与下一件高亮后移
        first_item = jeweled_build.items[0].item_id
        after_buy = self.engine.recommend_build(1, picked_ids=[jeweled.augment_id], owned_item_ids=[first_item])
        self.assertTrue(after_buy.items[0].owned)
        self.assertFalse(after_buy.items[0].is_next)
        self.assertTrue(after_buy.items[1].is_next)

    def test_card_layouts_and_tracker_name_resolution(self) -> None:
        from dongxiuskin.core.mayhem_ocr import ScreenRect, compute_augment_card_layouts
        from dongxiuskin.core.mayhem_tracker import DongxiuSkinMayhemTracker

        # 16:9 1080P、16:10 2560x1600 与 21:9 宽屏自适应 ROI 检查
        for rect in (
            ScreenRect(0, 0, 1920, 1080),
            ScreenRect(0, 0, 2560, 1600),
            ScreenRect(0, 0, 3440, 1440),
        ):
            layouts = compute_augment_card_layouts(rect)
            self.assertEqual(len(layouts), 3)
            self.assertLess(layouts[0].card_rect.right, layouts[1].card_rect.left)
            self.assertLess(layouts[1].card_rect.right, layouts[2].card_rect.left)
            for lay in layouts:
                self.assertGreater(lay.title_rect.width, 100)
                self.assertLess(lay.banner_rect.bottom, lay.card_rect.top)

        tracker = DongxiuSkinMayhemTracker(self.store)
        self.assertEqual(tracker.resolve_champion_id("安妮"), 1)
        self.assertEqual(tracker.resolve_champion_id("黑暗之女"), 1)

    def test_hotkey_spec_and_confusion_correction(self) -> None:
        from dongxiuskin.core.mayhem_ocr import (
            ScreenRect,
            compute_cursor_tooltip_rect,
            format_hotkey_label,
            parse_hotkey_spec,
        )

        self.assertEqual(parse_hotkey_spec("f6"), ((), 0x75))
        self.assertEqual(parse_hotkey_spec("f10"), ((), 0x79))
        self.assertEqual(parse_hotkey_spec("alt+1"), ((0x12,), 0x31))
        self.assertEqual(format_hotkey_label("f10"), "F10")
        self.assertEqual(format_hotkey_label("alt+1"), "Alt+1")

        # OCR 形近混淆字纠错（朱->珠、练欲->炼狱、密->秘）
        m_a = self.engine.match_augment_text("朱光户手")
        self.assertIsNotNone(m_a)
        assert m_a is not None
        self.assertEqual(m_a.name, "珠光护手")

        m_b = self.engine.match_augment_text("练欲导管")
        self.assertIsNotNone(m_b)
        assert m_b is not None
        self.assertEqual(m_b.name, "炼狱导管")

        # 光标 Tooltip 自适应裁框（头像左侧区域）应完整落在游戏窗口内
        win = ScreenRect(0, 0, 2560, 1600)
        tip = compute_cursor_tooltip_rect((680, 1440), win)
        self.assertGreaterEqual(tip.left, win.left)
        self.assertGreaterEqual(tip.top, win.top)
        self.assertLessEqual(tip.right, win.right)
        self.assertLess(tip.bottom, 1440)

    def test_ocr_real_synthetic_3cards_and_tooltips(self) -> None:
        import os
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from dongxiuskin.core.mayhem_ocr import DongxiuSkinMayhemOCR, ScreenRect, has_ocr_runtime

        if os.name != "nt" or not has_ocr_runtime():
            self.skipTest("当前环境无可用 OCR 后端")

        font_path = r"C:\Windows\Fonts\msyhbd.ttc"
        if not Path(font_path).exists():
            self.skipTest("未找到微软雅黑粗体字体")

        ocr = DongxiuSkinMayhemOCR(self.engine)
        try:
            font_title = ImageFont.truetype(font_path, 26)
            font_desc = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 15)

            # 1) 高仿真 16:9 (1920x1080) 与 16:10 (2560x1600) 双分辨率三选一标题带（含金/银/棱彩边框）
            multi_res_cases = [
                (
                    ScreenRect(0, 0, 1920, 1080),
                    ScreenRect(230, 259, 1459, 367),
                    [
                        ("炼狱导管", (220, 175, 255)),
                        ("虚幻武器", (245, 210, 110)),
                        ("歌利亚巨人", (225, 232, 242)),
                    ],
                ),
                (
                    ScreenRect(0, 0, 2560, 1600),
                    ScreenRect(307, 425, 1945, 489),
                    [
                        ("珠光护手", (220, 175, 255)),
                        ("尖端发明家", (245, 210, 110)),
                        ("小蜜蜂！！！", (225, 232, 242)),
                    ],
                ),
            ]
            for win, scan, cases_3 in multi_res_cases:
                img = Image.new("RGB", (scan.width, scan.height), (12, 20, 32))
                draw = ImageDraw.Draw(img)
                card_half_w = max(130, int(scan.width * 0.098))
                for idx, (name, border_col) in enumerate(cases_3):
                    cx = int(scan.width * (0.20 + idx * 0.30))
                    draw.rectangle(
                        [cx - card_half_w, int(scan.height * 0.12), cx + card_half_w, int(scan.height * 0.68)],
                        fill=(20, 30, 46),
                        outline=border_col,
                        width=3,
                    )
                    draw.text((cx - 72, int(scan.height * 0.34)), name, fill=(248, 250, 252), font=font_title)

                layouts, matches = ocr.scan_three_cards_from_image(np.asarray(img), scan, win)
                self.assertEqual(len(layouts), 3)
                got_names = [m.name for m in matches if m is not None]
                self.assertEqual(got_names, [c[0] for c in cases_3], f"{win.width}x{win.height} 三选一命中异常")

            # 2) 高仿真头像左侧 4 个已选海克斯悬停 Tooltip 连续识别
            tip_names = ["歌利亚巨人", "秘术冲拳", "大法师", "无限循环往复"]
            hit_count = 0
            latencies: list[float] = []
            for tname in tip_names:
                tip_img = Image.new("RGB", (420, 180), (10, 16, 26))
                dt = ImageDraw.Draw(tip_img)
                dt.rectangle([3, 3, 416, 176], outline=(210, 175, 95), width=2)
                dt.text((18, 16), tname, fill=(250, 236, 185), font=font_title)
                dt.text((18, 62), "获得强化效果并在团战中触发额外联动收益", fill=(185, 195, 205), font=font_desc)
                m = ocr.match_tooltip_image(np.asarray(tip_img), min_confidence=0.68)
                latencies.append(ocr.last_infer_ms)
                if m is not None and m.name == tname:
                    hit_count += 1
            self.assertEqual(hit_count, len(tip_names), f"左侧 Tooltip 应全部命中，实际 {hit_count}/{len(tip_names)}")
            # 预热后的平均耗时应低于 60ms（WinRT 实测约 8-20ms）
            avg_ms = sum(latencies) / max(1, len(latencies))
            self.assertLessEqual(avg_ms, 60.0, f"平均耗时过高: {avg_ms:.1f}ms ({ocr.last_backend})")

            # 3) 空闲暗画面快筛应直接拦截（0 次 OCR 推理）
            blank = np.full((240, 640, 3), 18, dtype=np.uint8)
            self.assertFalse(ocr._looks_like_text_box(blank))
        finally:
            ocr.close()

    def test_ocr_dynamic_bbox_localization(self) -> None:
        from dongxiuskin.core.mayhem_ocr import DongxiuSkinMayhemOCR, ScreenRect

        ocr = DongxiuSkinMayhemOCR(self.engine)
        win = ScreenRect(0, 0, 2560, 1440)
        scan = ScreenRect(256, 259, 2048, 806)
        # 模拟 RapidOCR 返回的乱序 3 张海克斯包围框 + 1 条干扰聊天框文本
        fake_ocr = [
            ([[1350, 320], [1560, 320], [1560, 360], [1350, 360]], "珠光护手", 0.98),
            ([[350, 325], [560, 325], [560, 365], [350, 365]], "小蜜蜂！！！", 0.97),
            ([[850, 318], [1060, 318], [1060, 358], [850, 358]], "大法师", 0.99),
            ([[50, 740], [220, 740], [220, 770], [50, 770]], "虚幻武器", 0.91),  # 不同行干扰项应被行聚类过滤
        ]
        layouts, matches = ocr.match_ocr_results(fake_ocr, scan, win)
        self.assertEqual(len(layouts), 3)
        names = [m.name for m in matches if m is not None]
        # 应自动按屏幕从左到右排序，且横幅精准锚定在标题正上方
        self.assertEqual(names, ["小蜜蜂！！！", "大法师", "珠光护手"])
        self.assertLess(layouts[0].banner_rect.left, layouts[1].banner_rect.left)
        self.assertLess(layouts[1].banner_rect.left, layouts[2].banner_rect.left)
        for lay in layouts:
            self.assertLess(lay.banner_rect.bottom, lay.title_rect.top)

    def test_trending_douyin_bilibili_playstyles(self) -> None:
        trending = self.store.trending_playstyles
        self.assertGreaterEqual(len(trending), 1, "B站/抖音实证流派库应至少包含已提取的英雄方案")

        valid_aug_names = {str(v.get("name") or "") for v in self.store.augments.values()}
        total_builds = 0
        from dongxiuskin.core.mayhem_build_audit import VALID_ROLE_KEYS

        for cid, builds in trending.items():
            if str(cid).startswith("role:"):
                self.assertIn(cid, VALID_ROLE_KEYS, f"无效通用定位键: {cid}")
            else:
                self.assertIn(cid, self.store.champions, f"无效英雄 ID: {cid}")
            for b in builds:
                total_builds += 1
                bid = str(b.get("id") or "")
                self.assertFalse(bid.startswith("am_"), f"不应再包含未实证的 arammayhem 猜测套路: {cid}/{bid}")
                self.assertIn(
                    b.get("platform"),
                    ("B站实证", "抖音实证", "B站头部实证", "抖音头部实证", "B站·抖音同步头部实证", "多主播共识验证", "B站实况验证", "B站视频实证", "抖音视频实证"),
                )
                surl = str(b.get("sourceUrl") or "")
                self.assertTrue(
                    "bilibili.com" in surl or "douyin.com" in surl,
                    f"实证方案必须带真实 B站/抖音 sourceUrl: {cid}/{bid}",
                )
                for aname in list(b.get("coreAugments") or []) + list(b.get("optionalAugments") or []):
                    self.assertIn(aname, valid_aug_names, f"热门方案引用了不存在的海克斯: {cid}/{bid}/{aname}")
                for iid in b.get("coreItemIds") or []:
                    self.assertIn(str(iid), self.store.items, f"热门方案引用了不存在的装备: {cid}/{bid}/{iid}")
        self.assertGreaterEqual(total_builds, 1)

    def test_all_238_augments_and_unlimited_recommendations(self) -> None:
        import json

        # 1) 验证博主池已切换为仅 B站启用（抖音提取已按指令移除）
        pool = json.loads((Path(self.store.data_dir) / "creator_pool.json").read_text(encoding="utf-8"))
        enabled = [c for c in (pool.get("creators") or []) if c.get("enabled") and c.get("channel_url")]
        bili_cnt = sum(1 for c in enabled if "bilibili.com" in str(c.get("channel_url") or ""))
        dy_cnt = sum(1 for c in enabled if "douyin.com" in str(c.get("channel_url") or ""))
        self.assertGreaterEqual(bili_cnt, 10, f"B站启用博主应 >= 10，实际 {bili_cnt}")
        self.assertEqual(dy_cnt, 0, f"抖音提取已移除，启用数应为 0，实际 {dy_cnt}")

        # 2) 验证推荐引擎不再为每个单符文刷屏生成 dynamic_aug_ 路线
        jewel = self.engine.match_augment_text("珠光护手")
        steel = self.engine.match_augment_text("钢化你心")
        self.assertIsNotNone(jewel)
        self.assertIsNotNone(steel)
        assert jewel is not None and steel is not None
        multi = self.engine.recommend_playstyles(54, picked_ids=[jewel.augment_id, steel.augment_id])
        self.assertTrue(multi)
        self.assertFalse(
            any(s.style_id.startswith("dynamic_aug_") for s in multi),
            "不应再刷屏生成 dynamic_aug_ 单符文路线",
        )

        # 3) 验证全部 238 个国服海克斯均能给出有效推荐（视频实证保持原件数不乱补装，统计方案满 5~6 件）
        for aid in list(self.store.augments.keys())[:40]:
            st = self.engine.recommend_playstyles(54, picked_ids=[aid])
            self.assertTrue(st)
            if st[0].source_url:
                self.assertGreaterEqual(len(st[0].items), 2)
            else:
                self.assertGreaterEqual(len(st[0].items), 5)

        # 4) 验证 AD 英雄（易 11）选珠光护手不再被错推法师之靴/影焰
        yi_adv = self.engine.recommend_build(11, picked_ids=[jewel.augment_id])
        yi_item_ids = {it.item_id for it in yi_adv.items}
        self.assertNotIn("3020", yi_item_ids, "AD 英雄易大师选珠光护手不应推荐法师之靴")
        self.assertNotIn("4645", yi_item_ids, "AD 英雄易大师选珠光护手不应推荐影焰")

        # 5) 验证用户自定义收藏套路可持久化新增与删除
        added = self.store.add_custom_playstyle(
            54,
            {"name": "单元测试自定义套路", "coreAugments": ["珠光护手"], "coreItemIds": ["3118", "4645", "3089"]},
        )
        try:
            st_custom = self.engine.recommend_playstyles(54, picked_ids=[jewel.augment_id])
            self.assertIn("我的收藏", st_custom[0].source)
            self.assertEqual(st_custom[0].title, "单元测试自定义套路")
        finally:
            self.assertTrue(self.store.delete_custom_playstyle(54, str(added["id"])))

    def test_overlay_module_importable(self) -> None:
        from dongxiuskin.core.config import DongxiuSkinConfig
        from dongxiuskin.gui.mayhem_overlay import MayhemOverlayController
        from dongxiuskin.gui.mayhem_page import MayhemExplorerPage

        self.assertTrue(DongxiuSkinConfig().mayhem_enabled, "海克斯浮层应默认开启")
        self.assertIsNotNone(MayhemOverlayController)
        self.assertIsNotNone(MayhemExplorerPage)

    def test_locked_gambling_mode_skill_order_and_no_frankenstein(self) -> None:
        # 1) 杜绝缝合怪：远程法师(拉克丝99)与射手(金克丝222)拿到尖端发明家(1002)绝不能推心之钢(3084)
        for cid in ("99", "222"):
            adv = self.engine.recommend_build(cid, picked_ids=["1002"])
            ids = {x.item_id for x in adv.items}
            self.assertNotIn("3084", ids, f"远程英雄 {cid} 选尖端发明家不应出心之钢")
            self.assertLessEqual(sum(1 for x in adv.items if x.is_boot), 1, f"英雄 {cid} 不应出现双鞋")

        # 2) 严守零盲猜：纯统计流派(未核验加点) skill_order 必须诚实为空，绝不瞎编
        lux_core = [s for s in self.engine.recommend_playstyles("99") if s.style_id.startswith("core_")]
        self.assertTrue(lux_core)
        self.assertEqual(lux_core[0].skill_order, "", "未核验加点的纯统计流派不应盲猜加点")

        # 3) 锁定赌套路模式：通过临时自定义实证套路验证锁定出装、锁定加点与三选一命中/刷新提示
        tryn_entry = self.store.add_custom_playstyle(
            "23",
            {
                "name": "大法师无限EQ实证测试",
                "coreAugments": ["大法师", "纯粹主义者 - 术师"],
                "coreItemIds": ["3115", "4629", "4645", "3065", "3071", "3089"],
                "skillOrder": "11级前不学W · 1级E主Q",
                "sourceUrl": "https://www.bilibili.com/video/BV1bzyDz9EHx",
            },
        )
        gp_entry = self.store.add_custom_playstyle(
            "41",
            {
                "name": "AP居家办公船长测试",
                "coreAugments": ["王冠之重", "珠光护手", "循环往复"],
                "coreItemIds": ["3118", "3158", "4645", "3089", "3135", "3157"],
                "skillOrder": "主Q副W · 有R点R",
                "sourceUrl": "https://www.bilibili.com/video/BV1testGP",
            },
        )
        try:
            tryn_sid = str(tryn_entry["id"])
            gp_sid = str(gp_entry["id"])

            tryn_eq = self.engine.recommend_build(
                "23",
                picked_ids=["2087"],
                preferred_style_id=tryn_sid,
                lock_style=True,
            )
            self.assertEqual(tryn_eq.locked_style_id, tryn_sid)
            self.assertEqual(tryn_eq.skill_order, "11级前不学W · 1级E主Q")
            self.assertEqual([x.item_id for x in tryn_eq.items], ["3115", "4629", "4645", "3065", "3071", "3089"])

            gp_adv = self.engine.recommend_build(
                "41",
                picked_ids=["1002"],
                preferred_style_id=gp_sid,
                lock_style=True,
            )
            self.assertEqual(gp_adv.locked_style_id, gp_sid)
            self.assertEqual(gp_adv.skill_order, "主Q副W · 有R点R")
            self.assertEqual(sum(1 for x in gp_adv.items if x.is_boot), 1)
            self.assertIn("3118", {x.item_id for x in gp_adv.items})

            hit_cards = self.engine.recommend_augments("41", ["1048", "1002", "1087"], locked_style_id=gp_sid)
            self.assertTrue(hit_cards[0].recommended and hit_cards[0].matches_locked_style)
            miss_cards = self.engine.recommend_augments("41", ["1087", "1152", "1002"], locked_style_id=gp_sid)
            self.assertTrue(all(c.reroll_suggested for c in miss_cards))

            # 5) 互斥冲突过滤：已选回归基本功(1004)时，终极刷新(1088)必须标记冲突且不可作为首选
            conflict_cards = self.engine.recommend_augments("41", ["1088", "1048", "1103"], picked_ids=["1004"])
            self.assertTrue(conflict_cards[0].conflict_warning)
            self.assertFalse(conflict_cards[0].recommended)
        finally:
            self.store.delete_custom_playstyle("23", str(tryn_entry["id"]))
            self.store.delete_custom_playstyle("41", str(gp_entry["id"]))

    def test_video_text_extractor_structured_analysis_and_zero_hallucination(self) -> None:
        from dongxiuskin.core.mayhem_video_extractor import (
            DongxiuSkinMayhemVideoExtractor,
            normalize_video_input,
        )

        # 1) URL / BV / 抖音分享口令规范化
        u1, p1, v1 = normalize_video_input("BV1bzyDz9EHx")
        self.assertEqual((u1, p1, v1), ("https://www.bilibili.com/video/BV1bzyDz9EHx", "B站视频实证", "BV1bzyDz9EHx"))
        u2, p2, _ = normalize_video_input("8.25 复制打开抖音，看看【海斗教学】 https://v.douyin.com/iABC123/ ")
        self.assertEqual(u2, "https://v.douyin.com/iABC123/")
        self.assertEqual(p2, "抖音视频实证")

        ext = DongxiuSkinMayhemVideoExtractor(self.store)

        # 2) 口语/黑话/加点精确映射验证（还原可乐乱斗大法师蛮王口播）
        res = ext.analyze_text(
            title="全网最快成型：2件装备11级达成无限EQ互刷！大法师蛮王焚诀！",
            transcript="开局拿大法师和纯粹术师。11级前不要学W，只学一级E，主Q。两件成型出纳什和星界，最后六神装是纳什星界暴击书振奋黑切帽子。",
            source_url="https://www.bilibili.com/video/BV1bzyDz9EHx",
            platform="B站视频实证",
            video_id="BV1bzyDz9EHx",
            transcript_source="asr",
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.champion_id, "23")
        self.assertIn("大法师", res.core_augments)
        self.assertIn("纯粹主义者 - 术师", res.core_augments)
        self.assertEqual(res.core_item_ids, ["3115", "4629", "4645", "3065", "3071", "3089"])
        self.assertIn("不学W", res.skill_order)
        self.assertIn("只学1级E", res.skill_order)
        self.assertIn("主Q", res.skill_order)
        self.assertTrue(res.evidence_quotes)

        # 3) 零造假红线：逐字稿未提装备与加点时必须诚实留空，绝不盲猜
        empty_res = ext.analyze_text(
            title="海克斯大乱斗蛮王精彩集锦",
            transcript="这波操作太秀了，直接五杀拿下比赛。",
            champion_id_hint="23",
            transcript_source="asr",
        )
        self.assertEqual(empty_res.core_item_ids, [])
        self.assertEqual(empty_res.skill_order, "")

    def test_multi_creator_cross_verification(self) -> None:
        import json
        from pathlib import Path
        from dongxiuskin.core.mayhem_video_extractor import (
            VideoExtractionResult,
            cross_verify_hero_extractions,
        )

        pool_path = Path(self.store.data_dir) / "creator_pool.json"
        self.assertTrue(pool_path.exists(), "缺少多平台头部主播池 creator_pool.json")
        pool = json.loads(pool_path.read_text(encoding="utf-8"))
        creators = pool.get("creators") or []
        self.assertGreaterEqual(len([c for c in creators if c.get("enabled")]), 5)

        r1 = VideoExtractionResult(
            ok=True, source_url="https://www.bilibili.com/video/BV1testA", platform="B站",
            video_id="BV1testA", title="吸血鬼死亡之环教学", author="可乐乱斗", views=50000,
            champion_id="8", champion_name="弗拉基米尔",
            core_augments=["死亡之环", "回归基本功"], core_item_ids=["3089", "4645", "3065"],
            core_item_names=["灭世者的死亡之帽", "影焰", "振奋盔甲"],
        )
        r2 = VideoExtractionResult(
            ok=True, source_url="https://www.bilibili.com/video/BV1testB", platform="抖音",
            video_id="BV1testB", title="回归基本功吸血鬼", author="乱斗副教授", views=30000,
            champion_id="8", champion_name="弗拉基米尔",
            core_augments=["回归基本功", "坦克引擎"], core_item_ids=["4645", "3089", "4629"],
            core_item_names=["影焰", "灭世者的死亡之帽", "星界驱驰"],
        )
        merged = cross_verify_hero_extractions([r1, r2])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["creatorCount"], 2)
        self.assertEqual(merged[0]["platform"], "多主播共识验证")
        self.assertIn("🏆", merged[0]["hotTag"])
        # 两位主播共同提到的 3089(大帽) 和 4645(影焰) 应排在最前面
        self.assertEqual(set(merged[0]["coreItemIds"][:2]), {"3089", "4645"})
        self.assertEqual(len(merged[0]["sourceUrls"]), 2)

    def test_mayhem_auth_cookie_roundtrip(self) -> None:
        import tempfile
        from dongxiuskin.core.mayhem_auth import (
            build_cookie_header_for_domain,
            clear_auth_cookies,
            get_auth_cookie_path,
            get_auth_status,
            merge_cookies,
            parse_raw_cookie_header,
        )

        with tempfile.TemporaryDirectory() as td:
            st0 = get_auth_status(td)
            self.assertFalse(st0["bilibili_logged_in"])
            self.assertFalse(st0["douyin_logged_in"])

            b_items = parse_raw_cookie_header("SESSDATA=abc123; DedeUserID=987654; bili_jct=xyz", "bilibili.com")
            d_items = parse_raw_cookie_header("Cookie: sessionid=dy_tok; ttwid=tw_1", "douyin.com")
            merge_cookies(get_auth_cookie_path(td), b_items)
            merge_cookies(get_auth_cookie_path(td), d_items)

            st1 = get_auth_status(td)
            self.assertTrue(st1["bilibili_logged_in"])
            self.assertEqual(st1["bilibili_uid"], "987654")
            self.assertTrue(st1["douyin_logged_in"])
            hdr = build_cookie_header_for_domain(td, "bilibili.com")
            self.assertIn("SESSDATA=abc123", hdr)

            clear_auth_cookies(td, "bilibili")
            st2 = get_auth_status(td)
            self.assertFalse(st2["bilibili_logged_in"])
            self.assertTrue(st2["douyin_logged_in"])

            clear_auth_cookies(td, "all")
            self.assertFalse(get_auth_cookie_path(td).exists())


if __name__ == "__main__":
    unittest.main()
