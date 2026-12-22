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


if __name__ == "__main__":
    unittest.main()
