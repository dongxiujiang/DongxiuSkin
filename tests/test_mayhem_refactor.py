"""海克斯大乱斗重构回归：否定剔除、图标视觉匹配、零补装、实证卡不合并、AramHex 隔离。"""
from __future__ import annotations

import unittest
from pathlib import Path

import numpy as np

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_engine import DongxiuSkinMayhemEngine
from dongxiuskin.core.mayhem_video_extractor import (
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    build_creator_playstyle_entries,
)

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "mayhem"


class TestRefactor(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = DongxiuSkinMayhemDataStore(DATA_DIR)
        cls.ext = DongxiuSkinMayhemVideoExtractor(cls.store)
        cls.engine = DongxiuSkinMayhemEngine(cls.store)

    def test_negation_items_excluded(self) -> None:
        _, names, _, neg = self.ext._extract_items_and_negations(
            "蛮王出装", "千万别出暴击书和三相，别出无尽荒野箭。正确出装是电刀纳什，再出巫妖之祸。"
        )
        self.assertEqual(set(names), {"斯塔缇克电刃", "纳什之牙", "巫妖之祸"})
        self.assertIn("无尽之刃", neg)
        # 散件（如与海克斯同名的残暴之力、耀光）严禁混入成装列表
        _, names2, _, _ = self.ext._extract_items_and_negations(
            "残暴之力船长出装", "拿到残暴之力后先合耀光，第一件收集者，第二件无尽之刃。"
        )
        self.assertNotIn("残暴之力", names2)
        self.assertNotIn("耀光", names2)
        self.assertEqual(set(names2), {"收集者", "无尽之刃"})
        # 否定语境加点（如“不用无脑主Q副E”）不误提为推荐加点
        sk, _, _ = self.ext._extract_skill_order_with_quotes("加点上可以不用无脑主Q副E")
        self.assertEqual(sk, "")

    def test_arena_items_and_catchphrase_augments_blocked(self) -> None:
        # 1) 依据游戏数据模式字段 (maps) 自动拦截斗魂竞技场专属装（残忍/困惑），放行嚎哭深渊合法装（暴食胫甲 3008）
        for arena_item in ("残忍", "困惑"):
            self.assertNotIn(arena_item, self.ext._name_to_item_id)
        self.assertIn("暴食胫甲", self.ext._name_to_item_id)
        self.assertEqual(self.ext._name_to_item_id["暴食胫甲"], "3008")
        res = self.ext.analyze_text(
            title="大乱斗「冰与火之鳄」3分钟教你成为鳄鱼高手",
            transcript="小打小闹就此结束，拯救你的大乱斗！这伤害太残忍了，大力出奇迹，第一件青龙刀，第二件振奋盔甲，第三件反甲。",
            champion_id_hint="58",
            transcript_source="subtitle",
        )
        self.assertNotIn("拯救", res.core_augments)
        self.assertNotIn("大力", res.core_augments)
        self.assertNotIn("残忍", res.core_augments)
        self.assertNotIn("残忍", res.core_item_names)
        self.assertEqual(res.core_item_names, ["朔极之矛", "振奋盔甲", "荆棘之甲"])

        # 2) 长词掩码：无限循环往复不重复抽出循环往复，灵魂虹吸不重复抽出虹吸
        augs, _ = self.ext._extract_augments_with_quotes(
            "无限循环往复+灵魂虹吸",
            "拿到无限循环往复和灵魂虹吸，除此之外还有暴击飞弹易损流。",
        )
        self.assertIn("无限循环往复", augs)
        self.assertNotIn("循环往复", augs)
        self.assertIn("灵魂虹吸", augs)
        self.assertNotIn("虹吸", augs)
        self.assertNotIn("暴击飞弹", augs)

    def test_narrative_reversal_enemy_item_and_lvl1_skill(self) -> None:
        # 1) 还原 BV1onC6zAEnJ：大老婆=大法师、狂妄换掉放弃不提、毁坏仪式+帽子+推推棒+法穿、一级E满级Q
        res1 = self.ext.analyze_text(
            title="究极完全体陀螺蛮",
            transcript="开局大老婆刷脸，一级E满级Q冷却12秒。本来想出狂妄加无穷饥渴，结果第二个海克斯拿到尤里卡，狂妄换掉直接全AP，核心必备毁坏仪式加帽子，直接出影焰推推棒法穿。",
            champion_id_hint="23",
            transcript_source="subtitle+ocr",
        )
        self.assertIn("大法师", res1.core_augments)
        self.assertIn("尤里卡", res1.core_augments)
        self.assertNotIn("狂妄", res1.core_item_names)
        self.assertIn("毁坏仪式", res1.core_item_names)
        self.assertIn("灭世者的死亡之帽", res1.core_item_names)
        self.assertIn("影焰", res1.core_item_names)
        self.assertIn("海克斯科技火箭腰带", res1.core_item_names)
        self.assertIn("虚空之杖", res1.core_item_names)
        self.assertIn("只学1级E", res1.skill_order)
        self.assertIn("主Q", res1.skill_order)

        # 2) 还原 BV1XtCbzZEAD：反例“帝国指令千万不要学”与敌方装备“对面出了夜刃”必须剔除
        res2 = self.ext.analyze_text(
            title="秘术冲拳寒冰出装",
            transcript="视频里的帝国指令属于硬赌大法师，千万不要学。对面火男派克出了女妖夜刃。第一件电刀，第二件飓风。",
            champion_id_hint="22",
            transcript_source="subtitle",
        )
        self.assertNotIn("帝国指令", res2.core_item_names)
        self.assertNotIn("夜之锋刃", res2.core_item_names)
        self.assertEqual(res2.core_item_names, ["斯塔缇克电刃", "卢安娜的飓风"])

    def test_multi_hero_title_detected(self) -> None:
        self.assertGreaterEqual(len(self.ext._count_distinct_champions_in_title("永恩亚索一图流")), 2)
        self.assertEqual(len(self.ext._count_distinct_champions_in_title("虚幻武器提莫出装")), 1)

    def test_hashtag_stripped_before_champion_detect(self) -> None:
        # #英雄联盟曙光预约 里的“曙光”不应误判为蕾欧娜 (89)
        self.assertEqual(
            self.ext._detect_champion("这赛季海斗最后一次更新，海克斯调整和bug修复 #海克斯大乱斗 #英雄联盟曙光预约", ""),
            "",
        )
        self.assertEqual(
            self.ext._detect_champion("狼母绝对是海斗里的高等英雄 #海克斯大乱斗 #英雄联盟曙光预约", ""),
            "799",
        )

    def test_icon_matcher(self) -> None:
        import cv2
        from dongxiuskin.core.mayhem_icon_matcher import MayhemItemIconMatcher

        m = MayhemItemIconMatcher(self.store)
        if not m.ensure_ready():
            self.skipTest("no icons")
        rng = np.random.default_rng(1)
        frame = rng.integers(20, 90, size=(720, 1280, 3), dtype=np.uint8)
        self.assertEqual(m.match_frame(frame), [])
        ids = ["3087", "3115", "6653", "3089"]
        for i, iid in enumerate(ids):
            p = self.store.icons_dir / f"{iid}.png"
            if not p.exists():
                self.skipTest("icon missing")
            ico = cv2.cvtColor(cv2.imdecode(np.fromfile(str(p), np.uint8), cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)
            x = 243 + i * 86
            frame[520:588, x : x + 68] = cv2.resize(ico, (68, 68))
        got = {h.item_id for h in m.match_frame(frame)}
        self.assertEqual(got, set(ids))

    def _res(self, author: str, vid: str, title: str) -> VideoExtractionResult:
        return VideoExtractionResult(
            ok=True, source_url=f"https://www.bilibili.com/video/{vid}", platform="B站", video_id=vid,
            title=title, author=author, creator_fans=250000, champion_id="223",
            core_augments=["大法师"], core_item_ids=["3115", "3089", "3087"],
        )

    def test_same_items_two_creators_two_cards_unique_titles(self) -> None:
        rs = [self._res("甲", "BV1aaaaaaaaa", "大法师蛮王出装教学"), self._res("乙", "BV1bbbbbbbbb", "大法师蛮王出装教学")]
        es = build_creator_playstyle_entries(rs)
        self.assertEqual(len(es), 2)
        self.assertEqual(len({e["name"] for e in es}), 2)
        self.assertTrue(all(len(e["coreItemIds"]) == 3 for e in es))

    def test_overview_and_banned_author_rejected(self) -> None:
        self.assertEqual(build_creator_playstyle_entries([self._res("布锅锅", "BV1ccccccccc", "大法师出装教学")]), [])
        self.assertEqual(build_creator_playstyle_entries([self._res("甲", "BV1ddddddddd", "大法师一图流")]), [])
        self.assertEqual(build_creator_playstyle_entries([self._res("兰林汉的粉丝", "BV1fffffffff", "猴哥：AP纳尔一A秒人")]), [])
        self.assertEqual(build_creator_playstyle_entries([self._res("空白的心丶z", "BV1ggggggggg", "【小超梦海斗】开局亮剑")]), [])
        self.assertEqual(build_creator_playstyle_entries([self._res("想想凯菇会怎么发瘟", "BV1hhhhhhhhh", "驴酱海克斯大乱斗")]), [])
        self.assertEqual(build_creator_playstyle_entries([self._res("化学催化剂i", "BV1iiiiiiiii", "海克斯人品局鉴赏：抓抓乐机器人")]), [])

    def test_verified_build_not_padded_and_no_fake_situational(self) -> None:
        cid = "223"
        orig = self.store.trending_playstyles.get(cid)
        try:
            self.store.trending_playstyles[cid] = [{
                "id": "t1", "name": "测试卡", "platform": "B站实证", "coreAugments": ["大法师"],
                "coreItemIds": ["3115", "3089", "3087"], "sourceUrl": "https://www.bilibili.com/video/BV1aaaaaaaaa",
                "creator": "甲",
            }]
            adv = self.engine.recommend_build(cid, [], [])
            self.assertTrue(adv.is_verified)
            self.assertEqual([i.item_id for i in adv.items], ["3115", "3089", "3087"])
            self.assertEqual(adv.creator_name, "甲")
            # 博主实证卡未明示情境替换装时，绝不自动套公式生成假替换装
            self.assertEqual(adv.situational_items, [])
        finally:
            if orig is None:
                self.store.trending_playstyles.pop(cid, None)
            else:
                self.store.trending_playstyles[cid] = orig

    def test_overlay_prerequisite_tags_creator_and_lock_btn_visible(self) -> None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dongxiuskin.gui.mayhem_overlay import DynamicBuildBarOverlay

        app = QApplication.instance() or QApplication([])
        cid = "223"
        orig = self.store.trending_playstyles.get(cid)
        try:
            self.store.trending_playstyles[cid] = [{
                "id": "t_prereq", "name": "法转物测试卡", "platform": "B站实证",
                "coreAugments": ["纯粹主义者", "回归基本功", "物理转法术"],
                "coreItemIds": ["3115", "3089", "3087"],
                "sourceUrl": "https://www.bilibili.com/video/BV1eeeeeeeee",
                "creator": "驻韩研究员",
            }]
            adv = self.engine.recommend_build(cid, [], [])
            self.assertIn("⚡ 需纯粹主义者", adv.prerequisite_tags)
            self.assertIn("🚫 回归基本功(禁R)", adv.prerequisite_tags)
            self.assertIn("🔮 需法转物/物转法", adv.prerequisite_tags)

            bar = DynamicBuildBarOverlay(self.store)
            bar.update_build(adv, 0, 1)
            app.processEvents()
            self.assertFalse(bar.prereq_wrap.isHidden())
            self.assertGreaterEqual(bar.prereq_lay.count(), 3)
            # 无 skill_order 且无假 situational_items 且未锁定时，meta_row 与 🔓随缘 切换键仍必须可见且展示博主名
            self.assertFalse(bar.meta_row_wrap.isHidden())
            self.assertIn("驻韩研究员", bar.lbl_situational.text())
            self.assertEqual(bar.width(), 404)
            bar.close()
        finally:
            if orig is None:
                self.store.trending_playstyles.pop(cid, None)
            else:
                self.store.trending_playstyles[cid] = orig

    def test_explorer_page_hero_switch_never_squishes_cards(self) -> None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dongxiuskin.gui.mayhem_page import MayhemExplorerPage

        app = QApplication.instance() or QApplication([])
        page = MayhemExplorerPage(
            store=self.store,
            initial_enabled=True,
            on_toggle_overlay=lambda _: None,
            on_check_update=lambda: None,
            on_install_ocr=lambda: None,
            on_preview_overlay=lambda _: None,
            get_current_champion_id=lambda: 23,
            on_apply_playstyle=lambda *_: None,
        )
        try:
            page.resize(980, 680)
            page.reload_data(defer_grid=False)
            page.show()
            app.processEvents()
            for cid in ("23", "22", "41"):
                page.select_champion_by_id(cid)
                app.processEvents()
                cards = []
                for i in range(page.builds_list_lay.count()):
                    w = page.builds_list_lay.itemAt(i).widget()
                    if w is not None and w.objectName() == "SubCard":
                        cards.append(w)
                self.assertGreaterEqual(len(cards), 2, f"Expected >=2 verified cards on cid={cid}")
                for idx, w in enumerate(cards, 1):
                    req_h = w.heightForWidth(w.width()) if w.hasHeightForWidth() else w.sizeHint().height()
                    self.assertGreaterEqual(
                        w.height() + 4,
                        req_h,
                        f"Card #{idx} on cid={cid} squished: h={w.height()} < req={req_h}",
                    )
                    self.assertGreaterEqual(w.height(), 165)
        finally:
            page.close()

    def test_item_order_respects_chronological_ordinals_over_title_clickbait(self) -> None:
        from dongxiuskin.core.mayhem_video_extractor import DongxiuSkinMayhemVideoExtractor

        ext = DongxiuSkinMayhemVideoExtractor(self.store)
        res = ext.analyze_text(
            title="大帽秒杀流！大法师船长一桶核爆",
            transcript="这套船长海克斯大乱斗核心出装顺序：第一件先出残疫，第二件接着出兰德里的折磨，第三件出影焰，第四件补灭世者的死亡之帽，最后补虚空之杖。",
            champion_id_hint="41",
            source_url="https://www.bilibili.com/video/BV1order00001",
            platform="B站实证",
            video_id="BV1order00001",
            author="安逸天晴",
        )
        self.assertTrue(res.ok)
        self.assertEqual(
            res.core_item_names,
            ["残疫", "兰德里的折磨", "影焰", "灭世者的死亡之帽", "虚空之杖"],
        )


if __name__ == "__main__":
    unittest.main()
