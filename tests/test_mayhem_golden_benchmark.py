"""L1 & L2 & L4 海克斯大乱斗 V2.1 全片口播四源二分提取 + 双区 UI + 抖音持久化防滑块 黄金基准回归测试集。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DXSKIN_GAMING_SAFE", "1")

from dongxiuskin.core.mayhem_auth import (
    AuthCookieItem,
    clear_auth_cookies,
    get_auth_cookie_path,
    get_auth_status,
    load_douyin_local_storage,
    merge_cookies,
    save_douyin_local_storage,
)
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_engine import DongxiuSkinMayhemEngine
from dongxiuskin.core.mayhem_video_extractor import (
    DongxiuSkinMayhemVideoExtractor,
    _STARTER_GUARDIAN_ITEMS,
    build_creator_playstyle_entries,
    normalize_spoken_gaming_text,
)


class TestMayhemV2GoldenBenchmark(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parents[1]
        cls.store = DongxiuSkinMayhemDataStore(root / "data" / "mayhem")
        cls.engine = DongxiuSkinMayhemEngine(cls.store)
        cls.extractor = DongxiuSkinMayhemVideoExtractor(cls.store, whisper_model_size="small", max_audio_seconds=0)

    def test_spoken_gaming_slang_normalization_yasuo(self) -> None:
        raw = (
            "第一件盾叔，第二件绿叉，第三件15，前三件绝对固定不变；"
            "第四件开始缺吸血买破败，怕控制买水银，AP多买自然之力，拿到灰形治疗考虑真分；"
            "彩色找秘书同学、交响乐，金色找彗星治疗，白色找暗影积分。"
        )
        norm = normalize_spoken_gaming_text(raw)
        self.assertIn("盾书", norm)
        self.assertIn("死亡之舞", norm)
        self.assertIn("水银弯刀", norm)
        self.assertIn("会心治疗", norm)
        self.assertIn("振奋", norm)
        self.assertIn("秘术冲拳", norm)
        self.assertIn("暗影疾奔", norm)
        # 确保 15秒 / 15级 等正常数字绝不被误转成死亡之舞
        safe_num = normalize_spoken_gaming_text("大招冷却只有15秒，15级之后无敌")
        self.assertNotIn("死亡之舞", safe_num)

    def test_yasuo_yixiaodong_shieldbook_strict_core_vs_situational_split(self) -> None:
        """黄金用例 1 (BV1bJVJ6MEUo 以小冬·亚索盾书公式)：前三件必出 毁坏仪式→幻影之舞→死亡之舞，后续针对装严禁混入必出格。"""
        desc = (
            "出装：守护者战锤  盾书  绿叉  死舞  后续在破败、大穿、兰顿、自然之力、无尽、水银里任选\n"
            "海克斯全刷干找天胡：交响乐、秘冲、会心治疗、狂徒豪气、暗影疾奔、灵巧、魔转物"
        )
        spoken = (
            "[00:03] 盾书就是亚索的爹，出装上依旧舍弃鞋子啊，出门战锤加小书来保证前期战斗力。"
            "[00:11] 第一件盾叔，第二件绿叉，第三件15，前三件绝对公式不变！"
            "[00:17] 第四件开始缺吸血买破败，缺伤害买大穿，怕控制买水银，AP多买自然之力，暴击多买蓝盾，拿到彗星治疗或者吸血很多可以考虑绿甲。"
            "[00:35] 玩法上要记得主E。"
        )
        res = self.extractor.analyze_text(
            title="海斗2分钟第14期：亚索  盾书出装公式",
            transcript=spoken,
            spoken_transcript=spoken,
            description=desc,
            transcribed_duration_sec=100.0,
            duration_sec=100,
            champion_id_hint="157",
            source_url="https://www.bilibili.com/video/BV1bJVJ6MEUo",
            platform="B站实证",
            video_id="BV1bJVJ6MEUo",
            author="以小冬",
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.champion_id, "157")
        self.assertEqual(res.core_item_names[:3], ["毁坏仪式", "幻影之舞", "死亡之舞"])
        # 严禁出门守护者战锤或后续针对装塞入必出栏
        for starter_id in _STARTER_GUARDIAN_ITEMS:
            self.assertNotIn(starter_id, res.core_item_ids)
        for sit_name in ("自然之力", "兰顿之兆", "水银弯刀"):
            self.assertNotIn(sit_name, res.core_item_names)
        self.assertIn("守护者战锤", res.core_stage_note)
        self.assertIn("舍弃鞋子", res.core_stage_note)
        sit_names = {o["name"] for o in res.situational_options}
        self.assertTrue({"破败王者之刃", "多米尼克领主的致意", "自然之力", "兰顿之兆"}.issubset(sit_names))
        self.assertEqual(set(res.core_item_ids) & {o["itemId"] for o in res.situational_options}, set())
        self.assertIn("主E", res.skill_order)

        entries = build_creator_playstyle_entries([res])
        self.assertEqual(len(entries), 1)
        self.assertEqual(set(entries[0]["coreItemIds"]) & set(entries[0]["situationalItemIds"]), set())

    def test_entertainment_30pct_winrate_and_zero_build_hud_only_rejected(self) -> None:
        """黄金负例 (BV1Etxc6PEJd 黄铜爆音亚索)：自认三成胜率娱乐科研或口播零出装讲解必须拦截，严禁拿 HUD 强凑。"""
        res = self.extractor.analyze_text(
            title="海斗科研「黄铜爆音亚索」击飞不求人！30秒一次蓄力大喇叭??",
            transcript="今天科研一把黄铜爆音亚索，大概只有三成胜率，纯图一乐大家千万别在排位学。",
            spoken_transcript="今天科研一把黄铜爆音亚索，大概只有三成胜率，纯图一乐。",
            champion_id_hint="157",
            hud_item_ids=["3046", "3031", "6333"],
            source_url="https://www.bilibili.com/video/BV1Etxc6PEJd",
            video_id="BV1Etxc6PEJd",
            author="安逸天晴",
        )
        self.assertFalse(res.ok)

        res_no_verbal = self.extractor.analyze_text(
            title="亚索海斗精彩五杀时刻",
            transcript="这波直接EQ闪现接大招五杀帅不帅兄弟们点个赞！",
            spoken_transcript="这波直接EQ闪现接大招五杀帅不帅兄弟们点个赞！",
            champion_id_hint="157",
            hud_item_ids=["3046", "3031", "6333"],
            source_url="https://www.bilibili.com/video/BV1hudonly01",
            video_id="BV1hudonly01",
            author="测试博主",
        )
        self.assertFalse(res_no_verbal.ok)

    def test_cross_promo_bv_links_in_description_never_pollute_augments(self) -> None:
        """简介中带 BV 号的往期系列目录（如《海克斯焚诀》命运之武器BV1xxx）必须剥离，绝不污染当前视频海克斯。"""
        noisy_desc = (
            "《海克斯焚诀》系列：\n"
            "《海克斯焚诀》命运之武器BV1XExs64EmK\n"
            "《海克斯焚诀》之虚空裂隙BV1QXQJBuEhH\n"
            "海克斯大乱斗【奇亚娜】全方位攻略教程：BV1SzLc6bECH\n"
        )
        spoken = "AP卡莎核心海克斯拿虚幻武器和小蜜蜂，第一件出纳什之牙，第二件做斯塔缇克电刃，第三件黄昏与黎明，后面补虚空之杖和灭世者的死亡之帽。"
        res = self.extractor.analyze_text(
            title="AP卡莎最完美的出装公式！【海克斯大乱斗】",
            transcript=spoken,
            spoken_transcript=spoken,
            description=noisy_desc,
            champion_id_hint="145",
            source_url="https://www.bilibili.com/video/BV1ga1az6ELj",
            video_id="BV1ga1az6ELj",
            author="Hylon",
        )
        self.assertTrue(res.ok)
        self.assertNotIn("命运之武器", res.core_augments)
        self.assertNotIn("虚空裂隙", res.core_augments)
        self.assertIn("虚幻武器", res.core_augments)

    def test_dual_zone_engine_and_offscreen_ui_rendering(self) -> None:
        """L4 无头 GUI 验收：主界面卡片与局内 404px 浮层同时支持 ①~⑥ 必出装、出门节奏条与看阵容可选补装专区且锚点零漂移。"""
        from PySide6.QtWidgets import QApplication, QLabel
        from dongxiuskin.gui.mayhem_overlay import DynamicBuildBarOverlay
        from dongxiuskin.gui.mayhem_page import MayhemExplorerPage

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            # 构造带完整 coreStageNote + situationalOptions 的亚索实证卡验证双区渲染
            orig_157 = list(self.store.trending_playstyles.get("157") or [])
            try:
                self.store.trending_playstyles["157"] = [
                    {
                        "id": "v2_test_yasuo_shieldbook",
                        "name": "【战争交响乐】盾书核心战士流（以小冬）",
                        "platform": "B站实证",
                        "creator": "以小冬",
                        "creators": ["以小冬"],
                        "creatorCount": 1,
                        "creatorFans": 210000,
                        "hotTag": "📺 以小冬 · 21.0万粉",
                        "coreAugments": ["战争交响乐", "秘术冲拳", "会心治疗"],
                        "coreItemIds": ["123430", "3046", "6333"],
                        "coreItems": ["毁坏仪式", "幻影之舞", "死亡之舞"],
                        "coreStageNote": "出门守护者战锤+小书 · 舍弃鞋子 · 前3件固定",
                        "situationalItemIds": ["3153", "3036", "4401", "3143"],
                        "situationalOptions": [
                            {"itemId": "3153", "name": "破败王者之刃", "condition": "缺吸血"},
                            {"itemId": "3036", "name": "多米尼克领主的致意", "condition": "缺伤害"},
                            {"itemId": "4401", "name": "自然之力", "condition": "对面AP多"},
                            {"itemId": "3143", "name": "兰顿之兆", "condition": "对面暴击多"},
                        ],
                        "prerequisiteTags": ["✓ 无纯粹主义可用"],
                        "skillOrder": "主E",
                        "skillTip": "等对面交完控制先E小兵叠层",
                        "summary": "[全片口播+四源核验] 以小冬：盾书核心战士流",
                        "sourceUrl": "https://www.bilibili.com/video/BV1bJVJ6MEUo",
                    }
                ]
                engine = DongxiuSkinMayhemEngine(self.store)
                adv = engine.recommend_build("157", preferred_style_id="v2_test_yasuo_shieldbook", lock_style=True)
                self.assertEqual([x.name for x in adv.items], ["毁坏仪式", "幻影之舞", "死亡之舞"])
                self.assertEqual(adv.core_stage_note, "出门守护者战锤+小书 · 舍弃鞋子 · 前3件固定")
                self.assertEqual(len(adv.situational_items), 4)
                self.assertEqual(adv.situational_items[2].name, "自然之力")
                self.assertEqual(adv.situational_items[2].synergy_reason, "对面AP多")

                page = MayhemExplorerPage(
                    self.store,
                    False,
                    lambda _: None,
                    lambda: None,
                    lambda: None,
                    lambda: None,
                    lambda: 0,
                )
                page.resize(1180, 780)
                page.show()
                page.select_champion_by_id("157")
                app.processEvents()
                all_texts = "\n".join(lbl.text() for lbl in page.findChildren(QLabel))
                self.assertIn("① 首件", all_texts)
                self.assertIn("② 必出", all_texts)
                self.assertIn("出门与合成节奏", all_texts)
                self.assertIn("可选·AP多", all_texts)
                self.assertIn("可选·暴击/AD多", all_texts)
                self.assertIn("可选·缺吸血", all_texts)
                page.close()

                bar = DynamicBuildBarOverlay(self.store)
                bar.show()
                app.processEvents()
                bottom_before = bar.y() + bar.height()
                bar.update_build(adv, style_idx=0, style_total=4)
                app.processEvents()
                bottom_after = bar.y() + bar.height()
                self.assertEqual(bar.width(), 404)
                self.assertEqual(abs(bottom_after - bottom_before), 0)
                self.assertFalse(bar.lbl_stage_bar.isHidden())
                # 3 件固定装 + 4 件可选装：前 3 件可选装紧跟在固定装右侧内联显示，第 4 件溢到下方“更多可选”条
                self.assertFalse(bar.lbl_sit_bar.isHidden())
                self.assertIn("更多可选", bar.lbl_sit_bar.text())
                bar.close()
            finally:
                self.store.trending_playstyles["157"] = orig_157

    def test_douyin_persistent_local_storage_and_antispider_status(self) -> None:
        """Q3 回归：抖音扫码登录态持久化 localStorage 风控令牌（xmst/secsdk）并精准区分有效 vs 待滑块解锁。"""
        import time

        with tempfile.TemporaryDirectory() as td:
            dpath = Path(td)
            merge_cookies(
                get_auth_cookie_path(dpath),
                [
                    AuthCookieItem(".douyin.com", True, "/", True, int(time.time()) + 86400 * 30, "sessionid", "dy_sess_ok"),
                    AuthCookieItem(".bilibili.com", True, "/", True, int(time.time()) + 86400 * 30, "SESSDATA", "bili_ok"),
                ],
            )
            save_douyin_local_storage(dpath, {"xmst": "token_abc123", "secsdk_csrf": "ok"}, verify_required=True)
            st1 = get_auth_status(dpath)
            self.assertTrue(st1["douyin_logged_in"])
            self.assertTrue(st1["douyin_verify_required"])
            self.assertFalse(st1["douyin_antispider_ready"])

            save_douyin_local_storage(dpath, {"VERIFY_TOKEN": "passed"}, verify_required=False)
            st2 = get_auth_status(dpath)
            self.assertFalse(st2["douyin_verify_required"])
            self.assertTrue(st2["douyin_antispider_ready"])
            self.assertEqual(load_douyin_local_storage(dpath)["storage"]["xmst"], "token_abc123")

            clear_auth_cookies(dpath, "douyin")
            st3 = get_auth_status(dpath)
            self.assertFalse(st3["douyin_logged_in"])
            self.assertTrue(st3["bilibili_logged_in"])

    def test_q2_single_core_alternative_gate_and_soft_risk_ranking(self) -> None:
        """Q2 回归：单核心装必须同时具备明确适配符文+口播证据；软风险作者/标题只降权不硬拒。"""
        from dongxiuskin.core.mayhem_video_extractor import VideoExtractionResult, build_creator_playstyle_entries

        # 1) 单核心装 + 明确符文 + 口播证据 -> 通过
        r_single_ok = VideoExtractionResult(
            ok=True,
            source_url="https://www.douyin.com/video/9001",
            platform="抖音视频实证",
            video_id="9001",
            title="秘冲亚索第一件绿叉玩法出装",
            author="联盟张三",
            champion_id="157",
            champion_name="亚索",
            core_augments=["秘术冲拳"],
            core_item_ids=["3046"],
            core_item_names=["幻影之舞"],
            situational_options=[{"itemId": "6333", "name": "死亡之舞", "condition": "补防爆"}],
            spoken_transcript="[00:10] 秘术冲拳亚索第一件固定先出绿叉，后面看阵容补装",
            evidence_quotes=["[00:10] 秘术冲拳亚索第一件固定先出绿叉"],
        )
        # 2) 单核心装但无口播证据 -> 拒绝
        r_single_bad = VideoExtractionResult(
            ok=True,
            source_url="https://www.douyin.com/video/9002",
            platform="抖音视频实证",
            video_id="9002",
            title="亚索随便玩",
            author="测试号",
            champion_id="157",
            champion_name="亚索",
            core_augments=["秘术冲拳"],
            core_item_ids=["3046"],
            core_item_names=["幻影之舞"],
            spoken_transcript="",
            evidence_quotes=[],
        )
        # 3) 软风险作者（含“搞笑”）+ 软风险标题（含“英雄池”）-> 不硬拒，打 riskFlags 且排在无风险卡之后
        r_soft_risk = VideoExtractionResult(
            ok=True,
            source_url="https://www.bilibili.com/video/BV1softRisk01",
            platform="B站视频实证",
            video_id="BV1softRisk01",
            title="海斗英雄池扩容计划-72 亚索装甲冲击出装",
            author="LOL搞笑王子",
            champion_id="157",
            champion_name="亚索",
            core_augments=["装甲冲击"],
            core_item_ids=["226668", "6333"],
            core_item_names=["毁坏仪式", "死亡之舞"],
            spoken_transcript="[00:05] 亚索装甲冲击第一件盾书第二件死舞",
            evidence_quotes=["[00:05] 亚索装甲冲击第一件盾书第二件死舞"],
        )
        r_clean = VideoExtractionResult(
            ok=True,
            source_url="https://www.bilibili.com/video/BV1cleanPro01",
            platform="B站视频实证",
            video_id="BV1cleanPro01",
            title="秘术冲拳亚索盾书死舞核心出装",
            author="以小冬",
            champion_id="157",
            champion_name="亚索",
            core_augments=["秘术冲拳", "会心治疗", "暗影疾奔", "灵巧", "魔法转物理"],
            optional_augments=["鼓声暴起 低音轰鸣"],
            core_item_ids=["226668", "6333"],
            core_item_names=["毁坏仪式", "死亡之舞"],
            spoken_transcript="[00:08] 前两件固定盾书死舞",
            evidence_quotes=["[00:08] 前两件固定盾书死舞"],
        )
        entries = build_creator_playstyle_entries([r_single_ok, r_single_bad, r_soft_risk, r_clean])
        urls = [e["sourceUrl"] for e in entries]
        self.assertIn("https://www.douyin.com/video/9001", urls)
        self.assertNotIn("https://www.douyin.com/video/9002", urls)
        self.assertIn("https://www.bilibili.com/video/BV1softRisk01", urls)
        # 无风险专职教学排在软风险卡之前，且 coreAugments 5 个不再被截断为 4 个
        self.assertLess(urls.index("https://www.bilibili.com/video/BV1cleanPro01"), urls.index("https://www.bilibili.com/video/BV1softRisk01"))
        clean_e = next(e for e in entries if e["sourceUrl"] == "https://www.bilibili.com/video/BV1cleanPro01")
        self.assertEqual(len(clean_e["coreAugments"]), 5)
        self.assertEqual(clean_e["optionalAugments"], ["鼓声暴起 低音轰鸣"])
        risk_e = next(e for e in entries if e["sourceUrl"] == "https://www.bilibili.com/video/BV1softRisk01")
        self.assertIn("soft_author_risk", risk_e["riskFlags"])
        self.assertIn("soft_title_risk", risk_e["riskFlags"])

    def test_q2_multi_build_time_split_and_media_cache(self) -> None:
        """Q2 回归：单视频按时间段拆出多流派不串装 + 媒体证据缓存命中跳过下载/Whisper。"""
        from dongxiuskin.core.mayhem_video_extractor import VideoExtractionResult, build_creator_playstyle_entries

        r_multi = VideoExtractionResult(
            ok=True,
            source_url="https://www.douyin.com/video/9003",
            platform="抖音视频实证",
            video_id="9003",
            title="亚索的两种新玩法出装",
            author="联盟张三",
            champion_id="157",
            champion_name="亚索",
            style_name="鼓声暴起半肉流",
            time_range="00:10-00:30",
            core_augments=["鼓声暴起 低音轰鸣"],
            core_item_ids=["226668", "3046"],
            core_item_names=["毁坏仪式", "幻影之舞"],
            spoken_transcript="[00:10] 第一种鼓声暴起出盾书绿叉 [00:35] 第二种装甲冲击出兰顿反甲",
            evidence_quotes=["[00:10] 第一种鼓声暴起出盾书绿叉"],
            extra_builds=[
                {
                    "style_name": "装甲冲击纯肉流",
                    "time_range": "00:35-00:55",
                    "core_augments": ["装甲冲击"],
                    "optional_augments": ["坦克引擎"],
                    "core_item_ids": ["3143", "3075"],
                    "core_item_names": ["兰顿之兆", "荆棘之甲"],
                    "situational_options": [],
                    "core_stage_note": "护甲拉满",
                    "skill_order": "",
                    "skill_tip": "纯肉一Q千血",
                    "evidence_quotes": ["[00:35] 第二种装甲冲击出兰顿反甲"],
                }
            ],
        )
        entries = build_creator_playstyle_entries([r_multi])
        self.assertEqual(len(entries), 2)
        by_tr = {e["timeRange"]: e for e in entries}
        self.assertEqual(by_tr["00:10-00:30"]["coreItemIds"], ["226668", "3046"])
        self.assertEqual(by_tr["00:35-00:55"]["coreItemIds"], ["3143", "3075"])

        # 媒体证据缓存命中测试：不触发下载直接解析（标准 12 位 BV 号）
        vid = "BV1cacheTst9"
        cache_p = self.extractor._media_cache_path(vid)
        try:
            self.extractor.save_media_evidence_cache(
                vid,
                {
                    "video_id": vid,
                    "source_url": f"https://www.bilibili.com/video/{vid}",
                    "platform": "B站视频实证",
                    "title": "秘术冲拳亚索出装",
                    "author": "测试博主",
                    "spoken_transcript": "[00:05] 秘术冲拳亚索第一件毁坏仪式，第二件幻影之舞，第三件死亡之舞",
                    "burned_in_ocr": "",
                    "description": "",
                    "author_notes": "",
                    "visual_item_ids": [],
                    "hud_item_ids": [],
                },
            )
            res = self.extractor.extract_from_url(f"https://www.bilibili.com/video/{vid}", champion_id_hint="157", use_local_llm=False, use_media_cache=True)
            self.assertTrue(res.ok)
            self.assertIn("毁坏仪式", res.core_item_names)
        finally:
            if cache_p and cache_p.exists():
                cache_p.unlink()

    def test_q2_tiered_augment_scoring_and_hot_augment_coverage(self) -> None:
        """Q2 回归：成型必需符文打分显著高于可选适配符文；热门海克斯 Top-12 覆盖率准确计算。"""
        from dongxiuskin.core.mayhem_engine import compute_hero_augment_coverage

        orig_157 = self.store.trending_playstyles.get("157")
        try:
            self.store.trending_playstyles["157"] = [
                {
                    "id": "t_req",
                    "name": "必需命中卡",
                    "platform": "B站实证",
                    "creator": "博主A",
                    "sourceUrl": "https://www.bilibili.com/video/BV1req000001",
                    "coreAugments": ["秘术冲拳"],
                    "optionalAugments": [],
                    "coreItemIds": ["226668", "3046"],
                },
                {
                    "id": "t_opt",
                    "name": "仅可选命中卡",
                    "platform": "B站实证",
                    "creator": "博主B",
                    "sourceUrl": "https://www.bilibili.com/video/BV1opt000001",
                    "coreAugments": ["大法师"],
                    "optionalAugments": ["秘术冲拳"],
                    "coreItemIds": ["226668", "6333"],
                },
            ]
            # 找“秘术冲拳”的 augment id
            mc_id = next(aid for aid, info in self.store.augments.items() if "秘术冲拳" in str(info.get("name") or ""))
            adv = DongxiuSkinMayhemEngine(self.store).recommend_build("157", picked_ids=[mc_id])
            by_id = {s.style_id: s for s in adv.playstyles}
            self.assertGreater(by_id["t_req"].match_score, by_id["t_opt"].match_score)
            self.assertEqual(adv.playstyles[0].style_id, "t_req")

            cov = compute_hero_augment_coverage(self.store, {"157": self.store.trending_playstyles["157"]}, top_n=12)
            self.assertEqual(cov["heroes_with_cards"], 1)
            self.assertGreaterEqual(cov["per_hero"]["157"]["matched_hot_required_count"], 1)
            self.assertGreaterEqual(cov["per_hero"]["157"]["matched_hot_count"], cov["per_hero"]["157"]["matched_hot_required_count"])
            self.assertEqual(cov["per_hero"]["1"]["matched_hot_count"], 0)
        finally:
            if orig_157 is None:
                self.store.trending_playstyles.pop("157", None)
            else:
                self.store.trending_playstyles["157"] = orig_157

    def test_real_cache_regressions_1_to_8(self) -> None:
        """第 9 条回归：基于 tests/fixtures/real_cache_regression_samples.json 真实缓存样本验证 1~8 全部修复。"""
        import json
        from unittest.mock import patch
        from dongxiuskin.core.mayhem_engine import compute_hero_augment_coverage
        from dongxiuskin.core.mayhem_video_extractor import (
            VideoExtractionResult,
            build_creator_playstyle_entries,
            normalize_spoken_gaming_text,
        )

        fix_path = Path(__file__).resolve().parent / "fixtures" / "real_cache_regression_samples.json"
        samples = json.loads(fix_path.read_text(encoding="utf-8"))

        # 1) 真实缓存 BV1FvCXzGEzc：跨 [00:50] 暴击\n[00:52] 说 分段纠偏 -> 毁坏仪式 + 死亡之舞
        s_fv = samples["BV1FvCXzGEzc"]
        norm_fv = normalize_spoken_gaming_text(s_fv["spoken_transcript"])
        self.assertIn("毁坏仪式", norm_fv)
        self.assertIn("死亡之舞", norm_fv)
        r_fv = self.extractor.analyze_text(
            title=s_fv["title"],
            transcript=s_fv["spoken_transcript"],
            spoken_transcript=s_fv["spoken_transcript"],
            description=s_fv.get("description", ""),
            burned_in_ocr=s_fv.get("burned_in_ocr", ""),
            champion_id_hint="157",
            source_url=s_fv["source_url"],
            platform=s_fv["platform"],
            video_id="BV1FvCXzGEzc",
            author=s_fv["author"],
            llm_config=None,
        )
        self.assertTrue(r_fv.ok)
        self.assertIn("毁坏仪式", r_fv.core_item_names)
        self.assertIn("死亡之舞", r_fv.core_item_names)

        # 3) 真实缓存 BV1YZkDz9EEW：无口播/简介/字幕出装依据，仅有 HUD 装备栏 -> 一律拒绝
        s_hud = samples["BV1YZkDz9EEW"]
        r_hud = self.extractor.analyze_text(
            title=s_hud["title"],
            transcript=s_hud["spoken_transcript"],
            spoken_transcript=s_hud["spoken_transcript"],
            description=s_hud.get("description", ""),
            burned_in_ocr=s_hud.get("burned_in_ocr", ""),
            hud_item_ids=s_hud.get("hud_item_ids") or ["3046", "6333"],
            champion_id_hint="157",
            source_url=s_hud["source_url"],
            platform=s_hud["platform"],
            video_id="BV1YZkDz9EEW",
            author=s_hud["author"],
            llm_config=None,
        )
        self.assertFalse(r_hud.ok)
        self.assertIn("无口播/简介/字幕出装依据", r_hud.error)

        # 4) 真实缓存 BV1qwsx6PEhv (B站) vs 7709526483513372324 (抖音)：跨平台口播相似度去重，只留 1 套
        s_bili = samples["BV1qwsx6PEhv"]
        s_dy = samples["7709526483513372324"]
        r_bili_dup = VideoExtractionResult(
            ok=True, source_url=s_bili["source_url"], platform="B站视频实证", video_id="BV1qwsx6PEhv",
            title=s_bili["title"], author=s_bili["author"], champion_id="157", champion_name="亚索",
            core_augments=["弹跳蜜蜂", "鼓声暴起 低音轰鸣"], core_item_ids=["3032", "6333"],
            core_item_names=["育恩塔尔荒野箭", "死亡之舞"], spoken_transcript=s_bili["spoken_transcript"],
            evidence_quotes=["[00:42] 弹跳蜜蜂和鼓声暴起"],
        )
        r_dy_dup = VideoExtractionResult(
            ok=True, source_url=s_dy["source_url"], platform="抖音视频实证", video_id="7709526483513372324",
            title=s_dy["title"], author=s_dy["author"], champion_id="157", champion_name="亚索",
            core_augments=["弹跳蜜蜂", "鼓声暴起 低音轰鸣"], core_item_ids=["3032", "6333"],
            core_item_names=["育恩塔尔荒野箭", "死亡之舞"], spoken_transcript=s_dy["spoken_transcript"],
            evidence_quotes=["[00:43] 弹跳蜜蜂和鼓声暴起"],
        )
        dedup_entries = build_creator_playstyle_entries([r_bili_dup, r_dy_dup])
        self.assertEqual(len(dedup_entries), 1)

        # 5) 真实缓存 7720568486493211940 (单英雄标题带“一图流”仅软降权不硬拒) & BV1kKnt6vErV (“先做毁坏仪式”通过单核心门槛)
        s_zj = samples["7720568486493211940"]
        r_zj = VideoExtractionResult(
            ok=True, source_url=s_zj["source_url"], platform="抖音视频实证", video_id="7720568486493211940",
            title=s_zj["title"], author=s_zj["author"], champion_id="157", champion_name="亚索",
            core_augments=["秘术冲拳", "鼓声暴起 低音轰鸣"], core_item_ids=["123430", "6333"],
            core_item_names=["毁坏仪式", "死亡之舞"], spoken_transcript=s_zj["spoken_transcript"],
            evidence_quotes=["[00:56] 第一件无脑锁盾书"],
        )
        s_jy = samples["BV1kKnt6vErV"]
        r_jy = VideoExtractionResult(
            ok=True, source_url=s_jy["source_url"], platform="B站视频实证", video_id="BV1kKnt6vErV",
            title=s_jy["title"], author=s_jy["author"], champion_id="157", champion_name="亚索",
            core_augments=["鼓声暴起 低音轰鸣"], core_item_ids=["123430"],
            core_item_names=["毁坏仪式"], spoken_transcript=s_jy["spoken_transcript"],
            evidence_quotes=["[00:27] 所以 前期先做毁坏仪式"],
        )
        kept_5 = build_creator_playstyle_entries([r_zj, r_jy])
        kept_5_urls = [e["sourceUrl"] for e in kept_5]
        self.assertIn(s_zj["source_url"], kept_5_urls)
        self.assertIn(s_jy["source_url"], kept_5_urls)

        # 6) 已按指令移除抖音提取，仅支持 B站视频提取（确保不会再调用抖音下载通道）
        with tempfile.TemporaryDirectory() as td, patch(
            "dongxiuskin.core.mayhem_douyin_helper.download_douyin_media", return_value=True
        ) as mock_dl:
            with self.assertRaisesRegex(RuntimeError, "已移除抖音提取"):
                self.extractor._download_audio_or_subtitle(
                    "https://www.douyin.com/video/7696894177419031530",
                    Path(td),
                    media_url_hint="https://example.com/fake_play.mp4",
                )
            mock_dl.assert_not_called()

        # 7 & 8) 海克斯精确匹配（“虹吸”绝不误命中“灵魂虹吸”）+ 覆盖率分别报告仅必需与含可选
        siphon_id = next((aid for aid, info in self.store.augments.items() if str(info.get("name") or "").strip() == "虹吸"), "")
        soul_siphon_name = next((str(info.get("name") or "") for info in self.store.augments.values() if "灵魂虹吸" in str(info.get("name") or "")), "灵魂虹吸")
        if siphon_id:
            orig_157 = self.store.trending_playstyles.get("157")
            try:
                self.store.trending_playstyles["157"] = [
                    {
                        "id": "exact_test_1",
                        "name": "灵魂虹吸卡",
                        "platform": "B站实证",
                        "creator": "测试",
                        "sourceUrl": "https://www.bilibili.com/video/BV1exact00001",
                        "coreAugments": [soul_siphon_name],
                        "optionalAugments": ["弹跳蜜蜂"],
                        "coreItemIds": ["123430", "3046"],
                    }
                ]
                adv = DongxiuSkinMayhemEngine(self.store).recommend_build("157", picked_ids=[siphon_id])
                c = next(s for s in adv.playstyles if s.style_id == "exact_test_1")
                self.assertNotIn("虹吸", c.matched_augments)
                cov = compute_hero_augment_coverage(self.store, {"157": self.store.trending_playstyles["157"]}, top_n=12)
                y_cov = cov["per_hero"]["157"]
                self.assertIn("hot_augment_coverage_required_only", y_cov)
                self.assertIn("hot_augment_coverage_with_optional", y_cov)
                self.assertGreater(y_cov["matched_hot_count"], y_cov["matched_hot_required_count"])
            finally:
                if orig_157 is None:
                    self.store.trending_playstyles.pop("157", None)
                else:
                    self.store.trending_playstyles["157"] = orig_157

        # 10) 同一格二选一 (coreSlotChoices) + 顺序不完整 (orderIncomplete) + 去重按质量分择优
        r_low_q = VideoExtractionResult(
            ok=True, source_url=s_bili["source_url"], platform="B站视频实证", video_id="BV1qwsx6PEhv",
            title=s_bili["title"], author=s_bili["author"], champion_id="157", champion_name="亚索",
            core_augments=["弹跳蜜蜂"], core_item_ids=["3032", "6333"], core_item_names=["育恩塔尔荒野箭", "死亡之舞"],
            order_incomplete=True, spoken_transcript=s_bili["spoken_transcript"], evidence_quotes=[],
        )
        r_high_q = VideoExtractionResult(
            ok=True, source_url=s_dy["source_url"], platform="抖音视频实证", video_id="7709526483513372324",
            title=s_dy["title"], author=s_dy["author"], champion_id="157", champion_name="亚索",
            core_augments=["弹跳蜜蜂", "鼓声暴起 低音轰鸣"],
            core_item_ids=["3032", "3006", "123430", "6333"],
            core_item_names=["育恩塔尔荒野箭", "狂战士胫甲", "毁坏仪式", "死亡之舞"],
            core_slot_choices=[{"slotIndex": 0, "primaryItemId": "3032", "primaryName": "育恩塔尔荒野箭", "altItemId": "3046", "altName": "幻影之舞", "note": "首件二选一"}],
            skill_order="主E副Q",
            order_incomplete=False, spoken_transcript=s_dy["spoken_transcript"],
            evidence_quotes=["[00:58] 装备推荐 荒野箭 攻速鞋 毁坏仪式 死亡之舞"],
        )
        # 故意把低质量版本放前面，验证去重按质量分择优替换为高质量版本（不固定保留第一个）
        picked_best = build_creator_playstyle_entries([r_low_q, r_high_q])
        self.assertEqual(len(picked_best), 1)
        self.assertEqual(picked_best[0]["sourceUrl"], s_dy["source_url"])
        self.assertEqual(picked_best[0]["coreSlotChoices"][0]["altName"], "幻影之舞")
        self.assertFalse(picked_best[0]["orderIncomplete"])

        # 真实缓存 BV1Wya369Eww：口播只提中期影焰与第三件无尽，无前两件顺序 -> 必须标 orderIncomplete
        s_ap = samples["BV1Wya369Eww"]
        self.assertIn("第三件", s_ap["spoken_transcript"])
        self.assertNotIn("第一件", s_ap["spoken_transcript"])

    def test_v3_generic_architecture_gates(self) -> None:
        """V3 通用架构回归：模式字段判定、pypinyin 仅找候选+歧义拒收、未识别词日志、单条套路独立拒收不连累同视频。"""
        import json
        from unittest.mock import patch
        from dongxiuskin.core.mayhem_video_extractor import is_item_available_in_aram_mayhem

        # 1) 模式字段判定（绝不手写黑白名单）
        self.assertTrue(is_item_available_in_aram_mayhem(self.store.items.get("3008")))  # 暴食胫甲（嚎哭深渊可用）
        self.assertFalse(is_item_available_in_aram_mayhem(self.store.items.get("447109")))  # 残忍（仅斗魂竞技场）
        self.assertFalse(is_item_available_in_aram_mayhem(self.store.items.get("223008")))  # 竞技场版暴食胫甲

        # 2) 外置别名 + pypinyin 唯一匹配 + 多候选歧义拒收 + 未识别词记录
        iid_boot, nm_boot, st_boot = self.extractor.resolve_item_strict("吸血鞋", video_id="UT_V3")
        self.assertEqual((nm_boot, st_boot), ("暴食胫甲", "alias"))
        self.assertEqual(iid_boot, "3008")

        iid_arc, nm_arc, st_arc = self.extractor.resolve_item_strict("元湖", video_id="UT_V3")
        self.assertEqual((nm_arc, st_arc), ("公理圆弧", "pinyin_unique"))
        self.assertTrue(bool(iid_arc))

        # 模拟两个装备映射到同一拼音键 -> 必须返回 ambiguous 且拒绝
        orig_py = self.extractor._pinyin_to_items.get("ceshiqiyi")
        try:
            self.extractor._pinyin_to_items["ceshiqiyi"] = {"收集者", "无尽之刃"}
            iid_amb, nm_amb, st_amb = self.extractor.resolve_item_strict("测试歧义", video_id="UT_V3")
            self.assertEqual(iid_amb, "")
            self.assertEqual(st_amb, "ambiguous")
            self.assertIn("歧义", nm_amb)
        finally:
            if orig_py is None:
                self.extractor._pinyin_to_items.pop("ceshiqiyi", None)
            else:
                self.extractor._pinyin_to_items["ceshiqiyi"] = orig_py

        # 3) 单条套路独立拒收隔离（同视频里 1 条造假被拒写日志，另 1 条核对通过仍正常收录）
        with tempfile.TemporaryDirectory() as td:
            orig_dir = self.store.data_dir
            self.store.data_dir = Path(td)
            try:
                iid_unk, _nm_unk, st_unk = self.extractor.resolve_item_strict("神秘未收录装备XYZ", video_id="UT_V3")
                self.assertEqual((iid_unk, st_unk), ("", "unrecognized"))
                unk_log = Path(td) / "unrecognized_terms.jsonl"
                self.assertTrue(unk_log.exists())
                self.assertIn("神秘未收录装备XYZ", unk_log.read_text(encoding="utf-8"))

                mock_llm_out = {
                    "builds": [
                        {
                            "style_title": "幻觉错装路线",
                            "core_augments": ["珠光护手"],
                            "core_items": ["收集者", "毁坏仪式", "无尽之刃"],  # 毁坏仪式未在口播中出现 -> 必须拒收
                            "evidence_quotes": ["[00:10] 第一件收集者"],
                        },
                        {
                            "style_title": "正常实证路线",
                            "core_augments": ["珠光护手"],
                            "core_items": ["收集者", "公理圆弧", "暴食胫甲"],
                            "situational_options": [
                                {
                                    "item": "夺萃之镰",
                                    "trigger_type": "enemy",
                                    "condition": "前排非常多",
                                    "replace_item": "收集者",
                                    "quote": "[00:50] 前排非常多把收集者换成吸蓝刀",
                                },
                                {
                                    "item": "狂战士胫甲",
                                    "trigger_type": "augment",
                                    "condition": "有大腕",
                                    "replace_item": "暴食胫甲",
                                    "quote": "[00:55] 有大腕可以把吸血鞋换成攻速鞋",
                                },
                            ],
                            "evidence_quotes": ["[00:20] 先做收集者，第二件圆湖，然后吸血鞋"],
                        },
                    ]
                }
                spoken = (
                    "[00:20] 珠光护手卢锡安先做收集者，第二件圆湖，然后吸血鞋。"
                    "[00:50] 对面前排非常多把收集者换成吸蓝刀。"
                    "[00:55] 有大腕可以把吸血鞋换成攻速鞋。"
                )
                with patch.object(self.extractor, "_refine_with_optional_llm", return_value=mock_llm_out):
                    res = self.extractor.analyze_text(
                        title="珠光护手卢锡安出装教学",
                        transcript=spoken,
                        spoken_transcript=spoken,
                        champion_id_hint="236",
                        source_url="https://www.bilibili.com/video/BV1UTV3000001",
                        platform="B站视频实证",
                        video_id="BV1UTV3000001",
                        author="测试博主",
                        llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
                    )
                self.assertTrue(res.ok)
                self.assertEqual(res.core_item_names, ["收集者", "公理圆弧", "暴食胫甲"])
                self.assertEqual(res.extra_builds, [])
                # 验证换装条件保留了 triggerType / replaceItem / quote
                trig_types = {opt.get("triggerType") for opt in res.situational_options}
                self.assertEqual(trig_types, {"enemy", "augment"})
                # 验证被拒收的第 1 条已写入 extraction_reject_log.jsonl
                rej_log = Path(td) / "extraction_reject_log.jsonl"
                self.assertTrue(rej_log.exists())
                rej_lines = [json.loads(x) for x in rej_log.read_text(encoding="utf-8").splitlines() if x.strip()]
                self.assertTrue(any(r.get("style_title") == "幻觉错装路线" and r.get("reject_code") == "ungrounded_core_item" for r in rej_lines))
            finally:
                self.store.data_dir = orig_dir

    def test_v3_q1_universal_gate_swap_role_check_and_id_norm(self) -> None:
        """Q1 回归：通用路线必须有原文依据、换装装备严禁入固定格（卢锡安夺萃之镰）、狂妄总价2800、异构ID唯一映射否则隔离。"""
        import json
        from unittest.mock import patch
        from dongxiuskin.core.mayhem_video_extractor import (
            build_creator_playstyle_entries,
            normalize_item_id_for_aram_mayhem,
        )

        # Q1-3: 狂妄 total=2800 且严格解析命中 6697
        self.assertEqual(self.store.items["6697"]["total"], 2800)
        self.assertEqual(self.store.items["6697"]["category"], "complete_equipment")
        iid_hub, nm_hub, st_hub = self.extractor.resolve_item_strict("狂妄", video_id="UT_Q1")
        self.assertEqual((iid_hub, nm_hub, st_hub), ("6697", "狂妄", "exact"))

        # Q1-4: 异构 ID 唯一对应到嚎哭深渊才转换，否则隔离
        self.assertEqual(normalize_item_id_for_aram_mayhem(self.store, "126697"), ("6697", "normalized"))
        self.assertEqual(normalize_item_id_for_aram_mayhem(self.store, "447109"), ("", "isolated"))

        with tempfile.TemporaryDirectory() as td:
            orig_dir = self.store.data_dir
            self.store.data_dir = Path(td)
            try:
                # Q1-1a: 原文明确声明“不挑海克斯/保底出装” -> 允许空必需符文并标“通用”
                spoken_univ = "[00:10] 这套是不挑海克斯的保底出装，第一件收集者，第二件公理圆弧，第三件无尽之刃。"
                mock_univ = {
                    "builds": [{
                        "style_title": "不挑海克斯保底暴击流",
                        "required_augments": [],
                        "optional_augments": [],
                        "is_universal_route": True,
                        "core_items": ["收集者", "公理圆弧", "无尽之刃"],
                        "evidence_quotes": ["[00:10] 这套是不挑海克斯的保底出装，第一件收集者"],
                    }]
                }
                with patch.object(self.extractor, "_refine_with_optional_llm", return_value=mock_univ):
                    r_u = self.extractor.analyze_text(
                        title="卢锡安保底出装",
                        transcript=spoken_univ,
                        spoken_transcript=spoken_univ,
                        champion_id_hint="236",
                        source_url="https://www.bilibili.com/video/BV1UTQ1UNIV01",
                        platform="B站视频实证",
                        video_id="BV1UTQ1UNIV01",
                        author="测试博主",
                        llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
                    )
                self.assertTrue(r_u.ok)
                self.assertTrue(r_u.is_universal_route)
                self.assertEqual(r_u.core_augments, [])
                u_entries = build_creator_playstyle_entries([r_u])
                self.assertEqual(len(u_entries), 1)
                self.assertTrue(u_entries[0]["isUniversalRoute"])
                self.assertIn("🌐 通用", u_entries[0]["prerequisiteTags"])
                self.assertTrue(u_entries[0]["name"].startswith("【通用】"))

                # Q1-1b: 原文未声明通用/保底，只是没识别出符文 -> 严禁当通用，必须拒收
                spoken_no_aug = "[00:10] 第一件收集者，第二件公理圆弧，第三件无尽之刃。"
                with patch.object(self.extractor, "_refine_with_optional_llm", return_value=mock_univ):
                    r_no = self.extractor.analyze_text(
                        title="卢锡安出装",
                        transcript=spoken_no_aug,
                        spoken_transcript=spoken_no_aug,
                        champion_id_hint="236",
                        source_url="https://www.bilibili.com/video/BV1UTQ1NOAUG1",
                        platform="B站视频实证",
                        video_id="BV1UTQ1NOAUG1",
                        author="测试博主",
                        llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
                    )
                self.assertFalse(r_no.ok)
                self.assertIn("missing_required_augment", r_no.error)

                # Q1-2: 角色校验（卢锡安夺萃之镰只出现在“前排非常多把收集者换成吸蓝刀”，误填固定格必须拒收！）
                spoken_swap = (
                    "[00:25] 珠光护手卢锡安先出收集者、公理圆弧、无尽、吸血鞋、大穿、无穷饥渴。"
                    "\n[00:34] 如果对面前排非常多，把收集者换成吸蓝刀。"
                )
                mock_swap = {
                    "builds": [
                        {
                            "style_title": "错误把换装塞固定格",
                            "required_augments": ["珠光护手"],
                            "core_items": ["收集者", "公理圆弧", "无尽之刃", "暴食胫甲", "多米尼克领主的致意", "夺萃之镰"],
                            "evidence_quotes": ["[00:25] 先出收集者、公理圆弧、无尽、吸血鞋、大穿、无穷饥渴"],
                        },
                        {
                            "style_title": "正确区分固定格与换装",
                            "required_augments": ["珠光护手"],
                            "core_items": ["收集者", "公理圆弧", "无尽之刃", "暴食胫甲", "多米尼克领主的致意", "无穷饥渴"],
                            "situational_options": [
                                {
                                    "item": "夺萃之镰",
                                    "trigger_type": "enemy",
                                    "replace_item": "收集者",
                                    "condition": "对面前排非常多",
                                    "quote": "[00:34] 如果对面前排非常多，把收集者换成吸蓝刀",
                                }
                            ],
                            "evidence_quotes": ["[00:25] 先出收集者、公理圆弧、无尽、吸血鞋、大穿、无穷饥渴"],
                        },
                    ]
                }
                with patch.object(self.extractor, "_refine_with_optional_llm", return_value=mock_swap):
                    r_sw = self.extractor.analyze_text(
                        title="珠光护手卢锡安教学",
                        transcript=spoken_swap,
                        spoken_transcript=spoken_swap,
                        champion_id_hint="236",
                        source_url="https://www.bilibili.com/video/BV1UTQ1SWAP01",
                        platform="B站视频实证",
                        video_id="BV1UTQ1SWAP01",
                        author="测试博主",
                        llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
                    )
                self.assertTrue(r_sw.ok)
                self.assertEqual(
                    r_sw.core_item_names,
                    ["收集者", "公理圆弧", "无尽之刃", "暴食胫甲", "多米尼克领主的致意", "无穷饥渴"],
                )
                self.assertEqual(r_sw.extra_builds, [])
                self.assertEqual(r_sw.situational_options[0]["name"], "夺萃之镰")
                self.assertEqual(r_sw.situational_options[0]["replaceItem"], "收集者")
                rej_log = Path(td) / "extraction_reject_log.jsonl"
                rej_rows = [json.loads(x) for x in rej_log.read_text(encoding="utf-8").splitlines() if x.strip()]
                self.assertTrue(any(r.get("reject_code") == "swap_item_in_core" and "夺萃之镰" in r.get("detail", "") for r in rej_rows))
            finally:
                self.store.data_dir = orig_dir

    def test_q2_scripts_require_apply_to_live_and_backup(self) -> None:
        """Q2 门禁：全部 6 个批处理脚本必须默认写 candidates/，仅传 --apply-to-live 才写主库且写前自动备份。"""
        from dongxiuskin.core.mayhem_video_extractor import resolve_playstyle_output_path

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            live = d / "trending_playstyles.json"
            live.write_text('{"157": []}', encoding="utf-8")
            cand_p = resolve_playstyle_output_path(d, "demo_script", apply_to_live=False)
            self.assertEqual(cand_p.parent.name, "candidates")
            self.assertNotEqual(cand_p, live)
            live_p = resolve_playstyle_output_path(d, "demo_script", apply_to_live=True)
            self.assertEqual(live_p, live)
            backups = list((d / "candidates").glob("trending_playstyles_live_backup_*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), '{"157": []}')

        root = Path(__file__).resolve().parents[1]
        scripts = [
            "scripts/q3_expand_hot_heroes.py",
            "scripts/rebuild_dedicated_library.py",
            "scripts/backfill_all_platforms.py",
            "scripts/backfill_douyin_library.py",
            "scripts/extract_all_173_champions.py",
            "scripts/sync_all_champions_video_pipeline.py",
        ]
        for rel in scripts:
            txt = (root / rel).read_text(encoding="utf-8")
            self.assertIn("--apply-to-live", txt, f"{rel} 缺少 --apply-to-live 门禁")
            self.assertIn("resolve_playstyle_output_path", txt, f"{rel} 未调用统一安全写库门禁")
        sync_txt = (root / "scripts/sync_all_champions_video_pipeline.py").read_text(encoding="utf-8")
        self.assertNotIn('add_argument("--apply",', sync_txt)

    def test_q3a_slot_choice_rejects_order_swap_and_wrong_target(self) -> None:
        """Q3-A：先后顺序互换与跨定位错配不得写入 coreSlotChoices，同定位互斥替换正常放行。"""
        from unittest.mock import patch

        spoken = (
            "[00:01] 到底选荒野箭还是绿叉其实都是有原因的，拿了秘术冲拳先出绿叉，没拿秘术冲拳把绿叉换成荒野箭。"
            "[01:54] 出守护者后可以直接毁坏仪式，想先伤害先出荒野箭再毁坏仪式，出完这两件再出死亡之舞和大穿。"
        )
        mock_llm = {
            "is_valid_single_hero_build": True,
            "champion_name": "亚索",
            "builds": [
                {
                    "style_title": "秘术冲拳绿叉流",
                    "required_augments": ["秘术冲拳"],
                    "core_items": ["毁坏仪式", "幻影之舞", "死亡之舞", "多米尼克领主的致意"],
                    "core_slot_choices": [
                        # 错配到毁坏仪式 + 顺序调换措辞 -> 必须拦截
                        {"slot_index": 0, "primary": "毁坏仪式", "alt": "育恩塔尔荒野箭", "note": "首件按喜好调换"},
                        # 正确同定位二选一：绿叉(1) <-> 荒野箭 -> 正常放行
                        {"slot_index": 1, "primary": "幻影之舞", "alt": "育恩塔尔荒野箭", "note": "同定位二选一"},
                    ],
                    "evidence_quotes": ["[00:01] 到底选荒野箭还是绿叉"],
                }
            ],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=mock_llm):
            res = self.extractor.analyze_text(
                title="亚索绿叉荒野箭教学",
                transcript=spoken,
                spoken_transcript=spoken,
                champion_id_hint="157",
                source_url="https://www.bilibili.com/video/BV1UTQ3ASLOT1",
                platform="B站视频实证",
                video_id="BV1UTQ3ASLOT1",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertTrue(res.ok)
        self.assertEqual(len(res.core_slot_choices), 1)
        self.assertEqual(res.core_slot_choices[0]["slotIndex"], 1)
        self.assertEqual(res.core_slot_choices[0]["primaryName"], "幻影之舞")
        self.assertEqual(res.core_slot_choices[0]["altName"], "育恩塔尔荒野箭")

    def test_q3b_universal_route_positive_and_negative_cases(self) -> None:
        """Q3-B：仅原文明确给出“没拿到某海克斯也能这么出”时放行，普通“常规/稳健”无声明反例必须拒收。"""
        from unittest.mock import patch

        pos_spoken = "[00:05] 别再只盯着秘术冲拳了，没拿到彩色海克斯也能玩，破败起手接无尽之刃，第三件死亡之舞。"
        pos_llm = {
            "is_valid_single_hero_build": True,
            "champion_name": "亚索",
            "builds": [{
                "style_title": "破败无尽通用线",
                "required_augments": [],
                "is_universal_route": True,
                "core_items": ["破败王者之刃", "无尽之刃", "死亡之舞"],
                "evidence_quotes": ["[00:05] 没拿到彩色海克斯也能玩，破败起手接无尽之刃，第三件死亡之舞"],
            }],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=pos_llm):
            r_pos = self.extractor.analyze_text(
                title="海斗亚索通用思路",
                transcript=pos_spoken,
                spoken_transcript=pos_spoken,
                champion_id_hint="157",
                source_url="https://www.bilibili.com/video/BV1UTQ3BPOS01",
                platform="B站视频实证",
                video_id="BV1UTQ3BPOS01",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertTrue(r_pos.ok)
        self.assertTrue(r_pos.is_universal_route)

        # 反例：只说“常规出装、打法稳健、没拿到人头、没有暴击率/没有CD”，未明确说明没拿到某海克斯也能这么出 -> 必须拒收
        for idx, neg_spoken in enumerate([
            "[00:05] 这局我们走常规出装，破败接无尽之刃，打法稳健一点就行。",
            "[00:05] 前期没拿到人头也没关系，先出破败再补无尽之刃慢慢发育。",
            "[00:05] 这件装备没有暴击率，第三件就补无尽之刃，破败起手就行。",
            "[00:05] 这件装备没有CD还很贵不推荐，直接出破败和无尽之刃。",
        ]):
            neg_llm = {
                "is_valid_single_hero_build": True,
                "champion_name": "亚索",
                "builds": [{
                    "style_title": "破败无尽路线",
                    "required_augments": [],
                    "is_universal_route": True,
                    "core_items": ["破败王者之刃", "无尽之刃"],
                    "evidence_quotes": [neg_spoken],
                }],
            }
            with patch.object(self.extractor, "_refine_with_optional_llm", return_value=neg_llm):
                r_neg = self.extractor.analyze_text(
                    title="亚索常规打法",
                    transcript=neg_spoken,
                    spoken_transcript=neg_spoken,
                    champion_id_hint="157",
                    source_url=f"https://www.bilibili.com/video/BV1UTQ3BNEG0{idx}",
                    platform="B站视频实证",
                    video_id=f"BV1UTQ3BNEG0{idx}",
                    author="测试博主",
                    llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
                )
            self.assertFalse(r_neg.ok, f"反例 {idx} 不应放行通用路线")

    def test_q4_dedupe_merges_independent_but_not_repost_credibility(self) -> None:
        """Q4：同英雄同装备同必需符文合并去重；同内容搬运不累加 creatorCount，独立博主才累加。"""
        from dongxiuskin.core.mayhem_video_extractor import dedupe_playstyles_by_signature

        # 搬运对（同名 + 括号后缀）
        repost_pair = [
            {
                "name": "珠光手镯大招秒杀流",
                "coreItemIds": ["6697", "6676", "3031"],
                "coreAugments": ["珠光手镯", "珠光护手"],
                "creator": "博主甲",
                "creators": ["博主甲"],
                "creatorCount": 1,
                "sourceUrl": "https://www.bilibili.com/video/BV1AAAA",
                "sourceUrls": ["https://www.bilibili.com/video/BV1AAAA"],
                "evidenceQuotes": ["[00:10] 先出狂妄收集者无尽"],
            },
            {
                "name": "珠光手镯大招秒杀流（抖音主播）",
                "coreItemIds": ["6697", "6676", "3031"],
                "coreAugments": ["珠光护手", "珠光手镯"],
                "creator": "抖音搬运号",
                "creators": ["抖音搬运号"],
                "creatorCount": 1,
                "sourceUrl": "https://www.douyin.com/video/7700000001",
                "sourceUrls": ["https://www.douyin.com/video/7700000001"],
                "evidenceQuotes": ["[00:10] 先出狂妄收集者无尽"],
            },
        ]
        res_repost = dedupe_playstyles_by_signature(repost_pair)
        self.assertEqual(len(res_repost), 1)
        self.assertEqual(res_repost[0]["creatorCount"], 1)
        self.assertEqual(len(res_repost[0]["sourceUrls"]), 2)

        # 独立博主对（不同标题 + 不同口播文案 + 不同作者）
        indep_pair = [
            {
                "name": "回响施放即时战力AP流",
                "coreItemIds": ["6655", "4645", "3089"],
                "coreAugments": ["回响施放"],
                "creator": "博主甲",
                "creators": ["博主甲"],
                "creatorCount": 1,
                "sourceUrl": "https://www.bilibili.com/video/BV1BBBB",
                "sourceUrls": ["https://www.bilibili.com/video/BV1BBBB"],
                "evidenceQuotes": ["[00:20] 拿回响直接卢登影焰帽子打爆发"],
            },
            {
                "name": "回响Q丢子流",
                "coreItemIds": ["6655", "4645", "3089"],
                "coreAugments": ["回响施放"],
                "creator": "博主乙",
                "creators": ["博主乙"],
                "creatorCount": 1,
                "sourceUrl": "https://www.bilibili.com/video/BV1CCCC",
                "sourceUrls": ["https://www.bilibili.com/video/BV1CCCC"],
                "evidenceQuotes": ["[01:05] 远距离疯狂甩Q消耗前排非常舒服"],
            },
        ]
        res_indep = dedupe_playstyles_by_signature(indep_pair)
        self.assertEqual(len(res_indep), 1)
        self.assertEqual(res_indep[0]["creatorCount"], 2)
        self.assertEqual(res_indep[0]["creators"], ["博主甲", "博主乙"])

    def test_invalid_required_augment_and_7_item_overflow_transparency(self) -> None:
        """追加 1 & 2：非法必需符文（不在 augments.json）直接拒收；口播 7 件装备不静默截断，第 7 件显式顺延备选。"""
        from unittest.mock import patch

        # 1. 非法必需符文拒收
        bad_aug_llm = {
            "is_valid_single_hero_build": True,
            "champion_name": "卡莎",
            "builds": [{
                "style_title": "虚假符文测试",
                "required_augments": ["不存在的假海克斯"],
                "core_items": ["影焰", "风暴狂涌"],
                "evidence_quotes": ["[00:10] 不存在的假海克斯出影焰风暴狂涌"],
            }],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=bad_aug_llm):
            r_bad = self.extractor.analyze_text(
                title="卡莎测试",
                transcript="[00:10] 不存在的假海克斯出影焰风暴狂涌",
                spoken_transcript="[00:10] 不存在的假海克斯出影焰风暴狂涌",
                champion_id_hint="145",
                source_url="https://www.bilibili.com/video/BV1UTBADAU01",
                platform="B站视频实证",
                video_id="BV1UTBADAU01",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertFalse(r_bad.ok)
        self.assertIn("augments.json", r_bad.error)

        # 2. 7 件成装显式顺延不静默截断
        spoken_7 = "[00:14] 核心必拿小蜜蜂，出装选择影焰、风暴狂涌、虚空之杖、灭世者的死亡之帽、魔宗、视界专注和黯炎火炬。"
        llm_7 = {
            "is_valid_single_hero_build": True,
            "champion_name": "卡莎",
            "builds": [{
                "style_title": "小蜜蜂范围特效流",
                "required_augments": ["小蜜蜂！！！"],
                "core_items": ["影焰", "风暴狂涌", "虚空之杖", "灭世者的死亡之帽", "魔宗", "视界专注", "黯炎火炬"],
                "evidence_quotes": [spoken_7],
            }],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=llm_7):
            r_7 = self.extractor.analyze_text(
                title="卡莎小蜜蜂教学",
                transcript=spoken_7,
                spoken_transcript=spoken_7,
                champion_id_hint="145",
                source_url="https://www.bilibili.com/video/BV1UTOVER07",
                platform="B站视频实证",
                video_id="BV1UTOVER07",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertTrue(r_7.ok)
        self.assertEqual(len(r_7.core_item_ids), 6)
        self.assertTrue(any(o["name"] == "黯炎火炬" and o.get("triggerType") == "overflow" for o in r_7.situational_options))
        self.assertIn("黯炎火炬", r_7.core_stage_note)

    def test_q2_llm_unavailable_rejects_without_regex_fallback_and_breaker(self) -> None:
        """Q2：LLM 返回为空时直接拒收并标 retryable=True（严禁静默降级正则）；批处理连续失败触发熔断暂停。"""
        from unittest.mock import patch
        from dongxiuskin.core.mayhem_video_extractor import BatchLLMCircuitBreaker, VideoExtractionResult

        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=None):
            r = self.extractor.analyze_text(
                title="海斗亚索教学",
                transcript="[00:05] 秘术冲拳亚索第一件破败第二件无尽第三件死亡之舞。",
                spoken_transcript="[00:05] 秘术冲拳亚索第一件破败第二件无尽第三件死亡之舞。",
                champion_id_hint="157",
                source_url="https://www.bilibili.com/video/BV1UTLLMFAIL1",
                platform="B站视频实证",
                video_id="BV1UTLLMFAIL1",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertFalse(r.ok)
        self.assertEqual(r.error_code, "llm_unavailable")
        self.assertTrue(r.retryable)

        br = BatchLLMCircuitBreaker(max_consecutive_failures=2)
        self.assertFalse(br.record("BV_CONTENT", VideoExtractionResult(ok=False, source_url="u0", error="无口播")))
        self.assertEqual(len(br.content_rejects), 1)
        self.assertEqual(len(br.retryable_queue), 0)
        self.assertFalse(br.record("BV_LLM1", r))
        self.assertTrue(br.record("BV_LLM2", r))
        self.assertTrue(br.paused)
        self.assertEqual(len(br.retryable_queue), 2)

    def test_q1_shield_heal_infer_and_synergy_no_last_rule_fallback(self) -> None:
        """Q1：shield_heal 不应因裸词“友军”误标，且 synergy_rules 同步不得把无匹配 tag 符文灌入末条规则。"""
        from dongxiuskin.core.mayhem_live_sync import _infer_augment_tags

        self.assertNotIn("shield_heal", _infer_augment_tags("小猫咪找妈妈", "站在一个友军的附近获得移动速度。"))
        self.assertNotIn("shield_heal", _infer_augment_tags("哎哟，我的硬币！", "参与击杀掉落硬币，你和友军可以收集。"))
        self.assertIn("shield_heal", _infer_augment_tags("强力护盾", "当你获得护盾时获得适应之力。"))
        self.assertIn("shield_heal", _infer_augment_tags("急救用具", "获得20%治疗和护盾强度。"))

    def test_order_preference_not_rejected_as_swap_and_overflow_timestamp(self) -> None:
        """追加1/2：固定格先后顺序偏好不误杀整卡，真实替换冲突仍拒收；多流派溢出装备优先匹配本流派时间戳。"""
        from unittest.mock import patch

        spoken_order = (
            "[00:22] 没拿到秘术冲拳时把绿叉换成荒野箭。"
            "[01:57] 第一件荒野箭再出毁坏仪式，想先容错的先出毁坏仪式，然后死亡之舞。"
        )
        llm_order = {
            "is_valid_single_hero_build": True,
            "champion_name": "亚索",
            "builds": [{
                "style_title": "无秘冲荒野箭保底流",
                "is_universal_route": True,
                "required_augments": [],
                "core_items": ["育恩塔尔荒野箭", "毁坏仪式", "死亡之舞"],
                "situational_options": [
                    {"item": "毁坏仪式", "condition": "想先容错时可以先出", "trigger_type": "stage", "quote": "[01:57] 想先容错的先出毁坏仪式"}
                ],
                "evidence_quotes": ["[00:22] 没拿到秘术冲拳时把绿叉换成荒野箭"],
            }],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=llm_order):
            r_ok = self.extractor.analyze_text(
                title="亚索海斗教学",
                transcript=spoken_order,
                spoken_transcript=spoken_order,
                champion_id_hint="157",
                source_url="https://www.bilibili.com/video/BV1UTORD001",
                platform="B站视频实证",
                video_id="BV1UTORD001",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertTrue(r_ok.ok)
        self.assertEqual(r_ok.core_item_names, ["育恩塔尔荒野箭", "毁坏仪式", "死亡之舞"])
        # 真实替换冲突仍必须拒收
        llm_real_swap = {
            "is_valid_single_hero_build": True,
            "champion_name": "亚索",
            "builds": [{
                "style_title": "误入替换装测试",
                "required_augments": ["秘术冲拳"],
                "core_items": ["幻影之舞", "育恩塔尔荒野箭", "死亡之舞"],
                "situational_options": [
                    {"item": "育恩塔尔荒野箭", "replace_item": "幻影之舞", "condition": "没拿到秘术冲拳时替换绿叉", "trigger_type": "augment"}
                ],
                "evidence_quotes": ["[00:22] 没拿到秘术冲拳时把绿叉换成荒野箭"],
            }],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=llm_real_swap):
            r_rej = self.extractor.analyze_text(
                title="亚索海斗教学",
                transcript=spoken_order,
                spoken_transcript=spoken_order,
                champion_id_hint="157",
                source_url="https://www.bilibili.com/video/BV1UTORD002",
                platform="B站视频实证",
                video_id="BV1UTORD002",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertFalse(r_rej.ok)

    def test_q1_creator_admission_and_q3_slot_choice_mirror(self) -> None:
        """Q1：白名单优先、池外>=3万粉、批产号拦截、粉丝未知记None单独隔离可重试；Q3：replaceItem 同步镜像至对应格二选一。"""
        from unittest.mock import patch
        from dongxiuskin.core.mayhem_video_extractor import (
            evaluate_creator_admission,
            fetch_bilibili_creator_fans,
        )

        wl = {"安逸天晴", "驻韩研究员"}
        self.assertEqual(evaluate_creator_admission("安逸天晴", None, wl)["status"], "whitelist")
        self.assertEqual(evaluate_creator_admission("海斗小助手", 999999, wl)["status"], "batch_helper_blocked")
        r_anon = evaluate_creator_admission("抖音主播", None, wl)
        self.assertFalse(r_anon["admitted"])
        self.assertEqual(r_anon["status"], "author_missing")
        self.assertTrue(r_anon["retryable"])
        # 粉丝查询失败必须为 None -> fans_unknown & retryable=True（不能记成 0）
        r_unk = evaluate_creator_admission("某外部博主", None, wl)
        self.assertFalse(r_unk["admitted"])
        self.assertEqual(r_unk["status"], "fans_unknown")
        self.assertTrue(r_unk["retryable"])
        # 池外低粉拦截（不可重试）
        r_low = evaluate_creator_admission("某外部博主", 12000, wl)
        self.assertFalse(r_low["admitted"])
        self.assertEqual(r_low["status"], "low_fans")
        self.assertFalse(r_low["retryable"])
        # 池外 >= 3 万粉放行
        self.assertEqual(evaluate_creator_admission("某达标博主", 35000, wl)["status"], "admitted_external")
        # fetch_bilibili_creator_fans 网络失败返回 None 而非 0
        with patch("urllib.request.urlopen", side_effect=OSError("network down")):
            fans, _, _ = fetch_bilibili_creator_fans("BV1TESTFAIL01")
        self.assertIsNone(fans)

        # Q3：situational_options 带 replace_item 指向第 1 格时，自动同步到 core_slot_choices[0]
        spoken = "[00:10] 拿秘术冲拳先出绿叉快速成型压Q到1.33秒。[00:22] 没拿秘术冲拳把绿叉换成数值更高的荒野箭。[00:35] 第二件出死亡之舞，第三件多米尼克领主的致意。"
        llm_mock = {
            "is_valid_single_hero_build": True,
            "champion_name": "亚索",
            "builds": [{
                "style_title": "秘冲绿叉流",
                "required_augments": ["秘术冲拳"],
                "core_items": ["幻影之舞", "死亡之舞", "多米尼克领主的致意"],
                "core_slot_choices": [],
                "situational_options": [{
                    "item": "育恩塔尔荒野箭",
                    "replace_item": "幻影之舞",
                    "trigger_type": "augment",
                    "condition": "拿秘术冲拳出绿叉快速成型，没拿秘术冲拳数值不够换荒野箭",
                    "quote": spoken,
                }],
                "evidence_quotes": [spoken],
            }],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=llm_mock):
            r_mir = self.extractor.analyze_text(
                title="亚索海斗教学",
                transcript=spoken,
                spoken_transcript=spoken,
                champion_id_hint="157",
                source_url="https://www.bilibili.com/video/BV1UTMIR001",
                platform="B站视频实证",
                video_id="BV1UTMIR001",
                author="测试博主",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertTrue(r_mir.ok)
        self.assertEqual(len(r_mir.core_slot_choices), 1)
        self.assertEqual(r_mir.core_slot_choices[0]["slotIndex"], 0)
        self.assertEqual(r_mir.core_slot_choices[0]["primaryName"], "幻影之舞")
        self.assertEqual(r_mir.core_slot_choices[0]["altName"], "育恩塔尔荒野箭")

    def test_q2_dual_run_stability_gate(self) -> None:
        from dongxiuskin.core.mayhem_video_extractor import evaluate_extraction_stability

        c_base = {
            "name": "【秘术冲拳】秘冲绿叉流",
            "coreItemIds": ["3046", "123430", "6333", "3036"],
            "coreItems": ["幻影之舞", "毁坏仪式", "死亡之舞", "多米尼克领主的致意"],
            "coreAugments": ["秘术冲拳", "生机迸发"],
        }
        c_same_aug_reordered = {
            **c_base,
            "coreAugments": ["生机迸发", "秘术冲拳"],
        }
        r_ok = evaluate_extraction_stability([c_base], [c_same_aug_reordered])
        self.assertTrue(r_ok["stable"])

        c_item_order_diff = {
            **c_base,
            "coreItemIds": ["123430", "3046", "6333", "3036"],
            "coreItems": ["毁坏仪式", "幻影之舞", "死亡之舞", "多米尼克领主的致意"],
        }
        r_ord = evaluate_extraction_stability([c_base], [c_item_order_diff])
        self.assertFalse(r_ord["stable"])
        self.assertIn("顺序不一致", r_ord["reason"])

        c_item_missing = {
            **c_base,
            "coreItemIds": ["3046", "6333"],
            "coreItems": ["幻影之舞", "死亡之舞"],
        }
        r_miss = evaluate_extraction_stability([c_base], [c_item_missing])
        self.assertFalse(r_miss["stable"])
        self.assertIn("集合不一致", r_miss["reason"])

        c_aug_diff = {**c_base, "coreAugments": ["秘术冲拳"]}
        r_aug = evaluate_extraction_stability([c_base], [c_aug_diff])
        self.assertFalse(r_aug["stable"])
        self.assertIn("必需符文不一致", r_aug["reason"])

        r_cnt = evaluate_extraction_stability([c_base], [c_base, c_aug_diff])
        self.assertFalse(r_cnt["stable"])
        self.assertIn("拆卡数量不一致", r_cnt["reason"])

    def test_v4_freshness_conditional_order_single_match_skill_and_route_cond(self) -> None:
        from unittest.mock import patch
        from dongxiuskin.core.mayhem_video_extractor import (
            _extract_conditional_route_prerequisite,
            _is_single_match_commentary,
            build_creator_playstyle_entries,
            evaluate_video_freshness,
        )

        # Rule 1: freshness gate (> 2026-06-22), unknown date isolated & retryable
        self.assertTrue(evaluate_video_freshness("2026-06-23")["admitted"])
        self.assertFalse(evaluate_video_freshness("2026-06-22")["admitted"])
        self.assertEqual(evaluate_video_freshness("2026-06-22")["status"], "expired")
        unk = evaluate_video_freshness(None)
        self.assertFalse(unk["admitted"])
        self.assertEqual(unk["status"], "date_unknown")
        self.assertTrue(unk["retryable"])

        # Rule 3: single-match commentary rejected (BV1Wya369Eww pattern), structured guide admitted
        sm, _ = _is_single_match_commentary(
            "当你玩ap亚索拿到了牙仙子＋珠光护手！一个e技能秒杀对手！",
            "[00:02] 宝宝，我们今天来玩黑夜使者亚索。[00:06] 开局拿下有始有终。[00:09] 这把牙仙子法爆AP锁",
            "",
            order_incomplete=True,
        )
        self.assertTrue(sm)
        sm_ok, _ = _is_single_match_commentary(
            "AP卡莎最完美的出装公式！【海克斯大乱斗】",
            "[00:07] 如果七级之前有虚幻武器可以直接做黄昏与黎明，没拿到先出纳什之牙，第二件做电刀",
            "",
            order_incomplete=False,
        )
        self.assertFalse(sm_ok)

        # Rule 5: negative/conditional prerequisite NEVER labeled "通用"
        rc = _extract_conditional_route_prerequisite("无CD海克斯电刀攻速流", "", ["[00:03] 没有CD海克斯千万不要玩蘑菇流"], "")
        self.assertEqual(rc, "没有CD类海克斯时")

        # Rule 2 + Rule 4 + Rule 5 integrated through analyze_text + build_creator_playstyle_entries
        spoken = "[00:03] 没有CD海克斯不要玩蘑菇流，第一件电刀，第二件纳什之牙，第三件虚空之杖，主E副Q。"
        llm_mock = {
            "is_valid_single_hero_build": True,
            "champion_name": "提莫",
            "builds": [{
                "style_title": "电刀攻速流",
                "required_augments": [],
                "is_universal_route": True,
                "route_condition": "没有CD类海克斯时",
                "core_items": ["斯塔缇克电刃", "纳什之牙", "虚空之杖"],
                "conditional_build_orders": [
                    {"condition": "7级前有虚幻武器", "items": ["纳什之牙", "斯塔缇克电刃", "虚空之杖"], "quote": spoken},
                    {"condition": "没有CD类海克斯时", "items": ["斯塔缇克电刃", "纳什之牙", "虚空之杖"], "quote": spoken},
                ],
                "skill_order": "主E副Q",
                "evidence_quotes": [spoken],
            }],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=llm_mock):
            res = self.extractor.analyze_text(
                title="海斗2分钟：提莫出装顺序教学",
                transcript=spoken,
                spoken_transcript=spoken,
                champion_id_hint="17",
                source_url="https://www.bilibili.com/video/BV1UTV40001",
                platform="B站视频实证",
                video_id="BV1UTV40001",
                author="以小冬",
                published_date="2026-12-01",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertTrue(res.ok)
        self.assertEqual(res.published_date, "2026-12-01")
        self.assertEqual(res.skill_order, "主E副Q")
        self.assertFalse(res.is_universal_route)
        self.assertEqual(res.route_condition, "没有CD类海克斯时")
        self.assertEqual(len(res.conditional_build_orders), 2)
        entries = build_creator_playstyle_entries([res])
        self.assertEqual(len(entries), 1)
        e0 = entries[0]
        self.assertFalse(e0["isUniversalRoute"])
        self.assertNotIn("通用", e0["name"])
        self.assertIn("没有CD类海克斯时", e0["name"])
        self.assertEqual(e0["publishDate"], "2026-12-01")
        self.assertEqual(len(e0["conditionalBuildOrders"]), 2)

    def test_v5_outline_or_augment_trivia_and_short_build_isolation(self) -> None:
        from unittest.mock import patch
        from dongxiuskin.core.mayhem_video_extractor import (
            _format_augment_groups_text,
            _is_mechanism_or_trivia_video,
            build_creator_playstyle_entries,
            evaluate_extraction_stability,
        )

        # 1) OR vs AND augment condition formatting & stability gate
        self.assertEqual(
            _format_augment_groups_text([["珠光护手", "珠光手镯"]], ["珠光护手", "珠光手镯"]),
            "珠光护手 或 珠光手镯",
        )
        self.assertEqual(
            _format_augment_groups_text([["亮出你的剑"], ["牙仙子"]], ["亮出你的剑", "牙仙子"]),
            "亮出你的剑 + 牙仙子",
        )
        c_or = {
            "name": "珠光AP流",
            "coreItemIds": ["123430", "3031", "4628"],
            "coreItems": ["毁坏仪式", "无尽之刃", "视界专注"],
            "coreAugments": ["珠光护手", "珠光手镯"],
            "requiredAugmentGroups": [["珠光护手", "珠光手镯"]],
        }
        c_and = {
            **c_or,
            "requiredAugmentGroups": [["珠光护手"], ["珠光手镯"]],
        }
        st_diff = evaluate_extraction_stability([c_or], [c_and])
        self.assertFalse(st_diff["stable"])
        self.assertIn("逻辑(或/且)不一致", st_diff["reason"])

        # 2) Mechanism / damage test / trivia video rejected, structured guide admitted
        is_triv, _ = _is_mechanism_or_trivia_video(
            "斯莫德Q技能机制原理与伤害测试，到底哪个伤害高？",
            "[00:05] 今天在训练营测一下伤害，科普一下Q技能机制原理。",
            "",
        )
        self.assertTrue(is_triv)
        is_guide, _ = _is_mechanism_or_trivia_video(
            "海斗2分钟：伊泽瑞尔出装顺序教学",
            "[00:10] 第一件魔切，第二件视界专注，第三件法穿棒。",
            "",
        )
        self.assertFalse(is_guide)

        # 3) Two-step planned_routes + OR augment + <3 fixed items isolated with discrepancy log
        spoken = (
            "[01:15] 没拿到珠光护手或珠光手镯时，第一件魔切，第二件视界专注，第三件法穿棒，第四件大帽，第五件大天使或巫妖。\n"
            "[02:10] 开局拿到珠光护手或者珠光手镯，AP出盾书、无尽、视界专注、法穿棒、大帽、巫妖。\n"
            "[02:31] 珠光护手或者珠光手镯也可以走AD，出吸蓝刀、无尽。"
        )
        llm_mock = {
            "is_valid_single_hero_build": True,
            "champion_name": "伊泽瑞尔",
            "planned_routes": [
                {"route_id": 1, "title": "无珠光魔切AP流", "condition": "无珠光护手/珠光手镯时", "time_range": "01:15-01:55"},
                {"route_id": 2, "title": "珠光AP法爆流", "condition": "珠光护手 或 珠光手镯，AP", "time_range": "02:10-03:16"},
                {"route_id": 3, "title": "珠光AD暴击流", "condition": "珠光护手 或 珠光手镯，AD", "time_range": "02:31-02:41"},
            ],
            "builds": [
                {
                    "style_title": "魔切视界AP流",
                    "time_range": "01:15-01:55",
                    "required_augment_groups": [],
                    "required_augments": [],
                    "route_condition": "无珠光护手/珠光手镯时",
                    "core_items": ["魔切", "视界专注", "虚空之杖", "灭世者的死亡之帽", "大天使之杖"],
                    "core_slot_choices": [
                        {"slot_index": 4, "primary": "大天使之杖", "alt": "巫妖之祸", "note": "第五件大天使或巫妖"}
                    ],
                    "evidence_quotes": ["[01:15] 没拿到珠光护手或珠光手镯时，第一件魔切，第二件视界专注，第三件法穿棒，第四件大帽，第五件大天使或巫妖"],
                },
                {
                    "style_title": "珠光AP法爆流",
                    "time_range": "02:10-03:16",
                    "required_augment_groups": [["珠光护手", "珠光手镯"]],
                    "required_augments": ["珠光护手", "珠光手镯"],
                    "core_items": ["毁坏仪式", "无尽之刃", "视界专注", "虚空之杖", "灭世者的死亡之帽", "巫妖之祸"],
                    "evidence_quotes": ["[02:10] 开局拿到珠光护手或者珠光手镯，AP出盾书、无尽、视界专注、法穿棒、大帽、巫妖"],
                },
                {
                    "style_title": "珠光AD暴击流",
                    "time_range": "02:31-02:41",
                    "required_augment_groups": [["珠光护手", "珠光手镯"]],
                    "required_augments": ["珠光护手", "珠光手镯"],
                    "core_items": ["夺萃之镰", "无尽之刃"],
                    "evidence_quotes": ["[02:31] 珠光护手或者珠光手镯也可以走AD，出吸蓝刀、无尽"],
                },
            ],
        }
        with patch.object(self.extractor, "_refine_with_optional_llm", return_value=llm_mock):
            res = self.extractor.analyze_text(
                title="海斗2分钟：伊泽瑞尔出装教学",
                transcript=spoken,
                spoken_transcript=spoken,
                champion_id_hint="81",
                source_url="https://www.bilibili.com/video/BV1UTV50001",
                platform="B站视频实证",
                video_id="BV1UTV50001",
                author="夜陨zz",
                published_date="2026-12-18",
                llm_config={"provider": "gemini", "api_key": "dummy", "api_url": "http://127.0.0.1:8081"},
            )
        self.assertTrue(res.ok)
        self.assertEqual(len(res.planned_routes), 3)
        self.assertEqual(len(res.isolated_short_builds), 1)
        self.assertEqual(res.isolated_short_builds[0]["core_item_names"], ["夺萃之镰", "无尽之刃"])
        self.assertTrue(len(res.route_discrepancy_log) >= 1)
        self.assertEqual(res.core_item_names[0], "魔宗")
        entries = build_creator_playstyle_entries([res])
        self.assertEqual(len(entries), 2)
        ap_entry = [e for e in entries if e.get("requiredAugmentGroups")][0]
        self.assertEqual(ap_entry["requiredAugmentGroups"], [["珠光护手", "珠光手镯"]])
        self.assertEqual(ap_entry["augmentConditionText"], "珠光护手 或 珠光手镯")

    def test_staged_duplicate_route_detection_and_counterexamples(self):
        """反例与正例测试：
        1. 仅单格尾件替换且已并入同格二选一的拆卡 -> 必须被重复卡检查命中；
        2. 装备先后顺序不同的路线 -> 严禁误判为重复卡（必须分开）；
        3. 核心符文前提不同的路线 -> 严禁误判为重复卡（必须分开）。
        """
        from dongxiuskin.core.mayhem_staged_extractor import StagedMayhemVideoPipeline

        def _mk_route(rid, title, item_pairs, aug_groups=None, slot_choices=None):
            return {
                "route_id": rid,
                "style_title": title,
                "status": "passed",
                "required_augment_groups_names": aug_groups or [],
                "core_items": [
                    {"slot": i + 1, "itemId": iid, "name": nm, "ts": "00:10"}
                    for i, (iid, nm) in enumerate(item_pairs)
                ],
                "core_slot_choices": slot_choices or [],
                "situational_options": [],
            }

        # 正例：路线2仅第6格把大天使换成魔宗，且路线1第6格已含大天使/魔宗二选一 -> 命中重复卡
        r_base = _mk_route(
            1,
            "无虚幻纳什过渡AP卡莎",
            [("3115", "纳什之牙"), ("3087", "斯塔缇克电刃"), ("2510", "黄昏与黎明"), ("3135", "虚空之杖"), ("3089", "灭世者的死亡之帽"), ("3003", "大天使之杖")],
            aug_groups=[],
            slot_choices=[{"slot": 6, "primaryItemId": "3003", "primaryName": "大天使之杖", "altItemId": "3004", "altName": "魔宗"}],
        )
        r_single_slot_dup = _mk_route(
            2,
            "物转法魔宗收尾AP卡莎",
            [("3115", "纳什之牙"), ("3087", "斯塔缇克电刃"), ("2510", "黄昏与黎明"), ("3135", "虚空之杖"), ("3089", "灭世者的死亡之帽"), ("3004", "魔宗")],
            aug_groups=[["物理转魔法"]],
        )
        dups = StagedMayhemVideoPipeline.detect_duplicate_routes([r_base, r_single_slot_dup])
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["route_id"], 2)
        self.assertEqual(dups[0]["duplicate_of_route_id"], 1)

        # 反例1：装备先后顺序不同（黄昏先出 vs 纳什先出）-> 必须分开，不判重复
        r_order_a = _mk_route(
            1,
            "有虚幻直做黄昏",
            [("2510", "黄昏与黎明"), ("3087", "斯塔缇克电刃"), ("3115", "纳什之牙"), ("3135", "虚空之杖"), ("3089", "灭世者的死亡之帽"), ("3003", "大天使之杖")],
            aug_groups=[["虚幻武器"]],
        )
        r_order_b = _mk_route(
            2,
            "无虚幻先出纳什",
            [("3115", "纳什之牙"), ("3087", "斯塔缇克电刃"), ("2510", "黄昏与黎明"), ("3135", "虚空之杖"), ("3089", "灭世者的死亡之帽"), ("3003", "大天使之杖")],
            aug_groups=[],
        )
        self.assertEqual(StagedMayhemVideoPipeline.detect_duplicate_routes([r_order_a, r_order_b]), [])

        # 反例2：核心符文前提不同（无海克斯 vs 必需海克斯）且非单格同格替换 -> 必须分开，不判重复
        r_aug_a = _mk_route(
            1,
            "常规路线",
            [("3004", "魔宗"), ("4628", "视界专注"), ("3135", "虚空之杖"), ("3089", "灭世者的死亡之帽")],
            aug_groups=[],
        )
        r_aug_b = _mk_route(
            2,
            "珠光路线",
            [("3004", "魔宗"), ("4628", "视界专注"), ("3135", "虚空之杖"), ("3089", "灭世者的死亡之帽")],
            aug_groups=[["珠光护手", "珠光手镯"]],
        )
        self.assertEqual(StagedMayhemVideoPipeline.detect_duplicate_routes([r_aug_a, r_aug_b]), [])

    def test_staged_tft_rejection_and_casual_mention_counterexample(self):
        """云顶之弈/金铲铲拒收规则与反例测试：
        1. 标题或全片主体为云顶之弈/金铲铲（TFT）-> 必须拒收 (`wrong_game_mode`)；
        2. 海克斯大乱斗（嚎哭深渊 5v5）出装教学里只是顺口提到云顶/金铲铲/TFT -> 绝不能拒收。
        """
        from unittest.mock import patch

        from dongxiuskin.core.mayhem_staged_extractor import (
            StagedMayhemVideoPipeline,
            _is_tft_or_wrong_mode_video,
        )

        # 正例1：标题明确指向云顶之弈/金铲铲
        hit1, reason1 = _is_tft_or_wrong_mode_video(
            title="云顶之弈S14赌狗阵容：三星五费卡莎出装教学",
            description="金铲铲通用上分攻略",
            spoken_transcript="[00:05] 今天教大家8人口D牌追三星卡莎，羁绊拉满。",
            burned_in_ocr="",
        )
        self.assertTrue(hit1)
        self.assertIn("云顶", reason1)

        # 正例2：标题未写云顶，但全片无海克斯大乱斗上下文且高频出现云顶术语
        hit2, reason2 = _is_tft_or_wrong_mode_video(
            title="卡莎最新上分阵容教学",
            description="",
            spoken_transcript="[00:05] 3-2拉人口开羁绊，4-2上8人口D牌搜4费卡，追三直接吃鸡。",
            burned_in_ocr="[00:10] 羁绊搭配 / 选秀抢装",
        )
        self.assertTrue(hit2)
        self.assertIn("云顶", reason2)

        # 反例：海克斯大乱斗视频里顺口提到云顶/金铲铲 -> 绝不能拦截
        hit3, _ = _is_tft_or_wrong_mode_video(
            title="海克斯大乱斗：珠光伊泽瑞尔出装教学",
            description="嚎哭深渊 5v5 出装攻略",
            spoken_transcript=(
                "[00:05] 大家好今天讲海克斯大乱斗伊泽瑞尔，"
                "珠光护手这个名字玩过云顶之弈和金铲铲的兄弟肯定很熟，"
                "但咱们嚎哭深渊里第一件出魔宗，第二件视界专注，第三件虚空之杖，第四件灭世者的死亡之帽。"
            ),
            burned_in_ocr="",
        )
        self.assertFalse(hit3)

        # 端到端 Stage 2 检查：云顶视频直接拦截为 wrong_game_mode，不放行
        pipe = StagedMayhemVideoPipeline(self.store, llm_config={"provider": "gemini", "api_key": "dummy"})
        s1_tft = {
            "title": "金铲铲之战：三星伊泽瑞尔出装攻略",
            "author": "夜陨zz",
            "creator_fans": 50000,
            "description": "云顶之弈S14",
            "author_notes": "",
            "publish_date": "2026-12-20",
            "champion_name": "伊泽瑞尔",
            "spoken_transcript": "[00:05] 8人口D牌追三，给魔宗、视界专注、灭世者的死亡之帽。",
            "burned_in_ocr": "",
        }
        s2_tft = pipe.run_stage2_admission(s1_tft)
        self.assertFalse(s2_tft["admitted"])
        self.assertEqual(s2_tft["category"], "wrong_game_mode")

        # 端到端 Stage 2 反例：海克斯大乱斗顺口提云顶，走 LLM 判定 build_guide 正常收录
        s1_hex_casual = {
            "title": "海克斯大乱斗：伊泽瑞尔出装教学",
            "author": "夜陨zz",
            "creator_fans": 50000,
            "description": "",
            "author_notes": "",
            "publish_date": "2026-12-20",
            "champion_name": "伊泽瑞尔",
            "spoken_transcript": (
                "[00:05] 这海克斯跟云顶之弈里叫法一样，但咱们大乱斗出装第一件魔宗，第二件视界专注，第三件虚空之杖，第四件灭世者的死亡之帽。"
            ),
            "burned_in_ocr": "",
        }
        with patch(
            "dongxiuskin.core.mayhem_staged_extractor._call_llm_json",
            return_value={
                "admitted": True,
                "category": "build_guide",
                "reason": "主体为海克斯大乱斗伊泽瑞尔出装教学，顺口提及云顶之弈不影响收录。",
                "evidence_quotes": ["[00:05] 咱们大乱斗出装第一件魔宗"],
            },
        ):
            s2_hex = pipe.run_stage2_admission(s1_hex_casual)
        self.assertTrue(s2_hex["admitted"])
        self.assertEqual(s2_hex["category"], "build_guide")

    def test_staged_creator_gate_discussion_removed_augment_and_non_dup_guard(self):
        """四大通用规则测试：
        1. 六阶段提取前执行博主准入（白名单或>=3万粉放行，低粉/批产号/未知作者/粉丝未知拦截）；
        2. 讨论/论证类标题（如“论……为什么”）不按出装教学收录；
        3. 依赖当前版本已移除海克斯的套路直接拒收；
        4. Stage 6 重复检查结论为“不重复/不属于重复卡”时绝不得隔离。
        """
        from unittest.mock import patch

        from dongxiuskin.core.mayhem_staged_extractor import StagedMayhemVideoPipeline

        pipe = StagedMayhemVideoPipeline(
            self.store,
            llm_config={"provider": "gemini", "api_key": "dummy"},
            creator_whitelist={"夜陨zz"},
        )

        def _base_s1(**overrides):
            d = {
                "video_id": "BV1TEST00001",
                "title": "海克斯大乱斗：伊泽瑞尔出装教学",
                "author": "夜陨zz",
                "creator_fans": None,
                "description": "",
                "author_notes": "",
                "publish_date": "2026-12-20",
                "champion_name": "伊泽瑞尔",
                "spoken_transcript": "[00:05] 第一件魔宗，第二件视界专注，第三件虚空之杖，第四件灭世者的死亡之帽。",
                "burned_in_ocr": "",
            }
            d.update(overrides)
            return d

        # 1a. 低粉池外博主拦截（例如 1061 粉）
        r_low = pipe.run_stage2_admission(_base_s1(author="普通路人博主", creator_fans=1061))
        self.assertFalse(r_low["admitted"])
        self.assertEqual(r_low["category"], "creator_low_fans")

        # 1b. 批产号拦截
        r_batch = pipe.run_stage2_admission(_base_s1(author="海斗出装小助手", creator_fans=80000))
        self.assertFalse(r_batch["admitted"])
        self.assertEqual(r_batch["category"], "creator_batch_helper_blocked")

        # 1c. 未知作者拦截
        r_anon = pipe.run_stage2_admission(_base_s1(author="未知", creator_fans=80000))
        self.assertFalse(r_anon["admitted"])
        self.assertEqual(r_anon["category"], "creator_author_missing")

        # 1d. 非白名单且粉丝数未知拦截
        r_unk = pipe.run_stage2_admission(_base_s1(author="池外未查粉作者", creator_fans=None))
        self.assertFalse(r_unk["admitted"])
        self.assertEqual(r_unk["category"], "creator_fans_unknown")

        # 2. 讨论/论证类标题（即使白名单作者）按通用规则拒收为 discussion_or_argument
        r_disc = pipe.run_stage2_admission(
            _base_s1(
                title="海斗骚套路（十二）论蛮王猎魔人为什么最暴力，一刀血条消失",
                author="夜陨zz",
            )
        )
        self.assertFalse(r_disc["admitted"])
        self.assertEqual(r_disc["category"], "discussion_or_argument")

        # 3. 依赖当前版本已移除/不存在海克斯 -> Stage 5 拒收
        s1_rem = _base_s1()
        route_meta = {"route_id": 1, "title": "旧版海克斯路线", "condition_summary": "拿到旧版已移除海克斯", "time_ranges": ["00:00-01:00"]}
        raw_removed_aug = {
            "style_title": "旧版海克斯路线",
            "required_augment_groups": [[{"name": "已移除不存在海克斯XYZ", "ts": "00:10", "quote": "[00:10] 拿到旧版海克斯"}]],
            "removed_or_unknown_augments": [],
            "route_condition": {"text": "拿到已移除不存在海克斯XYZ", "ts": "00:10", "quote": "[00:10]"},
            "is_universal_route": False,
            "core_items": [
                {"slot": 1, "name": "魔宗", "ts": "00:15", "quote": "[00:15] 第一件魔宗"},
                {"slot": 2, "name": "视界专注", "ts": "00:20", "quote": "[00:20] 第二件视界专注"},
                {"slot": 3, "name": "虚空之杖", "ts": "00:25", "quote": "[00:25] 第三件法穿棒"},
            ],
        }
        val_rem = pipe._validate_route_payload(s1_rem, route_meta, raw_removed_aug, total_catalog_routes=1)
        self.assertEqual(val_rem["status"], "rejected")
        self.assertIn("已移除或不存在的海克斯", val_rem["reason"])

        # 4. Stage 6 重复检查：LLM 把路线 3 放进 duplicate_route_issues 但结论是“不属于重复卡”，绝不得标重或隔离
        s4_mock = {"routes": [{"route_id": 1, "title": "路线A"}, {"route_id": 3, "title": "路线B"}]}
        s5_mock = {
            "total_catalog_routes": 2,
            "passed_count": 2,
            "incomplete_passed_count": 0,
            "isolated_count": 0,
            "rejected_count": 0,
            "routes": [
                {
                    "route_id": 1,
                    "style_title": "路线A",
                    "status": "passed",
                    "build_incomplete": False,
                    "required_augment_groups": [],
                    "required_augment_groups_names": [],
                    "augment_condition_text": "",
                    "route_condition": {"text": ""},
                    "core_items": [
                        {"slot": 1, "itemId": "3004", "name": "魔宗", "ts": "00:10"},
                        {"slot": 2, "itemId": "4628", "name": "视界专注", "ts": "00:15"},
                        {"slot": 3, "itemId": "3135", "name": "虚空之杖", "ts": "00:20"},
                    ],
                    "core_slot_choices": [],
                    "conditional_build_orders": [],
                    "situational_options": [],
                    "core_stage_note": {"note": ""},
                    "skill_order": {"order": ""},
                },
                {
                    "route_id": 3,
                    "style_title": "路线B",
                    "status": "passed",
                    "build_incomplete": False,
                    "required_augment_groups": [],
                    "required_augment_groups_names": [],
                    "augment_condition_text": "",
                    "route_condition": {"text": ""},
                    "core_items": [
                        {"slot": 1, "itemId": "4628", "name": "视界专注", "ts": "00:30"},
                        {"slot": 2, "itemId": "3004", "name": "魔宗", "ts": "00:35"},
                        {"slot": 3, "itemId": "3135", "name": "虚空之杖", "ts": "00:40"},
                    ],
                    "core_slot_choices": [],
                    "conditional_build_orders": [],
                    "situational_options": [],
                    "core_stage_note": {"note": ""},
                    "skill_order": {"order": ""},
                },
            ],
        }
        llm_contradictory_audit = {
            "audit_pass": False,
            "flagged_route_ids": [3],
            "missing_routes": [],
            "item_order_issues": [],
            "augment_condition_issues": [],
            "branch_swap_skill_issues": [],
            "duplicate_route_issues": [
                {
                    "route_id": 3,
                    "duplicate_of_route_id": 1,
                    "issue": "路线3与路线1出装顺序不同，因此不应合并为重复路线，按严格标准不属于重复卡。",
                }
            ],
            "summary": "核查完毕，路线3不属于重复卡。",
        }
        with patch("dongxiuskin.core.mayhem_staged_extractor._call_llm_json", return_value=llm_contradictory_audit):
            s6_res = pipe.run_stage6_omission_audit(s1_rem, s4_mock, s5_mock)
        self.assertEqual(s6_res["duplicate_route_ids"], [])
        self.assertEqual(s6_res["llm_audit"]["duplicate_route_issues"], [])
        self.assertEqual(s6_res["llm_audit"]["flagged_route_ids"], [])
        self.assertTrue(s6_res["llm_audit"]["audit_pass"])

    def test_staged_wild_rift_rejection_and_casual_mention_counterexample(self):
        """英雄联盟手游（含符文大乱斗）拒收规则与反例测试：
        1. 标题含“符文大乱斗”或“英雄联盟手游”-> 必须拒收 (`wrong_game_mode`)；
        2. 全片无端游海克斯大乱斗上下文且多次指向手游/符文大乱斗 -> 必须拒收；
        3. 端游海克斯大乱斗教学里只是顺口提到手游/符文大乱斗 -> 绝不能拒收。
        """
        from unittest.mock import patch

        from dongxiuskin.core.mayhem_staged_extractor import (
            StagedMayhemVideoPipeline,
            _is_tft_or_wrong_mode_video,
        )

        # 正例1：标题明确指向符文大乱斗（英雄联盟手游模式）
        hit1, reason1 = _is_tft_or_wrong_mode_video(
            title="符文大乱斗五飞剑女枪！顶级剑修出山！甚至还是不死流！",
            description="英雄联盟手游符文大乱斗出装攻略",
            spoken_transcript="[00:05] 今天教大家手游符文大乱斗女枪怎么出装。",
            burned_in_ocr="",
        )
        self.assertTrue(hit1)
        self.assertIn("手游", reason1)

        # 正例2：标题未写手游，但正文多次指向英雄联盟手游/符文大乱斗且无端游上下文
        hit2, reason2 = _is_tft_or_wrong_mode_video(
            title="女枪最新出装攻略",
            description="LOL手游上分",
            spoken_transcript="[00:05] 英雄联盟手游里鞋子直接买推推棒附魔，符文乱斗非常强。",
            burned_in_ocr="",
        )
        self.assertTrue(hit2)
        self.assertIn("手游", reason2)

        # 反例：端游海克斯大乱斗教学顺口提到手游/符文大乱斗 -> 绝不能拦截
        hit3, _ = _is_tft_or_wrong_mode_video(
            title="海克斯大乱斗：伊泽瑞尔出装教学",
            description="端游嚎哭深渊 5v5",
            spoken_transcript=(
                "[00:05] 大家好今天讲海克斯大乱斗伊泽瑞尔，"
                "这套海克斯机制跟英雄联盟手游的符文大乱斗里有点像，"
                "咱们端游第一件魔宗，第二件视界专注，第三件虚空之杖，第四件灭世者的死亡之帽。"
            ),
            burned_in_ocr="",
        )
        self.assertFalse(hit3)

        # 端到端 Stage 2 检查：符文大乱斗直接拦截为 wrong_game_mode
        pipe = StagedMayhemVideoPipeline(
            self.store,
            llm_config={"provider": "gemini", "api_key": "dummy"},
            creator_whitelist={"夜陨zz"},
        )
        s2_wr = pipe.run_stage2_admission(
            {
                "title": "符文大乱斗女枪出装教学",
                "author": "夜陨zz",
                "creator_fans": 50000,
                "description": "英雄联盟手游",
                "author_notes": "",
                "publish_date": "2026-12-20",
                "champion_name": "厄运小姐",
                "spoken_transcript": "[00:05] 符文大乱斗第一件收集者，第二件无尽之刃，第三件多米尼克领主的致意。",
                "burned_in_ocr": "",
            }
        )
        self.assertFalse(s2_wr["admitted"])
        self.assertEqual(s2_wr["category"], "wrong_game_mode")

        # 端到端 Stage 2 反例：端游海克斯大乱斗顺口提到手游，正常收录
        with patch(
            "dongxiuskin.core.mayhem_staged_extractor._call_llm_json",
            return_value={
                "admitted": True,
                "category": "build_guide",
                "reason": "主体为端游海克斯大乱斗伊泽瑞尔出装教学，顺口提及手游不影响收录。",
                "evidence_quotes": ["[00:05] 咱们端游第一件魔宗"],
            },
        ):
            s2_pc = pipe.run_stage2_admission(
                {
                    "title": "海克斯大乱斗：伊泽瑞尔出装教学",
                    "author": "夜陨zz",
                    "creator_fans": 50000,
                    "description": "",
                    "author_notes": "",
                    "publish_date": "2026-12-20",
                    "champion_name": "伊泽瑞尔",
                    "spoken_transcript": "[00:05] 这个海克斯跟英雄联盟手游的符文大乱斗很像，但咱们端游第一件魔宗，第二件视界专注，第三件虚空之杖，第四件灭世者的死亡之帽。",
                    "burned_in_ocr": "",
                }
            )
        self.assertTrue(s2_pc["admitted"])
        self.assertEqual(s2_pc["category"], "build_guide")


if __name__ == "__main__":
    unittest.main()
