"""DongxiuSkinMayhemVideoExtractor - 视频转文本（字幕/离线ASR）+ 海克斯大乱斗套路结构化分析引擎。

核心设计原则（零造假、全溯源）：
  1. 支持 B站 (BV / bilibili.com / b23.tv) 与 抖音 (douyin.com / v.douyin.com 分享口令) 链接；
  2. 双级文本提取：优先拉取平台现成字幕（快路径），无字幕时仅下载低码率音频并调用本地离线中文 ASR (faster-whisper)；
  3. 结合国服全量英雄外号 + 现役 311 海克斯库 + 玩家高频装备黑话/同音纠错词典 + 技能加点语义提取，
     所有提取出的英雄/海克斯/装备 100% 强制校验本地数据库，绝不凭空编造未提及的装备或加点；
  4. 支持可选的 OpenAI 兼容 LLM 二次精炼（不填 Key 时纯离线零成本稳定运行），并保留原文证据句供人工一眼核验。
"""
from __future__ import annotations

import json
import os
import re
import ssl
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

from .mayhem_auth import build_cookie_header_for_domain, get_auth_cookie_path, get_auth_status
from .mayhem_bilibili_sync import _BILI_AUGMENT_ALIASES, _CN_CHAMP_NICKNAMES, _COMPARE_PREFIX_RE, _build_champion_matcher, _clean_build_title
from .mayhem_data import DongxiuSkinMayhemDataStore

_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？；、）】》]+")
_BVID_RE = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")

# 彻底排除泛娱乐/集锦/录像切片/非LOL端游账号，严格只保留【专门讲出装】的垂直教学博主
_BANNED_NON_TEACH_AUTHORS: frozenset[str] = frozenset({
    "布锅锅", "国电武术馆馆长", "聒噪的山海君", "BBGG丶狮子喵", "冲男阿凉",
    "蔚蓝边际", "yizhilugou", "觅渡Dzg", "十六van游戏", "王氏上单",
    "无蓝矢", "不死斩剑圣", "慎ninja", "今井jzg", "大乱斗录像厅",
    "海克斯放映员", "王稳健233", "东北大鹌鹑", "空白的心丶z", "想想凯菇会怎么发瘟",
    "PBE联盟", "LOL小绿毛资讯", "柯然大大", "小超梦", "洞主", "驴酱",
})
_ENTERTAINMENT_AUTHOR_BAN_RE = re.compile(
    r"(录像|放映|集锦|切片|官方|赛事|鬼畜|手游|穿越火线|金铲铲|云顶|王者荣耀|精彩时刻|素材库|的粉丝|粉丝团|搬运|资讯|PBE)"
)
# 软降权作者/标题词：命中只降权并打风险标签，不直接前置硬拒绝（交由全片口播实证判定）
_SOFT_RISK_AUTHOR_RE = re.compile(r"(搞笑|整活|娱乐|摆烂)")
_PRO_CLIP_TITLE_BAN_RE = re.compile(
    r"(姿态|JKL|TheShy|Uzi|UZI|笑笑|西卡|Doinb|Rookie|Faker|水晶哥|霸哥|骚男|大鹌鹑|神超|猴哥|兰林汉|"
    r"小超梦|洞主|凯哥|驴酱|电棍|otto|炫神|余小C|山泥若|火星包|芜湖神|PDD|pdd|宁王|宝蓝|"
    r"挑战赛|主播大战|看新版|看海斗|水友赛|精彩集锦|搞笑集锦|TOP\d|每日一笑|主播炸了)"
)
_SR_ONLY_TITLE_RE = re.compile(r"(上单|打野|中单|下路|辅助|韩服|欧美服|峡谷|排位|上分|单排上分)")
_ARAM_MODE_HINT_RE = re.compile(r"(海克斯|海斗|大乱斗|符文大乱斗|乱斗|极地)")
_MULTI_OVERVIEW_BAN_RE = re.compile(
    r"(云顶|金铲铲|铲子|羁绊|手游|吃鸡|三星四费|三星五费|小程序|"
    r"十大|排行|梯度|全位置|"
    r"更新公告|大更新|热补丁|线下解说|决赛|符文怎么用|海克斯怎么选|全符文|"
    r"人品局鉴赏|人品局|皮肤优化|皮肤鉴赏|新皮肤|背景故事|双城之战|双城2|语音台词)"
)
_SOFT_RISK_TITLE_RE = re.compile(
    r"(一图流|英雄池|盘点|全方位攻略|全攻略|\d+\s*种(?:玩法|出装|套路|流派)|(?:两|三|四|五)种(?:玩法|出装|套路|流派)|另两个|搞笑)"
)
_BUILD_TEACH_CUE_RE = re.compile(
    r"(出装|教学|攻略|焚诀|焚决|路线|装备|加点|原理|套路|玩法|思路|核心装|第一件|第二件|六神|成型|搭配|先做|先买|裸出|裸做|起手|做一件|必出|必买|补出|补一件|成装|两件|三件)"
)

# 国服 LOL 玩家高频装备简称 / 黑话 / ASR 常见同音误识别 -> 标准国服装备中文名
ITEM_SLANG_TO_NAME: dict[str, str] = {
    # AP / 冷却 / 灼烧
    "暴击书": "影焰",
    "暴击盾书": "毁坏仪式",
    "阴影": "影焰",
    "影验": "影焰",
    "影炎": "影焰",
    "科技枪": "海克斯科技枪刃",
    "大天使": "大天使之杖",
    "炽天使": "大天使之杖",
    "炽天使之拥": "大天使之杖",
    "魔切": "魔宗",
    "摩切": "魔宗",
    "冰心": "冰霜之心",
    "血铠": "霸王血铠",
    "霸王血凯": "霸王血铠",
    "重伤穿": "凡性的提醒",
    "饮魔刀": "玛莫提乌斯之噬",
    "黑火": "黯炎火炬",
    "吸蓝": "夺萃之镰",
    "残意": "残疫",
    "残易": "残疫",
    "蝉翼": "残疫",
    "星际驱驰": "星界驱驰",
    "星界驱动": "星界驱驰",
    "星界": "星界驱驰",
    "清界": "星界驱驰",
    "纳时之牙": "纳什之牙",
    "纳什": "纳什之牙",
    "那时": "纳什之牙",
    "纳士之亚": "纳什之牙",
    "纳士": "纳什之牙",
    "电刀": "斯塔缇克电刃",
    "大面": "兰德里的折磨",
    "黄昏与黎明": "黄昏与黎明",
    "皇后的黎明": "黄昏与黎明",
    "黄昏与另一名": "黄昏与黎明",
    "无邀": "巫妖之祸",
    "无腰": "巫妖之祸",
    "巫妖": "巫妖之祸",
    "大帽": "灭世者的死亡之帽",
    "帽子": "灭世者的死亡之帽",
    "死亡之帽": "灭世者的死亡之帽",
    "法穿棒": "虚空之杖",
    "法穿杖": "虚空之杖",
    "法穿": "虚空之杖",
    "虚空杖": "虚空之杖",
    "金身": "中娅沙漏",
    "沙漏": "中娅沙漏",
    "中亚": "中娅沙漏",
    "中娅": "中娅沙漏",
    "大面具": "兰德里的折磨",
    "面具": "兰德里的折磨",
    "兰德里": "兰德里的折磨",
    "兰德里的苦楚": "兰德里的折磨",
    "黑火炬": "黯炎火炬",
    "火炬": "黯炎火炬",
    "暗炎火炬": "黯炎火炬",
    "卢登的伙伴": "卢登的回声",
    "卢登": "卢登的回声",
    "巫妖": "巫妖之祸",
    "冰杖": "瑞莱的冰晶节杖",
    "视界": "视界专注",
    "帝国": "帝国指令",
    "鬼书": "莫雷洛秘典",
    "重伤书": "莫雷洛秘典",
    "减治疗": "莫雷洛秘典",
    "峡谷制造者": "裂隙制造者",
    "裂隙": "裂隙制造者",
    "推推棒": "海克斯科技火箭腰带",
    "火箭腰带": "海克斯科技火箭腰带",
    "风暴": "风暴狂涌",
    "月石": "月石再生器",
    "救赎": "救赎",
    # AD / 暴击 / 战士 / 急速
    "青龙刀": "朔极之矛",
    "朔极": "朔极之矛",
    "锁机之矛": "朔极之矛",
    "黑切": "黑色切割者",
    "吸蓝刀": "夺萃之镰",
    "夺萃": "夺萃之镰",
    "迅刃": "纳沃利烁刃",
    "纳沃利迅刃": "纳沃利烁刃",
    "纳沃利": "纳沃利烁刃",
    "无尽": "无尽之刃",
    "海妖": "海妖杀手",
    "破败": "破败王者之刃",
    "飓风": "卢安娜的飓风",
    "绿叉": "幻影之舞",
    "羊刀": "鬼索的狂暴之刃",
    "火炮": "疾射火炮",
    "盾弓": "不朽盾弓",
    "大穿甲": "多米尼克领主的致意",
    "多米尼克": "多米尼克领主的致意",
    "凡性": "凡性的提醒",
    "重伤弓": "凡性的提醒",
    "荒野箭": "育恩塔尔荒野箭",
    "育恩塔尔": "育恩塔尔荒野箭",
    "饮血": "饮血剑",
    "巨九": "巨型九头蛇",
    "贪九": "贪欲九头蛇",
    "贪欲": "贪欲九头蛇",
    "亵渎": "亵渎九头蛇",
    "挺进": "挺进破坏者",
    "三相": "三相之力",
    "血手": "斯特拉克的挑战护手",
    "盾书": "毁坏仪式",
    "盾叔": "毁坏仪式",
    "遁数": "毁坏仪式",
    "顿书": "毁坏仪式",
    "毁灭仪式": "毁坏仪式",
    "死舞": "死亡之舞",
    "死五": "死亡之舞",
    "死午": "死亡之舞",
    "大穿": "多米尼克领主的致意",
    "轻语": "多米尼克领主的致意",
    "大轻语": "多米尼克领主的致意",
    "真分": "振奋盔甲",
    "振分": "振奋盔甲",
    "蓝盾": "兰顿之兆",
    "兰盾": "兰顿之兆",
    "水银刀": "水银弯刀",
    "水银弯刀": "水银弯刀",
    "荒野剑": "育恩塔尔荒野箭",
    "守护者之锤": "守护者战锤",
    "战锤": "守护者战锤",
    "巨蛇": "巨蛇之牙",
    "焚天": "焚天",
    "公理": "公理圆弧",
    "公园胡": "公理圆弧",
    "幽梦": "幽梦之灵",
    "夜刃": "夜之锋刃",
    "无穷饥渴": "无穷饥渴",
    "无充机客": "无穷饥渴",
    "无穷即可": "无穷饥渴",
    "证分": "振奋盔甲",
    "猎魔人": "猎魔人弩箭",
    "界弓": "界弓",
    "借弓": "界弓",
    "巨峰": "卢安娜的飓风",
    "智慧末刃": "智慧末刃",
    "收集者": "收集者",
    # 坦克 / 鞋子
    "心之刚": "心之钢",
    "钢": "心之钢",
    "心之钢": "心之钢",
    "狂徒": "狂徒铠甲",
    "振奋": "振奋盔甲",
    "绿甲": "振奋盔甲",
    "无终": "无终恨意",
    "无尽绝望": "无终恨意",
    "贾修": "千变者贾修",
    "假修": "千变者贾修",
    "反甲": "荆棘之甲",
    "日炎": "日炎圣盾",
    "冰拳": "冰脉护手",
    "冰脉": "冰脉护手",
    "兰顿": "兰顿之兆",
    "三速鞋": "轻灵之靴",
    "轻灵鞋": "轻灵之靴",
    "水银鞋": "水银之靴",
    "布甲鞋": "铁板靴",
    "铁板鞋": "铁板靴",
    "护甲鞋": "铁板靴",
    "攻速鞋": "狂战士胫甲",
    "法穿鞋": "法师之靴",
    "cd鞋": "明朗之靴",
    "冷却鞋": "明朗之靴",
    "明朗鞋": "明朗之靴",
}

# 扩展海克斯口语简称 / ASR 常见同音字 -> 标准海克斯名称
AUGMENT_SLANG_TO_NAME: dict[str, str] = {
    **_BILI_AUGMENT_ALIASES,
    "纯粹术师": "纯粹主义者 - 术师",
    "纯粹数师": "纯粹主义者 - 术师",
    "纯粹主义者": "纯粹主义者 - 术师",
    "徐荒王副": "循环往复",
    "循环往复": "循环往复",
    "秘书冲拳": "秘术冲拳",
    "王冠": "王冠之重",
    "大腕": "大腕",
    "大碗": "大腕",
    "尖端": "尖端发明家",
    "油力卡": "尤里卡",
    "虚后武器": "虚幻武器",
    "徐旺五七": "虚幻武器",
    "发明家": "尖端发明家",
    "无限循环": "无限循环往复",
    "基本功": "回归基本功",
    "歌利亚": "歌利亚巨人",
    "双刀": "双刀流",
    "虚幻": "虚幻武器",
    "炼狱导管": "炼狱导管",
    "易损": "易损",
    "牙仙子": "牙仙子",
    "超凡邪恶": "超凡邪恶",
    "灵魂虹吸": "灵魂虹吸",
    "罪恶快感": "罪恶快感",
    "缩小引擎": "缩小引擎",
    "坦克引擎": "坦克引擎",
    "亮出你的剑": "亮出你的剑",
    "拔剑": "亮出你的剑",
    "面包奶酪": "面包和奶酪",
    "面包黄油": "面包和黄油",
    "面包果酱": "面包和果酱",
    "老练狙神": "老练狙神",
    "狙神飞星": "狙神飞星",
    "万用瞄准镜": "万用瞄准镜",
    "战争交响乐": "战争交响乐",
    "圣火": "圣火",
    "连波击锤": "连拨击锤",
    "居家方式": "作弊：我能回城！",
    "无线r": "终极刷新",
    "无限r": "终极刷新",
    "大老婆": "大法师",
    "大脑和": "大法师",
    "回响释放": "回响施放",
    "雾法接球": "物法皆修",
    "步法接球": "物法皆修",
    "法转物": "魔法转物理",
    "魔转物": "魔法转物理",
    "物转法": "物理转魔法",
    "物理转法术": "物理转魔法",
    "彗星治疗": "会心治疗",
    "灰形治疗": "会心治疗",
    "灰心治疗": "会心治疗",
    "慧心治疗": "会心治疗",
    "暗影积分": "暗影疾奔",
    "暗影急奔": "暗影疾奔",
    "秘冲": "秘术冲拳",
    "秘书同学": "秘术冲拳",
    "秘术同学": "秘术冲拳",
    "交响乐": "战争交响乐",
    "狂凄豪气": "狂徒豪气",
}

_STARTER_GUARDIAN_ITEMS: dict[str, str] = {
    "3184": "守护者战锤",
    "3177": "守护者之刃",
    "3112": "守护者法球",
    "2051": "守护者号角",
}


def normalize_spoken_gaming_text(text: str) -> str:
    """将全片口播/AI字幕中的高频海斗同音错字在出装语境下安全还原为标准装备/海克斯术语。"""
    s = str(text or "")
    if not s:
        return ""
    for wrong, right in (
        ("盾叔", "盾书"),
        ("遁数", "盾书"),
        ("顿书", "盾书"),
        ("盾修", "毁坏仪式"),
        ("盾胸", "毁坏仪式"),
        ("端书", "毁坏仪式"),
        ("率差", "绿叉"),
        ("幻眼剑", "荒野箭"),
        ("幻影剑", "荒野箭"),
        ("黄野剑", "荒野箭"),
        ("荒野剑", "荒野箭"),
        ("密冲", "秘术冲拳"),
        ("蜜冲", "秘术冲拳"),
        ("蜜秋", "秘术冲拳"),
        ("大川", "多米尼克领主的致意"),
        ("顿攻", "不朽盾弓"),
        ("智慧默认", "智慧末刃"),
        ("铁板削", "铁板靴"),
        ("是银鞋", "水银之靴"),
        ("影印", "影焰"),
        ("破败棋手", "破败起手"),
        ("锁字甲", "锁子甲"),
        ("压锁", "亚索"),
        ("牙俗", "亚索"),
        ("牙锁", "亚索"),
        ("牙索", "亚索"),
        ("毁灭仪式", "毁坏仪式"),
        ("真分", "振奋"),
        ("振分", "振奋"),
        ("彗星治疗", "会心治疗"),
        ("灰形治疗", "会心治疗"),
        ("灰心治疗", "会心治疗"),
        ("慧心治疗", "会心治疗"),
        ("暗影积分", "暗影疾奔"),
        ("秘书冲拳", "秘术冲拳"),
        ("秘书同学", "秘术冲拳"),
        ("秘术同学", "秘术冲拳"),
        ("狂凄豪气", "狂徒豪气"),
        ("湛克斯", "海克斯"),
        ("痦克斯", "海克斯"),
    ):
        s = s.replace(wrong, right)
    # 口播中“第三件15 / 绿叉15 / 盾书15”即“死舞(死亡之舞)”（严格排除 15秒/15级/15%/1.5/150）
    s = re.sub(
        r"((?:第一件|第二件|第三件|第四件|第五件|盾书|毁坏仪式|绿叉|幻影之舞|破败|无尽|电刀|荒野箭|荒野剑|搭配|先出|再出)[^。；;\n]{0,8}?)"
        r"(?<![0-9.])(?:15|十五)(?![0-9.%秒级万分点层])",
        r"\1死亡之舞",
        s,
    )
    # AD 暴击/护盾语境（亚索/永恩/绿叉/盾/护盾/无限盾）下，口播“暴击书/暴击数/暴击说”（含跨换行与 [MM:SS] 分段）指【毁坏仪式】，而非 AP 法爆【影焰】
    if re.search(r"(?:亚索|永恩|绿叉|幻影之舞|无限盾|护盾|盾书|荒野箭|死舞|死亡之舞)", s) and not re.search(
        r"(?:纳什之牙|巫妖之祸|星界驱驰|灭世者的死亡之帽|大法师)", s
    ):
        s = re.sub(r"暴击(?:\s*(?:\[\d{2}:\d{2}\]\s*)?)[书数说]", "毁坏仪式", s)
        # 口播“出完毁坏仪式 死亡这两件核心装备” / “毁坏仪式 死亡 破坏 大穿” -> 死亡之舞 / 破败王者之刃
        s = re.sub(r"(毁坏仪式[\s，,、]{0,4})死亡(?=(?:这)?[两三四]件|核心|[\s，,、]+(?:破败|破坏|大穿))", r"\1死亡之舞", s)
        s = re.sub(r"(死亡之舞[\s，,、]{0,4})破坏(?=[\s，,、]+(?:大穿|无尽|轻语))", r"\1破败王者之刃", s)
    # 出装语境“买水银/出水银/补水银/怕控制水银”且后不接“鞋/之靴” -> 水银弯刀
    s = re.sub(r"((?:买|出|补|选|换|任选|或者|、)[^，,。；;\n]{0,3}?)水银(?!鞋|之靴|弯刀|饰带)", r"\1水银弯刀", s)
    return s


_GAME_CHECK_TS: float = 0.0
_GAME_ACTIVE_CACHE: bool = False


def is_lol_game_active() -> bool:
    """检测英雄联盟客户端或对局进程是否在运行（用于自动切换低优先级护航模式，零掉帧、零跳Ping）。"""
    global _GAME_CHECK_TS, _GAME_ACTIVE_CACHE
    if os.environ.get("DXSKIN_GAMING_SAFE") == "1":
        return True
    import time as _t

    now = _t.monotonic()
    if now - _GAME_CHECK_TS < 12.0:
        return _GAME_ACTIVE_CACHE
    _GAME_CHECK_TS = now
    active = False
    try:
        import psutil  # type: ignore

        targets = {"league of legends.exe", "leagueclientux.exe", "leagueclient.exe"}
        for p in psutil.process_iter(["name"]):
            nm = str((p.info or {}).get("name") or "").lower()
            if nm in targets:
                active = True
                break
    except Exception:
        active = False
    _GAME_ACTIVE_CACHE = active
    return active


def _low_priority_subproc_flags() -> int:
    """Windows 子进程静默低优先级标志（CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS，绝不弹窗或抢占游戏帧率）。"""
    import subprocess as _sp

    return int(getattr(_sp, "CREATE_NO_WINDOW", 0x08000000)) | 0x00004000

_LOCAL_GEMINI_CFG_CACHE: dict[str, str] | None = None
_LOCAL_GEMINI_CFG_CHECKED = False


def discover_local_gemini_config() -> dict[str, str] | None:
    """自动检测本机已登录的 Gemini 客户端配置 (~/.gemini/.env 或环境变量)，无需手动填写 Key。"""
    global _LOCAL_GEMINI_CFG_CACHE, _LOCAL_GEMINI_CFG_CHECKED
    if _LOCAL_GEMINI_CFG_CHECKED:
        return dict(_LOCAL_GEMINI_CFG_CACHE) if _LOCAL_GEMINI_CFG_CACHE else None
    _LOCAL_GEMINI_CFG_CHECKED = True

    env_vals: dict[str, str] = {}
    env_file = Path.home() / ".gemini" / ".env"
    if env_file.exists():
        try:
            for ln in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = ln.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                env_vals[k.strip()] = v.strip().strip('"').strip("'")
        except Exception:
            pass

    api_key = (os.environ.get("GEMINI_API_KEY") or env_vals.get("GEMINI_API_KEY") or "").strip()
    base_url = (
        os.environ.get("GOOGLE_GEMINI_BASE_URL")
        or env_vals.get("GOOGLE_GEMINI_BASE_URL")
        or ""
    ).strip().rstrip("/")
    if not api_key:
        _LOCAL_GEMINI_CFG_CACHE = None
        return None

    _LOCAL_GEMINI_CFG_CACHE = {
        "provider": "gemini",
        "api_url": base_url or "https://generativelanguage.googleapis.com",
        "api_key": api_key,
        # 最低使用 Neon 档模型（gemini-3.8-flash / gemini-3.1-pro），绝不降级到 3.5/lite
        "model": os.environ.get("DXSKIN_GEMINI_MODEL") or "gemini-3.8-flash",
    }
    return dict(_LOCAL_GEMINI_CFG_CACHE)

_WHISPER_INITIAL_PROMPT = "英雄联盟海克斯大乱斗出装加点教学：毁坏仪式、盾书、死亡之舞、幻影之舞、会心治疗、秘术冲拳、大法师、纯粹主义者。"

_WHISPER_HOTWORDS = "海克斯大乱斗 毁坏仪式 盾书 死亡之舞 幻影之舞 振奋盔甲 兰顿之兆 自然之力 会心治疗 秘术冲拳 牙仙子 珠光护手 大法师"

_MODEL_LOCK = threading.Lock()
_OCR_WORKER_SEM = threading.Semaphore(6)
_GEMINI_API_SEM = threading.Semaphore(3)
_CACHED_WHISPER_MODEL: Any = None
_CACHED_WHISPER_NAME: str = ""


@dataclass
class VideoExtractionResult:
    ok: bool
    source_url: str
    platform: str = ""
    video_id: str = ""
    title: str = ""
    author: str = ""
    creator_fans: int = 0
    views: int = 0
    duration_sec: int = 0
    transcript_source: str = ""  # "subtitle" | "asr" | "metadata_only"
    transcript_text: str = ""
    champion_id: str = ""
    champion_name: str = ""
    style_name: str = ""
    core_augments: list[str] = field(default_factory=list)
    required_augment_groups: list[list[str]] = field(default_factory=list)
    augment_condition_text: str = ""
    core_item_ids: list[str] = field(default_factory=list)
    core_item_names: list[str] = field(default_factory=list)
    skill_order: str = ""
    skill_tip: str = ""
    evidence_quotes: list[str] = field(default_factory=list)
    summary: str = ""
    error: str = ""
    burned_in_ocr: str = ""
    pasted_item_names: list[str] = field(default_factory=list)
    hud_item_names: list[str] = field(default_factory=list)
    description: str = ""
    author_notes: str = ""
    core_stage_note: str = ""
    situational_options: list[dict[str, str]] = field(default_factory=list)
    spoken_transcript: str = ""
    transcribed_duration_sec: float = 0.0
    optional_augments: list[str] = field(default_factory=list)
    time_range: str = ""
    risk_flags: list[str] = field(default_factory=list)
    extra_builds: list[dict[str, Any]] = field(default_factory=list)
    core_slot_choices: list[dict[str, Any]] = field(default_factory=list)
    conditional_build_orders: list[dict[str, Any]] = field(default_factory=list)
    order_incomplete: bool = False
    is_universal_route: bool = False
    route_condition: str = ""
    published_date: str = ""
    planned_routes: list[dict[str, Any]] = field(default_factory=list)
    isolated_short_builds: list[dict[str, Any]] = field(default_factory=list)
    route_discrepancy_log: list[str] = field(default_factory=list)
    error_code: str = ""
    retryable: bool = False

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "VideoExtractionResult":
        allowed = {f.name for f in fields(cls)}
        clean = {k: v for k, v in (raw or {}).items() if k in allowed}
        clean.setdefault("ok", True)
        clean.setdefault("source_url", "")
        return cls(**clean)

    def to_cache_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "source_url": self.source_url,
            "platform": self.platform,
            "video_id": self.video_id,
            "title": self.title,
            "author": self.author,
            "creator_fans": int(self.creator_fans or 0),
            "views": int(self.views or 0),
            "duration_sec": int(self.duration_sec or 0),
            "transcript_source": self.transcript_source,
            "transcript_text": (self.transcript_text or "")[:16000],
            "champion_id": self.champion_id,
            "champion_name": self.champion_name,
            "style_name": self.style_name,
            "core_augments": list(self.core_augments),
            "required_augment_groups": [list(g) for g in (self.required_augment_groups or [])],
            "augment_condition_text": str(self.augment_condition_text or ""),
            "core_item_ids": list(self.core_item_ids),
            "core_item_names": list(self.core_item_names),
            "skill_order": self.skill_order,
            "skill_tip": self.skill_tip,
            "evidence_quotes": list(self.evidence_quotes),
            "summary": self.summary,
            "error": self.error,
            "burned_in_ocr": (self.burned_in_ocr or "")[:6000],
            "pasted_item_names": list(self.pasted_item_names[:6]),
            "hud_item_names": list(self.hud_item_names[:6]),
            "description": (self.description or "")[:2000],
            "author_notes": (self.author_notes or "")[:2000],
            "core_stage_note": (self.core_stage_note or "")[:240],
            "situational_options": list(self.situational_options[:8]),
            "spoken_transcript": (self.spoken_transcript or "")[:16000],
            "transcribed_duration_sec": round(float(self.transcribed_duration_sec or 0.0), 1),
            "optional_augments": list(self.optional_augments),
            "time_range": str(self.time_range or ""),
            "risk_flags": list(self.risk_flags),
            "extra_builds": list(self.extra_builds),
            "core_slot_choices": list(self.core_slot_choices),
            "conditional_build_orders": list(self.conditional_build_orders),
            "order_incomplete": bool(self.order_incomplete),
            "is_universal_route": bool(self.is_universal_route),
            "route_condition": str(self.route_condition or ""),
            "published_date": str(self.published_date or ""),
            "planned_routes": list(self.planned_routes),
            "isolated_short_builds": list(self.isolated_short_builds),
            "route_discrepancy_log": list(self.route_discrepancy_log),
            "error_code": str(self.error_code or ""),
            "retryable": bool(self.retryable),
        }

    def to_playstyle_entry(self) -> dict[str, Any]:
        cid_tag = self.video_id or str(abs(hash(self.source_url)) % 10**8)
        prefix = "bili" if "B站" in self.platform else ("dy" if "抖音" in self.platform else "vid")
        view_txt = f"{self.views / 10000:.1f}万播" if self.views >= 10000 else (f"{self.views}播" if self.views > 0 else "视频实证")
        augs_txt = " / ".join(self.core_augments[:3]) if self.core_augments else ("通用/保底路线" if self.is_universal_route else "原视频核对")
        core_ids = list(self.core_item_ids[:6])
        core_set = set(core_ids)
        clean_sit_opts: list[dict[str, str]] = []
        sit_ids: list[str] = []
        for opt in (self.situational_options or []):
            if not isinstance(opt, dict):
                continue
            siid = str(opt.get("itemId") or opt.get("item_id") or "").strip()
            cond = str(opt.get("condition") or opt.get("when") or "").strip()
            sname = str(opt.get("name") or "").strip()
            if not siid or siid in core_set or siid in sit_ids:
                continue
            row: dict[str, str] = {"itemId": siid, "name": sname, "condition": cond or "按阵容选"}
            if opt.get("triggerType"):
                row["triggerType"] = str(opt["triggerType"])
            if opt.get("replaceItem"):
                row["replaceItem"] = str(opt["replaceItem"])
            if opt.get("quote"):
                row["quote"] = str(opt["quote"])
            clean_sit_opts.append(row)
            sit_ids.append(siid)
        if self.is_universal_route and not self.core_augments:
            wtu = f"【通用/保底路线】不挑海克斯 · {self.core_stage_note}" if self.core_stage_note else "【通用/保底路线】不挑海克斯，参考本视频实证出装"
        elif self.core_stage_note:
            wtu = f"抽到【{augs_txt}】· {self.core_stage_note}"
        elif 0 < len(core_ids) < 6 and clean_sit_opts:
            wtu = f"抽到【{augs_txt}】前 {len(core_ids)} 件核心必出固定，后续格子按下方对面阵容选"
        elif 0 < len(core_ids) < 6:
            wtu = f"抽到【{augs_txt}】参考本视频实证出装（共 {len(core_ids)} 件必出核心装，其余格子局内自由补装）"
        else:
            wtu = f"抽到【{augs_txt}】参考本视频实证路线"
        return {
            "id": f"{prefix}_ext_{cid_tag}",
            "name": self.style_name or _clean_build_title(self.title) or "视频提取套路",
            "platform": self.platform or "视频实证",
            "hotTag": view_txt,
            "summary": self.summary or f"{self.author or 'UP主'}({view_txt})：{self.title}",
            "coreAugments": list(self.core_augments),
            "requiredAugmentGroups": [list(g) for g in (self.required_augment_groups or [])],
            "augmentConditionText": str(self.augment_condition_text or _format_augment_groups_text(self.required_augment_groups, self.core_augments)),
            "optionalAugments": list(self.optional_augments),
            "coreItemIds": core_ids,
            "coreStageNote": self.core_stage_note,
            "situationalItemIds": sit_ids[:6],
            "situationalOptions": clean_sit_opts[:6],
            "skillOrder": self.skill_order,
            "skillTip": self.skill_tip,
            "whenToUse": wtu,
            "whenNotToUse": "",
            "sourceUrl": self.source_url,
            "transcriptSource": self.transcript_source,
            "transcribedDurationSec": round(float(self.transcribed_duration_sec or 0.0), 1),
            "durationSec": int(self.duration_sec or 0),
            "evidenceQuotes": list(self.evidence_quotes[:5]),
            "timeRange": str(self.time_range or ""),
            "riskFlags": list(self.risk_flags),
            "coreSlotChoices": list(self.core_slot_choices),
            "conditionalBuildOrders": list(self.conditional_build_orders),
            "orderIncomplete": bool(self.order_incomplete),
            "isUniversalRoute": bool(self.is_universal_route),
            "routeCondition": str(self.route_condition or ""),
            "publishDate": str(self.published_date or ""),
        }


def normalize_video_input(raw_input: str) -> tuple[str, str, str]:
    """解析用户粘贴的链接/BV号/抖音分享口令，返回 (clean_url, platform, video_id)。"""
    text = (raw_input or "").strip()
    if not text:
        return "", "", ""
    m_bv = _BVID_RE.search(text)
    if m_bv and "douyin" not in text.lower():
        bvid = m_bv.group(1)
        return f"https://www.bilibili.com/video/{bvid}", "B站视频实证", bvid
    m_url = _URL_RE.search(text)
    url = m_url.group(0) if m_url else text
    low = url.lower()
    if "bilibili.com" in low or "b23.tv" in low:
        return url, "B站视频实证", m_bv.group(1) if m_bv else ""
    if "douyin.com" in low or "iesdouyin.com" in low:
        vid_m = re.search(r"/video/(\d+)", url)
        return url, "抖音视频实证", vid_m.group(1) if vid_m else ""
    return url, "视频实证", ""


def has_video_extractor_runtime() -> dict[str, bool]:
    """检测本机视频拉取与离线中文 ASR 依赖就绪情况。"""
    import importlib.util

    return {
        "yt_dlp": importlib.util.find_spec("yt_dlp") is not None,
        "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
        "ffmpeg": bool(_resolve_ffmpeg_exe()),
    }


def _resolve_ffmpeg_exe() -> str:
    import shutil

    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg  # type: ignore

        return str(imageio_ffmpeg.get_ffmpeg_exe() or "")
    except Exception:
        return ""


_SHARED_RAPID_OCR: Any = None
_RAPID_OCR_LOCK = threading.Lock()


def _get_shared_rapid_ocr() -> Any:
    """线程安全单例加载 RapidOCR (PP-OCR ONNX)，高清识别视频烧录花字且无需拉起多个 PowerShell 子进程。"""
    global _SHARED_RAPID_OCR
    with _RAPID_OCR_LOCK:
        if _SHARED_RAPID_OCR is not None:
            return _SHARED_RAPID_OCR
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            _SHARED_RAPID_OCR = RapidOCR()
        except Exception:
            _SHARED_RAPID_OCR = False
        return _SHARED_RAPID_OCR


def _resolve_local_whisper_dir(sz: str) -> str:
    """查找本机已缓存的 faster-whisper 模型目录（存在且 model.bin > 50MB 则直接离线秒加载）。"""
    d1 = Path.home() / ".cache" / "dxskin_whisper" / sz
    if (d1 / "model.bin").exists() and (d1 / "model.bin").stat().st_size > 50_000_000:
        return str(d1)
    hf_snaps = Path.home() / ".cache" / "huggingface" / "hub" / f"models--Systran--faster-whisper-{sz}" / "snapshots"
    if hf_snaps.exists():
        for snap in hf_snaps.iterdir():
            if (snap / "model.bin").exists() and (snap / "model.bin").stat().st_size > 50_000_000:
                return str(snap)
    return ""


def _get_whisper_model(model_size: str = "small") -> Any:
    """线程安全单例加载 faster-whisper 模型（游戏运行期间优先秒加载本机已缓存离线模型+切 CPU 低优 4 线程零占显卡/零大包下载）。"""
    global _CACHED_WHISPER_MODEL, _CACHED_WHISPER_NAME
    gaming = is_lol_game_active()
    mode_key = f"{model_size}:{'cpu_game' if gaming else 'auto'}"
    with _MODEL_LOCK:
        if _CACHED_WHISPER_MODEL is not None and _CACHED_WHISPER_NAME == mode_key:
            return _CACHED_WHISPER_MODEL
        if gaming:
            try:
                import psutil  # type: ignore

                psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            except Exception:
                pass
        os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        try:
            import huggingface_hub.constants as _hfc  # type: ignore

            if "huggingface.co" in str(getattr(_hfc, "ENDPOINT", "")):
                _hfc.ENDPOINT = os.environ["HF_ENDPOINT"]
        except Exception:
            pass
        from faster_whisper import WhisperModel  # type: ignore

        has_cuda = False
        if not gaming:
            try:
                import ctranslate2  # type: ignore

                has_cuda = getattr(ctranslate2, "get_cuda_device_count", lambda: 0)() > 0
            except Exception:
                has_cuda = False
        device = "cuda" if has_cuda else "cpu"
        compute_type = "float16" if has_cuda else "int8"
        base_cands = [model_size] if model_size == "base" else [model_size, "base"]
        if gaming:
            # 游戏护航期间：优先使用本机已落盘缓存的模型，彻底杜绝后台偷跑 480MB 模型大包抢占团战带宽
            cached_first = [sz for sz in base_cands if _resolve_local_whisper_dir(sz)]
            uncached_rest = [sz for sz in base_cands if sz not in cached_first]
            candidates = cached_first + uncached_rest
        else:
            candidates = base_cands
        last_err: Exception | None = None
        for cand_sz in candidates:
            local_ref = _resolve_local_whisper_dir(cand_sz)
            model_ref = local_ref or cand_sz
            try:
                kwargs: dict[str, Any] = {"device": device, "compute_type": compute_type}
                if device == "cpu":
                    kwargs["cpu_threads"] = 4 if gaming else 8
                _CACHED_WHISPER_MODEL = WhisperModel(model_ref, **kwargs)
                _CACHED_WHISPER_NAME = mode_key
                return _CACHED_WHISPER_MODEL
            except Exception as exc:
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        return _CACHED_WHISPER_MODEL


_AD_SPAM_COMMENT_RE = re.compile(r"(电竞|陪玩|抽免单|领券|下单|女客服|幼稚园群|粉丝群|商务合作|代练|淘宝|橱窗)")


def _fetch_bili_author_notes(aid: int | str, owner_mid: int | str = "", timeout: float = 7.0) -> str:
    """拉取 B站视频下 UP 主置顶评论或作者首评中的「省流出装/海克斯文字总结」，自动过滤陪玩/广告置顶。"""
    if not aid:
        return ""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"https://api.bilibili.com/x/v2/reply/main?type=1&oid={aid}&mode=3&ps=8",
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
        },
    )
    notes: list[str] = []
    owner_s = str(owner_mid or "").strip()
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = (json.loads(resp.read().decode("utf-8", "replace")).get("data") or {})
        candidates: list[dict[str, Any]] = []
        top_upper = (data.get("top") or {}).get("upper")
        if isinstance(top_upper, dict):
            candidates.append(top_upper)
        for rep in (data.get("replies") or [])[:6]:
            if isinstance(rep, dict):
                mid_r = str((rep.get("member") or {}).get("mid") or "").strip()
                if owner_s and mid_r == owner_s:
                    candidates.append(rep)
        for c in candidates:
            msg = str(((c.get("content") or {}).get("message")) or "").strip()
            if not msg or len(msg) < 6:
                continue
            clean_lines = [
                ln.strip()
                for ln in msg.splitlines()
                if ln.strip() and not _AD_SPAM_COMMENT_RE.search(ln) and "http" not in ln.lower()
            ]
            joined = "；".join(clean_lines).strip()
            if len(joined) >= 6 and joined not in notes:
                notes.append(joined[:600])
    except Exception:
        return ""
    return "\n".join(notes)[:900]


def _fetch_bili_api_meta(bvid: str, timeout: float = 8.0) -> dict[str, Any]:
    if not bvid:
        return {}
    ctx = ssl.create_default_context()
    req = urllib.request.Request(
        f"https://api.bilibili.com/x/web-interface/view?bvid={urllib.parse.quote(bvid)}",
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
            "Cookie": "buvid3=00000000-0000-0000-0000-000000000000infoc;",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return data.get("data") or {}
    except Exception:
        return {}


def _parse_subtitle_file(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            obj = json.loads(raw)
            body = obj.get("body") if isinstance(obj, dict) else []
            return "。".join(str(x.get("content") or "").strip() for x in (body or []) if x.get("content"))
        except Exception:
            pass
    lines: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("WEBVTT") or "-->" in s or s.isdigit():
            continue
        s = re.sub(r"<[^>]+>", "", s).strip()
        if s and (not lines or lines[-1] != s):
            lines.append(s)
    return "。".join(lines)


def is_item_available_in_aram_mayhem(item_info: dict[str, Any] | None) -> bool:
    """完全依据游戏数据模式字段 (maps) 判断装备是否在嚎哭深渊/海克斯大乱斗模式可用（零手写黑白名单）。"""
    if not isinstance(item_info, dict):
        return False
    maps = item_info.get("maps")
    if isinstance(maps, list) and maps:
        return "嚎哭深渊" in maps
    return str(item_info.get("category") or "") != "arena"


def normalize_item_id_for_aram_mayhem(store: DongxiuSkinMayhemDataStore, item_id: str) -> tuple[str, str]:
    """将异构装备 ID 规范化为嚎哭深渊可用 ID：仅当同名可唯一对应到 1 件嚎哭深渊装备时转换，否则返回 ('', 'isolated') 隔离。"""
    iid = str(item_id or "").strip()
    if not iid or iid not in store.items:
        return "", "isolated"
    info = store.items[iid]
    if is_item_available_in_aram_mayhem(info):
        return iid, "ok"
    nm = str(info.get("name") or "").strip()
    if not nm:
        return "", "isolated"
    matches = [
        cand_id
        for cand_id, cand_info in store.items.items()
        if str(cand_info.get("name") or "").strip() == nm and is_item_available_in_aram_mayhem(cand_info)
    ]
    if len(matches) == 1:
        return matches[0], "normalized"
    return "", "isolated"


# 仅当视频原文明确给出“没拿到/没刷到/没抽到某海克斯也能这么出”或不挑/不吃海克斯的保底/通用路线时，才允许 required_augments 为空并标“通用”
# 纯通用句式（不特判任何英雄或具体海克斯名），严禁把“没有暴击率/没有CD”等装备属性误判为通用路线
_UNIVERSAL_ROUTE_EVIDENCE_RE = re.compile(
    r"(?:不吃海克斯|不挑海克斯|不依赖海克斯|什么海克斯都能|啥海克斯都能|随便拿海克斯|"
    r"没(?:有|抽到|刷到|拿到|roll到|摇到).{0,8}(?:海克斯|符文|彩色|金彩|核心)(?:[^。！？\n]{0,32}(?:也能|也可以|怎么出|这么出|就出|照样|也能玩|值得留|就得|换成|推荐|思路))|"
    r"别(?:再)?(?:只|光)盯着.{1,10}(?:海克斯|符文)|"
    r"不胡(?:海克斯)?(?:时|的时候|怎么出|也能|照样)|没胡(?:海克斯)?(?:时|的时候|怎么出|也能|照样)|"
    r"保底(?:出装|路线|玩法)|通用(?:出装|路线|玩法|套路))"
)
_NO_AUG_FALLBACK_CUE_RE = re.compile(
    r"(?:没(?:有|抽到|刷到|拿到|roll到|摇到)|拿不到|刷不到|抽不到|别(?:再)?(?:只|光)盯着)([^。！？\n]{1,42})"
)
_FALLBACK_ACTION_CUE_RE = re.compile(r"(?:也能|也可以|怎么出|这么出|就出|照样|也能玩|值得留|就得|换成|推荐|思路|替代)")

# 用于识别“先后顺序互换”（两件都要出，只是先出谁），严禁被误判为同格二选一替换
_ORDER_SWAP_NOTE_RE = re.compile(
    r"(?:按喜好调换|顺序互换|先后顺序|可互换顺序|先出.{1,8}再出|想先.{1,6}先.{1,6}|谁先出都)"
)

# 明确的条件换装句式：用于角色校验（凡只出现在换装条件里的装备，不得填进固定核心格）
_SWAP_CLAUSE_RE = re.compile(
    r"(?:把.{1,10}换(?:成|为|掉)|换(?:成|为)|替?换掉|改出|转出|可以换|如果.{1,18}(?:多|少|缺|高|低|有).{0,10}换)"
)


def _to_pinyin_key(text: str) -> str:
    """将中文词转为无调连续拼音（仅用于找候选，绝不直接替换歧义词）。"""
    clean = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", str(text or "")).strip().lower()
    if not clean:
        return ""
    try:
        from pypinyin import lazy_pinyin  # type: ignore

        return "".join(lazy_pinyin(clean)).lower()
    except Exception:
        return clean


class DongxiuSkinMayhemVideoExtractor:
    """视频链接 → 字幕/ASR逐字稿 → 强校验海克斯大乱斗套路分析器。"""

    def __init__(
        self,
        store: DongxiuSkinMayhemDataStore,
        whisper_model_size: str = "small",
        max_audio_seconds: int = 0,
        cookies_from_browser: str = "",
    ) -> None:
        self.store = store
        self.whisper_model_size = whisper_model_size
        self.max_audio_seconds = max_audio_seconds
        self.cookies_from_browser = (cookies_from_browser or "").strip()
        self._champ_matcher = _build_champion_matcher(store.champions)
        self._item_aliases, self._aug_aliases = self._load_external_aliases()
        self._name_to_item_id = self._build_item_name_index()
        self._pinyin_to_items = self._build_item_pinyin_index()
        self._valid_aug_names = {str(v.get("name") or "") for v in store.augments.values() if v.get("name")}
        self._py6_to_items: dict[str, set[str]] = {}
        for _nm in self._name_to_item_id:
            _k6 = _to_pinyin_key(_nm)[:6]
            if len(_k6) == 6:
                self._py6_to_items.setdefault(_k6, set()).add(_nm)
        self._py6_to_augs: dict[str, set[str]] = {}
        for _ag in self._valid_aug_names:
            _k6a = _to_pinyin_key(_ag)[:6]
            if len(_k6a) == 6:
                self._py6_to_augs.setdefault(_k6a, set()).add(_ag)
        self._sorted_aug_names = sorted(self._valid_aug_names, key=len, reverse=True)
        self._unrecognized_seen: set[str] = set()

    def _load_external_aliases(self) -> tuple[dict[str, str], dict[str, str]]:
        """从独立别名数据文件 data/mayhem/item_aliases.json 加载黑话映射（代码不硬编码维护）。"""
        item_al = dict(ITEM_SLANG_TO_NAME)
        aug_al = dict(AUGMENT_SLANG_TO_NAME)
        alias_p = Path(self.store.data_dir) / "item_aliases.json"
        if alias_p.exists():
            try:
                obj = json.loads(alias_p.read_text(encoding="utf-8"))
                if isinstance(obj.get("item_aliases"), dict):
                    item_al.update({str(k): str(v) for k, v in obj["item_aliases"].items() if k and v})
                if isinstance(obj.get("augment_aliases"), dict):
                    aug_al.update({str(k): str(v) for k, v in obj["augment_aliases"].items() if k and v})
            except Exception:
                pass
        return item_al, aug_al

    def _build_item_name_index(self) -> dict[str, str]:
        """标准装备中文名 -> 最优海斗真实可买成装/鞋 ID（完全依据游戏数据 maps 模式字段判断，零手写黑白名单）。"""
        used_ids: set[str] = set()
        for c in self.store.champions.values():
            for b in (c.get("core_builds") or []):
                for x in (b.get("items") or []):
                    used_ids.add(str(x))
            for x in (c.get("flex_items") or []):
                used_ids.add(str(x))
            for x in (c.get("boots") or []):
                used_ids.add(str(x))
        for m in self.store.augment_items.values():
            for lst in m.values():
                for e in lst:
                    if e.get("item"):
                        used_ids.add(str(e["item"]))

        idx: dict[str, str] = {}
        ranked: list[tuple[int, int, int, str, str]] = []
        for iid_raw, info in self.store.items.items():
            iid = str(iid_raw).strip()
            name = str(info.get("name") or "").strip()
            if len(name) < 2 or iid == "1001" or name == "鞋子":
                continue
            if not is_item_available_in_aram_mayhem(info):
                continue
            is_std_4 = iid.isdigit() and len(iid) == 4
            if not is_std_4 and iid not in used_ids:
                continue
            cat = str(info.get("category") or "")
            total = int(info.get("total") or 0)
            tags = info.get("tags") or []
            types = info.get("types") or []
            is_boot = bool(info.get("is_boot")) or ("boots" in tags) or ("Boots" in types)
            if total >= 3900 and iid not in used_ids:
                continue
            if (iid in used_ids) or (cat == "complete_equipment" and total >= 1800) or (is_boot and total >= 900) or total == 950:
                in_used_rank = 0 if iid in used_ids else 1
                is_std = 0 if is_std_4 else 1
                ranked.append((in_used_rank, is_std, -total, name, iid))
        ranked.sort()
        for _, _, _, name, iid in ranked:
            idx.setdefault(name, iid)
        return idx

    def _build_item_pinyin_index(self) -> dict[str, set[str]]:
        """为所有合法嚎哭深渊装备的全称与动态 2~3 字后缀建立无调拼音候选索引（仅用于找候选，多匹配必拒收）。"""
        py_map: dict[str, set[str]] = {}
        for name in self._name_to_item_id:
            keys = {name}
            if len(name) >= 4:
                keys.add(name[-2:])
                keys.add(name[-3:])
            for k in keys:
                pk = _to_pinyin_key(k)
                if len(pk) >= 4:
                    py_map.setdefault(pk, set()).add(name)
        return py_map

    def _record_unrecognized_term(self, term: str, video_id: str = "", context: str = "") -> None:
        t = str(term or "").strip()
        if not t or t in self._unrecognized_seen:
            return
        self._unrecognized_seen.add(t)
        try:
            log_p = Path(self.store.data_dir) / "unrecognized_terms.jsonl"
            log_p.parent.mkdir(parents=True, exist_ok=True)
            with log_p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"term": t, "video_id": video_id, "context": context[:120], "ts": int(time.time())}, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _log_build_rejection(self, video_id: str, style_title: str, reject_code: str, detail: str) -> None:
        try:
            log_p = Path(self.store.data_dir) / "extraction_reject_log.jsonl"
            log_p.parent.mkdir(parents=True, exist_ok=True)
            with log_p.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "video_id": video_id,
                            "style_title": style_title,
                            "reject_code": reject_code,
                            "detail": detail[:240],
                            "ts": int(time.time()),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except Exception:
            pass

    def resolve_item_strict(self, raw_name: str, video_id: str = "", context: str = "") -> tuple[str, str, str]:
        """严格解析装备名 -> (item_id, std_name, status): exact | alias | pinyin_unique | ambiguous | unrecognized。
        使用 pypinyin 仅找候选；多个不同装备都能匹配时返回 ambiguous 触发拒收，绝不瞎猜！
        """
        raw = str(raw_name or "").strip()
        if not raw:
            return "", "", "unrecognized"
        if raw in self._name_to_item_id:
            iid = self._name_to_item_id[raw]
            return iid, raw, "exact"
        std_alias = self._item_aliases.get(raw)
        if std_alias and std_alias in self._name_to_item_id:
            return self._name_to_item_id[std_alias], std_alias, "alias"
        pk = _to_pinyin_key(raw)
        cands = sorted(self._pinyin_to_items.get(pk) or set())
        if len(cands) == 1:
            std = cands[0]
            return self._name_to_item_id[std], std, "pinyin_unique"
        if len(cands) > 1:
            return "", f"{raw}(歧义:{'/'.join(cands[:4])})", "ambiguous"
        self._record_unrecognized_term(raw, video_id=video_id, context=context)
        return "", raw, "unrecognized"

    def _has_universal_route_evidence(self, raw_text: str) -> bool:
        """纯通用校验：仅当原文明确声明不挑海克斯，或“没拿到/别只盯着某个 augments.json 内的海克斯也能这么出”时返回 True。"""
        if not raw_text:
            return False
        if _UNIVERSAL_ROUTE_EVIDENCE_RE.search(raw_text):
            return True
        # 动态核对 augments.json 中的所有海克斯名称与外部别名，禁止硬编码任何具体海克斯名
        aug_tokens = list(self._sorted_aug_names) + [k for k in self._aug_aliases.keys() if len(k) >= 2]
        for m in _NO_AUG_FALLBACK_CUE_RE.finditer(raw_text):
            seg = m.group(1)
            # 同一句或紧邻后 30 字内必须给出“也能这么出/换成/值得留”等保底动作
            tail = raw_text[m.start() : min(len(raw_text), m.end() + 30)]
            if not _FALLBACK_ACTION_CUE_RE.search(tail):
                continue
            if any(tok in seg for tok in aug_tokens):
                return True
        return False

    def _item_search_terms(self, std_name: str) -> list[str]:
        """返回装备的标准名与所有指向该标准名的黑话/简称（长度>=2），用于通用原文匹配。"""
        terms: list[str] = []
        if std_name:
            terms.append(std_name)
        for alias, target in self._item_aliases.items():
            if target == std_name and len(alias) >= 2 and alias not in terms:
                terms.append(alias)
        return terms

    def _item_has_text_or_visual_evidence(
        self, std_name: str, raw_text: str, raw_text_pinyin: str, pasted_names: list[str]
    ) -> bool:
        """核验单件装备在原视频口播/简介/硬字幕或贴图中是否存在字面、别名或无调拼音依据。"""
        if std_name in pasted_names:
            return True
        if std_name in raw_text:
            return True
        # 检查独立别名表指向该装备的别名是否出现在原文
        for al, target in self._item_aliases.items():
            if target == std_name and len(al) >= 2 and al in raw_text:
                return True
        # 检查无调拼音（全称或 2~3 字唯一后缀，且仅当该后缀在合法库中唯一指向本装备，防止歧义误放）
        full_py = _to_pinyin_key(std_name)
        if len(full_py) >= 6 and full_py in raw_text_pinyin:
            return True
        if len(std_name) >= 4:
            for suf in (std_name[-3:], std_name[-2:]):
                spk = _to_pinyin_key(suf)
                if len(spk) >= 5 and len(self._pinyin_to_items.get(spk) or set()) == 1 and spk in raw_text_pinyin:
                    return True
        # 检查核心简称的拼音（如 吸血鞋 -> xixuexie, 吸蓝刀 -> xilandao）
        for al, target in self._item_aliases.items():
            if target == std_name and len(al) >= 2:
                apk = _to_pinyin_key(al)
                if len(apk) >= 5 and apk in raw_text_pinyin:
                    return True
        # 口播省字兜底：仅当 6 位拼音前缀唯一指向本装备时命中（防 暗影/虚空 等前缀撞车）
        if len(full_py) >= 8 and self._py6_to_items.get(full_py[:6]) == {std_name}:
            if full_py[:6] in raw_text_pinyin:
                return True
        return False

    def _aug_has_text_evidence(self, aug_name: str, raw_text: str, raw_text_pinyin: str) -> bool:
        """核验海克斯符文在本视频口播/标题/简介/硬字幕中是否存在字面、别名或无调拼音依据。"""
        an = str(aug_name or "").strip()
        if not an:
            return False
        if an in raw_text:
            return True
        # 兼容带副标题的符文（如“鼓声暴起 低音轰鸣”“纯粹主义者 - 术师”“作弊：我能回城！”）
        base = re.split(r"[\s\-：:]+", an)[0].strip()
        if len(base) >= 2 and base in raw_text:
            return True
        for al, target in self._aug_aliases.items():
            if target == an and len(al) >= 2:
                if al in raw_text:
                    return True
                apk = _to_pinyin_key(al)
                if len(apk) >= 5 and apk in raw_text_pinyin:
                    return True
        full_py = _to_pinyin_key(base if len(base) >= 3 else an)
        if len(full_py) >= 5 and full_py in raw_text_pinyin:
            return True
        if len(full_py) >= 8 and self._py6_to_augs.get(full_py[:6]) == {an}:
            if full_py[:6] in raw_text_pinyin:
                return True
        return False

    def _item_only_in_swap_clauses(self, std_name: str, raw_text: str, pasted_names: list[str]) -> bool:
        """角色校验：若某装备未出现在贴图中，且在本视频所有提及它的句子里 100% 都是“把A换成B”等条件换装句，则不得填进固定核心格。"""
        if std_name in pasted_names:
            return False
        aliases = [std_name] + [
            al for al, target in self._item_aliases.items()
            if target == std_name and len(al) >= 2
        ]
        # 按标点与换行切分，保留含时间戳的独立子句
        sents = [s.strip() for s in re.split(r"[。！？!?；;\n]+", raw_text or "") if s.strip()]
        hit_sents: list[str] = []
        for s in sents:
            if any(tok in s for tok in aliases):
                hit_sents.append(s)
        if not hit_sents:
            return False
        # 仅当每一句提及该装备的句子都明确属于“条件换装/替换”句式，且不是核心列表句时，判定为纯换装装备
        for s in hit_sents:
            if not _SWAP_CLAUSE_RE.search(s):
                return False
        return True

    def _download_audio_or_subtitle(
        self,
        url: str,
        work_dir: Path,
        on_progress: Callable[[str], None] | None = None,
        media_url_hint: str = "",
    ) -> tuple[dict[str, Any], str, Path | None]:
        """拉取视频元信息、现成字幕或低码率音频文件。"""
        import yt_dlp  # type: ignore

        ffmpeg_exe = _resolve_ffmpeg_exe()
        meta: dict[str, Any] = {}
        sub_text = ""
        audio_path: Path | None = None

        if on_progress:
            on_progress("正在解析视频信息与字幕...")

        common_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 30,
            "retries": 3,
            "outtmpl": str(work_dir / "media.%(ext)s"),
        }
        if ffmpeg_exe:
            common_opts["ffmpeg_location"] = str(Path(ffmpeg_exe).parent)
        cookie_file = get_auth_cookie_path(self.store.data_dir)
        if cookie_file.exists() and cookie_file.stat().st_size > 20:
            common_opts["cookiefile"] = str(cookie_file)
        elif self.cookies_from_browser:
            common_opts["cookiesfrombrowser"] = (self.cookies_from_browser,)

        is_bili = "bilibili.com" in url.lower() or "b23.tv" in url.lower()
        is_douyin = "douyin.com" in url.lower() or "iesdouyin.com" in url.lower()
        bili_authed = bool(get_auth_status(self.store.data_dir).get("bilibili_logged_in"))
        if is_bili or is_douyin:
            # 国内 B站/抖音 直连，避免经过本地代理触发 30s 超时或限速
            common_opts["proxy"] = ""
            common_opts["socket_timeout"] = 18
            common_opts["retries"] = 2
        if is_lol_game_active():
            # 游戏护航模式：单流限速 600KB/s，彻底杜绝打游戏跳 Ping
            common_opts["ratelimit"] = 600_000

        # 0.5) B站已登录直连获取精确元信息与平台带时间戳字幕（注意：不再跳过完整音轨下载，确保 0:00~片尾全片口播双轨提取！）
        if is_bili and bili_authed:
            m_bv = _BVID_RE.search(url)
            if m_bv:
                bvid = m_bv.group(0)
                try:
                    bili_ck = build_cookie_header_for_domain(self.store.data_dir, "bilibili.com")
                    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    hdr = {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                        "Referer": "https://www.bilibili.com/",
                        "Cookie": bili_ck,
                    }
                    v_req = urllib.request.Request(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=hdr)
                    with direct_opener.open(v_req, timeout=8) as vr:
                        v_obj = json.loads(vr.read().decode("utf-8", "replace"))
                    v_data = v_obj.get("data") or {}
                    meta = {
                        "title": str(v_data.get("title") or ""),
                        "description": str(v_data.get("desc") or ""),
                        "uploader": str((v_data.get("owner") or {}).get("name") or ""),
                        "owner_mid": str((v_data.get("owner") or {}).get("mid") or ""),
                        "aid": v_data.get("aid") or "",
                        "view_count": int((v_data.get("stat") or {}).get("view") or 0),
                        "duration": int(v_data.get("duration") or 0),
                        "id": bvid,
                    }
                    v_cid = v_data.get("cid")
                    if v_cid:
                        p_req = urllib.request.Request(
                            f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={v_cid}", headers=hdr
                        )
                        with direct_opener.open(p_req, timeout=8) as pr:
                            p_obj = json.loads(pr.read().decode("utf-8", "replace"))
                        subs = ((p_obj.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
                        zh_subs = [
                            s for s in subs
                            if "zh" in str(s.get("lan") or "").lower() or "中文" in str(s.get("lan_doc") or "")
                        ]
                        if zh_subs:
                            surl = str(zh_subs[0].get("subtitle_url") or "")
                            if surl.startswith("//"):
                                surl = "https:" + surl
                            if surl.startswith("http"):
                                with direct_opener.open(urllib.request.Request(surl, headers=hdr), timeout=8) as sr:
                                    s_obj = json.loads(sr.read().decode("utf-8", "replace"))
                                sub_chunks: list[str] = []
                                for it in (s_obj.get("body") or []):
                                    c_txt = str(it.get("content") or "").strip()
                                    if not c_txt:
                                        continue
                                    sec_f = int(float(it.get("from") or 0.0))
                                    sub_chunks.append(f"[{sec_f // 60:02d}:{sec_f % 60:02d}] {c_txt}")
                                if sub_chunks:
                                    sub_text = "\n".join(sub_chunks)
                except Exception:
                    pass

        # 0) 抖音直连快速路径：优先使用搜索 XHR 透传的 media_url_hint，再退回 iesdouyin 移动端分享页直拿 MP4 流
        if is_douyin:
            try:
                from .mayhem_douyin_helper import download_douyin_media, fetch_douyin_video_info

                if media_url_hint:
                    mp4_path = work_dir / "media.mp4"
                    if on_progress:
                        on_progress("正在通过抖音直链下载音频流用于本地转写...")
                    if download_douyin_media(media_url_hint, mp4_path, timeout=35.0):
                        return (
                            {"title": "", "description": "", "uploader": "", "view_count": 0, "duration": 0, "id": ""},
                            "",
                            mp4_path,
                        )
                if on_progress:
                    on_progress("正在解析抖音视频直链...")
                dy_info = fetch_douyin_video_info(url, timeout=14.0)
                if dy_info:
                    dy_au = str(dy_info.get("uploader") or "")
                    dy_ti = str(dy_info.get("title") or "")
                    if dy_au and (dy_au in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(dy_au)):
                        raise ValueError(f"已前置拦截非专职出装抖音账号：{dy_au}")
                    if dy_ti and (_MULTI_OVERVIEW_BAN_RE.search(dy_ti) or _PRO_CLIP_TITLE_BAN_RE.search(dy_ti)):
                        raise ValueError(f"已前置拦截非单英雄出装抖音视频：{dy_ti[:40]}")
                if dy_info and dy_info.get("media_url"):
                    mp4_path = work_dir / "media.mp4"
                    if on_progress:
                        on_progress("正在下载抖音音频流用于本地转写...")
                    if download_douyin_media(dy_info["media_url"], mp4_path, timeout=35.0):
                        return (
                            {
                                "title": dy_info.get("title", ""),
                                "description": dy_info.get("description", ""),
                                "uploader": dy_info.get("uploader", ""),
                                "view_count": int(dy_info.get("view_count") or 0),
                                "duration": int(dy_info.get("duration") or 0),
                                "id": dy_info.get("id", ""),
                            },
                            "",
                            mp4_path,
                        )
            except ValueError:
                raise
            except Exception:
                pass

        # 1) 若尚未拿到字幕则顺带探测现成字幕（不提前 return，继续拉取完整音轨跑全片热词口播提取）
        if (not sub_text) and ((not is_bili) or bili_authed):
            try:
                sub_opts = {
                    **common_opts,
                    "skip_download": True,
                    "writesubtitles": True,
                    "writeautomaticsub": True,
                    "subtitleslangs": ["zh-Hans", "zh-CN", "zh", "ai-zh"],
                }
                with yt_dlp.YoutubeDL(sub_opts) as ydl:
                    info = ydl.extract_info(url, download=True) or {}
                if not meta.get("title"):
                    meta = {
                        "title": str(info.get("title") or ""),
                        "description": str(info.get("description") or ""),
                        "uploader": str(info.get("uploader") or ""),
                        "view_count": int(info.get("view_count") or 0),
                        "duration": int(info.get("duration") or 0),
                        "id": str(info.get("id") or ""),
                    }
                for f in work_dir.glob("media*"):
                    if f.suffix.lower() in (".vtt", ".srt", ".ass", ".json"):
                        sub_text = _parse_subtitle_file(f)
                        if sub_text:
                            break
            except Exception:
                pass

        # 2) 下载最小体积纯音频流（单次请求，顺带获取字幕若存在）
        if on_progress:
            on_progress("正在下载纯音频用于本地转写...")

        audio_opts = {
            **common_opts,
            "format": "bestaudio[ext=m4a]/bestaudio/worst",
            "postprocessors": [],
        }
        with yt_dlp.YoutubeDL(audio_opts) as ydl:
            info = ydl.extract_info(url, download=True) or {}
            if not meta.get("title"):
                meta = {
                    "title": str(info.get("title") or ""),
                    "description": str(info.get("description") or ""),
                    "uploader": str(info.get("uploader") or ""),
                    "view_count": int(info.get("view_count") or 0),
                    "duration": int(info.get("duration") or 0),
                    "id": str(info.get("id") or ""),
                }
        for f in work_dir.glob("media.*"):
            if f.suffix.lower() not in (".vtt", ".srt", ".ass", ".json", ".part", ".ytdl"):
                audio_path = f
                break

        # 长视频截断至前 max_audio_seconds 秒（用 ffmpeg 零重编码快速切片），避免 40 分钟直播录像卡死
        if audio_path and ffmpeg_exe and self.max_audio_seconds > 0 and meta.get("duration", 0) > self.max_audio_seconds + 15:
            import subprocess

            clipped = work_dir / "clipped.wav"
            try:
                subprocess.run(
                    [
                        ffmpeg_exe, "-y", "-i", str(audio_path),
                        "-t", str(self.max_audio_seconds),
                        "-ar", "16000", "-ac", "1", str(clipped),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=60,
                    check=True,
                )
                if clipped.exists() and clipped.stat().st_size > 1000:
                    audio_path = clipped
            except Exception:
                pass
        elif audio_path and ffmpeg_exe and audio_path.suffix.lower() not in (".wav", ".mp3", ".m4a", ".flac", ".ogg"):
            import subprocess

            wav_out = work_dir / "audio_16k.wav"
            try:
                subprocess.run(
                    [ffmpeg_exe, "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1", str(wav_out)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=60,
                    check=True,
                )
                if wav_out.exists() and wav_out.stat().st_size > 1000:
                    audio_path = wav_out
            except Exception:
                pass

        return meta, sub_text, audio_path

    def _decode_audio_to_f32(self, audio_path: Path) -> Any:
        """通过 ffmpeg 直接解码为 16kHz 单声道 float32 numpy 数组，彻底绕过 PyAV 版本兼容差异。"""
        import subprocess
        import numpy as np

        ffmpeg_exe = _resolve_ffmpeg_exe()
        if not ffmpeg_exe:
            return str(audio_path)
        cmd = [ffmpeg_exe, "-nostdin", "-i", str(audio_path)]
        if self.max_audio_seconds > 0:
            cmd += ["-t", str(self.max_audio_seconds)]
        cmd += ["-f", "f32le", "-acodec", "pcm_f32le", "-ar", "16000", "-ac", "1", "pipe:1"]
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=150,
            check=True,
            creationflags=_low_priority_subproc_flags(),
        )
        return np.frombuffer(proc.stdout, dtype=np.float32)

    def _transcribe_audio_full(
        self,
        audio_path: Path,
        on_progress: Callable[[str], None] | None = None,
    ) -> tuple[str, float]:
        """00:00 ~ 视频片尾 100% 全量博主口播语音转写（带 [MM:SS] 时间戳与海斗热词增强，返回 (口播全文, 覆盖结束秒数)）。"""
        if on_progress:
            on_progress(f"正在全片转写博主口播语音 ({self.whisper_model_size})...")
        audio_input = self._decode_audio_to_f32(audio_path)
        audio_dur = round(float(len(audio_input)) / 16000.0, 1) if hasattr(audio_input, "__len__") else 0.0
        model = _get_whisper_model(self.whisper_model_size)
        try:
            seg_iter, _info = model.transcribe(
                audio_input,
                language="zh",
                vad_filter=True,
                beam_size=2,
                condition_on_previous_text=False,
                initial_prompt=_WHISPER_INITIAL_PROMPT,
                hotwords=_WHISPER_HOTWORDS,
            )
            segments = list(seg_iter)
        except Exception:
            seg_iter, _info = model.transcribe(
                audio_input,
                language="zh",
                vad_filter=True,
                beam_size=2,
                condition_on_previous_text=False,
                initial_prompt=_WHISPER_INITIAL_PROMPT,
            )
            segments = list(seg_iter)
        chunks: list[str] = []
        last_end = audio_dur
        for seg in segments:
            t = str(getattr(seg, "text", "") or "").strip()
            if not t:
                continue
            st_sec = int(float(getattr(seg, "start", 0.0) or 0.0))
            end_sec = float(getattr(seg, "end", 0.0) or 0.0)
            if end_sec > last_end:
                last_end = end_sec
            chunks.append(f"[{st_sec // 60:02d}:{st_sec % 60:02d}] {t}")
        return normalize_spoken_gaming_text("\n".join(chunks)), round(last_end, 1)

    def _transcribe_audio(
        self,
        audio_path: Path,
        on_progress: Callable[[str], None] | None = None,
    ) -> str:
        txt, _dur = self._transcribe_audio_full(audio_path, on_progress=on_progress)
        return txt

    def _inspect_video_keyframes(
        self,
        video_path: Path,
        work_dir: Path,
        max_frames: int = 24,
        duration_sec: int = 0,
    ) -> tuple[str, list[str], list[str], list[str], list[str]]:
        """从本地视频全片顺序抽帧，同时执行三路核验：
        1) WinRT 原生 OCR（~10ms/帧，失败自动降级 RapidOCR）提取 UP 主校对过的画面烧录硬字幕（零 AI 同音错字）；
        2) OpenCV 画面出装贴图图标簇视觉识别；
        3) 对局后段（最后 30%）底部主播自身 HUD 3x2 装备栏实穿成装识别（天然排除敌方装备与前期已卖装）。
        返回 (ocr_text, pasted_vis_ids, pasted_vis_names, hud_vis_ids, hud_vis_names)。
        """
        import subprocess
        import cv2
        import numpy as np

        ffmpeg_exe = _resolve_ffmpeg_exe()
        if not ffmpeg_exe or not video_path.exists():
            return "", [], [], [], []
        frames_dir = work_dir / "keyframes"
        frames_dir.mkdir(exist_ok=True)
        for old in frames_dir.glob("kf_*.jpg"):
            try:
                old.unlink()
            except Exception:
                pass

        span_sec = max(20, min(int(duration_sec or 0), 900)) if duration_sec else 180
        step_sec = max(2.2, span_sec / float(max(10, max_frames)))
        vf_expr = f"fps=1/{step_sec:.2f},scale='min(1280,iw)':-2"
        try:
            subprocess.run(
                [
                    ffmpeg_exe,
                    "-nostdin",
                    "-y",
                    "-i",
                    str(video_path),
                    "-vf",
                    vf_expr,
                    "-q:v",
                    "3",
                    "-frames:v",
                    str(max_frames),
                    str(frames_dir / "kf_%03d.jpg"),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=False,
                creationflags=_low_priority_subproc_flags(),
            )
        except Exception:
            return "", [], [], [], []

        frame_files = sorted(frames_dir.glob("kf_*.jpg"))
        if not frame_files:
            return "", [], [], [], []

        # 自动检测有效视频内容纵坐标（剥离 9:16 竖屏上下黑边）
        sample_imgs: list[np.ndarray] = []
        for ratio in (0.2, 0.5, 0.75, 0.9):
            sf = frame_files[min(len(frame_files) - 1, int(len(frame_files) * ratio))]
            sbgr = cv2.imread(str(sf))
            if sbgr is not None:
                sample_imgs.append(sbgr)
        if not sample_imgs:
            return "", [], [], [], []
        fh, fw = sample_imgs[0].shape[:2]
        same_shape = [x for x in sample_imgs if x.shape[:2] == (fh, fw)]
        row_b = np.max(np.stack(same_shape, axis=0), axis=0).mean(axis=(1, 2))
        act_rows = np.flatnonzero(row_b > 12.0)
        act_y0 = int(act_rows[0]) if act_rows.size else 0
        act_y1 = int(act_rows[-1]) + 1 if act_rows.size else fh
        act_h = max(60, act_y1 - act_y0)

        worker = None
        ocr_sem_acquired = False
        shared_rapid = _get_shared_rapid_ocr()
        rapid_ocr = shared_rapid if shared_rapid and shared_rapid is not False else None
        if rapid_ocr is None:
            try:
                from .mayhem_ocr import _WinRtOcrWorker, has_winrt_ocr_runtime

                if has_winrt_ocr_runtime():
                    _OCR_WORKER_SEM.acquire()
                    ocr_sem_acquired = True
                    worker = _WinRtOcrWorker()
            except Exception:
                if ocr_sem_acquired:
                    _OCR_WORKER_SEM.release()
                    ocr_sem_acquired = False
                worker = None

        icon_matcher = None
        try:
            from .mayhem_icon_matcher import get_shared_item_icon_matcher

            icon_matcher = get_shared_item_icon_matcher(self.store)
        except Exception:
            icon_matcher = None

        out_lines: list[str] = []
        seen_lines: set[str] = set()
        prev_sub_gray: np.ndarray | None = None
        best_icon_cluster: list[tuple[str, str, float]] = []
        best_cluster_score = 0.0
        # hud_item_scores[item_id] = (name, best_score, hit_count, first_frame_idx, last_frame_idx)
        hud_item_scores: dict[str, tuple[str, float, int, int, int]] = {}

        mid_start_idx = max(0, len(frame_files) // 3)
        late_start_idx = max(0, len(frame_files) - 4)
        # 逐帧扫描画面贴图装备（单帧仅 ~40ms），避免 2~3 秒短展示的出装条被跨步漏检
        pasted_stride = 1 if len(frame_files) <= 28 else max(2, len(frame_files) // 14)

        try:
            for f_idx, fp in enumerate(frame_files):
                bgr = cv2.imread(str(fp))
                if bgr is None:
                    continue
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                ch, cw = rgb.shape[:2]

                # 1) 画面下中段烧录硬字幕高清 RapidOCR（原生 720p/1080p 不缩图 720px，彻底消除花字乱码，附带 [MM:SS] 时间戳）
                if rapid_ocr is not None or worker is not None:
                    sy0 = max(0, act_y0 + int(act_h * 0.64))
                    sy1 = min(ch, act_y0 + int(act_h * 0.94))
                    sx0, sx1 = int(cw * 0.05), int(cw * 0.95)
                    sub_rgb = rgb[sy0:sy1, sx0:sx1]
                    if sub_rgb.size > 0 and sub_rgb.shape[0] >= 24 and sub_rgb.shape[1] >= 80:
                        sub_gray = cv2.cvtColor(sub_rgb, cv2.COLOR_RGB2GRAY)
                        changed = True
                        if prev_sub_gray is not None and prev_sub_gray.shape == sub_gray.shape:
                            diff = float(np.mean(np.abs(sub_gray.astype(np.float32) - prev_sub_gray.astype(np.float32))))
                            if diff < 3.6:
                                changed = False
                        if changed:
                            prev_sub_gray = sub_gray
                            ocr_res = None
                            try:
                                if rapid_ocr is not None:
                                    with _RAPID_OCR_LOCK:
                                        ocr_res, _ = rapid_ocr(sub_rgb[:, :, ::-1])
                                elif worker is not None:
                                    ocr_res = worker.recognize(sub_rgb)
                            except Exception:
                                ocr_res = None
                            if ocr_res:
                                segs: list[str] = []
                                for item in ocr_res:
                                    if not isinstance(item, (list, tuple)) or len(item) < 2:
                                        continue
                                    txt = str(item[1] or "").strip()
                                    conf = float(item[2]) if len(item) >= 3 and item[2] is not None else 0.9
                                    cn_cnt = sum(1 for c in txt if "\u4e00" <= c <= "\u9fff")
                                    if conf >= 0.68 and cn_cnt >= 2:
                                        segs.append(txt)
                                line = normalize_spoken_gaming_text(" ".join(segs).strip())
                                if line and line not in seen_lines:
                                    seen_lines.add(line)
                                    t_sec = int(round(f_idx * step_sec))
                                    out_lines.append(f"[{t_sec // 60:02d}:{t_sec % 60:02d}] {line}")

                # 2) 画面贴出成排装备图标检测（采样 ~5 帧，确保预留 >=20% CPU 空余）
                if icon_matcher is not None and (f_idx % pasted_stride == 0 or f_idx == len(frame_files) - 2):
                    try:
                        act_rgb = rgb[act_y0:act_y1, :] if (act_y1 - act_y0) >= 120 else rgb
                        boxes = icon_matcher.match_frame(act_rgb)
                        if len(boxes) >= 2:
                            c_score = sum(b.score for b in boxes)
                            if c_score > best_cluster_score:
                                best_cluster_score = c_score
                                best_icon_cluster = [(b.item_id, b.name, b.score) for b in boxes]
                    except Exception:
                        pass

                # 3) 对局中后期（>=33% 进度）底部玩家自身 HUD 3x2 实穿成装检测，同时记录首次出现帧序以还原合成先后顺序
                if icon_matcher is not None and f_idx >= mid_start_idx:
                    try:
                        hud_boxes = icon_matcher.match_hud_inventory(rgb, act_y0=act_y0, act_y1=act_y1)
                        for hb in hud_boxes:
                            prev = hud_item_scores.get(hb.item_id)
                            if prev is None:
                                hud_item_scores[hb.item_id] = (hb.name, hb.score, 1, f_idx, f_idx)
                            else:
                                hud_item_scores[hb.item_id] = (
                                    hb.name,
                                    max(prev[1], hb.score),
                                    prev[2] + 1,
                                    min(prev[3], f_idx),
                                    max(prev[4], f_idx),
                                )
                    except Exception:
                        pass
        finally:
            if worker is not None:
                try:
                    worker.close()
                except Exception:
                    pass
            if ocr_sem_acquired:
                _OCR_WORKER_SEM.release()

        vis_ids = [x[0] for x in best_icon_cluster[:6]]
        vis_names = [x[1] for x in best_icon_cluster[:6]]
        # HUD 实穿成装要求：① 后期仍在装备栏内（排除前期卖掉的过渡装）且 ② 至少在 >=2 帧命中或单帧超高置信 (>=0.82)；
        # 最终按「首次出现帧序」升序排列，还原真实合成时间轴顺序！
        hud_filtered = [
            kv for kv in hud_item_scores.items()
            if kv[1][4] >= late_start_idx and (kv[1][2] >= 2 or kv[1][1] >= 0.82)
        ]
        hud_ranked = sorted(hud_filtered, key=lambda kv: (kv[1][3], -kv[1][2], -kv[1][1]))[:6]
        hud_ids = [kv[0] for kv in hud_ranked]
        hud_names = [kv[1][0] for kv in hud_ranked]
        return "。".join(out_lines)[:3200], vis_ids, vis_names, hud_ids, hud_names

    def _ocr_video_keyframes(
        self,
        video_path: Path,
        work_dir: Path,
        max_frames: int = 12,
    ) -> str:
        """向后兼容：仅返回关键帧画面硬字幕 OCR 串。"""
        ocr_txt, _vis_ids, _vis_names, _hud_ids, _hud_names = self._inspect_video_keyframes(
            video_path, work_dir, max_frames=max_frames
        )
        return ocr_txt

    def _parse_situational_options_from_llm(self, raw_opts: Any, core_id_set: set[str]) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        if not isinstance(raw_opts, list):
            return out
        for it in raw_opts:
            trig_type = "enemy"
            rep_item = ""
            quote_s = ""
            if isinstance(it, dict):
                raw_n = str(it.get("item") or it.get("name") or "").strip()
                cond = str(it.get("condition") or it.get("when") or it.get("reason") or "").strip()
                trig_type = str(it.get("trigger_type") or it.get("triggerType") or "enemy").strip().lower()
                rep_item = str(it.get("replace_item") or it.get("replaceItem") or "").strip()
                quote_s = str(it.get("quote") or "").strip()
            elif isinstance(it, str):
                raw_n = it.strip()
                cond = "按阵容选"
            else:
                continue
            if not raw_n:
                continue
            iid, iname, st_res = self.resolve_item_strict(raw_n)
            if st_res in ("ambiguous", "unrecognized") or not iid or iid in _STARTER_GUARDIAN_ITEMS or iid in core_id_set or iid in seen_ids:
                continue
            if not is_item_available_in_aram_mayhem(self.store.items.get(iid)):
                continue
            seen_ids.add(iid)
            cond_full = cond or "按阵容选"
            if rep_item and rep_item not in cond_full:
                cond_full = f"{cond_full}(换{rep_item})"
            entry_opt: dict[str, str] = {
                "itemId": iid,
                "name": iname,
                "condition": cond_full[:44],
                "triggerType": trig_type if trig_type in ("augment", "enemy", "stage") else "enemy",
            }
            if rep_item:
                entry_opt["replaceItem"] = rep_item[:20]
            if quote_s:
                entry_opt["quote"] = quote_s[:100]
            out.append(entry_opt)
        return out[:6]

    def _extract_situational_and_stage_notes(
        self,
        author_text: str,
        spoken_and_ocr: str,
        negated_names: set[str],
    ) -> tuple[str, list[dict[str, str]], set[str]]:
        """从简介/置顶省流与全片口播中提取：① 出门装/舍弃鞋子等核心节奏说明；② 看对面阵容/局势任选的可替换装备及条件。"""
        merged = normalize_spoken_gaming_text(f"{author_text}。\n{spoken_and_ocr}")
        stage_parts: list[str] = []
        for giid, gname in _STARTER_GUARDIAN_ITEMS.items():
            short_g = gname.replace("守护者", "")
            if gname in merged or (len(short_g) >= 2 and f"出门{short_g}" in merged) or (short_g == "战锤" and "出门战锤" in merged):
                stage_parts.append(f"出门{gname}")
                break
        if re.search(r"(?:舍弃鞋子|不出鞋子?|不要鞋子?|不买鞋子?)", merged):
            stage_parts.append("舍弃鞋子")
        m_fix = re.search(r"前\s*([二三四两234])\s*件(?:成装)?(?:绝对)?(?:公式|固定)?不变", merged)
        if m_fix:
            cn_num = {"二": "2", "两": "2", "三": "3", "四": "4"}.get(m_fix.group(1), m_fix.group(1))
            stage_parts.append(f"前{cn_num}件成装固定")

        kw_pairs: list[tuple[str, str, str]] = []
        for name, iid in self._name_to_item_id.items():
            if len(name) >= 2 and iid not in _STARTER_GUARDIAN_ITEMS:
                kw_pairs.append((name, name, iid))
        for slang, std_name in ITEM_SLANG_TO_NAME.items():
            iid = self._name_to_item_id.get(std_name)
            if iid and len(slang) >= 2 and iid not in _STARTER_GUARDIAN_ITEMS:
                kw_pairs.append((slang, std_name, iid))
        kw_pairs.sort(key=lambda x: -len(x[0]))

        def _find_items_in_seg(seg: str) -> list[tuple[str, str]]:
            low = seg.lower()
            masked = list(low)
            hits: list[tuple[int, str, str]] = []
            for kw, std_name, iid in kw_pairs:
                if std_name in negated_names:
                    continue
                pos = "".join(masked).find(kw.lower())
                if pos >= 0:
                    hits.append((pos, iid, std_name))
                    for j in range(pos, pos + len(kw)):
                        masked[j] = " "
            hits.sort(key=lambda x: x[0])
            return [(ii, sn) for _, ii, sn in hits]

        sit_map: dict[str, tuple[str, str]] = {}
        cond_rules: tuple[tuple[re.Pattern[str], str], ...] = (
            (re.compile(r"缺吸血[^，,。；;\n]{0,10}"), "缺吸血"),
            (re.compile(r"(?:缺伤害|肉多|坦克多|打不动肉)[^，,。；;\n]{0,12}"), "打肉/缺伤害"),
            (re.compile(r"(?:怕控制|控制多)[^，,。；;\n]{0,10}"), "怕控制"),
            (re.compile(r"(?:AP|ap|法术|法师)多[^，,。；;\n]{0,12}"), "对面AP多"),
            (re.compile(r"暴击多[^，,。；;\n]{0,12}"), "对面暴击多"),
            (re.compile(r"(?:拿到会心|吸血很多|回复多)[^，,。；;\n]{0,14}"), "拿会心/高回复"),
            (re.compile(r"(?:对面回血|治疗多|重伤)[^，,。；;\n]{0,12}"), "对面回血多"),
            (re.compile(r"如果要买[^，,。；;\n]{0,16}(?:大穿|穿透)以?后[^，,。；;\n]{0,6}"), "大穿之后补"),
        )
        for pat_c, label_c in cond_rules:
            for m_c in pat_c.finditer(merged):
                for iid, sn in _find_items_in_seg(m_c.group(0)):
                    if label_c == "大穿之后补" and sn == "多米尼克领主的致意":
                        continue
                    sit_map.setdefault(iid, (sn, label_c))

        # 泛指任选句（如“后续在破败、大穿、兰顿、自然之力、无尽、水银里任选” / “第四件开始...”）
        for m_pool in re.finditer(
            r"(?:后续在|后面在|第四件开始|第4件开始|第五件开始|其余装备在|后面看阵容选?|后续看情况补?)([^。；;\n]{4,80})",
            merged,
        ):
            for iid, sn in _find_items_in_seg(m_pool.group(1)):
                sit_map.setdefault(iid, (sn, "按对面阵容选"))

        sit_opts = [{"itemId": iid, "name": sn, "condition": cond} for iid, (sn, cond) in sit_map.items()][:6]
        return " · ".join(stage_parts), sit_opts, set(sit_map.keys())

    def analyze_text(
        self,
        title: str,
        transcript: str,
        description: str = "",
        author_notes: str = "",
        spoken_transcript: str = "",
        transcribed_duration_sec: float = 0.0,
        champion_id_hint: str = "",
        source_url: str = "",
        platform: str = "视频实证",
        video_id: str = "",
        author: str = "",
        creator_fans: int = 0,
        views: int = 0,
        duration_sec: int = 0,
        transcript_source: str = "asr",
        visual_item_ids: list[str] | None = None,
        hud_item_ids: list[str] | None = None,
        burned_in_ocr: str = "",
        published_date: str = "",
        llm_config: dict[str, str] | None = None,
    ) -> VideoExtractionResult:
        """四源全片联合解析（0:00~片尾完整博主口播 + 简介/置顶省流 + 原生高清RapidOCR + 贴图/时间轴HUD + 本机Gemini二分核验）。"""
        norm_title = normalize_spoken_gaming_text(title)
        norm_desc = normalize_spoken_gaming_text(description)
        norm_notes = normalize_spoken_gaming_text(author_notes)
        norm_spoken = normalize_spoken_gaming_text(spoken_transcript or transcript)
        norm_ocr = normalize_spoken_gaming_text(burned_in_ocr)
        _promo_line_re = re.compile(
            r"(BV[0-9A-Za-z]{10}|https?://|传送门|往期|系列：|天阶功法|心里话|幼稚园群|粉丝群|硬币|bgm\s*[:：]|持续更新中)",
            re.I,
        )
        clean_written_lines: list[str] = []
        for blk in (norm_desc, norm_notes):
            for ln in str(blk or "").splitlines():
                ln_s = ln.strip()
                if not ln_s or _AD_SPAM_COMMENT_RE.search(ln_s) or _promo_line_re.search(ln_s):
                    continue
                clean_written_lines.append(ln_s)
        author_written = "\n".join(clean_written_lines)

        # 1) 识别英雄（优先标题实测，其次外部 hint，最后简介/正文；若标题明确为另一英雄则以标题为准防止串英雄）
        title_cid = self._detect_champion(norm_title, "")
        hint_cid = str(champion_id_hint or "").strip()
        if title_cid and title_cid in self.store.champions:
            cid = title_cid
        elif hint_cid and hint_cid in self.store.champions:
            cid = hint_cid
        else:
            cid = self._detect_champion(norm_title, f"{author_written}。{norm_ocr or norm_spoken}")
        cname = str((self.store.champions.get(cid) or {}).get("name") or "")

        parts_all = [x for x in (author_written, norm_ocr, norm_spoken) if x and x.strip()]
        combined_text = "\n".join(parts_all)

        # 硬拦截明确自认娱乐低胜率科研（排除安逸天晴固定片尾谦辞口癖“不说九成吧，两成/三成胜率也是有的”，纯娱乐无出装片由下方零口播装备门禁与 Gemini 联合拦截）
        _full_chk = f"{norm_title}。{combined_text}"
        if re.search(r"(?:纯娱乐别学|纯整活别学)", _full_chk) or (
            re.search(r"(?:两成胜率|三成胜率)", _full_chk)
            and not re.search(r"不说[九9]成", _full_chk)
            and not re.search(r"装备构[筑驻助]|装备的构[筑驻助]|核心出装|第一件", _full_chk)
        ):
            return VideoExtractionResult(
                ok=False,
                source_url=source_url,
                platform=platform,
                video_id=video_id,
                title=title,
                author=author,
                duration_sec=duration_sec,
                transcript_source=transcript_source,
                transcript_text=combined_text,
                champion_id=cid,
                champion_name=cname,
                error="已过滤自认低胜率娱乐测试/非出装教学视频",
            )

        # v5 规则3：硬拦截机制原理、伤害测试、知识科普类视频（仅收完整出装教学）
        is_mech_trivia, mech_reason = _is_mechanism_or_trivia_video(norm_title, norm_spoken, norm_ocr)
        if is_mech_trivia:
            self._log_build_rejection(video_id, norm_title, "mechanism_or_trivia", mech_reason)
            return VideoExtractionResult(
                ok=False,
                source_url=source_url,
                platform=platform,
                video_id=video_id,
                title=title,
                author=author,
                creator_fans=creator_fans,
                views=views,
                duration_sec=duration_sec,
                transcript_source=transcript_source,
                transcript_text=combined_text,
                spoken_transcript=norm_spoken[:16000],
                transcribed_duration_sec=transcribed_duration_sec,
                burned_in_ocr=(norm_ocr or "")[:6000],
                champion_id=cid,
                champion_name=cname,
                published_date=str(published_date or "").strip(),
                error=f"已过滤机制原理/伤害测试/知识科普类视频：{mech_reason}",
                error_code="mechanism_or_trivia",
            )

        # 2) 提取海克斯（简介/置顶省流 + 全片口播 + 硬字幕联合提取）
        augs, aug_quotes = self._extract_augments_with_quotes(norm_title, combined_text)

        # 3) 提取正向装备 + 拆分「固定必出成装」与「出门节奏 / 看阵容可选装」
        verbal_item_ids, verbal_item_names, item_quotes, negated_names = self._extract_items_and_negations(norm_title, combined_text)
        core_stage_note, sit_options, sit_id_set = self._extract_situational_and_stage_notes(
            author_written, f"{norm_ocr}\n{norm_spoken}", negated_names
        )
        # 剔除出门守护者散件（已写入 core_stage_note）以及明确属于看阵容任选的可选装（确保必出核心栏纯净）
        non_starter_ids = [i for i in verbal_item_ids if i not in _STARTER_GUARDIAN_ITEMS]
        core_only_ids = [i for i in non_starter_ids if i not in sit_id_set]
        if len(core_only_ids) >= 2:
            item_ids = core_only_ids[:6]
        else:
            item_ids = non_starter_ids[:6]
            sit_options = [o for o in sit_options if o["itemId"] not in set(item_ids)]
        item_names = [str((self.store.items.get(i) or {}).get("name") or i) for i in item_ids]

        # 视觉取证放行：口播无装备依据且贴图 >=3 件合法成装时继续拆解；纠偏/反面教材类标题排除
        _is_corrective_video = bool(re.search(r"(在干嘛|误区|别出|不要出|纠偏|避坑)", title or ""))
        if not verbal_item_ids and (len(set(visual_item_ids or [])) < 3 or _is_corrective_video):
            return VideoExtractionResult(
                ok=False,
                source_url=source_url,
                platform=platform,
                video_id=video_id,
                title=title,
                author=author,
                duration_sec=duration_sec,
                transcript_source=transcript_source,
                transcript_text=combined_text,
                spoken_transcript=norm_spoken[:16000],
                transcribed_duration_sec=transcribed_duration_sec,
                burned_in_ocr=(norm_ocr or "")[:6000],
                champion_id=cid,
                champion_name=cname,
                error="已过滤无口播/简介/字幕出装依据的视频（禁止仅靠装备栏HUD强凑方案）",
            )

        pasted_names: list[str] = []
        hud_names: list[str] = []
        for src_ids, tag_lbl, collector in (
            (visual_item_ids or [], "画面装备贴图识别", pasted_names),
            (hud_item_ids or [], "对局底部HUD实穿识别", hud_names),
        ):
            added_vis: list[str] = []
            for viid in src_ids:
                v_str = str(viid).strip()
                v_info = self.store.items.get(v_str)
                if not v_info or v_str in _STARTER_GUARDIAN_ITEMS:
                    continue
                v_name = str(v_info.get("name") or "").strip()
                if not v_name or not is_item_available_in_aram_mayhem(v_info):
                    continue
                collector.append(v_name)
                if tag_lbl == "对局底部HUD实穿识别" and not verbal_item_ids:
                    # 口播完全未讲出装时绝不拿 HUD 塞入主推荐
                    continue
                if v_name in negated_names or v_name in item_names or v_str in sit_id_set:
                    continue
                if len(item_ids) < 6 and not sit_options:
                    item_ids.append(v_str)
                    item_names.append(v_name)
                    added_vis.append(v_name)
            if added_vis:
                item_quotes.append(f"{tag_lbl}：{' + '.join(added_vis)}")

        # 4) 提取技能加点（支持口播对阵加点分支，如“长手多主E副W，近战多主E副Q”）
        skill_order, skill_tip, skill_quotes = self._extract_skill_order_with_quotes(f"{norm_title}。{combined_text}")

        # 5) 本机 Gemini MCP (Neon/Pro) 四源全片无截断联合分析（严格二分 core_items vs situational_options + 分层符文 + 按时间段多流派拆卡）
        llm_style_title = ""
        llm_evidence = ""
        optional_augs: list[str] = []
        required_aug_groups: list[list[str]] = []
        augment_cond_text = ""
        time_range = ""
        extra_builds: list[dict[str, Any]] = []
        core_slot_choices: list[dict[str, Any]] = []
        conditional_build_orders: list[dict[str, Any]] = []
        route_condition: str = ""
        order_incomplete = False
        is_universal_route = False
        planned_routes: list[dict[str, Any]] = []
        isolated_short_builds: list[dict[str, Any]] = []
        route_discrepancy_log: list[str] = []
        risk_flags: list[str] = []
        if author and _SOFT_RISK_AUTHOR_RE.search(author):
            risk_flags.append("soft_author_risk")
        if norm_title and _SOFT_RISK_TITLE_RE.search(norm_title):
            risk_flags.append("soft_title_risk")

        def _clean_aug_list(raw_list: Any, exclude: set[str] | None = None) -> list[str]:
            out_a: list[str] = []
            ex = exclude or set()
            for a in (raw_list or []):
                raw_a = str(a).strip()
                a_s = self._aug_aliases.get(raw_a, AUGMENT_SLANG_TO_NAME.get(raw_a, raw_a))
                if a_s in self._valid_aug_names and a_s not in self._RANDOMIZER_AUGS and a_s not in out_a and a_s not in ex:
                    out_a.append(a_s)
            return out_a

        def _clean_item_ids_strict(raw_names: Any, style_title_s: str = "") -> tuple[list[str], list[str], str]:
            """严格解析单条套路的核心装备；遇多装备拼音歧义或非嚎哭深渊模式装直接返回拒收原因。"""
            iids: list[str] = []
            inames: list[str] = []
            for iname in (raw_names or []):
                raw_n = str(iname).strip()
                if not raw_n:
                    continue
                iid, std_n, st_res = self.resolve_item_strict(raw_n, video_id=video_id, context=style_title_s or norm_title)
                if st_res == "ambiguous":
                    return [], [], f"pinyin_ambiguous:{std_n}"
                if st_res == "unrecognized" or not iid:
                    return [], [], f"unrecognized_item:{raw_n}"
                if iid in _STARTER_GUARDIAN_ITEMS:
                    continue
                if not is_item_available_in_aram_mayhem(self.store.items.get(iid)):
                    return [], [], f"mode_unavailable_item:{std_n}({iid})"
                if iid not in iids:
                    iids.append(iid)
                    inames.append(std_n)
            return iids, inames, ""

        def _clean_item_ids_from_names(raw_names: Any) -> tuple[list[str], list[str]]:
            iids, inames, _err = _clean_item_ids_strict(raw_names)
            return iids, inames

        if llm_config and llm_config.get("api_key") and llm_config.get("api_url") and (combined_text or pasted_names):
            refined = self._refine_with_optional_llm(
                llm_config,
                cname=cname,
                title=norm_title,
                description=author_written[:2400],
                transcript=norm_spoken[:12000],
                burned_in_ocr=norm_ocr[:6000],
                pasted_items=pasted_names,
                hud_items=hud_names,
            )
            if not refined:
                return VideoExtractionResult(
                    ok=False,
                    source_url=source_url,
                    platform=platform,
                    video_id=video_id,
                    title=title,
                    author=author,
                    creator_fans=creator_fans,
                    views=views,
                    duration_sec=duration_sec,
                    transcript_source=transcript_source,
                    transcript_text=combined_text,
                    champion_id=cid,
                    champion_name=cname,
                    description=description,
                    author_notes=author_notes,
                    spoken_transcript=norm_spoken,
                    transcribed_duration_sec=transcribed_duration_sec,
                    burned_in_ocr=(norm_ocr or "")[:6000],
                    pasted_item_names=list(pasted_names[:6]),
                    hud_item_names=list(hud_names[:6]),
                    risk_flags=risk_flags,
                    error="LLM 不可用或返回为空，已拒收并标记为可重试（禁止静默降级到正则）",
                    error_code="llm_unavailable",
                    retryable=True,
                )
            if refined:
                _has_usable_builds = isinstance(refined.get("builds"), list) and any(
                    isinstance(b, dict) and len(b.get("core_items") or []) >= 3 for b in refined["builds"]
                )
                if refined.get("is_valid_single_hero_build") is False and not _has_usable_builds:
                    rej = str(refined.get("reject_reason") or "非单英雄海斗出装教学").strip()
                    return VideoExtractionResult(
                        ok=False,
                        source_url=source_url,
                        platform=platform,
                        video_id=video_id,
                        title=title,
                        author=author,
                        creator_fans=creator_fans,
                        views=views,
                        duration_sec=duration_sec,
                        transcript_source=transcript_source,
                        transcript_text=combined_text,
                        champion_id=cid,
                        champion_name=cname,
                        description=description,
                        author_notes=author_notes,
                        spoken_transcript=norm_spoken,
                        transcribed_duration_sec=transcribed_duration_sec,
                        burned_in_ocr=(norm_ocr or "")[:6000],
                        pasted_item_names=list(pasted_names[:6]),
                        hud_item_names=list(hud_names[:6]),
                        risk_flags=risk_flags,
                        error=f"已过滤非单英雄出装视频：{rej}",
                    )
                llm_champ = str(refined.get("champion_name") or "").strip()
                if llm_champ:
                    resolved_cid = self._detect_champion(llm_champ, "")
                    if resolved_cid and resolved_cid in self.store.champions:
                        cid = resolved_cid
                        cname = str((self.store.champions.get(cid) or {}).get("name") or "")

                raw_builds = refined.get("builds") if isinstance(refined.get("builds"), list) and refined.get("builds") else [refined]
                for pr_idx, pr_raw in enumerate(refined.get("planned_routes") or [], start=1):
                    if not isinstance(pr_raw, dict):
                        continue
                    planned_routes.append({
                        "route_id": int(pr_raw.get("route_id") or pr_idx),
                        "title": str(pr_raw.get("title") or "").strip()[:40],
                        "condition": str(pr_raw.get("condition") or "").strip()[:80],
                        "time_range": str(pr_raw.get("time_range") or "").strip()[:40],
                    })

                # 预计算整条视频原文无调拼音（仅本视频自身文本，严禁跨视频污染！）用于单条套路逐件证据自检
                raw_ev_text = f"{norm_title}\n{author_written}\n{norm_ocr}\n{norm_spoken}"
                raw_ev_pinyin = _to_pinyin_key(raw_ev_text)

                def _parse_slot_choices(raw_choices: Any, cur_iids: list[str], cur_inames: list[str]) -> list[dict[str, Any]]:
                    out_c: list[dict[str, Any]] = []
                    cur_set = set(cur_iids)
                    for ch in (raw_choices or []):
                        if not isinstance(ch, dict):
                            continue
                        try:
                            sidx = int(ch.get("slot_index", ch.get("slotIndex", -1)))
                        except Exception:
                            sidx = -1
                        p_raw = str(ch.get("primary") or ch.get("primaryName") or "").strip()
                        a_raw = str(ch.get("alt") or ch.get("altName") or "").strip()
                        note_s = str(ch.get("note") or "同一格二选一").strip()[:100]
                        # 先后顺序互换（两件都要出，只是先出谁）不是同格二选一，直接拦截
                        if _ORDER_SWAP_NOTE_RE.search(note_s):
                            continue
                        p_iid, _p_std, p_st = self.resolve_item_strict(p_raw, video_id=video_id)
                        a_iid, a_std, a_st = self.resolve_item_strict(a_raw, video_id=video_id)
                        if a_st in ("ambiguous", "unrecognized") or not a_iid:
                            continue
                        # alt 已存在于其他固定核心格中时，属于顺序互换而非同格替代，严禁写入二选一
                        if a_iid in cur_set:
                            continue
                        if sidx < 0 and p_iid and p_iid in cur_iids:
                            sidx = cur_iids.index(p_iid)
                        if 0 <= sidx < len(cur_iids) and a_iid != cur_iids[sidx]:
                            if not self._item_has_text_or_visual_evidence(a_std, raw_ev_text, raw_ev_pinyin, pasted_names):
                                continue
                            # 通用防错配校验：若原文明确说明“把另一固定格装备X换成alt”或“选X还是alt”，而primary并非X，则判定配错对象
                            p_name = cur_inames[sidx]
                            alt_terms = self._item_search_terms(a_std)
                            other_matched_swap = False
                            primary_matched_swap = False
                            for o_idx, o_nm in enumerate(cur_inames):
                                o_terms = self._item_search_terms(o_nm)
                                has_pair = False
                                for ot in o_terms:
                                    for at in alt_terms:
                                        if re.search(
                                            rf"(?:把{re.escape(ot)}换(?:成|为)|选{re.escape(at)}还是{re.escape(ot)}|选{re.escape(ot)}还是{re.escape(at)}|{re.escape(ot)}(?:和|或){re.escape(at)}二选一|{re.escape(at)}(?:和|或){re.escape(ot)}二选一)",
                                            raw_ev_text,
                                        ):
                                            has_pair = True
                                            break
                                    if has_pair:
                                        break
                                if has_pair:
                                    if o_idx == sidx:
                                        primary_matched_swap = True
                                    else:
                                        other_matched_swap = True
                            if other_matched_swap and not primary_matched_swap:
                                continue
                            # 通用溯源：从口播原句中定位包含 (primary, alt) 替换关系的带时间戳原句，并避免笼统 note 丢失具体换装条件
                            p_terms = self._item_search_terms(p_name)
                            swap_quote = ""
                            swap_cond_hit = ""
                            for _ln in (norm_spoken or "").splitlines():
                                _ln_s = _ln.strip()
                                if not _ln_s:
                                    continue
                                has_p = any(t in _ln_s for t in p_terms)
                                has_a = any(t in _ln_s for t in alt_terms)
                                if has_p and has_a:
                                    swap_quote = _ln_s[:160]
                                    m_cond = re.search(
                                        r"((?:没拿到|拿不到|没有|刷不到|如果没|如果拿|拿到|对阵|对面)[^，。；：:]{2,36}(?:换成|替换|改为)[^，。；：:]{1,20})",
                                        _ln_s,
                                    )
                                    if m_cond:
                                        swap_cond_hit = m_cond.group(1).strip()
                                    break
                            if not swap_quote:
                                for _ln in (norm_spoken or "").splitlines():
                                    _ln_s = _ln.strip()
                                    if _ln_s and any(t in _ln_s for t in p_terms) and re.search(r"(?:换成|替换|改为)", _ln_s):
                                        swap_quote = _ln_s[:160]
                                        break
                            if swap_cond_hit and not re.search(r"(?:没拿到|拿不到|拿到|对面|对阵|换成|替换)", note_s):
                                note_s = swap_cond_hit[:48]
                            slot_entry: dict[str, Any] = {
                                "slotIndex": sidx,
                                "primaryItemId": cur_iids[sidx],
                                "primaryName": p_name,
                                "altItemId": a_iid,
                                "altName": a_std,
                                "note": note_s,
                            }
                            if swap_quote:
                                slot_entry["quote"] = swap_quote
                            out_c.append(slot_entry)
                    return out_c

                def _verify_single_build(b_obj: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
                    """按单条套路独立执行证据自检门禁：核心装/必需符文/换装条件/出装顺序必须有本视频原文依据，不连累同视频其他通过套路。"""
                    b_title = str(b_obj.get("style_title") or refined.get("style_title") or "").strip()
                    raw_c_items = b_obj.get("core_items") or []
                    b_iids, b_inames, strict_err = _clean_item_ids_strict(raw_c_items, style_title_s=b_title)
                    if strict_err:
                        self._log_build_rejection(video_id, b_title, "item_resolve_failed", strict_err)
                        return None, strict_err
                    # 视觉取证反哺：排除反面教材装与纠偏视频，仅补口播/LLM 漏列的贴图官方成装
                    if not re.search(r"(在干嘛|误区|别出|不要出|纠偏|避坑)", title or ""):
                        for _vn in (pasted_names or []):
                            if len(b_iids) >= 6:
                                break
                            _viid, _vstd, _ = self.resolve_item_strict(_vn, video_id=video_id, context=b_title)
                            if _viid and _viid not in b_iids and _viid not in sit_id_set and _vstd not in negated_names:
                                b_iids.append(_viid)
                                b_inames.append(_vstd)
                                risk_flags.append("visual_core_backfill:" + _vstd)
                    if not b_iids:
                        self._log_build_rejection(video_id, b_title, "empty_core_items", "核心装备为空")
                        return None, "empty_core_items"
                    # 禁止静默截断 >6 件核心装备：游戏装备栏物理上限 6 格，第 7+ 件显式顺延为备选并注明取舍依据
                    overflow_items: list[tuple[str, str]] = []
                    total_spoken_core_n = len(b_iids)
                    if total_spoken_core_n > 6:
                        overflow_items = list(zip(b_iids[6:], b_inames[6:]))
                        b_iids = b_iids[:6]
                        b_inames = b_inames[:6]
                    # 逐件核心装原文依据校验：严防把“圆弧”错认“毁坏仪式”或把“吸血鞋”错认“饮血剑”
                    ungrounded_items = [
                        nm for nm in b_inames
                        if not self._item_has_text_or_visual_evidence(nm, raw_ev_text, raw_ev_pinyin, pasted_names)
                    ]
                    if ungrounded_items:
                        detail = f"核心装缺乏本视频原文/拼音/贴图依据: {','.join(ungrounded_items)}"
                        self._log_build_rejection(video_id, b_title, "ungrounded_core_item", detail)
                        return None, detail
                    # 必需符文与 OR/AND 分组校验（禁止静默丢弃非法必需符文，支持“任一即可”的 OR 符文组）
                    raw_groups_input = b_obj.get("required_augment_groups")
                    raw_req_input = b_obj.get("required_augments") or b_obj.get("core_augments") or []
                    b_req_groups: list[list[str]] = []
                    invalid_req_augs: list[str] = []
                    if isinstance(raw_groups_input, list) and raw_groups_input:
                        for grp_raw in raw_groups_input:
                            grp_items = grp_raw if isinstance(grp_raw, list) else [grp_raw]
                            clean_g: list[str] = []
                            for a_raw in grp_items:
                                raw_a = str(a_raw).strip()
                                if not raw_a:
                                    continue
                                a_mapped = self._aug_aliases.get(raw_a, AUGMENT_SLANG_TO_NAME.get(raw_a, raw_a))
                                if a_mapped not in self._valid_aug_names and a_mapped not in self._RANDOMIZER_AUGS:
                                    invalid_req_augs.append(raw_a)
                                    continue
                                if a_mapped in self._valid_aug_names and a_mapped not in self._RANDOMIZER_AUGS and a_mapped not in clean_g:
                                    clean_g.append(a_mapped)
                            if clean_g:
                                b_req_groups.append(clean_g)
                    else:
                        for a_raw in raw_req_input:
                            raw_a = str(a_raw).strip()
                            if not raw_a:
                                continue
                            a_mapped = self._aug_aliases.get(raw_a, AUGMENT_SLANG_TO_NAME.get(raw_a, raw_a))
                            if a_mapped not in self._valid_aug_names and a_mapped not in self._RANDOMIZER_AUGS:
                                invalid_req_augs.append(raw_a)
                    if invalid_req_augs:
                        detail = f"必需符文未在 augments.json 中找到: {','.join(invalid_req_augs)}"
                        self._log_build_rejection(video_id, b_title, "invalid_required_augment", detail)
                        return None, detail
                    if b_req_groups:
                        b_req_raw = []
                        for g in b_req_groups:
                            for a in g:
                                if a not in b_req_raw:
                                    b_req_raw.append(a)
                    else:
                        b_req_raw = _clean_aug_list(raw_req_input)
                        if len(b_req_raw) >= 2:
                            # 通用兜底：若模型未给 required_augment_groups，检查原文是否以“或/或者/任一/还是”连接所有必需符文
                            or_linked = True
                            for idx_a in range(len(b_req_raw) - 1):
                                a1, a2 = b_req_raw[idx_a], b_req_raw[idx_a + 1]
                                p12 = rf"(?:{re.escape(a1)}[^。！？\n]{{0,6}}(?:或者|或|还是|/|任一)[^。！？\n]{{0,6}}{re.escape(a2)}|{re.escape(a2)}[^。！？\n]{{0,6}}(?:或者|或|还是|/|任一)[^。！？\n]{{0,6}}{re.escape(a1)})"
                                if not re.search(p12, raw_ev_text):
                                    or_linked = False
                                    break
                            b_req_groups = [list(b_req_raw)] if or_linked else [[a] for a in b_req_raw]
                        else:
                            b_req_groups = [[a] for a in b_req_raw]
                    ungrounded_req_augs = [
                        a for a in b_req_raw
                        if not self._aug_has_text_evidence(a, raw_ev_text, raw_ev_pinyin)
                    ]
                    if ungrounded_req_augs:
                        detail = f"必需符文缺乏本视频原文依据: {','.join(ungrounded_req_augs)}"
                        self._log_build_rejection(video_id, b_title, "ungrounded_required_augment", detail)
                        return None, detail
                    b_req = b_req_raw
                    b_aug_cond_text = _format_augment_groups_text(b_req_groups, b_req)
                    b_opt = [
                        a for a in _clean_aug_list(b_obj.get("optional_augments"), exclude=set(b_req))
                        if self._aug_has_text_evidence(a, raw_ev_text, raw_ev_pinyin)
                    ]
                    b_stage = str(b_obj.get("core_stage_note") or "").strip()[:140]
                    b_ev = [str(q).strip()[:160] for q in (b_obj.get("evidence_quotes") or []) if str(q).strip()][:5]
                    if not b_ev and b_obj.get("evidence_summary"):
                        b_ev = [str(b_obj.get("evidence_summary")).strip()[:160]]
                    b_universal = False
                    b_route_cond = str(b_obj.get("route_condition") or "").strip()[:80]
                    if not b_route_cond:
                        b_route_cond = _extract_conditional_route_prerequisite(
                            b_title, b_stage, b_ev, raw_ev_text
                        )
                    # v5 规则3：固定装备少于 MIN_FIXED_CORE_ITEMS (3) 件的方案不入候选池，单独隔离并记录原因
                    if len(b_iids) < MIN_FIXED_CORE_ITEMS:
                        short_reason = f"固定装备少于{MIN_FIXED_CORE_ITEMS}件（仅{len(b_iids)}件：{' → '.join(b_inames)}），单独隔离"
                        isolated_short_builds.append({
                            "style_name": b_title,
                            "time_range": str(b_obj.get("time_range") or "").strip()[:40],
                            "core_augments": b_req,
                            "required_augment_groups": b_req_groups,
                            "augment_condition_text": b_aug_cond_text,
                            "route_condition": b_route_cond,
                            "core_item_ids": b_iids,
                            "core_item_names": b_inames,
                            "evidence_quotes": b_ev,
                            "reason": short_reason,
                        })
                        self._log_build_rejection(video_id, b_title, "short_core_items", short_reason)
                        return None, f"short_core_items:{short_reason}"
                    if not b_req:
                        # 规则5：有前提条件（如“没有CD类海克斯时”）的路线严禁标通用，归入 route_condition
                        if b_route_cond:
                            b_universal = False
                        else:
                            # 仅当本视频原文明确给出不挑海克斯的无前提保底路线时，才允许标“通用”
                            raw_has_univ = self._has_universal_route_evidence(raw_ev_text)
                            build_declares_univ = bool(b_obj.get("is_universal_route")) or self._has_universal_route_evidence(
                                f"{b_title} {b_stage} {' '.join(b_ev)}"
                            )
                            if raw_has_univ and build_declares_univ:
                                b_universal = True
                            else:
                                self._log_build_rejection(video_id, b_title, "missing_required_augment", "缺少必需海克斯符文（且原文未明确声明通用/前提条件路线）")
                                return None, "missing_required_augment"
                    elif b_route_cond and b_obj.get("is_universal_route"):
                        b_universal = False
                    b_choices = _parse_slot_choices(b_obj.get("core_slot_choices"), b_iids, b_inames)
                    b_cond_orders: list[dict[str, Any]] = []
                    for co_raw in (b_obj.get("conditional_build_orders") or []):
                        if not isinstance(co_raw, dict):
                            continue
                        co_cond = str(co_raw.get("condition") or "").strip()[:100]
                        co_items_in = co_raw.get("items") or []
                        if not co_cond or not isinstance(co_items_in, list):
                            continue
                        co_iids: list[str] = []
                        co_inames: list[str] = []
                        for ci in co_items_in[:6]:
                            ci_s = str(ci).strip()
                            if not ci_s:
                                continue
                            ci_id, ci_std, _ = self.resolve_item_strict(ci_s, video_id=video_id, context=b_title)
                            if ci_id and ci_id not in co_iids:
                                co_iids.append(ci_id)
                                co_inames.append(ci_std)
                        if len(co_inames) >= 2:
                            co_entry: dict[str, Any] = {
                                "condition": co_cond,
                                "itemIds": co_iids,
                                "items": co_inames,
                            }
                            co_q = str(co_raw.get("quote") or "").strip()[:160]
                            if co_q:
                                co_entry["quote"] = co_q
                            b_cond_orders.append(co_entry)
                    slot_alt_set = {str(c.get("altItemId") or "") for c in b_choices}
                    # Q1-2 角色校验：换装条件里的装备不得填进固定核心格（检查 LLM 自相矛盾 + 原文纯换装句式）
                    # 通用豁免：若 situational_options 中某条目只是固定格装备的“先后顺序偏好/晚点出说明”（非替换装），
                    # 从 situational_options 剥离即可，不得误杀整张卡（例如“想先容错先出A，想先伤害先出B”）。
                    raw_sits_input = b_obj.get("situational_options") or (refined.get("situational_options") if b_obj is raw_builds[0] else [])
                    filtered_sits_input: list[Any] = []
                    sit_conflict_names: list[str] = []
                    _sit_order_only_re = re.compile(
                        r"(?:先出|先做|先后|顺序|调换|互换|看喜好|晚点出|早点出|谁先出都|想先.{1,6}先)"
                    )
                    _sit_real_swap_re = re.compile(
                        r"(?:换成|替换|改为|代替|取代|替代|换掉|最后一件)"
                    )
                    for s_raw in (raw_sits_input or []):
                        if not isinstance(s_raw, dict):
                            continue
                        s_nm = str(s_raw.get("item") or s_raw.get("name") or "").strip()
                        if not s_nm:
                            continue
                        s_iid, s_std, s_st = self.resolve_item_strict(s_nm, video_id=video_id, context=b_title)
                        if s_iid and s_iid in set(b_iids) and s_iid not in slot_alt_set:
                            s_cond = str(s_raw.get("condition") or "").strip()
                            s_rep = str(s_raw.get("replace_item") or s_raw.get("replacesItemName") or "").strip()
                            rep_in_core = bool(s_rep and s_rep in set(b_inames))
                            is_order_only = (
                                (not s_rep or rep_in_core)
                                and bool(_ORDER_SWAP_NOTE_RE.search(s_cond) or _sit_order_only_re.search(s_cond))
                                and not bool(_sit_real_swap_re.search(s_cond))
                            )
                            if is_order_only:
                                continue
                            if s_std not in sit_conflict_names:
                                sit_conflict_names.append(s_std)
                        filtered_sits_input.append(s_raw)
                    _conflict_names = set(sit_conflict_names) | {
                        nm for nm in b_inames
                        if self._item_only_in_swap_clauses(nm, raw_ev_text, pasted_names)
                    }
                    if _conflict_names:
                        _kept = [(i, n) for i, n in zip(b_iids, b_inames) if n not in _conflict_names]
                        if len(_kept) >= MIN_FIXED_CORE_ITEMS:
                            b_iids = [x[0] for x in _kept]
                            b_inames = [x[1] for x in _kept]
                            risk_flags.append("swap_conflict_removed:" + ",".join(sorted(_conflict_names)))
                        else:
                            detail = f"剔除换装冲突件后核心装不足{MIN_FIXED_CORE_ITEMS}件: {','.join(sorted(_conflict_names))}"
                            self._log_build_rejection(video_id, b_title, "swap_item_in_core", detail)
                            return None, detail
                    raw_sits = self._parse_situational_options_from_llm(
                        filtered_sits_input,
                        set(b_iids) | slot_alt_set,
                    )
                    # 换装条件逐条核验本视频原文依据（剔除无依据换装，且严禁跨视频串入）
                    b_sits = [
                        s for s in raw_sits
                        if self._item_has_text_or_visual_evidence(str(s.get("name") or ""), raw_ev_text, raw_ev_pinyin, pasted_names)
                    ]
                    # 通用同格二选一同步：若 situational_options 已明确标注 replaceItem 为某固定格装备，
                    # 则同步镜像到 core_slot_choices 对应格（例如第 1 格），确保卡片该格清晰显示二选一。
                    existing_choice_pairs = {(int(c.get("slotIndex", -1)), str(c.get("altItemId") or "")) for c in b_choices}
                    for s_opt in b_sits:
                        rep_nm = str(s_opt.get("replaceItem") or "").strip()
                        alt_iid = str(s_opt.get("itemId") or "").strip()
                        alt_nm = str(s_opt.get("name") or "").strip()
                        if not rep_nm or not alt_iid or not alt_nm:
                            continue
                        if rep_nm in b_inames:
                            r_idx = b_inames.index(rep_nm)
                            if alt_iid != b_iids[r_idx] and (r_idx, alt_iid) not in existing_choice_pairs:
                                mirrored: dict[str, Any] = {
                                    "slotIndex": r_idx,
                                    "primaryItemId": b_iids[r_idx],
                                    "primaryName": rep_nm,
                                    "altItemId": alt_iid,
                                    "altName": alt_nm,
                                    "note": str(s_opt.get("condition") or "").strip()[:80],
                                }
                                if s_opt.get("quote"):
                                    mirrored["quote"] = str(s_opt["quote"])[:160]
                                b_choices.append(mirrored)
                                existing_choice_pairs.add((r_idx, alt_iid))
                    # 显式承接超出 6 格的溢出装备，记录取舍依据，绝不静默丢弃
                    if overflow_items:
                        existing_sit_ids = {str(s.get("itemId") or "") for s in b_sits}
                        ov_names: list[str] = []
                        for ov_idx, (ov_iid, ov_nm) in enumerate(overflow_items, start=7):
                            if not self._item_has_text_or_visual_evidence(ov_nm, raw_ev_text, raw_ev_pinyin, pasted_names):
                                continue
                            ov_names.append(ov_nm)
                            if ov_iid not in existing_sit_ids:
                                ov_quote = ""
                                ov_terms = self._item_search_terms(ov_nm)
                                # 优先从当前流派起始时间戳之后匹配，避免多流派视频串到前一套路的时间点
                                _ts_re = re.compile(r"\[(\d{1,2}):(\d{2})\]")
                                _min_sec = 0
                                _tr_src = str(b_obj.get("time_range") or "") + " " + (b_ev[0] if b_ev else "")
                                _m_tr = _ts_re.search(_tr_src)
                                if _m_tr:
                                    _min_sec = int(_m_tr.group(1)) * 60 + int(_m_tr.group(2))
                                _fallback_quote = ""
                                for _ln in (norm_spoken or "").splitlines():
                                    _ln_s = _ln.strip()
                                    if not _ln_s or not any(t in _ln_s for t in ov_terms):
                                        continue
                                    if not _fallback_quote:
                                        _fallback_quote = _ln_s[:160]
                                    _m_ln = _ts_re.search(_ln_s)
                                    _ln_sec = (int(_m_ln.group(1)) * 60 + int(_m_ln.group(2))) if _m_ln else 0
                                    if _ln_sec >= _min_sec:
                                        ov_quote = _ln_s[:160]
                                        break
                                if not ov_quote:
                                    ov_quote = _fallback_quote or (b_ev[0] if b_ev else "")
                                b_sits.append({
                                    "itemId": ov_iid,
                                    "name": ov_nm,
                                    "condition": f"原口播共列{total_spoken_core_n}件成装（原文未给换装条件），超出6格上限，第{ov_idx}件顺延为备选",
                                    "triggerType": "overflow",
                                    "quote": ov_quote,
                                })
                                existing_sit_ids.add(ov_iid)
                        if ov_names:
                            ov_note = f"原口播共列{total_spoken_core_n}件成装，前6件入固定格，超出件【{'/'.join(ov_names)}】顺延至备选"
                            b_stage = f"{ov_note} · {b_stage}" if b_stage else ov_note
                            b_stage = b_stage[:160]
                    b_ord_inc = bool(b_obj.get("order_incomplete"))
                    has_later_ord = bool(re.search(r"(?:第三件|第3件|第四件|第4件)", raw_ev_text))
                    has_first_ord = bool(
                        re.search(
                            r"(?:第一件|第1件|首件|先出|先做|先买|起手|裸出|裸做|装备推荐|出装顺序|前两件|前三件|前2件|前3件|两件套|三件套|直接出|改为)",
                            raw_ev_text,
                        )
                    )
                    if has_later_ord and not has_first_ord:
                        b_ord_inc = True
                    if b_ord_inc and "顺序不完整" not in b_stage:
                        b_stage = (f"顺序不完整（前两件无口播依据） · {b_stage}" if b_stage else "顺序不完整（前两件无口播依据）")[:140]
                    b_sk = str(b_obj.get("skill_order") or "").strip()
                    if b_sk and not re.search(r"(?:一级|1级|主\s*[QWEqwe]|副\s*[QWEqwe]|不学|不点|点满|满级\s*[QWEqwe]|加点)", f"{norm_title}。{combined_text}。{norm_ocr}"):
                        b_sk = ""
                    # 规则3：单局实况/单局抽卡解说硬拦截（仅收“英雄与符文搭配形成玩法”的教学推荐）
                    is_single_match, sm_reason = _is_single_match_commentary(
                        norm_title, norm_spoken, norm_ocr, b_ord_inc
                    )
                    if is_single_match:
                        self._log_build_rejection(video_id, b_title, "single_match_commentary", sm_reason)
                        return None, f"single_match_commentary:{sm_reason}"
                    return {
                        "role": str(b_obj.get("role") or "").strip(),
                        "champion_name": str(b_obj.get("champion_name") or "").strip(),
                        "style_name": b_title,
                        "time_range": str(b_obj.get("time_range") or "").strip()[:40],
                        "core_augments": b_req,
                        "required_augment_groups": b_req_groups,
                        "augment_condition_text": b_aug_cond_text,
                        "optional_augments": b_opt,
                        "is_universal_route": b_universal,
                        "route_condition": b_route_cond,
                        "core_item_ids": b_iids,
                        "core_item_names": b_inames,
                        "core_slot_choices": b_choices,
                        "conditional_build_orders": b_cond_orders,
                        "order_incomplete": b_ord_inc,
                        "situational_options": b_sits,
                        "core_stage_note": b_stage,
                        "skill_order": b_sk,
                        "skill_tip": str(b_obj.get("skill_tip") or "").strip(),
                        "evidence_quotes": b_ev,
                    }, ""

                verified_builds: list[dict[str, Any]] = []
                rejected_reasons: list[str] = []
                for b_raw in raw_builds[:8]:
                    if not isinstance(b_raw, dict):
                        continue
                    vb, rj = _verify_single_build(b_raw)
                    if vb is not None:
                        verified_builds.append(vb)
                    elif rj:
                        rejected_reasons.append(rj)

                # 通用同视频双路线单格差异联动：若同视频拆出的两条路线 core_item_ids 长度一致且仅在唯一槽位 k 不同，
                # 且口播原句明确给出该对装备的替换/二选一说明，则自动在槽位 k 补齐 core_slot_choices（说明严格取自原句，不编造）。
                if len(verified_builds) >= 2:
                    for i_a in range(len(verified_builds)):
                        for i_b in range(i_a + 1, len(verified_builds)):
                            va, vb_other = verified_builds[i_a], verified_builds[i_b]
                            ids_a, ids_b = va["core_item_ids"], vb_other["core_item_ids"]
                            if len(ids_a) != len(ids_b) or not ids_a:
                                continue
                            diff_idxs = [k for k in range(len(ids_a)) if ids_a[k] != ids_b[k]]
                            if len(diff_idxs) != 1:
                                continue
                            k = diff_idxs[0]
                            nm_a, nm_b = va["core_item_names"][k], vb_other["core_item_names"][k]
                            ta = self._item_search_terms(nm_a)
                            tb = self._item_search_terms(nm_b)
                            link_quote = ""
                            for _ln in (norm_spoken or "").splitlines():
                                _ln_s = _ln.strip()
                                if _ln_s and any(t in _ln_s for t in ta) and any(t in _ln_s for t in tb) and re.search(r"(?:换成|替换|改为|还是|二选一)", _ln_s):
                                    link_quote = _ln_s[:160]
                                    break
                            if not link_quote:
                                continue
                            # 严格基于两条路线已验证的原句/阶段说明拼接定位取舍，绝不编造原文未提内容
                            qa_aug = "、".join(va["core_augments"]) if va["core_augments"] else "无必需海克斯"
                            qb_aug = "、".join(vb_other["core_augments"]) if vb_other["core_augments"] else "无必需海克斯"
                            note_ab = f"{qa_aug}出{nm_a}；{qb_aug}换{nm_b}（见原句）"
                            note_ba = f"{qb_aug}出{nm_b}；{qa_aug}换{nm_a}（见原句）"
                            for src_v, p_id, p_nm, a_id, a_nm, nt in (
                                (va, ids_a[k], nm_a, ids_b[k], nm_b, note_ab),
                                (vb_other, ids_b[k], nm_b, ids_a[k], nm_a, note_ba),
                            ):
                                pairs = {(int(c.get("slotIndex", -1)), str(c.get("altItemId") or "")) for c in src_v["core_slot_choices"]}
                                if (k, a_id) not in pairs:
                                    src_v["core_slot_choices"].append({
                                        "slotIndex": k,
                                        "primaryItemId": p_id,
                                        "primaryName": p_nm,
                                        "altItemId": a_id,
                                        "altName": a_nm,
                                        "note": nt[:100],
                                        "quote": link_quote,
                                    })

                # v5 规则1：核对全片规划路线数 vs 实际通过门禁套路数，不一致时必须记录原因
                if planned_routes and len(planned_routes) != len(verified_builds):
                    non_short_rej = [r for r in rejected_reasons if not r.startswith("short_core_items:")]
                    summary_disc = (
                        f"全片规划路线 {len(planned_routes)} 套，实际通过门禁 {len(verified_builds)} 套"
                        f"（固定装备少于{MIN_FIXED_CORE_ITEMS}件单独隔离 {len(isolated_short_builds)} 套，"
                        f"其他门禁拒收 {len(non_short_rej)} 套）"
                    )
                    route_discrepancy_log.append(summary_disc)
                    for sb in isolated_short_builds:
                        route_discrepancy_log.append(f"[隔离] {sb.get('style_name') or '未命名路线'}: {sb.get('reason')}")
                    for nr in non_short_rej[:5]:
                        route_discrepancy_log.append(f"[拒收] {nr}")
                    if len(raw_builds) < len(planned_routes):
                        route_discrepancy_log.append(
                            f"[提取不足] 模型规划 {len(planned_routes)} 套但仅输出 {len(raw_builds)} 套 builds"
                        )
                    self._log_build_rejection(video_id, norm_title, "route_count_mismatch", "；".join(route_discrepancy_log))

                if not verified_builds:
                    rej_msg = "；".join(rejected_reasons[:3]) or "所有套路均未通过逐件原文证据自检门禁"
                    return VideoExtractionResult(
                        ok=False,
                        source_url=source_url,
                        platform=platform,
                        video_id=video_id,
                        title=title,
                        author=author,
                        creator_fans=creator_fans,
                        views=views,
                        duration_sec=duration_sec,
                        transcript_source=transcript_source,
                        transcript_text=combined_text,
                        champion_id=cid,
                        champion_name=cname,
                        description=description,
                        author_notes=author_notes,
                        spoken_transcript=norm_spoken,
                        transcribed_duration_sec=transcribed_duration_sec,
                        burned_in_ocr=(norm_ocr or "")[:6000],
                        pasted_item_names=list(pasted_names[:6]),
                        hud_item_names=list(hud_names[:6]),
                        risk_flags=risk_flags,
                        published_date=str(published_date or "").strip(),
                        planned_routes=planned_routes,
                        isolated_short_builds=isolated_short_builds,
                        route_discrepancy_log=route_discrepancy_log,
                        error=f"单套路证据自检拒收：{rej_msg}",
                    )

                vb0 = verified_builds[0]
                augs = vb0["core_augments"]
                required_aug_groups = list(vb0.get("required_augment_groups") or [])
                augment_cond_text = str(vb0.get("augment_condition_text") or "")
                optional_augs = vb0["optional_augments"]
                is_universal_route = bool(vb0.get("is_universal_route"))
                route_condition = str(vb0.get("route_condition") or "")
                item_ids = vb0["core_item_ids"]
                item_names = vb0["core_item_names"]
                core_slot_choices = vb0["core_slot_choices"]
                conditional_build_orders = list(vb0.get("conditional_build_orders") or [])
                order_incomplete = vb0["order_incomplete"]
                sit_options = vb0["situational_options"]
                core_stage_note = vb0["core_stage_note"] or core_stage_note
                if vb0["skill_order"]:
                    skill_order = vb0["skill_order"]
                elif not skill_order:
                    skill_order = ""
                if vb0["skill_tip"]:
                    skill_tip = vb0["skill_tip"]
                if vb0["style_name"]:
                    llm_style_title = vb0["style_name"]
                time_range = vb0["time_range"]
                if vb0["evidence_quotes"]:
                    llm_evidence = " | ".join(vb0["evidence_quotes"][:3])[:240]
                extra_builds = verified_builds[1:]

                if "llm" not in transcript_source:
                    transcript_source = f"{transcript_source}+llm" if transcript_source else "llm"

        if not item_ids:
            return VideoExtractionResult(
                ok=False,
                source_url=source_url,
                platform=platform,
                video_id=video_id,
                title=title,
                author=author,
                duration_sec=duration_sec,
                transcript_source=transcript_source,
                transcript_text=combined_text,
                champion_id=cid,
                champion_name=cname,
                error="未提取到有效必出核心装备",
            )

        quotes: list[str] = []
        if llm_evidence:
            quotes.append(llm_evidence[:160])
        for q in skill_quotes + item_quotes + aug_quotes:
            if q and q not in quotes:
                quotes.append(q)
            if len(quotes) >= 5:
                break

        style_name = _clean_build_title(title)
        if llm_style_title and (extra_builds or len(style_name) < 4 or len(style_name) > 22):
            style_name = llm_style_title
        elif len(style_name) < 4 and augs and cname:
            style_name = f"{augs[0]}·{cname}实证套路"

        if "llm" in transcript_source and ("asr" in transcript_source or "ocr" in transcript_source):
            src_tag = "全片口播+四源核验"
        elif "llm" in transcript_source:
            src_tag = "全片文本+语义核验"
        elif "icon" in transcript_source:
            src_tag = "全片口播+图标识别"
        elif "ocr" in transcript_source:
            src_tag = "全片口播+高清OCR"
        elif "asr" in transcript_source:
            src_tag = "全片口播ASR"
        elif transcript_source == "subtitle":
            src_tag = "平台字幕"
        else:
            src_tag = "简介元信息"
        view_s = f"{views / 10000:.1f}万播" if views >= 10000 else (f"{views}播" if views > 0 else "")
        meta_head = f"{author}({view_s})" if (author and view_s) else (author or platform)
        summary = f"[{src_tag}] {meta_head}：{style_name}"

        return VideoExtractionResult(
            ok=True,
            source_url=source_url,
            platform=platform,
            video_id=video_id,
            title=title,
            author=author,
            creator_fans=creator_fans,
            views=views,
            duration_sec=duration_sec,
            transcript_source=transcript_source,
            transcript_text=combined_text,
            champion_id=cid,
            champion_name=cname,
            style_name=style_name,
            core_augments=augs,
            required_augment_groups=required_aug_groups,
            augment_condition_text=augment_cond_text,
            optional_augments=optional_augs,
            core_item_ids=item_ids[:6],
            core_item_names=item_names[:6],
            skill_order=skill_order,
            skill_tip=skill_tip,
            evidence_quotes=quotes,
            summary=summary,
            burned_in_ocr=(norm_ocr or "")[:6000],
            pasted_item_names=list(pasted_names[:6]),
            hud_item_names=list(hud_names[:6]),
            description=description,
            author_notes=author_notes,
            core_stage_note=core_stage_note,
            situational_options=sit_options[:6],
            spoken_transcript=norm_spoken[:16000],
            transcribed_duration_sec=transcribed_duration_sec,
            time_range=time_range,
            risk_flags=risk_flags,
            extra_builds=extra_builds,
            core_slot_choices=core_slot_choices,
            conditional_build_orders=conditional_build_orders,
            order_incomplete=order_incomplete,
            is_universal_route=is_universal_route,
            route_condition=route_condition,
            published_date=str(published_date or "").strip(),
            planned_routes=planned_routes,
            isolated_short_builds=isolated_short_builds,
            route_discrepancy_log=route_discrepancy_log,
        )

    _SINGLE_CHAR_CHAMP_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
        (re.compile(r"(?<!浩|万)劫(?!掠)"), "238"),
        (re.compile(r"(?<!灰|余)烬"), "202"),
        (re.compile(r"(?<!晚|朝|彩|落)霞"), "498"),
        (re.compile(r"(?<!蔚)蔚(?!蓝)"), "254"),
        (re.compile(r"(?<!谨|不|审)慎(?!重)"), "98"),
        (re.compile(r"(?<!伊|卡|瓦)洛(?!克|斯)"), "497"),
        (re.compile(r"彗(?!星)"), "910"),
    )

    @staticmethod
    def _strip_hashtags_for_champion_match(text: str) -> str:
        """剥离 #话题标签（如 #英雄联盟曙光预约），防止活动/宣传词被误判为英雄名。"""
        return re.sub(r"#[^\s#]+", " ", str(text or ""))

    def _count_distinct_champions_in_title(self, title: str) -> set[str]:
        """统计标题中作为主角并列出现的不同英雄数量（>=2 代表多英雄合集/混讲，如“永恩亚索一图流”）。"""
        raw = self._strip_hashtags_for_champion_match(title)
        if not raw.strip():
            return set()
        low = raw.lower()
        for aug_noise in ("虚幻武器", "命运之武器", "歌利亚巨人", "小蜜蜂", "武器大师"):
            if aug_noise != "武器大师":
                low = low.replace(aug_noise, " " * len(aug_noise))
        chars = list(low)
        found: set[str] = set()
        for kw, cid in self._champ_matcher:
            if kw.isascii():
                m = re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", "".join(chars))
                pos = m.start() if m else -1
            else:
                pos = "".join(chars).find(kw)
            if pos >= 0:
                prefix = raw[max(0, pos - 3) : pos]
                if not _COMPARE_PREFIX_RE.search(prefix):
                    found.add(cid)
                for j in range(pos, pos + len(kw)):
                    chars[j] = " "
        rem = "".join(chars)
        for pat, cid in self._SINGLE_CHAR_CHAMP_PATTERNS:
            if cid in self.store.champions:
                m1 = pat.search(rem)
                if m1:
                    prefix = raw[max(0, m1.start() - 3) : m1.start()]
                    if not _COMPARE_PREFIX_RE.search(prefix):
                        found.add(cid)
        return found

    def _detect_champion(self, title: str, transcript: str) -> str:
        for text in (self._strip_hashtags_for_champion_match(title), transcript[:600]):
            raw_t = text or ""
            low = raw_t.lower()
            for aug_noise in ("虚幻武器", "命运之武器"):
                low = low.replace(aug_noise, " " * len(aug_noise))
            best_cid = ""
            best_pos = 10**9
            for kw, cid in self._champ_matcher:
                if kw.isascii():
                    m = re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low)
                    pos = m.start() if m else -1
                else:
                    pos = low.find(kw)
                if 0 <= pos < best_pos:
                    prefix = raw_t[max(0, pos - 3) : pos]
                    if _COMPARE_PREFIX_RE.search(prefix):
                        continue
                    best_pos = pos
                    best_cid = cid
            if not best_cid:
                for pat, cid in self._SINGLE_CHAR_CHAMP_PATTERNS:
                    if cid not in self.store.champions:
                        continue
                    m1 = pat.search(raw_t)
                    if m1 and m1.start() < best_pos:
                        prefix = raw_t[max(0, m1.start() - 3) : m1.start()]
                        if not _COMPARE_PREFIX_RE.search(prefix):
                            best_pos = m1.start()
                            best_cid = cid
            if best_cid:
                return best_cid
        return ""

    @staticmethod
    def _split_sentences(text: str) -> list[str]:
        parts = re.split(r"[。！？!?；;\n]+", text or "")
        return [p.strip() for p in parts if len(p.strip()) >= 3]

    _AMBIGUOUS_2CHAR_AUGS: frozenset[str] = frozenset({
        "拯救", "大力", "残忍", "力量", "属性", "属性！", "红包", "重型", "灵巧",
        "虹吸", "豪猪", "冰寒", "台风", "圣火", "侵蚀", "厄运", "反冲", "坚韧",
        "快步", "惊惧", "捐赠", "渴血", "溢流", "鞭挞", "砍伤", "弹球", "夺金",
        "慢炖", "注魔", "火狐", "夜狩", "易损",
    })
    _RANDOMIZER_AUGS: frozenset[str] = frozenset({
        "质变：棱彩阶", "质变：黄金阶", "质变：混沌", "潘多拉的盒子",
    })
    _AUG_CONTEXT_RE = re.compile(
        r"(海克斯|符文|强化|拿到|选到|抽到|刷到|开局|秒选|锁下|必拿|白银|黄金|棱彩|搭配|体系|流派|专属|\+)"
    )
    _AUG_FALSE_PHRASE_RE = re.compile(
        r"(拯救你的|拯救大乱斗|如何拯救|大力出奇迹|太残忍|很残忍|真残忍|发红包|抢红包)"
    )
    _SIDE_BUILD_SENT_RE = re.compile(r"(除此之外|其他搭配|其他流派|还可以玩|也可以玩|比如.{0,12}流)")

    def _extract_augments_with_quotes(self, title: str, transcript: str) -> tuple[list[str], list[str]]:
        scores: dict[str, float] = {}
        first_pos: dict[str, int] = {}
        quotes: list[str] = []

        # 统一标点归一映射（避免 罪恶快感 与 罪恶快感！ 重复出现）
        canonical_by_clean: dict[str, str] = {}
        for an in self._sorted_aug_names:
            ck = an.rstrip("！!")
            canonical_by_clean.setdefault(ck, an)

        def _is_valid_short_aug_hit(src_text: str, pos: int, kw_len: int, is_title: bool) -> bool:
            win = src_text[max(0, pos - 12) : min(len(src_text), pos + kw_len + 12)]
            if self._AUG_FALSE_PHRASE_RE.search(win):
                return False
            if is_title:
                return True
            return bool(self._AUG_CONTEXT_RE.search(win))

        def _scan(text: str, weight: float, base_offset: int, is_title: bool) -> None:
            if not text:
                return
            masked = list(text)
            # 1) 先按长度降序匹配官方标准名并原地掩码，彻底杜绝“无限循环往复”同时命中“循环往复”、“灵魂虹吸”同时命中“虹吸”
            for aname in self._sorted_aug_names:
                clean_a = aname.rstrip("！!")
                if len(clean_a) < 2:
                    continue
                canon = canonical_by_clean.get(clean_a, aname)
                is_short = (len(clean_a) <= 2) or (clean_a in self._AMBIGUOUS_2CHAR_AUGS)
                cur = "".join(masked)
                search_terms = [aname] if aname == clean_a else [aname, clean_a]
                hit_cnt = 0
                first_hit = -1
                for term in search_terms:
                    start = 0
                    while True:
                        idx = cur.find(term, start)
                        if idx < 0:
                            break
                        if (not is_short) or _is_valid_short_aug_hit(text, idx, len(term), is_title):
                            hit_cnt += 1
                            if first_hit < 0:
                                first_hit = idx
                            for j in range(idx, idx + len(term)):
                                masked[j] = " "
                        start = idx + len(term)
                    cur = "".join(masked)
                if hit_cnt > 0:
                    scores[canon] = scores.get(canon, 0.0) + weight * min(hit_cnt, 4)
                    first_pos.setdefault(canon, base_offset + first_hit)

            # 2) 再在剩余未掩码文本中按长度降序匹配口语黑话/同音词
            for alias, target in sorted(AUGMENT_SLANG_TO_NAME.items(), key=lambda kv: -len(kv[0])):
                if target not in self._valid_aug_names or len(alias) < 2:
                    continue
                canon = canonical_by_clean.get(target.rstrip("！!"), target)
                is_short = (len(alias) <= 2) and (alias in self._AMBIGUOUS_2CHAR_AUGS)
                cur = "".join(masked)
                hit_cnt = 0
                first_hit = -1
                start = 0
                while True:
                    idx = cur.find(alias, start)
                    if idx < 0:
                        break
                    if (not is_short) or _is_valid_short_aug_hit(text, idx, len(alias), is_title):
                        hit_cnt += 1
                        if first_hit < 0:
                            first_hit = idx
                        for j in range(idx, idx + len(alias)):
                            masked[j] = " "
                    start = idx + len(alias)
                if hit_cnt > 0:
                    scores[canon] = scores.get(canon, 0.0) + weight * 0.9 * min(hit_cnt, 4)
                    first_pos.setdefault(canon, base_offset + first_hit)

        _scan(title, 3.0, 0, is_title=True)
        # 过滤口播中顺带对比其他流派的句子（如“除此之外还有暴击飞弹易损流”）
        clean_sents = [s for s in self._split_sentences(transcript) if not self._SIDE_BUILD_SENT_RE.search(s)]
        _scan("。".join(clean_sents), 1.0, 1000, is_title=False)

        ranked = sorted(scores.keys(), key=lambda a: (-scores[a], first_pos.get(a, 10**9)))
        non_rand = [a for a in ranked if a not in self._RANDOMIZER_AUGS]
        chosen = (non_rand if non_rand else ranked)[:4]
        for s in clean_sents:
            if any(a.rstrip("！!") in s or any(al in s for al, tg in AUGMENT_SLANG_TO_NAME.items() if tg == a) for a in chosen):
                quotes.append(s[:110])
                if len(quotes) >= 2:
                    break
        return chosen, quotes

    _NEG_ITEM_CLAUSE_RE = re.compile(
        r"(不要出|别出|别再出?|千万别|千万不要|千万不要学|不要学|别学|不能出|不出|没必要出|不用出|放弃|淘汰|"
        r"陷阱|误区|错误|大忌|别买|不要买|别合|不要合|别裸|不要裸|垃圾|拉胯|刮痧|没伤害|属于硬赌|"
        r"纯陷阱|还在出|还出|还在陷入|别捅咕|没什么用|收益很低|换掉|卖掉)"
    )
    _ENEMY_ITEM_SENT_RE = re.compile(r"(?:对面|敌方|对手|敌人|他们)[^。；;]{0,20}(?:出了|出个|买|有|掏出)")
    _ABANDONED_PLAN_RE = re.compile(r"(?:本来想出|原本想出|原本打算出|本来准备出)([^。；;]{1,28})")
    _POS_OVERRIDE_CLAUSE_RE = re.compile(
        r"(必出|第一件|第二件|第三件|第四件|第五件|第六件|核心装|核心装备|核心必备|核心是|固定出装|正确出装|应该出|建议出|直接出|推荐出|先出|再出)"
    )
    _CONTRAST_SPLIT_RE = re.compile(r"(?:[，,、：:？?！!]|(?=但是|但|而是|其实|正确出装|正确玩法|应该出|建议出|直接出|改出|要出|核心必备|固定出装))")
    _SELL_OLD_RE = re.compile(r"(?:把)?([^，,。；;]{1,14}?)(?:直接)?(?:卖掉|卖了|换掉|换成|替换成)")

    def _extract_items_and_negations(
        self,
        title: str,
        transcript: str,
    ) -> tuple[list[str], list[str], list[str], set[str]]:
        """提取原视频正向推荐装备，并在子句级自动识别否定/反例/被替换装备（如“别出无尽荒野箭，出电刀纳什”）。"""
        kw_pairs: list[tuple[str, str, str]] = []
        for name, iid in self._name_to_item_id.items():
            if len(name) >= 2:
                kw_pairs.append((name, name, iid))
        for slang, std_name in ITEM_SLANG_TO_NAME.items():
            iid = self._name_to_item_id.get(std_name)
            if iid and len(slang) >= 2:
                kw_pairs.append((slang, std_name, iid))
        kw_pairs.sort(key=lambda x: -len(x[0]))

        ambiguous_short = {
            "钢", "帽子", "风暴", "帝国", "面具", "无尽", "破败", "振奋",
            "火炬", "贪欲", "亵渎", "视界", "公理", "救赎", "界弓", "那时", "清界", "无邀",
        }
        item_ctx_re = re.compile(
            r"(出装|初装|装备|第一件|第二件|第三件|第四件|第五件|第六件|六神|两件|三件|神装|裸|合|出个|补个|换成|必出|鞋子|成型|一套|先出|再出|最后)"
        )
        # 正文优先于标题扫描（避免标题倒叙词如“大帽秒杀流”把后期装顶到第 1 格），再补充标题兜底
        body_sents = self._split_sentences(transcript)
        title_sents = self._split_sentences(title)
        sentences = body_sents + title_sents

        ordinal_patterns: tuple[tuple[int, re.Pattern[str]], ...] = (
            (1, re.compile(r"(?:第一件|第1件|一件|先出|起手出?|首件|裸出?|出门(?:直接)?(?:出|合))")),
            (2, re.compile(r"(?:第二件|第2件|二件|接着出?|随后出?|再出|次件)")),
            (3, re.compile(r"(?:第三件|第3件|三件)")),
            (4, re.compile(r"(?:第四件|第4件|四件)")),
            (5, re.compile(r"(?:第五件|第5件|五件)")),
            (6, re.compile(r"(?:第六件|第6件|六件|最后(?:一件)?(?:补|出|合))")),
        )
        late_capstone_names = {
            "灭世者的死亡之帽", "虚空之杖", "莫雷洛秘典", "多米尼克领主的致意",
            "凡性的提醒", "守护天使", "中娅沙漏", "千变者贾修",
        }

        def _match_items_in_span(span_text: str, require_not_ambiguous: bool) -> list[tuple[int, str, str]]:
            low_s = span_text.lower()
            hits_in_span: list[tuple[int, str, str]] = []
            masked = list(low_s)
            for kw, std_name, iid in kw_pairs:
                if require_not_ambiguous and kw in ambiguous_short:
                    continue
                kl = kw.lower()
                cur_str = "".join(masked)
                pos = cur_str.find(kl)
                if pos >= 0:
                    hits_in_span.append((pos, std_name, iid))
                    for j in range(pos, pos + len(kl)):
                        masked[j] = " "
            hits_in_span.sort(key=lambda x: x[0])
            return [(p, sn, ii) for p, sn, ii in hits_in_span if ii != "1001" and sn != "鞋子"]

        # 预扫描所有子句：收集明确被否定/陷阱点名/被卖掉替换/本来想出放弃/敌方所出的反例装备，以及明确正向点名的装备
        negated_names: set[str] = set()
        explicit_pos_names: set[str] = set()

        for sent in sentences:
            if self._ENEMY_ITEM_SENT_RE.search(sent):
                for _, std_name, _ in _match_items_in_span(sent, require_not_ambiguous=False):
                    negated_names.add(std_name)
                continue
            for m_ab in self._ABANDONED_PLAN_RE.finditer(sent):
                for _, std_name, _ in _match_items_in_span(m_ab.group(1), require_not_ambiguous=False):
                    negated_names.add(std_name)
            for m_sell in self._SELL_OLD_RE.finditer(sent):
                old_seg = m_sell.group(1)
                for _, std_name, _ in _match_items_in_span(old_seg, require_not_ambiguous=False):
                    negated_names.add(std_name)

            clauses = [c.strip() for c in self._CONTRAST_SPLIT_RE.split(sent) if c.strip()]
            for idx_c, cl in enumerate(clauses):
                # 若紧随下一子句为“千万不要学 / 不要学 / 属于硬赌”，当前子句装备同样判负
                next_cl = clauses[idx_c + 1] if idx_c + 1 < len(clauses) else ""
                next_warn = bool(re.search(r"^(?:千万不要学|千万别学|不要学|别学|属于硬赌|纯陷阱)", next_cl))
                is_neg = bool(self._NEG_ITEM_CLAUSE_RE.search(cl)) or next_warn
                is_pos = bool(self._POS_OVERRIDE_CLAUSE_RE.search(cl)) and not is_neg
                if is_neg:
                    for _, std_name, _ in _match_items_in_span(cl, require_not_ambiguous=False):
                        negated_names.add(std_name)
                elif is_pos:
                    for _, std_name, _ in _match_items_in_span(cl, require_not_ambiguous=False):
                        explicit_pos_names.add(std_name)

        # 若某件装备在后文被明确作为“第一件/必出/正确出装”推荐（如先抑后扬反驳误区），解除黑名单
        negated_names -= explicit_pos_names

        found_ids: list[str] = []
        found_names: list[str] = []
        seen_names: set[str] = set()
        ordinal_rank: dict[str, int] = {}
        quotes: list[str] = []

        def _detect_clause_ordinal(cl_text: str) -> int:
            for rank_i, pat in ordinal_patterns:
                if pat.search(cl_text):
                    return rank_i
            return 0

        def _scan_positive_sentence(sent: str, require_not_ambiguous: bool) -> int:
            if self._ENEMY_ITEM_SENT_RE.search(sent):
                return 0
            # 剔除“把X换成Y”中的旧装备 X 与“本来想出X”过渡片段，仅扫描正向子句
            cleaned_sent = self._SELL_OLD_RE.sub("换成", self._ABANDONED_PLAN_RE.sub("", sent))
            clauses = [c.strip() for c in self._CONTRAST_SPLIT_RE.split(cleaned_sent) if c.strip()]
            added = 0
            cur_ord = 0
            for cl in clauses:
                if self._NEG_ITEM_CLAUSE_RE.search(cl):
                    continue
                cl_ord = _detect_clause_ordinal(cl)
                if cl_ord > 0:
                    cur_ord = cl_ord
                for _, std_name, iid in _match_items_in_span(cl, require_not_ambiguous=require_not_ambiguous):
                    if std_name in negated_names:
                        continue
                    if cl_ord > 0 and (std_name not in ordinal_rank or cl_ord < ordinal_rank[std_name]):
                        ordinal_rank[std_name] = cl_ord
                    elif cur_ord > 0 and std_name not in ordinal_rank:
                        ordinal_rank[std_name] = cur_ord
                    if std_name in seen_names:
                        continue
                    seen_names.add(std_name)
                    found_ids.append(iid)
                    found_names.append(std_name)
                    added += 1
                    if len(found_ids) >= 6:
                        return added
            return added

        # 第一遍：优先扫描出装语境句
        for sent in sentences:
            if len(found_ids) >= 6:
                break
            if item_ctx_re.search(sent):
                if _scan_positive_sentence(sent, require_not_ambiguous=False) > 0:
                    quotes.append(sent[:110])

        # 第二遍：扫描剩余非否定清单句（单句命中 >=2 件黑话或完整标准装备名）
        if len(found_ids) < 6:
            for sent in sentences:
                if len(found_ids) >= 6:
                    break
                if item_ctx_re.search(sent):
                    continue
                pos_clauses = [
                    c.strip()
                    for c in self._CONTRAST_SPLIT_RE.split(sent)
                    if c.strip() and not self._NEG_ITEM_CLAUSE_RE.search(c)
                ]
                if not pos_clauses:
                    continue
                joined_pos = "，".join(pos_clauses)
                probe_hits = {sn for _, sn, _ in _match_items_in_span(joined_pos, require_not_ambiguous=False) if sn not in negated_names}
                req_unambig = len(probe_hits) < 2
                if _scan_positive_sentence(sent, require_not_ambiguous=req_unambig) > 0 and sent[:110] not in quotes:
                    quotes.append(sent[:110])

        # 按显式合成顺序（第一件→第六件）+ 后期大件后置保护 + 正文先后顺序重排
        paired = list(zip(found_ids[:6], found_names[:6]))
        if len(paired) >= 2:
            def _order_key(idx_pair: tuple[int, tuple[str, str]]) -> tuple[int, int, int]:
                orig_idx, (iid, sname) = idx_pair
                ord_v = ordinal_rank.get(sname, 0)
                if ord_v > 0:
                    return (0, ord_v, orig_idx)
                is_late = 1 if sname in late_capstone_names else 0
                return (1 + is_late, orig_idx, orig_idx)

            paired = [p for _, p in sorted(enumerate(paired), key=_order_key)]
            found_ids = [x[0] for x in paired]
            found_names = [x[1] for x in paired]

        return found_ids[:6], found_names[:6], quotes[:2], negated_names

    def _extract_items_with_quotes(self, title: str, transcript: str) -> tuple[list[str], list[str], list[str]]:
        ids, names, quotes, _neg = self._extract_items_and_negations(title, transcript)
        return ids, names, quotes

    def _extract_skill_order_with_quotes(self, text: str) -> tuple[str, str, list[str]]:
        """仅当逐字稿/字幕明确提到加点规则时才提取，绝不盲猜。"""
        sentences = self._split_sentences(text)
        skip_skills: list[str] = []
        one_level_skills: list[str] = []
        main_sub = ""
        quotes: list[str] = []

        re_main_sub = re.compile(r"(?<!不用)(?<!不要)(?<!别)(?<!不用无脑)(?<!别无脑)主\s*([QWEqwe])\s*副\s*([QWEqwe])")
        re_neg_skill_clause = re.compile(r"(不用|不要|别|不必|不建议)(?:无脑|一直|盲目)?主\s*[QWEqwe]")
        re_skip = re.compile(r"(?:不学|别学|不要学|不点|别点|不要点|扣掉?)\s*([QWEqwe])")
        re_lvl1 = re.compile(r"(?:只学|只点|学|点|保留|留)?\s*(?:1|一)\s*级\s*([QWEqwe])(?=\s*(?:满级|主|副|CD|冷却|不升级|不点|即可|就行|就够|，|,|。|$))")
        re_max_first = re.compile(r"(?:先点满|先满|满级|主升|主点|主加|主)\s*([QWEqwe])")
        re_sub_second = re.compile(r"(?:副升|副点|副加|副)\s*([QWEqwe])")

        main_k = ""
        sub_k = ""
        for sent in sentences:
            hit = False
            if re_neg_skill_clause.search(sent):
                continue
            m = re_main_sub.search(sent)
            if m and not main_sub:
                main_k, sub_k = m.group(1).upper(), m.group(2).upper()
                main_sub = f"主{main_k}副{sub_k}"
                hit = True
            if not main_k:
                m_mf = re_max_first.search(sent)
                if m_mf:
                    main_k = m_mf.group(1).upper()
                    hit = True
            if not sub_k:
                m_sf = re_sub_second.search(sent)
                if m_sf:
                    sub_k = m_sf.group(1).upper()
                    hit = True
            for sk in re_skip.findall(sent):
                sku = sk.upper()
                if sku not in skip_skills:
                    skip_skills.append(sku)
                    hit = True
            for l1 in re_lvl1.findall(sent):
                l1u = l1.upper()
                if l1u not in one_level_skills:
                    one_level_skills.append(l1u)
                    hit = True
            if hit and sent[:110] not in quotes:
                quotes.append(sent[:110])

        parts: list[str] = []
        if skip_skills:
            parts.append(f"不学{'/'.join(skip_skills)}")
        if one_level_skills:
            parts.append(f"只学1级{'/'.join(one_level_skills)}")
        if main_sub:
            parts.append(main_sub)
        elif main_k and sub_k and main_k != sub_k:
            parts.append(f"主{main_k}副{sub_k}")
        elif main_k:
            parts.append(f"主{main_k}")

        if not parts:
            return "", "", []
        if "有R" not in " ".join(parts) and not any("回归基本功" in q for q in quotes):
            parts.append("有R点R")
        skill_order = " · ".join(parts)
        skill_tip = "；".join(quotes[:2])
        return skill_order, skill_tip, quotes[:2]

    def _refine_with_optional_llm(
        self,
        llm_config: dict[str, str],
        cname: str,
        title: str,
        transcript: str,
        description: str = "",
        burned_in_ocr: str = "",
        pasted_items: list[str] | None = None,
        hud_items: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """四源全片无截断语义核验引擎（对接本机已登录 Gemini 客户端，严格二分固定必出核心装 vs 看阵容可选补装）。"""
        api_url = str(llm_config.get("api_url") or "").strip().rstrip("/")
        api_key = str(llm_config.get("api_key") or "").strip()
        provider = str(llm_config.get("provider") or "").strip().lower()
        model = str(llm_config.get("model") or ("gemini-3.8-flash" if provider == "gemini" else "deepseek-chat")).strip()
        if not api_url or not api_key:
            return None

        valid_augs_list = sorted(a for a in self._valid_aug_names if a not in self._RANDOMIZER_AUGS)
        valid_items_list = sorted(k for k, v in self._name_to_item_id.items() if v not in _STARTER_GUARDIAN_ITEMS)
        vis_pasted_s = "、".join(pasted_items or []) or "无"
        vis_hud_s = " → ".join(hud_items or []) or "无"

        prompt = (
            "你是英雄联盟【国服海克斯大乱斗(符文大乱斗)】专职出装攻略结构化提取专家。\n"
            "请综合下方四路完整证据：【1. 视频简介与UP主置顶省流(作者手写最权威)】、【2. 整条视频0:00~片尾完整博主口播语音转写(含时间戳)】、"
            "【3. 整条视频画面高清硬字幕RapidOCR(校正口播同音字)】、【4. 画面贴图/时间轴HUD装备栏(仅作辅证)】，100%忠实提取该视频真正讲解的单英雄套路。\n\n"
            "【铁律红线】：\n"
            "0. 【先通读全片列方案，再逐套提取（两步强制法）】：先从 [00:00] 通读到片尾，把视频中提到的**每一套不同条件/路线的出装方案**完整列入 `planned_routes`（含路线序号 `route_id`、简短标题 `title`、触发条件 `condition`、对应时间段 `time_range`），然后再按 `planned_routes` 一一对应在 `builds` 中提取每套的完整装备与条件！即使某条支线在视频里只讲了 2 件装备（少于 3 件），也必须如实列入 `planned_routes` 和 `builds`（严禁凭空编造第 3 件），交由程序门禁统一单独隔离并记录差异。\n"
            "1. 白名单约束：海克斯与装备只能从下方【合法白名单】中选择标准全称，严禁编造。\n"
            "2. 海克斯取消数量上限且必须严格区分「同时必需(AND)」与「任一即可(OR)」：\n"
            "   - `required_augment_groups`（二维数组，必填）：外层表示**同时必需(AND)**，内层数组表示**任一即可(OR)**！\n"
            "     - 例1：口播说「开局拿到珠光护手或者珠光手镯」→ 必须写成 `\"required_augment_groups\": [[\"珠光护手\", \"珠光手镯\"]]`（任一即可），**严禁**写成 `[[\"珠光护手\"], [\"珠光手镯\"]]`（那代表同时必需）！\n"
            "     - 例2：口播说「必须同时拿到A和B」→ `\"required_augment_groups\": [[\"A\"], [\"B\"]]`。\n"
            "     - 例3：路线条件是「没拿到某海克斯时」（如没拿到珠光护手/珠光手镯）→ `required_augment_groups` 留空 `[]`，把前提写入 `route_condition`（如 `\"无珠光护手/珠光手镯时\"`），且严禁标 `is_universal_route: true`！\n"
            "   - `required_augments`：展开后的必需海克斯全称列表（与 `required_augment_groups` 一致）；`optional_augments`：拿到也不错的适配/补短板符文（如“看看你缺什么/可以留意/可以考虑”）。绝不含“质变/潘多拉”等随机变形器，绝不含片头口癖（拯救/大力/残忍），不混入旁提流派。\n"
            "3. 【核心必出成装 `core_items`、同一格二选一 `core_slot_choices` 与看阵容可选装 `situational_options` 严格规则】（最关键！）：\n"
            "   - `core_items`（1~6件成装）：**严格按博主口播原句报出的先后顺序排列**！绝不凭主观改换先后顺序（如口播说「装备推荐：荒野箭、攻速鞋、毁坏仪式、死亡之舞、破败、大穿」，就必须严格按这 6 件先后顺序输出）。\n"
            "   - **固定出装支持「同一格二选一」（`core_slot_choices`），且必须严格对应口播原句的同定位替换关系，绝不能跨定位错配！** 例如博主说「拿秘冲选绿叉、没拿秘冲把绿叉换成荒野箭」，则第 1 格（`slot_index: 0`）必须写入 `core_slot_choices`：`幻影之舞` ↔ `育恩塔尔荒野箭`（绝不是荒野箭替代毁坏仪式！）。**定位说明铁律：`note` 与 `condition` 必须如实保留原句中给出的定位取舍（例如原句提到便宜/快速成型/堆攻速 vs 数值更高/补伤害/补容错），但严格限于原句实际说过的内容，原文没提过的定位（攻速/伤害/容错等）严禁模型自行脑补！****注意：「先出A再出B，也可以先出B再出A」属于两件都要出的先后顺序互换，绝不是同格二选一，严禁写入 `core_slot_choices`！**\n"
            "   - **动态换装条件必须完整保留（涵盖「针对海克斯换装」与「针对敌方阵容换装」）**：每条 `situational_options` 必须写明 `trigger_type`（`\"augment\"` 针对抽到某海克斯换装 / `\"enemy\"` 针对敌方阵容换装 / `\"stage\"` 局势节奏替换）、`replace_item`（替换哪件固定装，无则空串）、`condition`（具体触发条件；若原句说明了原装与替代装各自的定位取舍如攻速/伤害/容错则如实写明，原文未提严禁编造）与 `quote`（对应口播原句含时间戳）。严禁遗漏口播里明确提到的海克斯换装或阵容换装！\n"
            "   - **严禁跨视频臆测或强凑替代装**：每一件 `core_items` 必须忠实于本视频原文（口播/简介/硬字幕/贴图），若听写出现同音词（如「圆弧/圆湖/元湖」=公理圆弧，「吸血鞋」=暴食胫甲），必须准确还原，绝不允许用其他装备张冠李戴！\n"
            "   - **严禁把换装条件里的装备塞进 `core_items` 固定格**：凡口播说「前排多把收集者换成吸蓝刀」「有大腕把吸血鞋换攻速鞋」的替换装备，**只能**放进 `situational_options`，严禁填进 `core_items` 任何一格！\n"
            "   - **条件出装顺序（`conditional_build_orders`）**：若博主给出了按条件分叉的不同完整出装顺序（例如「7级前有虚幻武器直接做黄昏与黎明→电刀→……；没拿到先出纳什之牙→电刀→黄昏与黎明→……」），除填写主序列 `core_items` 外，**必须**在 `conditional_build_orders` 中按每个条件分别列出完整出装顺序（`condition`、`items`、`quote`），不得只靠备注一带而过！\n"
            "   - **有前提条件的路线严禁标“通用”**：若路线有明确前提条件（例如「没有CD类海克斯时」「没拿到秘术冲拳时」「没刷到高CD海克斯时」），**严禁**设 `is_universal_route: true` 或在标题写「通用」，必须把前提条件填入 `route_condition`（如 `\"没有CD类海克斯时\"`）！只有真正不挑任何海克斯、无前提条件的常规出装才允许设 `is_universal_route: true`。\n"
            "   - **顺序不完整标记（`order_incomplete`）**：若博主口播并未说明第 1 件/第 2 件是什么（例如只说「中期配合影焰、第三件出无尽」），**必须设 `order_incomplete: true`** 并在 `core_stage_note` 注明「顺序不完整（前两件无口播依据）」，绝不能把中期装备伪装成第 1 件！\n"
            "   - 出门过渡装（守护者战锤/守护者之刃/守护者法球/守护者号角）及“舍弃鞋子/不出鞋”不要占 `core_items` 格子，统一简明写入 `core_stage_note`。\n"
            "   - 严禁提取中途卖掉换掉的过渡装、敌方装备、主播警告别出的反例陷阱装。\n"
            "4. 【多流派/多英雄/通用职业拆卡 vs 单套路分章节防误拆铁律】：当视频讲解了 2~6 套**真正独立成型的不同流派**（含同一英雄双路线、多英雄合集、role:enchanter 通用软辅；每套 build 可填 champion_name 或 role）（例如「AP Poke 流」vs「AD 暴击流」，或「A核心海克斯完整路线」vs「B核心海克斯完整路线」）时，才在 `builds` 数组中拆成多个独立对象，且每个对象必须填齐对应的 `time_range`、本路线专属 `required_augments`、`core_stage_note` 与 `evidence_quotes`。**严禁把同一套路的“片头引子/第1件对比段”与“后半段完整出装顺序/海克斯分章节讲解”误拆成两条残缺的 build！** 若视频前半段只对比了第1件二选一（如某海克斯出A、没拿到换B），后半段（如 01:30 之后）才依次报出第2~4件完整成装，必须**合并为同一套完整出装**，把全片讲到的第1~6件固定成装按顺序收全并把第1件差异写入 `core_slot_choices`，绝不允许按章节把第2~4件核心装切丢！\n"
            "5. 国服海斗黑话与同音字强制对照：盾书/盾叔/遁数/毁灭仪式=毁坏仪式（注意：在亚索/永恩/绿叉/护盾语境下“暴击书/暴击数”=毁坏仪式，在AP法师语境下“暴击书”=影焰），15(出装语境)/死舞=死亡之舞，绿叉/率差=幻影之舞，大穿/轻语=多米尼克领主的致意，重伤弓=凡性的提醒，绿甲/真分=振奋盔甲，蓝盾=兰顿之兆，水银(非鞋)=水银弯刀，荒野剑/荒野箭/幻眼剑=育恩塔尔荒野箭，推推棒=海克斯科技火箭腰带，帽子/大帽=灭世者的死亡之帽，法穿/法穿棒=虚空之杖，影焰=影焰，黑火/火炬=黯炎火炬，面具=兰德里的折磨，钢/新之缸=心之钢，霸王血凯=霸王血铠，练习制造者=裂隙制造者，儿与头环/儿女投环/割之拳冠=耳语头环，花小之剑/花巧之剑=花晓之剑，迅刃=纳沃利烁刃，公理=公理圆弧；彗星治疗/灰形治疗=会心治疗，暗影积分=暗影疾奔，秘冲/密冲/秘书冲拳/秘书同学=秘术冲拳，交响乐=战争交响乐，魔转物=魔法转物理，物转法=物理转魔法，大老婆/大脑和=大法师，王关之众/王冠之中=王冠之重，蛋卵粉奶昔=蛋白粉奶昔，弹跳密封=弹跳蜜蜂，最恶快感=罪恶快感，电瘀班机=炼狱扳机，违规基本功=回归基本功，异力步岛=屹立不倒，太坦的坚决=泰坦的坚决，居家办公=作弊：我能回城！。\n"
            "6. 技能加点（严禁推测）：同时检查口播转写（源2）与画面硬字幕OCR（源3）及简介（源1），只要任意一处明确提到加点或主升技能（含对阵分支，如“主Q副E”“主W”“长手多主E副W / 近战多主E副Q”、“只学1级E · 主Q”），必须准确提取并写入 `skill_order`；若所有来源均未提及加点，必须留空字符串 \"\"，严禁凭常识自行推测！\n"
            "7. 质量准入与容忍边界（只收教学推荐，拒收单局实况与纯科普/伤害测试）：**只收录「英雄与符文搭配形成玩法」的结构化出装教学推荐视频**！\n"
            "   - **放行核心闭环流派**：只要明确指定单一英雄或通用职业（如 role:enchanter 软辅通用） + 至少 1 个核心海克斯 + 明确给出 ≥3 件核心成装（例如「核心四件套：心之钢+狂徒+血铠+裂隙制造者」，即使视频同时讲解了攻转血/属性循环原理，也必须判定为有效单英雄玩法教学 `is_valid_single_hero_build: true`），或【源4 画面贴图识别】已检出 ≥2 件成装配合口播海克斯玩法，均应放行提取！\n"
            "   - 凡属单局实况录像/娱乐爽局（如「宝宝我们今天来玩XX」「这把开局拿下XX」）、纯伤害测试/数值对比且未给出 ≥3 件核心成装的机制科普、金铲铲/云顶、搞笑剧情/唱歌、纯操作集锦：\n"
            "   **仅在全片无任何成型出装教学时设 `is_valid_single_hero_build: false` 并在 `reject_reason` 注明原因**！\n\n"
            f"参考英雄：{cname or '未知'}\n"
            f"视频标题：{title}\n"
            f"【源1 视频简介与UP主置顶省流】：{description or '无'}\n"
            f"【源2 整条视频0:00~片尾完整博主口播转写】：{transcript or '无'}\n"
            f"【源3 整条视频高清硬字幕RapidOCR】：{burned_in_ocr or '无'}\n"
            f"【源4 画面贴图识别】：{vis_pasted_s}  |  【时间轴HUD辅证】：{vis_hud_s}\n\n"
            f"【合法海克斯白名单】：{', '.join(valid_augs_list)}\n"
            f"【合法海斗成装白名单】：{', '.join(valid_items_list)}\n\n"
            '严格输出纯 JSON（不要 markdown）：'
            '{"is_valid_single_hero_build":true,"reject_reason":"","champion_name":"标准英雄名",'
            '"planned_routes":[{"route_id":1,"title":"路线简短标题","condition":"该路线触发条件","time_range":"00:30-01:20"}],'
            '"builds":[{"style_title":"简明流派标题(14字内)","time_range":"00:30-01:20",'
            '"required_augment_groups":[["任一即可海克斯A","任一即可海克斯B"]],'
            '"required_augments":["成型必需核心海克斯"],'
            '"optional_augments":["拿到也不错的适配海克斯"],'
            '"core_stage_note":"出门装/卖鞋/前N件固定节奏说明(无则空字符串)",'
            '"core_items":["第1件必出成装","第2件必出成装"],'
            '"core_slot_choices":[{"slot_index":0,"primary":"幻影之舞","alt":"育恩塔尔荒野箭","note":"没拿到某海克斯或特定条件时的具体替换说明(绝不写笼统的二选一)"}],'
            '"conditional_build_orders":[{"condition":"触发该顺序的条件(无条件分叉则空数组)","items":["第1件","第2件","第3件"],"quote":"[MM:SS] 原句"}],'
            '"route_condition":"无必需符文但有前提条件时的条件说明(如:没有CD类海克斯时；无则空串)",'
            '"order_incomplete":false,'
            '"situational_options":[{"item":"换装/补装标准名","trigger_type":"augment或enemy或stage","replace_item":"替换哪件固定装(无则空串)","condition":"博主口播触发条件(如:有大腕/对面全丢子/前排多/AP多)","quote":"[MM:SS] 对应口播原句"}],'
            '"skill_order":"明确加点或空字符串","skill_tip":"一句话口播核心打法要点",'
            '"evidence_quotes":["[00:12] 对应本流派口播原句1","[00:30] 对应本流派口播原句2"],'
            '"evidence_summary":"一句话说明必出装顺序与可选装核验依据"}]}'
        )

        content = ""
        is_gemini = (provider == "gemini") or ("127.0.0.1" in api_url and "/chat/completions" not in api_url) or ("generativelanguage.googleapis.com" in api_url)
        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if is_gemini:
            # 最低使用 Neon 档模型（gemini-3.8-flash / gemini-3.1-pro / gemini-3.5-flash-thinking），不降级到旧 3.5-flash/lite
            min_neon_models = {"gemini-3.8-flash", "gemini-3.1-pro", "gemini-3.1-pro-enhanced", "gemini-3.5-flash-thinking"}
            first_mdl = model if model in min_neon_models else "gemini-3.8-flash"
            models_to_try = list(dict.fromkeys([first_mdl, "gemini-3.8-flash", "gemini-3.1-pro", "gemini-3.5-flash-thinking"]))
            with _GEMINI_API_SEM:
                for mdl in models_to_try:
                    endpoint = f"{api_url}/v1beta/models/{mdl}:generateContent"
                    payload = json.dumps(
                        {
                            "contents": [{"parts": [{"text": prompt}]}],
                            "generationConfig": {
                                "temperature": 0.0,
                                "responseMimeType": "application/json",
                            },
                        }
                    ).encode("utf-8")
                    req = urllib.request.Request(
                        endpoint,
                        data=payload,
                        headers={
                            "Content-Type": "application/json",
                            "x-goog-api-key": api_key,
                            "Authorization": f"Bearer {api_key}",
                        },
                        method="POST",
                    )
                    try:
                        with direct_opener.open(req, timeout=90) as resp:
                            body = json.loads(resp.read().decode("utf-8", "replace"))
                        content = str(
                            ((((body.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text"))
                            or ""
                        )
                        if content.strip():
                            break
                    except Exception:
                        continue
        else:
            endpoint = api_url if api_url.endswith("/chat/completions") else f"{api_url}/chat/completions"
            payload = json.dumps(
                {
                    "model": model,
                    "temperature": 0.0,
                    "messages": [{"role": "user", "content": prompt}],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=25, context=ssl.create_default_context()) as resp:
                    body = json.loads(resp.read().decode("utf-8", "replace"))
                content = str((((body.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
            except Exception:
                return None

        if not content:
            return None
        try:
            m = re.search(r"\{.*\}", content, flags=re.S)
            if not m:
                return None
            obj = json.loads(m.group(0))
            item_ids: list[str] = []
            for iname in (obj.get("core_items") or []):
                raw_n = str(iname).strip()
                std = ITEM_SLANG_TO_NAME.get(raw_n, raw_n)
                iid = self._name_to_item_id.get(std)
                if iid and iid not in item_ids:
                    item_ids.append(iid)
            obj["core_item_ids"] = item_ids
            return obj
        except Exception:
            return None

    def refine_batch_with_gemini(
        self,
        llm_config: dict[str, str],
        batch_rows: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """每次精读 1~2 条完整全片口播长文本（零 950 字截断！）送入 Neon/Pro 执行四源二分语义核验。"""
        api_url = str(llm_config.get("api_url") or "").strip().rstrip("/")
        api_key = str(llm_config.get("api_key") or "").strip()
        if not api_url or not api_key or not batch_rows:
            return {}
        valid_augs_list = sorted(a for a in self._valid_aug_names if a not in self._RANDOMIZER_AUGS)
        valid_items_list = sorted(k for k, v in self._name_to_item_id.items() if v not in _STARTER_GUARDIAN_ITEMS)

        items_blocks: list[str] = []
        for idx, b in enumerate(batch_rows):
            vid_k = str(b.get("key") or f"v{idx}")
            cname = str(b.get("champion_name") or "未知")
            title = normalize_spoken_gaming_text(str(b.get("title") or ""))[:150]
            desc_s = normalize_spoken_gaming_text(
                "\n".join(x for x in (str(b.get("description") or ""), str(b.get("author_notes") or "")) if x.strip())
            )[:2000]
            ocr_s = normalize_spoken_gaming_text(str(b.get("burned_in_ocr") or ""))[:4500]
            tr_s = normalize_spoken_gaming_text(str(b.get("spoken_transcript") or b.get("transcript_text") or ""))[:9000]
            pasted_s = "、".join(b.get("pasted_item_names") or []) or "无"
            hud_s = " → ".join(b.get("hud_item_names") or []) or "无"
            items_blocks.append(
                f"### 视频 {vid_k}\n"
                f"- 参考英雄：{cname}\n- 标题：{title}\n"
                f"- 简介与UP主置顶省流：{desc_s or '无'}\n"
                f"- 整片0:00~片尾完整博主口播：{tr_s or '无'}\n"
                f"- 整片高清硬字幕RapidOCR：{ocr_s or '无'}\n"
                f"- 贴图装：{pasted_s} | 时间轴HUD辅证：{hud_s}"
            )

        prompt = (
            "你是英雄联盟【国服海克斯大乱斗】专职出装攻略四源全片语义核验专家。请逐条精读完整口播与简介，输出 JSON 数组（每条对应一个 key）。\n"
            "【铁律】：\n"
            "1. 只能从下方白名单选取标准全称，严禁编造。\n"
            "2. 海克斯(1~4个)：不含质变/潘多拉，不含片头口癖（拯救/大力/残忍），不混入旁提流派。\n"
            "3. 【核心必出成装 `core_items` vs 看阵容可选装 `situational_options` 严格二分】：\n"
            "   - `core_items` 只放每局固定必出的核心成装，严格按第1件→第2件→第3件真实合成顺序排列；不满6件保持原样，**绝不把“第四件开始看阵容/缺吸血/AP多/暴击多/怕控制任选”的针对装塞进 `core_items`**！\n"
            "   - 看对面阵容/局势二选一或后续任选的装备必须放入 `situational_options: [{\"item\":\"标准装备名\",\"condition\":\"博主口播触发条件\"}]`。\n"
            "   - 出门守护者战锤/之刃/法球/号角及“舍弃鞋子”写入 `core_stage_note`，不占 `core_items`。\n"
            "   - 黑话对照：盾书/盾叔/遁数/毁灭仪式=毁坏仪式，15(出装语境)/死舞=死亡之舞，绿叉=幻影之舞，大穿/轻语=多米尼克领主的致意，绿甲/真分=振奋盔甲，蓝盾=兰顿之兆，水银(非鞋)=水银弯刀，彗星/灰形治疗=会心治疗，暗影积分=暗影疾奔，秘冲/秘书冲拳=秘术冲拳，交响乐=战争交响乐，魔转物=魔法转物理，物转法=物理转魔法，居家办公=作弊：我能回城！。\n"
            "4. 加点：仅原文明确提到时填写 `skill_order`（含对阵分支），未提必须为 \"\"。\n"
            "5. 若全片口播+简介+硬字幕并未讲解出装方案（如“三成胜率”纯技能测试、多英雄盘点/一图流、混剪、皮肤、峡谷排位），即使HUD有装备也必须设 `is_valid_single_hero_build: false`。\n\n"
            f"【合法海克斯白名单】：{', '.join(valid_augs_list)}\n"
            f"【合法海斗成装白名单】：{', '.join(valid_items_list)}\n\n"
            + "\n\n".join(items_blocks)
            + '\n\n严格输出纯 JSON 数组（不要 markdown）：'
            '[{"key":"视频key","is_valid_single_hero_build":true,"reject_reason":"","champion_name":"标准英雄名",'
            '"style_title":"14字内流派名","core_augments":["海克斯1"],"core_stage_note":"出门装/卖鞋节奏或空串",'
            '"core_items":["第1件必出成装","第2件必出成装"],'
            '"situational_options":[{"item":"看阵容可选装","condition":"触发条件"}],'
            '"skill_order":"","skill_tip":"","evidence_summary":"口播/简介核验依据"}]'
        )

        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        model = str(llm_config.get("model") or "gemini-3.8-flash").strip()
        min_neon = {"gemini-3.8-flash", "gemini-3.1-pro", "gemini-3.1-pro-enhanced", "gemini-3.5-flash-thinking"}
        first_mdl = model if model in min_neon else "gemini-3.8-flash"
        models_to_try = list(dict.fromkeys([first_mdl, "gemini-3.8-flash", "gemini-3.1-pro"]))

        content = ""
        with _GEMINI_API_SEM:
            for mdl in models_to_try:
                endpoint = f"{api_url}/v1beta/models/{mdl}:generateContent"
                payload = json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
                }).encode("utf-8")
                req = urllib.request.Request(
                    endpoint,
                    data=payload,
                    headers={"Content-Type": "application/json", "x-goog-api-key": api_key, "Authorization": f"Bearer {api_key}"},
                    method="POST",
                )
                try:
                    with direct_opener.open(req, timeout=90) as resp:
                        body = json.loads(resp.read().decode("utf-8", "replace"))
                    content = str(
                        ((((body.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text"))
                        or ""
                    )
                    if content.strip():
                        break
                except Exception:
                    continue
        if not content:
            return {}
        try:
            m = re.search(r"\[.*\]", content, flags=re.S)
            if not m:
                return {}
            arr = json.loads(m.group(0))
            out: dict[str, dict[str, Any]] = {}
            for obj in (arr if isinstance(arr, list) else []):
                if not isinstance(obj, dict):
                    continue
                k = str(obj.get("key") or "").strip()
                if not k:
                    continue
                iids: list[str] = []
                for iname in (obj.get("core_items") or []):
                    raw_n = str(iname).strip()
                    std = ITEM_SLANG_TO_NAME.get(raw_n, raw_n)
                    iid = self._name_to_item_id.get(std)
                    if iid and iid not in _STARTER_GUARDIAN_ITEMS and iid not in iids:
                        iids.append(iid)
                obj["core_item_ids"] = iids
                obj["parsed_situational_options"] = self._parse_situational_options_from_llm(
                    obj.get("situational_options"), set(iids)
                )
                out[k] = obj
            return out
        except Exception:
            return {}

    def _download_bili_lowres_video_for_visual(self, url: str, work_dir: Path) -> Path | None:
        """拉取紧凑 720p B站视频流（同时兼容 16:9 横屏与 9:16 竖屏）用于画面烧录硬字幕 OCR 与 HUD 装备栏识别。"""
        import yt_dlp  # type: ignore

        ffmpeg_exe = _resolve_ffmpeg_exe()
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "proxy": "",
            "socket_timeout": 20,
            "retries": 2,
            "format": (
                "bestvideo[height<=1280][width<=1280][filesize<18M][ext=mp4]/"
                "bestvideo[height<=720][filesize<18M][ext=mp4]/"
                "worstvideo[height>=360][ext=mp4]/"
                "worstvideo[ext=mp4]/worst[ext=mp4]/worst"
            ),
            "outtmpl": str(work_dir / "vis_bili.%(ext)s"),
        }
        if ffmpeg_exe:
            opts["ffmpeg_location"] = str(Path(ffmpeg_exe).parent)
        if is_lol_game_active():
            opts["ratelimit"] = 600_000
        cookie_file = get_auth_cookie_path(self.store.data_dir)
        if cookie_file.exists() and cookie_file.stat().st_size > 20:
            opts["cookiefile"] = str(cookie_file)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.extract_info(url, download=True)
            for f in work_dir.glob("vis_bili.*"):
                if f.suffix.lower() in (".mp4", ".mkv", ".webm", ".flv", ".m4s") and f.stat().st_size > 5000:
                    return f
        except Exception:
            pass
        return None

    def _media_cache_path(self, vid: str) -> Path | None:
        clean_vid = re.sub(r"[^0-9A-Za-z_-]", "", str(vid or "").strip())
        if not clean_vid:
            return None
        cache_dir = Path(self.store.data_dir) / "media_evidence_cache"
        return cache_dir / f"{clean_vid}.json"

    def load_media_evidence_cache(self, vid: str) -> dict[str, Any] | None:
        """读取持久化的转写 + OCR + 视觉证据缓存，改规则时无需重跑下载和 Whisper。"""
        p = self._media_cache_path(vid)
        if not p or not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (data.get("spoken_transcript") or data.get("burned_in_ocr") or data.get("description")):
                return data
        except Exception:
            return None
        return None

    def save_media_evidence_cache(self, vid: str, payload: dict[str, Any]) -> None:
        """持久化转写 + OCR + 视觉证据缓存（绝不含 Cookie / 凭据）。"""
        p = self._media_cache_path(vid)
        if not p:
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def extract_from_url(
        self,
        raw_input: str,
        champion_id_hint: str = "",
        llm_config: dict[str, str] | None = None,
        on_progress: Callable[[str], None] | None = None,
        use_local_llm: bool = True,
        use_media_cache: bool = True,
        media_url_hint: str = "",
    ) -> VideoExtractionResult:
        """端到端：视频链接 → 媒体证据缓存 / (字幕/ASR + 关键帧硬字幕OCR/贴图/HUD) + 本机Gemini闭集语义核验。"""
        url, platform, vid = normalize_video_input(raw_input)
        if not url:
            return VideoExtractionResult(ok=False, source_url="", error="请输入有效的 B 站 BV 号、视频链接或抖音分享口令")

        cached_ev = self.load_media_evidence_cache(vid) if (use_media_cache and vid) else None
        if cached_ev is not None:
            eff_llm = llm_config if llm_config is not None else (discover_local_gemini_config() if use_local_llm else None)
            if use_local_llm and not eff_llm:
                return VideoExtractionResult(
                    ok=False,
                    source_url=str(cached_ev.get("source_url") or url),
                    platform=str(cached_ev.get("platform") or platform),
                    video_id=str(cached_ev.get("video_id") or vid),
                    title=str(cached_ev.get("title") or ""),
                    champion_id=champion_id_hint,
                    error="未检测到可用 LLM 服务，已拒收并标记为可重试（禁止静默降级到正则）",
                    error_code="llm_unavailable",
                    retryable=True,
                )
            if on_progress:
                on_progress("命中转写与OCR媒体缓存，直接重跑语义判定...")
            return self.analyze_text(
                title=str(cached_ev.get("title") or ""),
                transcript=str(cached_ev.get("spoken_transcript") or cached_ev.get("transcript_text") or ""),
                description=str(cached_ev.get("description") or ""),
                author_notes=str(cached_ev.get("author_notes") or ""),
                spoken_transcript=str(cached_ev.get("spoken_transcript") or cached_ev.get("transcript_text") or ""),
                transcribed_duration_sec=float(cached_ev.get("transcribed_duration_sec") or 0.0),
                champion_id_hint=champion_id_hint,
                source_url=str(cached_ev.get("source_url") or url),
                platform=str(cached_ev.get("platform") or platform),
                video_id=str(cached_ev.get("video_id") or vid),
                author=str(cached_ev.get("author") or ""),
                views=int(cached_ev.get("views") or 0),
                duration_sec=int(cached_ev.get("duration_sec") or 0),
                transcript_source=str(cached_ev.get("transcript_source") or "cache"),
                visual_item_ids=list(cached_ev.get("visual_item_ids") or []),
                hud_item_ids=list(cached_ev.get("hud_item_ids") or []),
                burned_in_ocr=str(cached_ev.get("burned_in_ocr") or ""),
                llm_config=eff_llm,
            )

        rt = has_video_extractor_runtime()
        if not rt["yt_dlp"]:
            return VideoExtractionResult(ok=False, source_url=url, error="缺少 yt-dlp 依赖，请先运行 pip install yt-dlp")

        bili_meta = _fetch_bili_api_meta(vid) if vid.startswith("BV") else {}
        pre_title = str(bili_meta.get("title") or "")
        pre_author = str((bili_meta.get("owner") or {}).get("name") or "")
        pre_pubdate = int(bili_meta.get("pubdate") or 0)
        if pre_pubdate and pre_pubdate < 1735689600:
            return VideoExtractionResult(
                ok=False,
                source_url=url,
                platform=platform,
                video_id=vid,
                title=pre_title,
                author=pre_author,
                error=f"已前置拦截海克斯大乱斗上线前(2025年前)的旧版大乱斗/峡谷视频：{pre_title[:40]}",
            )
        if pre_title and (_MULTI_OVERVIEW_BAN_RE.search(pre_title) or _PRO_CLIP_TITLE_BAN_RE.search(pre_title)):
            return VideoExtractionResult(
                ok=False,
                source_url=url,
                platform=platform,
                video_id=vid,
                title=pre_title,
                author=pre_author,
                error=f"已前置拦截非单英雄出装教学视频：{pre_title[:40]}",
            )
        if pre_author and (pre_author in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(pre_author)):
            return VideoExtractionResult(
                ok=False,
                source_url=url,
                platform=platform,
                video_id=vid,
                title=pre_title,
                author=pre_author,
                error=f"已前置拦截非专职出装账号：{pre_author}",
            )
        visual_item_ids: list[str] = []
        hud_item_ids: list[str] = []
        burned_in_ocr = ""

        with tempfile.TemporaryDirectory(prefix="dxskin_vid_") as td:
            work_dir = Path(td)
            try:
                meta, sub_text, audio_path = self._download_audio_or_subtitle(
                    url, work_dir, on_progress=on_progress, media_url_hint=media_url_hint
                )
            except Exception as exc:
                return VideoExtractionResult(
                    ok=False,
                    source_url=url,
                    platform=platform,
                    video_id=vid,
                    error=f"拉取视频音频/字幕失败：{exc}",
                )

            title = str(meta.get("title") or bili_meta.get("title") or "")
            desc = str(meta.get("description") or bili_meta.get("desc") or "")
            author = str(meta.get("uploader") or (bili_meta.get("owner") or {}).get("name") or "")
            views = int(meta.get("view_count") or (bili_meta.get("stat") or {}).get("view") or 0)
            duration = int(meta.get("duration") or bili_meta.get("duration") or 0)
            vid_final = vid or str(meta.get("id") or "")
            aid_val = meta.get("aid") or bili_meta.get("aid") or ""
            owner_mid_val = meta.get("owner_mid") or ((bili_meta.get("owner") or {}).get("mid")) or ""
            author_notes = _fetch_bili_author_notes(aid_val, owner_mid_val) if aid_val else ""

            spoken_asr = ""
            trans_dur_sec = 0.0
            if audio_path is not None and rt["faster_whisper"]:
                try:
                    spoken_asr, trans_dur_sec = self._transcribe_audio_full(audio_path, on_progress=on_progress)
                except Exception as exc:
                    if not sub_text:
                        return VideoExtractionResult(
                            ok=False,
                            source_url=url,
                            platform=platform,
                            video_id=vid_final,
                            title=title,
                            error=f"本地全片口播转写失败：{exc}",
                        )
            elif (not sub_text) and audio_path is not None and (not rt["faster_whisper"]):
                return VideoExtractionResult(
                    ok=False,
                    source_url=url,
                    platform=platform,
                    video_id=vid_final,
                    title=title,
                    error="缺少 faster-whisper 依赖，无法对视频进行全片口播转写",
                )

            # 合并「0:00~片尾完整热词口播转写」与「平台带时间戳字幕」双轨互补
            if spoken_asr and sub_text:
                transcript = f"{spoken_asr}\n--- 平台字幕补充 ---\n{normalize_spoken_gaming_text(sub_text)}"
                transcript_source = "asr+subtitle"
            elif spoken_asr:
                transcript = spoken_asr
                transcript_source = "asr"
            elif sub_text:
                transcript = normalize_spoken_gaming_text(sub_text)
                transcript_source = "subtitle"
                trans_dur_sec = float(duration or 0.0)
            else:
                transcript = ""
                transcript_source = "metadata_only"

            # 强制对双平台视频（B站 + 抖音）执行全片关键帧高清 RapidOCR 硬字幕 + 贴图/底部时间轴 HUD 核验
            vis_target_path: Path | None = None
            if audio_path is not None and audio_path.suffix.lower() in (".mp4", ".mkv", ".webm", ".flv"):
                vis_target_path = audio_path
            elif vid_final.startswith("BV") and 0 < duration <= 900:
                vis_target_path = self._download_bili_lowres_video_for_visual(url, work_dir)

            if vis_target_path is not None:
                if on_progress:
                    on_progress("正在提取全片高清硬字幕 RapidOCR 与对局时间轴 HUD 装备栏...")
                kf_count = 20 if duration >= 120 else 14
                ocr_text, vis_ids, _vis_names, hud_ids, _hud_names = self._inspect_video_keyframes(
                    vis_target_path, work_dir, max_frames=kf_count, duration_sec=duration
                )
                if ocr_text:
                    burned_in_ocr = ocr_text
                    if "ocr" not in transcript_source:
                        transcript_source = f"{transcript_source}+ocr" if transcript_source != "metadata_only" else "ocr"
                if vis_ids:
                    visual_item_ids = vis_ids
                    if "icon" not in transcript_source:
                        transcript_source = f"{transcript_source}+icon"
                if hud_ids:
                    hud_item_ids = hud_ids
                    if "hud" not in transcript_source:
                        transcript_source = f"{transcript_source}+hud"

        if use_media_cache and vid_final and (transcript or burned_in_ocr or desc):
            self.save_media_evidence_cache(
                vid_final,
                {
                    "video_id": vid_final,
                    "source_url": url,
                    "platform": platform,
                    "title": title,
                    "author": author,
                    "views": views,
                    "duration_sec": duration,
                    "description": desc,
                    "author_notes": author_notes,
                    "spoken_transcript": transcript,
                    "transcribed_duration_sec": round(float(trans_dur_sec or 0.0), 1),
                    "transcript_source": transcript_source,
                    "burned_in_ocr": burned_in_ocr,
                    "visual_item_ids": list(visual_item_ids),
                    "hud_item_ids": list(hud_item_ids),
                },
            )

        eff_llm = llm_config if llm_config is not None else (discover_local_gemini_config() if use_local_llm else None)
        if use_local_llm and not eff_llm:
            return VideoExtractionResult(
                ok=False,
                source_url=url,
                platform=platform,
                video_id=vid_final,
                title=title,
                champion_id=champion_id_hint,
                error="未检测到可用 LLM 服务，已拒收并标记为可重试（禁止静默降级到正则）",
                error_code="llm_unavailable",
                retryable=True,
            )

        if on_progress:
            on_progress("正在执行全片口播+四源二分语义核验..." if eff_llm else "正在对照国服装备/海克斯库结构化提取...")

        return self.analyze_text(
            title=title,
            transcript=transcript,
            description=desc,
            author_notes=author_notes,
            spoken_transcript=transcript,
            transcribed_duration_sec=trans_dur_sec,
            champion_id_hint=champion_id_hint,
            source_url=url,
            platform=platform,
            video_id=vid_final,
            author=author,
            views=views,
            duration_sec=duration,
            transcript_source=transcript_source,
            visual_item_ids=visual_item_ids,
            hud_item_ids=hud_item_ids,
            burned_in_ocr=burned_in_ocr,
            llm_config=eff_llm,
        )

    def fetch_bili_full_spoken_and_meta(self, bvid: str) -> dict[str, Any]:
        """轻量级获取 B站视频 0:00~片尾完整口播文本 + 简介 + UP主置顶首评（仅当无完整中文字幕时才按限速流拉取纯音轨转写，免重复下载整段视频流）。"""
        import yt_dlp  # type: ignore

        bvid = str(bvid or "").strip()
        if not bvid.startswith("BV"):
            return {"ok": False, "error": "invalid_bvid"}
        bili_ck = build_cookie_header_for_domain(self.store.data_dir, "bilibili.com")
        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        hdr = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
            "Cookie": bili_ck,
        }
        try:
            v_req = urllib.request.Request(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=hdr)
            with direct_opener.open(v_req, timeout=8) as vr:
                v_data = (json.loads(vr.read().decode("utf-8", "replace")).get("data") or {})
        except Exception as exc:
            return {"ok": False, "error": f"view_api_err:{exc}"}

        pubdate = int(v_data.get("pubdate") or 0)
        title = str(v_data.get("title") or "")
        if pubdate and pubdate < 1735689600:
            return {"ok": False, "pre_2025": True, "error": f"pre_2025:{title[:30]}"}
        if title and (_MULTI_OVERVIEW_BAN_RE.search(title) or _PRO_CLIP_TITLE_BAN_RE.search(title)):
            return {"ok": False, "banned": True, "error": f"banned_title:{title[:30]}"}

        desc = str(v_data.get("desc") or "")
        aid = v_data.get("aid") or ""
        owner_mid = str((v_data.get("owner") or {}).get("mid") or "")
        author = str((v_data.get("owner") or {}).get("name") or "")
        duration = int(v_data.get("duration") or 0)
        views = int((v_data.get("stat") or {}).get("view") or 0)
        author_notes = _fetch_bili_author_notes(aid, owner_mid) if aid else ""

        sub_text = ""
        sub_end_sec = 0.0
        v_cid = v_data.get("cid")
        if v_cid and bili_ck:
            try:
                p_req = urllib.request.Request(f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={v_cid}", headers=hdr)
                with direct_opener.open(p_req, timeout=8) as pr:
                    p_obj = json.loads(pr.read().decode("utf-8", "replace"))
                subs = ((p_obj.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
                zh_subs = [
                    s for s in subs
                    if "zh" in str(s.get("lan") or "").lower() or "中文" in str(s.get("lan_doc") or "")
                ]
                if zh_subs:
                    surl = str(zh_subs[0].get("subtitle_url") or "")
                    if surl.startswith("//"):
                        surl = "https:" + surl
                    if surl.startswith("http"):
                        with direct_opener.open(urllib.request.Request(surl, headers=hdr), timeout=8) as sr:
                            s_obj = json.loads(sr.read().decode("utf-8", "replace"))
                        sub_chunks: list[str] = []
                        for it in (s_obj.get("body") or []):
                            c_txt = str(it.get("content") or "").strip()
                            if not c_txt:
                                continue
                            sec_f = int(float(it.get("from") or 0.0))
                            sec_to = float(it.get("to") or sec_f)
                            if sec_to > sub_end_sec:
                                sub_end_sec = sec_to
                            sub_chunks.append(f"[{sec_f // 60:02d}:{sec_f % 60:02d}] {c_txt}")
                        if sub_chunks:
                            sub_text = normalize_spoken_gaming_text("\n".join(sub_chunks))
            except Exception:
                pass

        asr_text = ""
        trans_dur = float(duration) if sub_text else 0.0
        # 若平台无中文字幕或字幕覆盖不足全片 65%，自动下载紧凑纯音轨执行 0:00~片尾完整 Whisper 转写
        need_audio_asr = (not sub_text) or (duration > 40 and sub_end_sec < duration * 0.65)
        if need_audio_asr and 0 < duration <= 900:
            with tempfile.TemporaryDirectory(prefix="dxskin_aud_") as td:
                wd = Path(td)
                opts: dict[str, Any] = {
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                    "proxy": "",
                    "socket_timeout": 18,
                    "retries": 2,
                    "format": "worstaudio[ext=m4a]/worstaudio/bestaudio[filesize<12M]/worst",
                    "outtmpl": str(wd / "aud.%(ext)s"),
                }
                if is_lol_game_active():
                    opts["ratelimit"] = 600_000
                ck_p = get_auth_cookie_path(self.store.data_dir)
                if ck_p.exists() and ck_p.stat().st_size > 20:
                    opts["cookiefile"] = str(ck_p)
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        ydl.extract_info(f"https://www.bilibili.com/video/{bvid}", download=True)
                    for f in wd.glob("aud.*"):
                        if f.stat().st_size > 2000:
                            asr_text, trans_dur = self._transcribe_audio_full(f)
                            break
                except Exception:
                    pass

        merged_spoken = (
            f"{asr_text}\n--- 平台字幕补充 ---\n{sub_text}"
            if (asr_text and sub_text)
            else (asr_text or sub_text)
        )
        return {
            "ok": True,
            "title": title,
            "description": desc,
            "author_notes": author_notes,
            "author": author,
            "duration_sec": duration,
            "views": views,
            "spoken_transcript": merged_spoken,
            "transcribed_duration_sec": max(trans_dur, round(sub_end_sec, 1)),
            "used_asr": bool(asr_text),
            "used_sub": bool(sub_text),
        }

    def _load_verified_creator_index(self) -> tuple[set[str], set[str]]:
        """加载 creator_pool.json 中已核验专职出装博主的 (B站 UID 集合, 博主昵称集合)。"""
        cached = getattr(self, "_verified_creator_idx", None)
        if cached is not None:
            return cached
        mids: set[str] = set()
        names: set[str] = set()
        pool_path = Path(self.store.data_dir) / "creator_pool.json"
        if pool_path.exists():
            try:
                cfg = json.loads(pool_path.read_text(encoding="utf-8"))
                for c in (cfg.get("creators") or []):
                    if not c.get("enabled", True):
                        continue
                    uid_s = str(c.get("uid") or "").strip()
                    nm_s = str(c.get("name") or "").strip()
                    if uid_s.isdigit():
                        mids.add(uid_s)
                    if nm_s:
                        names.add(nm_s)
            except Exception:
                pass
        self._verified_creator_idx = (mids, names)
        return mids, names

    _HERO_SIGNATURE_PLAYSTYLE_QUERIES: dict[str, tuple[str, ...]] = {
        "41": ("海克斯大乱斗 船长 居家办公", "海克斯大乱斗 船长 AP 出装"),
        "23": ("海克斯大乱斗 蛮王 大法师 出装", "海克斯大乱斗 蛮王 心之钢"),
        "22": ("海克斯大乱斗 寒冰 居家办公", "海克斯大乱斗 寒冰 踢踏舞"),
        "30": ("海克斯大乱斗 死歌 居家办公", "海克斯大乱斗 死歌 终极刷新"),
        "222": ("海克斯大乱斗 金克丝 AP", "海克斯大乱斗 金克丝 夹子", "海克斯大乱斗 金克丝 大法师"),
        "81": ("海克斯大乱斗 EZ 居家办公", "海克斯大乱斗 EZ 回归基本功"),
        "17": ("海克斯大乱斗 提莫 虚幻武器", "海克斯大乱斗 提莫 踢踏舞"),
        "145": ("海克斯大乱斗 卡莎 小蜜蜂", "海克斯大乱斗 卡莎 AP"),
        "157": ("海克斯大乱斗 亚索 双刀流", "海克斯大乱斗 亚索 AP"),
        "54": ("海克斯大乱斗 石头人 AP", "海克斯大乱斗 石头人 心之钢"),
        "21": ("海克斯大乱斗 女枪 AP",),
        "35": ("海克斯大乱斗 小丑 AP",),
        "55": ("海克斯大乱斗 卡特 虚幻武器", "海克斯大乱斗 卡特 大法师"),
        "75": ("海克斯大乱斗 狗头 AP", "海克斯大乱斗 狗头 叠角龙"),
        "8": ("海克斯大乱斗 吸血鬼 虚幻武器",),
        "11": ("海克斯大乱斗 剑圣 虚幻武器", "海克斯大乱斗 剑圣 踢踏舞"),
        "24": ("海克斯大乱斗 武器 珠光护手", "海克斯大乱斗 武器 坦克引擎"),
    }

    def search_hero_teaching_videos(
        self,
        champion_id: int | str,
        limit: int = 8,
        min_followers: int = 45000,
        min_play: int = 15000,
        relaxed_for_niche: bool = False,
    ) -> list[dict[str, Any]]:
        """在 B 站精准检索指定英雄【专门讲出装】的头部教学视频（剔除泛娱乐/集锦/切片/多英雄一图流，支持多页与同符文多博主全收录）。"""
        cid = str(champion_id)
        champ = self.store.champions.get(cid) or {}
        cname = str(champ.get("name") or "")
        if not cname:
            return []

        nick = next((k for k, v in _CN_CHAMP_NICKNAMES.items() if v == cname and not k.isascii()), cname)
        sig_queries = list(self._HERO_SIGNATURE_PLAYSTYLE_QUERIES.get(cid) or ())
        queries = [
            *sig_queries,
            f"海克斯大乱斗 {nick} 出装",
            f"海克斯大乱斗 {nick} 教学",
            f"海克斯大乱斗 {nick} 焚诀",
            f"海克斯大乱斗 {nick}",
            f"海斗 {nick} 出装",
        ]
        if cname != nick:
            queries.append(f"海克斯大乱斗 {cname} 出装")
        bili_cookie_hdr = build_cookie_header_for_domain(self.store.data_dir, "bilibili.com")
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://search.bilibili.com/",
            "Cookie": bili_cookie_hdr or "buvid3=00000000-0000-0000-0000-000000000000infoc;",
        }
        verified_mids, verified_names = self._load_verified_creator_index()
        seen_bv: set[str] = set()
        candidates: list[dict[str, Any]] = []
        aug_or_teach_re = re.compile(
            r"(出装|教学|攻略|焚诀|焚决|路线|加点|原理|套路|玩法|思路|核心装|搭配|"
            r"大法师|居家办公|无限|踢踏舞|心之钢|珠光|虚幻武器|牙仙子|回归基本功|双刀|炼狱|尤里卡|纯粹)"
        )

        import time as _time

        fans_cache: dict[str, int] = getattr(self, "_bili_fans_cache", {})
        self._bili_fans_cache = fans_cache
        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _get_fans(mid_s: str) -> int:
            if not mid_s:
                return 0
            if mid_s in fans_cache:
                return fans_cache[mid_s]
            try:
                f_req = urllib.request.Request(f"https://api.bilibili.com/x/relation/stat?vmid={mid_s}", headers=headers)
                with direct_opener.open(f_req, timeout=6) as fr:
                    fd = json.loads(fr.read().decode("utf-8", "replace"))
                val = int((fd.get("data") or {}).get("follower") or 0)
                fans_cache[mid_s] = val
                return val
            except Exception:
                return 0

        pages_to_scan = (1, 2) if limit >= 10 else (1,)
        order_modes = ("totalrank", "click") if relaxed_for_niche else ("click",)
        for q_idx, kw in enumerate(queries):
            if q_idx > 0:
                if q_idx >= len(sig_queries) + 2 and len(candidates) >= limit + 4:
                    break
                _time.sleep(0.25)
            for ord_mode in order_modes:
                if ord_mode == "click" and len(candidates) >= limit + 2 and q_idx >= len(sig_queries):
                    continue
                for pg_no in pages_to_scan:
                    if pg_no > 1 and (ord_mode != "totalrank" or q_idx >= len(sig_queries) + 1 or len(candidates) >= limit + 4):
                        break
                    url = (
                        "https://api.bilibili.com/x/web-interface/search/type"
                        f"?search_type=video&order={ord_mode}&page={pg_no}&page_size=40&keyword="
                        + urllib.parse.quote(kw)
                    )
                    try:
                        req = urllib.request.Request(url, headers=headers)
                        with direct_opener.open(req, timeout=10) as resp:
                            data = json.loads(resp.read().decode("utf-8", "replace"))
                        if int(data.get("code") or 0) != 0:
                            _time.sleep(1.2)
                            continue
                        for it in ((data.get("data") or {}).get("result") or []):
                            bvid = str(it.get("bvid") or "").strip()
                            if not bvid or bvid in seen_bv:
                                continue
                            pub_ts = int(it.get("pubdate") or 0)
                            if pub_ts and pub_ts < 1735689600:
                                continue
                            author_name = str(it.get("author") or "").strip()
                            if author_name in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(author_name):
                                continue
                            title = re.sub(r"<[^>]+>", "", str(it.get("title") or "")).strip()
                            desc = re.sub(r"<[^>]+>", "", str(it.get("description") or "")).strip()
                            if _MULTI_OVERVIEW_BAN_RE.search(title) or _PRO_CLIP_TITLE_BAN_RE.search(title):
                                continue
                            title_cids = self._count_distinct_champions_in_title(title)
                            if len(title_cids) >= 2:
                                continue
                            # 严禁串英雄：标题必须真实指向当前目标英雄 cid（绝不靠搜索词把别的英雄视频塞给冷门英雄）
                            if title_cids and cid not in title_cids:
                                continue
                            if (not title_cids) and (nick not in title and cname not in title):
                                continue
                            if not any(k in (title + desc) for k in ("海克斯大乱斗", "海斗", "符文大乱斗", "大乱斗")):
                                continue
                            mid_s = str(it.get("mid") or "").strip()
                            is_pool_teacher = (mid_s in verified_mids) or (author_name in verified_names)
                            if not is_pool_teacher and not aug_or_teach_re.search(title + " " + desc):
                                continue
                            play = int(it.get("play") or 0)
                            if play < 2000:
                                continue
                            fans = _get_fans(mid_s) if (min_followers > 0 or is_pool_teacher) else 0
                            if min_followers > 0 and not is_pool_teacher:
                                # 专职出装博主门槛：20W+大粉播放>=2000；4.5W+垂直教学博主播放>=1.5万；3.5W+专职爆款教学播放>=8万；
                                # 冷门/补量模式阶梯放宽至 1.5W+垂直教学(播>=3000) 或 专职出装标题(播>=1万)，同符文不同博主全部收录
                                is_super_head = fans >= 200000 and play >= 2000 and bool(_BUILD_TEACH_CUE_RE.search(title + " " + desc))
                                is_vertical_teacher = fans >= min_followers and play >= min_play
                                is_viral_teacher = fans >= 35000 and play >= 80000 and bool(_BUILD_TEACH_CUE_RE.search(title))
                                is_niche_teacher = (
                                    relaxed_for_niche
                                    and bool(_BUILD_TEACH_CUE_RE.search(title) or aug_or_teach_re.search(title))
                                    and ((fans >= 15000 and play >= 3000) or (play >= 10000 and fans >= 5000))
                                )
                                if not (is_super_head or is_vertical_teacher or is_viral_teacher or is_niche_teacher):
                                    continue
                            elif not is_pool_teacher and play < min_play:
                                continue
                            dur_str = str(it.get("duration") or "0:0")
                            dur_sec = 0
                            try:
                                p = [int(x) for x in dur_str.split(":")]
                                dur_sec = p[0] * 60 + p[1] if len(p) == 2 else (p[0] * 3600 + p[1] * 60 + p[2] if len(p) == 3 else 0)
                            except Exception:
                                dur_sec = 0
                            if dur_sec > 900:
                                continue
                            pool_boost = 2.6 if is_pool_teacher else (1.9 if fans >= 200000 else (1.5 if fans >= 100000 else 1.2))
                            teach_boost = 2.2 if _BUILD_TEACH_CUE_RE.search(title) else 1.2
                            score = play * pool_boost * teach_boost * (1.4 if 35 <= dur_sec <= 600 else 0.75)
                            seen_bv.add(bvid)
                            candidates.append({
                                "bvid": bvid,
                                "mid": mid_s,
                                "fans": fans,
                                "url": f"https://www.bilibili.com/video/{bvid}",
                                "title": title,
                                "author": author_name,
                                "play": play,
                                "duration_sec": dur_sec,
                                "score": score,
                            })
                    except Exception:
                        continue

        candidates.sort(key=lambda x: -x["score"])
        return candidates[:limit]

    def fetch_creator_channel_videos(
        self,
        creator: dict[str, Any],
        max_videos: int = 15,
        prefetched_raw_entries: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """直接拉取单个专职出装头部博主主页最新投稿列表（支持 B站/抖音主页 URL，自动剔除多英雄盘点与一图流）。"""
        import time as _time
        import yt_dlp  # type: ignore

        ch_url = str(creator.get("channel_url") or "").strip()
        if not ch_url:
            return []
        c_name_chk = str(creator.get("name") or "").strip()
        if c_name_chk in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(c_name_chk):
            return []

        raw_entries: list[dict[str, Any]] = []
        if prefetched_raw_entries is not None:
            raw_entries = list(prefetched_raw_entries)
        elif "douyin.com" in ch_url.lower():
            from .mayhem_douyin_helper import fetch_douyin_user_videos_subprocess

            raw_entries = fetch_douyin_user_videos_subprocess(
                ch_url, self.store.data_dir, max_videos=max_videos
            )
        else:
            opts: dict[str, Any] = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "playlistend": max_videos,
                "socket_timeout": 20,
                "proxy": "",
            }
            cookie_file = get_auth_cookie_path(self.store.data_dir)
            if cookie_file.exists() and cookie_file.stat().st_size > 20:
                opts["cookiefile"] = str(cookie_file)
            elif self.cookies_from_browser:
                opts["cookiesfrombrowser"] = (self.cookies_from_browser,)

            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(ch_url, download=False) or {}
                    raw_entries = list(info.get("entries") or [])
            except Exception:
                return []

        creator_fans_val = int(creator.get("fans") or 0)
        out: list[dict[str, Any]] = []
        for e in raw_entries[:max_videos]:
            vid = str(e.get("id") or "").strip()
            vurl = str(e.get("url") or "").strip()
            title = str(e.get("title") or "").strip()
            views = int(e.get("view_count") or 0)
            dur = int(e.get("duration") or 0)

            if vid.startswith("BV"):
                vurl = f"https://www.bilibili.com/video/{vid}"
                if not title or title == "None":
                    bm = _fetch_bili_api_meta(vid, timeout=8.0)
                    title = str(bm.get("title") or "")
                    views = int((bm.get("stat") or {}).get("view") or views)
                    dur = int(bm.get("duration") or dur)
                    _time.sleep(0.2)

            if not title or _MULTI_OVERVIEW_BAN_RE.search(title) or _PRO_CLIP_TITLE_BAN_RE.search(title):
                continue
            # 剔除兼做召唤师峡谷攻略的博主主页里的峡谷非大乱斗视频（如“上单冥火薇恩”“打野塞恩”）
            if _SR_ONLY_TITLE_RE.search(title) and not _ARAM_MODE_HINT_RE.search(title):
                continue
            title_cids = self._count_distinct_champions_in_title(title)
            if len(title_cids) >= 2:
                continue
            cid = self._detect_champion(title, "")
            if not cid:
                continue
            out.append({
                "creator_id": str(creator.get("id") or ""),
                "creator_name": c_name_chk,
                "creator_fans": creator_fans_val,
                "platform": str(creator.get("platform") or "B站"),
                "priority": int(creator.get("priority") or 5),
                "video_id": vid,
                "url": vurl,
                "title": title,
                "views": views,
                "duration_sec": dur,
                "champion_id": cid,
                "champion_name": str((self.store.champions.get(cid) or {}).get("name") or cid),
            })
        return out


def _extract_prerequisite_tags(core_augments: list[str], title: str = "", transcript: str = "") -> list[str]:
    """提取方案关键前提标签（严格区分有无纯粹主义者、回归基本功、居家办公、法转物/物转法、大法师等）。"""
    augs_s = " ".join(core_augments or [])
    full_s = f"{title} {augs_s} {(transcript or '')[:500]}"
    tags: list[str] = []
    purist_names = [a for a in (core_augments or []) if "纯粹主义者" in a]
    if purist_names:
        tags.append(f"⚡ 需{purist_names[0]}")
    elif "纯粹主义者" in full_s or "纯粹术师" in full_s:
        tags.append("⚡ 需纯粹主义者")
    else:
        tags.append("✓ 无纯粹主义可用")

    if "回归基本功" in augs_s or "回归基本功" in title:
        tags.append("🚫 回归基本功(禁R)")
    if "作弊：我能回城" in augs_s or "居家办公" in title:
        tags.append("🏠 居家办公")
    if any(k in augs_s or k in title for k in ("魔法转物理", "物理转魔法", "物理转法术", "魔转物", "物转法")):
        tags.append("🔮 需法转物/物转法")
    if "大法师" in augs_s:
        tags.append("🧙 大法师体系")
    if "虚幻武器" in augs_s:
        tags.append("🗡️ 虚幻武器")
    if "踢踏舞" in augs_s:
        tags.append("💃 踢踏舞")
    if "牙仙子" in augs_s:
        tags.append("🦷 牙仙子")
    if "珠光护手" in augs_s:
        tags.append("💎 珠光法爆")
    return tags


_HYBRID_CHAMP_IDS: set[str] = {
    "145", "10", "24", "81", "55", "17", "4", "110", "42", "35", "29",
    "102", "77", "106", "23", "41", "22", "84", "67", "96", "5", "48", "131",
}
_PURE_AP_ITEMS: set[str] = {"3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157", "4628", "4629", "3116", "3100", "3020", "3165", "4646"}
_PURE_AD_ITEMS: set[str] = {"3031", "6676", "3036", "3032", "3094", "3046", "3006", "6333", "3142", "6696", "6694", "3814", "6698", "6699", "6610", "3074", "3071", "3161", "3053", "3078", "6675", "6673"}


def _clean_cross_contaminated_items(
    item_ids: list[str],
    champion_id: str,
    core_augments: list[str],
    title: str,
) -> list[str]:
    """AP/AD 装备防串味自检：非双修/法转物/物转法/大法师/虚幻武器场景下，剔除孤立串味单件。"""
    if len(item_ids) < 2:
        return item_ids
    text = f"{title} {' '.join(core_augments or [])}"
    allow_hybrid = (
        str(champion_id) in _HYBRID_CHAMP_IDS
        or any(k in text for k in ("魔法转物理", "物理转魔法", "物理转法术", "魔转物", "物转法", "大法师", "虚幻武器", "双修", "混伤", "AP", "ap", "法爆"))
    )
    if allow_hybrid:
        return item_ids
    ap_hits = [i for i in item_ids if i in _PURE_AP_ITEMS]
    ad_hits = [i for i in item_ids if i in _PURE_AD_ITEMS]
    if len(ad_hits) >= 2 and len(ap_hits) == 1:
        return [i for i in item_ids if i not in _PURE_AP_ITEMS]
    if len(ap_hits) >= 2 and len(ad_hits) == 1:
        return [i for i in item_ids if i not in _PURE_AD_ITEMS]
    return item_ids


def ensure_unique_playstyle_name(base_name: str, author: str, used_names: set[str]) -> str:
    """确保同英雄下多张独立流派卡名称永不重复（同流派不同博主/不同视频均可共存且标题清晰区分）。"""
    clean_base = (base_name or "实证套路").strip()
    if clean_base not in used_names:
        used_names.add(clean_base)
        return clean_base
    short_author = re.sub(r"[（(].*?[)）]", "", (author or "博主")).strip()[:8] or "博主"
    cand = f"{clean_base}（{short_author}）"
    if cand not in used_names:
        used_names.add(cand)
        return cand
    seq = 2
    while True:
        cand_n = f"{clean_base}（{short_author}·#{seq}）"
        if cand_n not in used_names:
            used_names.add(cand_n)
            return cand_n
        seq += 1


def _spoken_char_trigrams(text: str) -> set[str]:
    """剥离时间戳与标点后提取字符 3-gram 集合，用于跨平台口播相似度去重。"""
    s = re.sub(r"\[\d{2}:\d{2}\]", "", str(text or ""))
    s = re.sub(r"--- 平台字幕补充 ---.*", "", s, flags=re.S)
    s = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", s).lower()
    if len(s) < 24:
        return set()
    return {s[i : i + 3] for i in range(len(s) - 2)}


def _spoken_jaccard_similarity(g1: set[str], g2: set[str]) -> float:
    if not g1 or not g2:
        return 0.0
    inter = len(g1 & g2)
    union = len(g1 | g2)
    return (inter / union) if union > 0 else 0.0


def _passes_single_core_alternative_gate(r: VideoExtractionResult) -> bool:
    """单核心装替代门槛：只有 1 件核心装时，必须同时具备明确适配符文 + 口播证据（或明确可选补装 + 口播语境）。"""
    if len(r.core_item_ids) >= 2:
        return True
    if len(r.core_item_ids) != 1:
        return False
    if not r.core_augments:
        return False
    spoken = str(r.spoken_transcript or r.transcript_text or "")
    has_spoken_cue = bool(spoken.strip()) and bool(_BUILD_TEACH_CUE_RE.search(spoken))
    has_quote_or_sit = bool(r.evidence_quotes) or bool(r.situational_options)
    return has_spoken_cue and has_quote_or_sit


def build_creator_playstyle_entries(
    extractions: list[VideoExtractionResult],
    existing_names: set[str] | None = None,
    dedupe_by_signature: bool = False,
) -> list[dict[str, Any]]:
    """按【每条原视频（及按时间段拆出的独立流派）独立成卡】构建专职出装方案。

    核心规则：
      1. 彻底拦截纯搬运/切片/金铲铲/云顶/一图流；标题或昵称命中“搞笑/英雄池/盘点”等软风险词仅降权，不硬拒绝；
      2. 准入门槛：需 >=1 个明确成型符文，且满足 >=2 件必出核心装，或通过「单核心装替代门槛」（1 件核心装 + 明确适配符文 + 口播证据）；
      3. 单视频按时间段拆出的多流派（extra_builds）各自独立成卡，带 timeRange 与 evidenceQuotes 防止串装；
      4. 取消符文 4 个上限并分层保存 coreAugments（成型必需）+ optionalAugments（拿到也不错）。
    """
    expanded: list[tuple[VideoExtractionResult, str]] = []
    for r in extractions:
        if not r.ok:
            continue
        expanded.append((r, ""))
        for b_idx, eb in enumerate(getattr(r, "extra_builds", None) or [], 2):
            if not isinstance(eb, dict):
                continue
            sub_r = VideoExtractionResult(
                ok=True,
                source_url=r.source_url,
                platform=r.platform,
                video_id=r.video_id,
                title=r.title,
                author=r.author,
                creator_fans=r.creator_fans,
                views=r.views,
                duration_sec=r.duration_sec,
                transcript_source=r.transcript_source,
                transcript_text=r.transcript_text,
                spoken_transcript=r.spoken_transcript,
                transcribed_duration_sec=r.transcribed_duration_sec,
                champion_id=r.champion_id,
                champion_name=r.champion_name,
                style_name=str(eb.get("style_name") or ""),
                core_augments=list(eb.get("core_augments") or []),
                optional_augments=list(eb.get("optional_augments") or []),
                required_augment_groups=[list(g) for g in (eb.get("required_augment_groups") or [])],
                augment_condition_text=str(eb.get("augment_condition_text") or ""),
                core_item_ids=list(eb.get("core_item_ids") or []),
                core_item_names=list(eb.get("core_item_names") or []),
                situational_options=list(eb.get("situational_options") or []),
                core_stage_note=str(eb.get("core_stage_note") or ""),
                skill_order=str(eb.get("skill_order") or ""),
                skill_tip=str(eb.get("skill_tip") or ""),
                evidence_quotes=list(eb.get("evidence_quotes") or []),
                time_range=str(eb.get("time_range") or ""),
                risk_flags=list(getattr(r, "risk_flags", None) or []) + (
                    ["role:" + str(eb.get("role") or "").strip().removeprefix("role:")]
                    if str(eb.get("role") or "").strip().startswith("role:") else []
                ),
                core_slot_choices=list(eb.get("core_slot_choices") or []),
                conditional_build_orders=list(eb.get("conditional_build_orders") or []),
                order_incomplete=bool(eb.get("order_incomplete")),
                is_universal_route=bool(eb.get("is_universal_route")) or str(eb.get("role") or "").startswith("role:"),
                route_condition=str(eb.get("route_condition") or ""),
                published_date=str(getattr(r, "published_date", "") or ""),
            )
            expanded.append((sub_r, f"#b{b_idx}"))

    valid = [
        (r, suffix) for r, suffix in expanded
        if r.ok and (r.core_augments or getattr(r, "is_universal_route", False) or str(getattr(r, "route_condition", "") or "").strip()) and _passes_single_core_alternative_gate(r)
    ]
    if not valid:
        return []

    def _risk_penalty(r: VideoExtractionResult) -> int:
        flags = set(getattr(r, "risk_flags", None) or [])
        if r.author and _SOFT_RISK_AUTHOR_RE.search(r.author):
            flags.add("soft_author_risk")
        if r.title and _SOFT_RISK_TITLE_RE.search(r.title):
            flags.add("soft_title_risk")
        return len(flags)

    # 无软风险专职教学优先，再按核心装完整度、加点完整性、粉丝数与播放量排序
    valid.sort(
        key=lambda pair: (
            _risk_penalty(pair[0]),
            -len(pair[0].core_item_ids),
            -(1 if pair[0].skill_order else 0),
            -int(pair[0].creator_fans or 0),
            -int(pair[0].views or 0),
        )
    )

    entries: list[dict[str, Any]] = []
    seen_video_keys: set[str] = set()
    # (vid_base, trigrams, entry_index, quality_score) 用于跨平台相似度去重时按质量分择优保留
    seen_spoken_sigs: list[tuple[str, set[str], int, float]] = []
    used_names: set[str] = set(existing_names or set())

    def _entry_quality_score(entry: dict[str, Any], r_obj: VideoExtractionResult) -> float:
        q = 0.0
        if not entry.get("orderIncomplete"):
            q += 5.0
        q += len(entry.get("coreItemIds") or []) * 2.0
        q += len(entry.get("coreSlotChoices") or []) * 2.0
        q += min(len(entry.get("situationalOptions") or []), 4) * 0.8
        if entry.get("skillOrder"):
            q += 2.0
        q += min(len(entry.get("evidenceQuotes") or []), 3) * 0.6
        if not (entry.get("riskFlags") or []):
            q += 3.0
        # 完整度优先，微弱参考播放量打破同分
        q += min(float(r_obj.views or 0) / 1_000_000.0, 0.5)
        return round(q, 4)

    _aug_style_hint_re = re.compile(
        r"(大法师|居家办公|心之钢|钢门|虚幻武器|牙仙子|珠光|踢踏舞|双刀|回归基本功|死亡之环|炼狱|小蜜蜂|"
        r"冲拳|坦克引擎|蛋白粉|装甲|命运|终极刷新|循环|亮剑|歌利亚|尤里卡|王冠|无限|法爆|AP|穿甲|核爆|核弹|"
        r"电刀|爆音|奶枪|种田|变大|双烧|暴击|叠角龙|雪球|易损|残暴|连拨|魔转物|物转法|红蓝|全能)",
        re.I,
    )

    for r, suffix in valid:
        surl = str(r.source_url or "").strip()
        vkey = f"{str(r.video_id or surl).strip()}{suffix}"
        if not vkey or vkey in seen_video_keys:
            continue

        author = str(r.author or "").strip() or ("抖音主播" if "douyin.com" in surl else "B站UP主")
        if author in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(author):
            continue

        title_s = str(r.title or "")
        if _MULTI_OVERVIEW_BAN_RE.search(title_s) or _PRO_CLIP_TITLE_BAN_RE.search(title_s):
            continue
        # 无明确单英雄名的「一图流」属于多英雄杂烩图，仍硬拦截；单英雄教学附带一图流仅软降权
        if "一图流" in title_s and (not str(r.champion_name or "").strip() or str(r.champion_name or "") not in title_s):
            continue

        # 跨平台/跨账号口播相似度去重：先记录是否命中重复，后面算出完整 entry 质量分后择优保留高质量版本
        r_vid_base = str(r.video_id or surl).strip()
        r_trigrams = _spoken_char_trigrams(str(r.spoken_transcript or r.transcript_text or ""))
        dup_sig_idx = -1
        if r_trigrams and not suffix:
            for s_i, (prev_vid, prev_g, _e_idx, _prev_q) in enumerate(seen_spoken_sigs):
                if prev_vid != r_vid_base and _spoken_jaccard_similarity(r_trigrams, prev_g) >= 0.45:
                    dup_sig_idx = s_i
                    break

        has_title_aug_or_teach = (
            any(a.rstrip("！!")[:2] in title_s for a in (r.core_augments or []) if len(a.rstrip("！!")) >= 2)
            or bool(_aug_style_hint_re.search(title_s))
            or bool(_BUILD_TEACH_CUE_RE.search(title_s))
        )
        tr_txt = str(r.spoken_transcript or r.transcript_text or "")
        has_body_build_proof = (
            (len(r.core_augments) >= 1 or bool(getattr(r, "is_universal_route", False)))
            and _passes_single_core_alternative_gate(r)
            and bool(_BUILD_TEACH_CUE_RE.search(tr_txt) or any(k in tr_txt for k in ("海克斯", "符文", "大乱斗", "海斗")))
        )
        if not (has_title_aug_or_teach or has_body_build_proof):
            continue

        entry = r.to_playstyle_entry()
        if suffix:
            entry["id"] = f"{entry['id']}_{suffix.lstrip('#')}"
        clean_iids = _clean_cross_contaminated_items(
            list(entry.get("coreItemIds") or []),
            str(r.champion_id or ""),
            list(r.core_augments or []),
            title_s,
        )
        if len(clean_iids) < 1 or (len(clean_iids) == 1 and not _passes_single_core_alternative_gate(r)):
            continue
        # 出装顺序兜底保护：除非正文明确说「第一件/先出/裸大帽或法穿」，否则不让灭世者的死亡之帽(3089)/虚空之杖(3135)排在启动核心装之前
        tr_all = f"{title_s}。{r.transcript_text or ''}"
        rush_cap = bool(re.search(r"(?:第一件|先出|裸出?|起手)[^，,。；;]{0,8}(?:帽子|大帽|死亡之帽|法穿|虚空之杖)", tr_all))
        if not rush_cap and clean_iids and clean_iids[0] in ("3089", "3135"):
            non_cap = [x for x in clean_iids if x not in ("3089", "3135")]
            caps = [x for x in clean_iids if x in ("3089", "3135")]
            caps.sort(key=lambda x: 0 if x == "3089" else 1)
            clean_iids = non_cap + caps

        seen_video_keys.add(vkey)
        if surl and not suffix:
            seen_video_keys.add(surl)

        prereqs = _extract_prerequisite_tags(r.core_augments, r.title, r.transcript_text)
        route_cond = str(getattr(r, "route_condition", "") or "").strip()
        is_univ = bool(getattr(r, "is_universal_route", False)) and not route_cond
        if is_univ and "🌐 通用" not in prereqs:
            prereqs.insert(0, "🌐 通用")
        elif route_cond and f"🎯 {route_cond}" not in prereqs:
            prereqs.insert(0, f"🎯 {route_cond}")
        is_dy = ("douyin.com" in surl) or ("抖音" in str(r.platform or ""))
        plat_label = "抖音实证" if is_dy else "B站实证"

        primary_aug = r.core_augments[0].rstrip("！!") if r.core_augments else ""
        short_aug = ("居家办公" if "我能回城" in primary_aug else primary_aug) if primary_aug else (route_cond if route_cond else ("通用" if is_univ else ""))
        raw_name = str(entry.get("name") or "").strip()
        if route_cond:
            raw_name = re.sub(r"^【通用】", "", raw_name).strip()
        if short_aug and short_aug[:2] not in raw_name:
            raw_name = f"【{short_aug}】{raw_name}"
        entry["name"] = ensure_unique_playstyle_name(raw_name, author, used_names)
        entry["isUniversalRoute"] = is_univ
        if route_cond:
            entry["routeCondition"] = route_cond
            if entry.get("whenToUse", "").startswith("【通用"):
                entry["whenToUse"] = re.sub(r"^【通用[^】]*】[^·]*·?\s*", f"【{route_cond}】 · ", entry["whenToUse"])
        if getattr(r, "published_date", ""):
            entry["publishDate"] = str(r.published_date)
        req_grps = list(getattr(r, "required_augment_groups", None) or [])
        aug_cond_s = str(getattr(r, "augment_condition_text", "") or _format_augment_groups_text(req_grps, r.core_augments))
        if req_grps:
            entry["requiredAugmentGroups"] = [list(g) for g in req_grps]
        if aug_cond_s:
            entry["augmentConditionText"] = aug_cond_s

        name_by_iid = dict(zip(r.core_item_ids, r.core_item_names))
        clean_set = set(clean_iids)
        clean_sits = [
            s for s in (entry.get("situationalOptions") or [])
            if isinstance(s, dict) and str(s.get("itemId") or "") and str(s.get("itemId") or "") not in clean_set
        ]
        entry["coreItemIds"] = clean_iids
        entry["coreItems"] = [name_by_iid.get(i, str(i)) for i in clean_iids]
        entry["situationalOptions"] = clean_sits
        entry["situationalItemIds"] = [str(s["itemId"]) for s in clean_sits]
        entry["platform"] = plat_label
        entry["creator"] = author
        entry["creators"] = [author]
        entry["creatorCount"] = 1
        fans_val = int(getattr(r, "creator_fans", 0) or 0)
        entry["creatorFans"] = fans_val
        entry["prerequisiteTags"] = prereqs
        entry["sourceUrls"] = [surl] if surl else []
        flags_out = list(dict.fromkeys(list(entry.get("riskFlags") or [])))
        if author and _SOFT_RISK_AUTHOR_RE.search(author) and "soft_author_risk" not in flags_out:
            flags_out.append("soft_author_risk")
        if title_s and _SOFT_RISK_TITLE_RE.search(title_s) and "soft_title_risk" not in flags_out:
            flags_out.append("soft_title_risk")
        entry["riskFlags"] = flags_out
        fans_txt = f" · {fans_val / 10000:.1f}万粉" if fans_val >= 10000 else ""
        entry["hotTag"] = f"{'🎵' if is_dy else '📺'} {author}{fans_txt}"
        q_score = _entry_quality_score(entry, r)
        if dup_sig_idx >= 0:
            _pv, _pg, old_e_idx, old_q = seen_spoken_sigs[dup_sig_idx]
            if q_score > old_q:
                entries[old_e_idx] = entry
                seen_spoken_sigs[dup_sig_idx] = (r_vid_base, r_trigrams, old_e_idx, q_score)
            continue
        new_e_idx = len(entries)
        entries.append(entry)
        if r_trigrams and not suffix:
            seen_spoken_sigs.append((r_vid_base, r_trigrams, new_e_idx, q_score))

    return dedupe_playstyles_by_signature(entries) if dedupe_by_signature else entries


def cross_verify_hero_extractions(
    extractions: list[VideoExtractionResult],
) -> list[dict[str, Any]]:
    """对同一英雄来自多位头部主播的提取结果进行交叉对比验证，生成共识与差异摘要。"""
    valid = [
        r for r in extractions
        if r.ok and (r.core_augments or len(r.core_item_ids) >= 2 or r.skill_order)
    ]
    if not valid:
        return []

    clusters: list[list[VideoExtractionResult]] = []
    for r in valid:
        r_augs = set(r.core_augments)
        placed = False
        for cl in clusters:
            cl_augs = set()
            for x in cl:
                cl_augs.update(x.core_augments)
            if r_augs and (r_augs & cl_augs):
                cl.append(r)
                placed = True
                break
        if not placed:
            clusters.append([r])

    verified_entries: list[dict[str, Any]] = []
    for cl in clusters:
        creators = list(dict.fromkeys(r.author or r.platform for r in cl))
        is_consensus = len(creators) >= 2

        aug_cnt: dict[str, int] = {}
        item_cnt: dict[str, int] = {}
        item_order: list[str] = []
        skill_votes: list[tuple[str, str, str]] = []
        for r in cl:
            for a in r.core_augments:
                aug_cnt[a] = aug_cnt.get(a, 0) + 1
            for iid in r.core_item_ids:
                item_cnt[iid] = item_cnt.get(iid, 0) + 1
                if iid not in item_order:
                    item_order.append(iid)
            if r.skill_order:
                skill_votes.append((r.skill_order, r.skill_tip, r.author))

        best_rep = max(cl, key=lambda x: (len(x.core_item_ids), 1 if x.skill_order else 0, x.views))
        merged_augs = sorted(aug_cnt.keys(), key=lambda a: (-aug_cnt[a], a))[:4]
        merged_items = sorted(item_order, key=lambda i: (-item_cnt[i], item_order.index(i)))[:6]
        consensus_items = [i for i in merged_items if item_cnt[i] >= 2]
        skill_order = skill_votes[0][0] if skill_votes else ""
        skill_tip = skill_votes[0][1] if skill_votes else ""

        entry = best_rep.to_playstyle_entry()
        entry["coreAugments"] = merged_augs
        entry["coreItemIds"] = merged_items
        entry["skillOrder"] = skill_order
        entry["skillTip"] = skill_tip
        entry["creatorCount"] = len(creators)
        entry["creators"] = creators
        entry["sourceUrls"] = list(dict.fromkeys(r.source_url for r in cl if r.source_url))
        if is_consensus:
            entry["platform"] = "多主播共识验证"
            entry["hotTag"] = f"🏆 {len(creators)}位主播共识"
            entry["summary"] = (
                f"经【{' / '.join(creators[:3])}】交叉对比验证（共识核心装备 {len(consensus_items)} 件）："
                f"{best_rep.title}"
            )
        else:
            entry["platform"] = f"{best_rep.platform or 'B站'}头部实证"
        verified_entries.append(entry)

    verified_entries.sort(key=lambda e: (-int(e.get("creatorCount") or 1), -len(e.get("coreItemIds") or [])))
    return verified_entries


def sync_creators_video_incremental(
    store: DongxiuSkinMayhemDataStore,
    per_creator: int = 12,
    max_transcribe: int = 6,
    whisper_model: str = "small",
    rate_limit_sec: float = 1.0,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """供「手动更新数据」按钮直接调用的专职出装博主视频增量提取与独立成卡合库引擎。"""
    import time as _time
    from collections import defaultdict
    from datetime import datetime
    from .fsutil import atomic_write_json

    data_dir = Path(store.data_dir)
    pool_path = data_dir / "creator_pool.json"
    if not pool_path.exists():
        return {"ok": False, "added": 0, "message": "未找到 creator_pool.json"}

    rt = has_video_extractor_runtime()
    if not (rt["yt_dlp"] and rt["faster_whisper"]):
        return {"ok": False, "added": 0, "message": "缺少 yt-dlp/faster-whisper"}

    pool_cfg = json.loads(pool_path.read_text(encoding="utf-8"))
    creators = [c for c in (pool_cfg.get("creators") or []) if c.get("enabled") and c.get("channel_url")]
    creators.sort(key=lambda c: -int(c.get("priority") or 0))
    if not creators:
        return {"ok": False, "added": 0, "message": "暂无启用的专职出装博主"}

    extractor = DongxiuSkinMayhemVideoExtractor(
        store,
        whisper_model_size=whisper_model,
        max_audio_seconds=0,
    )

    ckpt_path = data_dir / "multi_creator_checkpoint.json"
    audit_path = data_dir / "multi_creator_audit.md"
    ckpt: dict[str, Any] = {}
    if ckpt_path.exists():
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        except Exception:
            ckpt = {}
    cached_videos: dict[str, dict[str, Any]] = ckpt.setdefault("videos", {})

    by_hero: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ok_creators = 0

    dy_creators = [c for c in creators if "douyin.com" in str(c.get("channel_url") or "").lower()]
    dy_batch_map: dict[str, list[dict[str, Any]]] = {}
    if dy_creators:
        if on_progress:
            on_progress(f"批量扫描抖音 {len(dy_creators)} 位专职出装博主...")
        from .mayhem_douyin_helper import fetch_douyin_creators_batch_subprocess

        dy_batch_map = fetch_douyin_creators_batch_subprocess(
            [str(c.get("channel_url") or "") for c in dy_creators],
            store.data_dir,
            max_videos=per_creator,
        )

    bili_idx = 0
    for c in creators:
        ch_url = str(c.get("channel_url") or "")
        if "douyin.com" in ch_url.lower():
            vids = extractor.fetch_creator_channel_videos(
                c, max_videos=per_creator, prefetched_raw_entries=dy_batch_map.get(ch_url, [])
            )
        else:
            bili_idx += 1
            if bili_idx > 1:
                _time.sleep(0.5)
            if on_progress:
                on_progress(f"扫描B站出装博主({bili_idx}/{len(creators) - len(dy_creators)})")
            vids = extractor.fetch_creator_channel_videos(c, max_videos=per_creator)
        short_vids = [v for v in vids if int(v.get("duration_sec") or 0) <= 900]
        if short_vids:
            ok_creators += 1
        for v in short_vids:
            by_hero[v["champion_id"]].append(v)

    hero_rank = sorted(
        by_hero.keys(),
        key=lambda cid: (
            -len({v["creator_id"] for v in by_hero[cid]}),
            -max(int(v.get("views") or 0) for v in by_hero[cid]),
        ),
    )

    transcribed_now = 0
    transcribed_by_plat: dict[str, int] = {"bili": 0, "douyin": 0}
    per_plat_cap = max(2, (max_transcribe + 1) // 2)
    hero_raw_results: dict[str, list[VideoExtractionResult]] = defaultdict(list)

    bili_heroes = [cid for cid in hero_rank if any("抖音" != str(v.get("platform") or "") for v in by_hero[cid])]
    dy_heroes = [cid for cid in hero_rank if any(str(v.get("platform") or "") == "抖音" for v in by_hero[cid])]
    interleaved_heroes: list[str] = []
    seen_h: set[str] = set()
    max_len = max(len(bili_heroes), len(dy_heroes), 0)
    for i in range(max_len):
        if i < len(dy_heroes) and dy_heroes[i] not in seen_h:
            interleaved_heroes.append(dy_heroes[i])
            seen_h.add(dy_heroes[i])
        if i < len(bili_heroes) and bili_heroes[i] not in seen_h:
            interleaved_heroes.append(bili_heroes[i])
            seen_h.add(bili_heroes[i])
    for cid in hero_rank:
        if cid not in seen_h:
            interleaved_heroes.append(cid)
            seen_h.add(cid)

    for cid in interleaved_heroes:
        vids = sorted(
            by_hero[cid],
            key=lambda v: (
                -(1 if _BUILD_TEACH_CUE_RE.search(str(v.get("title") or "")) else 0),
                -(1 if 35 <= int(v.get("duration_sec") or 0) <= 600 else 0),
                -int(v.get("priority") or 0),
                -int(v.get("views") or 0),
            ),
        )
        picked_vids: set[str] = set()
        for v in vids:
            if len(picked_vids) >= 6:
                break
            vid_key = v["video_id"] or v["url"]
            if vid_key in picked_vids:
                continue
            if vid_key in cached_videos:
                cached_r = VideoExtractionResult.from_dict(cached_videos[vid_key])
                if not cached_r.creator_fans and v.get("creator_fans"):
                    cached_r.creator_fans = int(v["creator_fans"])
                hero_raw_results[cid].append(cached_r)
                picked_vids.add(vid_key)
                continue
            if transcribed_now >= max_transcribe:
                continue
            plat_bucket = "douyin" if str(v.get("platform") or "") == "抖音" else "bili"
            if dy_heroes and bili_heroes and transcribed_by_plat[plat_bucket] >= per_plat_cap:
                continue

            if on_progress:
                on_progress(f"提取视频({transcribed_now + 1}/{max_transcribe}) [{v['platform']}] {v['champion_name']}")
            res = extractor.extract_from_url(v["url"], champion_id_hint=cid)
            transcribed_now += 1
            transcribed_by_plat[plat_bucket] += 1
            if res.ok:
                res.author = v["creator_name"] or res.author
                res.platform = v["platform"]
                res.creator_fans = int(v.get("creator_fans") or res.creator_fans or 0)
                res.views = res.views or int(v.get("views") or 0)
                res.duration_sec = res.duration_sec or int(v.get("duration_sec") or 0)
                if not res.champion_id or res.champion_id not in store.champions:
                    res.champion_id = cid
                res.champion_name = str((store.champions.get(res.champion_id) or {}).get("name") or v["champion_name"])
                cached_videos[vid_key] = res.to_cache_dict()
                hero_raw_results[res.champion_id].append(res)
                picked_vids.add(vid_key)
                ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
                atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            _time.sleep(rate_limit_sec)

    tp_path = data_dir / "trending_playstyles.json"
    tp = json.loads(tp_path.read_text(encoding="utf-8")) if tp_path.exists() else {}

    verified_by_hero: dict[str, list[dict[str, Any]]] = {}
    for cid, res_list in hero_raw_results.items():
        existing_names = {str(x.get("name") or "") for x in (tp.get(cid) or []) if x.get("name")}
        entries = build_creator_playstyle_entries(res_list, existing_names=existing_names)
        if entries:
            verified_by_hero[cid] = entries

    added = 0
    for cid, entries in verified_by_hero.items():
        cur = list(tp.get(cid) or [])
        existing_urls = {str(x.get("sourceUrl") or "") for x in cur if x.get("sourceUrl")}
        existing_ids = {str(x.get("id") or "") for x in cur if x.get("id")}
        used_names = {str(x.get("name") or "") for x in cur if x.get("name")}
        for e in entries:
            if e.get("id") in existing_ids or (e.get("sourceUrl") and e.get("sourceUrl") in existing_urls):
                continue
            e["name"] = ensure_unique_playstyle_name(str(e.get("name") or ""), str(e.get("creator") or ""), used_names)
            cur.append(e)
            existing_ids.add(str(e.get("id") or ""))
            if e.get("sourceUrl"):
                existing_urls.add(str(e.get("sourceUrl") or ""))
            added += 1
        tp[cid] = cur
    if added > 0:
        atomic_write_json(tp_path, tp, ensure_ascii=False, indent=2)

    lines = [
        f"# 海克斯大乱斗·双平台专职出装博主独立实证报告 ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})",
        "",
        f"- 有效扫描专职出装博主：{ok_creators}/{len(creators)} 位 | 覆盖英雄：{len(hero_rank)} 位",
        f"- 本轮新转写：{transcribed_now} 条 | 累计缓存：{len(cached_videos)} 条 | 新增独立实证方案：{added} 套",
        "",
        "| 英雄 | 来源与博主 | 关键前提 | 核心海克斯 | 原视频实证装备 | 技能加点 | 原视频验真链接 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for cid, entries in verified_by_hero.items():
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        for e in entries:
            inames = [str((store.items.get(str(i)) or {}).get("name") or i) for i in (e.get("coreItemIds") or [])]
            src_col = f"{e.get('platform', '')} · {e.get('creator') or '/'.join(e.get('creators') or [])}"
            prereq_col = " / ".join(e.get("prerequisiteTags") or [])
            lines.append(
                f"| {cname}({cid}) | {src_col} | {prereq_col} | "
                f"{' / '.join(e.get('coreAugments') or [])} | {' + '.join(inames) or '(见原视频)'} | "
                f"{e.get('skillOrder') or '(未提)'} | {e.get('sourceUrl', '')} |"
            )
    audit_path.write_text("\n".join(lines), encoding="utf-8")

    return {
        "ok": True,
        "ok_creators": ok_creators,
        "total_creators": len(creators),
        "heroes_discovered": len(hero_rank),
        "transcribed_now": transcribed_now,
        "added": added,
        "message": f"专职出装博主扫描 {ok_creators}/{len(creators)} 位，新增 {added} 套独立实证方案",
    }


def sync_single_champion_videos(
    store: DongxiuSkinMayhemDataStore,
    champion_id: int | str,
    max_videos: int = 5,
    whisper_model: str = "small",
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """针对单个英雄一键定向搜索专职出装教学视频（多流派/多博主独立成卡），提取并写入本地套路库。"""
    import time as _time
    from datetime import datetime
    from .fsutil import atomic_write_json

    cid = str(champion_id)
    champ = store.champions.get(cid) or {}
    cname = str(champ.get("name") or cid)
    if not champ:
        return {"ok": False, "added": 0, "message": f"未找到英雄 {cid}"}

    rt = has_video_extractor_runtime()
    if not rt["yt_dlp"]:
        return {"ok": False, "added": 0, "message": "缺少 yt-dlp 依赖"}

    extractor = DongxiuSkinMayhemVideoExtractor(
        store,
        whisper_model_size=whisper_model,
        max_audio_seconds=0,
    )

    if on_progress:
        on_progress(f"正在定向搜索 {cname} 的专职出装教学视频...")
    candidates = extractor.search_hero_teaching_videos(cid, limit=max(max_videos + 3, 7))
    if not candidates:
        return {"ok": False, "added": 0, "message": f"暂未搜到 {cname} 的专职出装教学视频（请检查 B站 登录态）"}

    data_dir = Path(store.data_dir)
    ckpt_path = data_dir / "multi_creator_checkpoint.json"
    ckpt: dict[str, Any] = {}
    if ckpt_path.exists():
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        except Exception:
            ckpt = {}
    cached_videos: dict[str, dict[str, Any]] = ckpt.setdefault("videos", {})

    extracted: list[VideoExtractionResult] = []
    processed = 0
    for cand in candidates:
        if processed >= max_videos:
            break
        bvid = str(cand.get("bvid") or "")
        url = str(cand.get("url") or "")
        if not url:
            continue
        if bvid and bvid in cached_videos:
            cached_r = VideoExtractionResult.from_dict(cached_videos[bvid])
            if not cached_r.creator_fans and cand.get("fans"):
                cached_r.creator_fans = int(cand["fans"])
            extracted.append(cached_r)
            processed += 1
            continue
        processed += 1
        if on_progress:
            on_progress(f"正在提取 {cname} 出装教学 ({processed}/{min(max_videos, len(candidates))})：{cand.get('author', '')}...")
        res = extractor.extract_from_url(url, champion_id_hint=cid)
        if res.ok:
            res.author = str(cand.get("author") or res.author or "B站UP主")
            res.platform = "B站"
            res.creator_fans = int(cand.get("fans") or res.creator_fans or 0)
            res.views = res.views or int(cand.get("play") or 0)
            res.duration_sec = res.duration_sec or int(cand.get("duration_sec") or 0)
            if not res.champion_id or res.champion_id not in store.champions:
                res.champion_id = cid
            res.champion_name = str((store.champions.get(res.champion_id) or {}).get("name") or cname)
            if res.champion_id == cid:
                extracted.append(res)
            if bvid:
                cached_videos[bvid] = res.to_cache_dict()
                ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
                atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
        _time.sleep(0.4)

    tp_path = data_dir / "trending_playstyles.json"
    tp = json.loads(tp_path.read_text(encoding="utf-8")) if tp_path.exists() else {}
    cur = list(tp.get(cid) or [])
    existing_urls = {str(x.get("sourceUrl") or "") for x in cur if x.get("sourceUrl")}
    existing_ids = {str(x.get("id") or "") for x in cur if x.get("id")}
    used_names = {str(x.get("name") or "") for x in cur if x.get("name")}

    entries = build_creator_playstyle_entries(extracted, existing_names=set(used_names))
    added = 0
    for e in entries:
        if e.get("id") in existing_ids or (e.get("sourceUrl") and e.get("sourceUrl") in existing_urls):
            continue
        e["name"] = ensure_unique_playstyle_name(str(e.get("name") or ""), str(e.get("creator") or ""), used_names)
        cur.insert(0, e)
        existing_ids.add(str(e.get("id") or ""))
        if e.get("sourceUrl"):
            existing_urls.add(str(e.get("sourceUrl") or ""))
        added += 1
    if added > 0:
        tp[cid] = cur
        atomic_write_json(tp_path, tp, ensure_ascii=False, indent=2)
        store.load_local()

    return {
        "ok": True,
        "added": added,
        "total_for_hero": len(cur),
        "message": f"{cname} 新增 {added} 套独立出装方案（当前共 {len(cur)} 套）" if added > 0 else f"{cname} 扫描 {processed} 条视频，暂无更多新实证方案（当前共 {len(cur)} 套）",
    }


def _is_likely_repost_pair(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """通用判断两张同签名卡片是否属于同一内容的跨平台/跨号搬运（搬运不累加可信度 creatorCount）。"""
    # 1. 同作者或泛化占位作者名（如“抖音主播”与原视频同名套路）
    ca = str(a.get("creator") or "").strip()
    cb = str(b.get("creator") or "").strip()
    if ca and cb and ca == cb:
        return True
    # 2. 去掉括号后缀后套路标题完全一致或高度重叠（例如“珠光手镯大招秒杀流” vs “珠光手镯大招秒杀流（抖音主播）”）
    def _norm_title(t: str) -> str:
        t = re.sub(r"[（(][^）)]{1,20}[）)]", "", str(t or ""))
        t = re.sub(r"【[^】]{1,20}】", "", t)
        return re.sub(r"\s+", "", t).strip().lower()

    na, nb = _norm_title(a.get("name", "")), _norm_title(b.get("name", ""))
    if na and nb and (na == nb or (len(min(na, nb, key=len)) >= 6 and (na in nb or nb in na))):
        return True
    # 3. 口播原句 trigram 相似度 >= 0.45（同一段文案/搬运视频）
    qa = " ".join(str(x) for x in (a.get("evidenceQuotes") or []))
    qb = " ".join(str(x) for x in (b.get("evidenceQuotes") or []))
    ta, tb = _spoken_char_trigrams(qa), _spoken_char_trigrams(qb)
    if ta and tb and _spoken_jaccard_similarity(ta, tb) >= 0.45:
        return True
    return False


def dedupe_playstyles_by_signature(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按「同固定装备 + 同必需符文」通用合并去重：独立多博主才累加 creatorCount，同内容搬运仅合并链接不累加可信度。"""
    if len(entries) <= 1:
        return list(entries)
    grouped: dict[tuple[tuple[str, ...], tuple[str, ...]], list[dict[str, Any]]] = {}
    order: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    for e in entries:
        ik = tuple(str(x) for x in (e.get("coreItemIds") or []))
        ak = tuple(sorted(str(x) for x in (e.get("coreAugments") or [])))
        sig = (ik, ak)
        if sig not in grouped:
            grouped[sig] = []
            order.append(sig)
        grouped[sig].append(e)

    merged_out: list[dict[str, Any]] = []
    for sig in order:
        grp = grouped[sig]
        if len(grp) == 1:
            merged_out.append(grp[0])
            continue
        base = dict(grp[0])
        urls = list(dict.fromkeys([u for u in (base.get("sourceUrls") or ([base.get("sourceUrl")] if base.get("sourceUrl") else [])) if u]))
        creators = list(dict.fromkeys([c for c in (base.get("creators") or ([base.get("creator")] if base.get("creator") else [])) if c]))
        indep_count = int(base.get("creatorCount") or 1)
        accepted_refs = [base]
        for other in grp[1:]:
            ou = [u for u in (other.get("sourceUrls") or ([other.get("sourceUrl")] if other.get("sourceUrl") else [])) if u]
            for u in ou:
                if u not in urls:
                    urls.append(u)
            is_repost = any(_is_likely_repost_pair(ref, other) for ref in accepted_refs)
            if not is_repost:
                oc = [c for c in (other.get("creators") or ([other.get("creator")] if other.get("creator") else [])) if c]
                for c in oc:
                    if c not in creators:
                        creators.append(c)
                indep_count += 1
                accepted_refs.append(other)
        base["sourceUrls"] = urls
        base["creators"] = creators
        base["creatorCount"] = indep_count
        merged_out.append(base)
    return merged_out


def backup_live_playstyles(data_dir: Path) -> Path | None:
    """写主库 trending_playstyles.json 前自动备份时间戳副本到 data/mayhem/candidates/。"""
    import shutil
    from datetime import datetime

    live_path = Path(data_dir) / "trending_playstyles.json"
    if not live_path.exists():
        return None
    cand_dir = Path(data_dir) / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak_path = cand_dir / f"trending_playstyles_live_backup_{ts}.json"
    shutil.copy2(live_path, bak_path)
    return bak_path


def resolve_playstyle_output_path(
    data_dir: Path,
    script_tag: str,
    apply_to_live: bool = False,
    candidate_filename: str = "",
) -> Path:
    """批处理脚本统一写库门禁：默认只写 data/mayhem/candidates/ 候选文件；仅显式传 --apply-to-live 时写主库并先备份。"""
    data_dir = Path(data_dir)
    if apply_to_live:
        backup_live_playstyles(data_dir)
        return data_dir / "trending_playstyles.json"
    cand_dir = data_dir / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    fname = candidate_filename or f"{script_tag}_candidate.json"
    return cand_dir / fname


class BatchLLMCircuitBreaker:
    """批处理 LLM 连续失败熔断器：将可重试的 LLM 故障与内容拒收严格分开，连续失败达阈值即整批暂停。"""

    def __init__(self, max_consecutive_failures: int = 3) -> None:
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        self.consecutive_llm_failures = 0
        self.paused = False
        self.retryable_queue: list[dict[str, Any]] = []
        self.content_rejects: list[dict[str, Any]] = []

    def record(self, video_id: str, result: VideoExtractionResult) -> bool:
        """记录单条提取结果。返回 True 表示已触发熔断、调用方必须暂停整批任务。"""
        if result.ok:
            self.consecutive_llm_failures = 0
            return False
        if result.retryable or result.error_code == "llm_unavailable":
            self.consecutive_llm_failures += 1
            self.retryable_queue.append({
                "video_id": video_id,
                "source_url": result.source_url,
                "error_code": result.error_code or "llm_unavailable",
                "error": result.error,
                "retryable": True,
            })
            if self.consecutive_llm_failures >= self.max_consecutive_failures:
                self.paused = True
                return True
            return False
        # 内容拒收不计入 LLM 连续故障，且绝不进入 retryable_queue
        self.consecutive_llm_failures = 0
        self.content_rejects.append({
            "video_id": video_id,
            "source_url": result.source_url,
            "error_code": result.error_code or "content_rejected",
            "error": result.error,
            "retryable": False,
        })
        return False


# ---------------------------------------------------------------------------
# Q1 博主准入与真实粉丝数门禁（白名单优先 + 池外 >=3万粉 + 拦截批产号；查询失败记 None 单独隔离可重试）
# ---------------------------------------------------------------------------
MIN_EXTERNAL_CREATOR_FANS = 30000
_BATCH_HELPER_CREATOR_RE = re.compile(r"(?:小助手|攻略助手|出装助手|海斗助手|秘籍助手|推荐助手|攻略号|营销号)")
_ANON_CREATOR_NAMES = {"", "?", "未知", "抖音主播", "B站UP主", "b站up主", "匿名"}


def load_creator_whitelist(data_dir: Path) -> set[str]:
    """从 creator_pool.json 加载已启用白名单博主名称集合。"""
    p = Path(data_dir) / "creator_pool.json"
    if not p.exists():
        return set()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return {
            str(c.get("name") or "").strip()
            for c in (raw.get("creators") or [])
            if c.get("enabled", True) and str(c.get("name") or "").strip()
        }
    except Exception:
        return set()


def evaluate_creator_admission(
    author: str,
    creator_fans: int | None,
    whitelist_names: set[str],
    min_fans: int = MIN_EXTERNAL_CREATOR_FANS,
) -> dict[str, Any]:
    """评估单条视频博主的准入状态。

    规则：
      1. 白名单（creator_pool.json）直接放行（status='whitelist'）；
      2. 批产号（如 *小助手）直接拦截（status='batch_helper_blocked', retryable=False）；
      3. 匿名/作者信息缺失单独隔离可重试（status='author_missing', retryable=True）；
      4. 池外博主粉丝数查询失败必须传 None（严禁记成 0），单独隔离可重试（status='fans_unknown', retryable=True）；
      5. 池外博主真实粉丝数 < min_fans 直接拦截（播放量高也不能自动放行，status='low_fans', retryable=False）；
      6. 池外博主真实粉丝数 >= min_fans 放行（status='admitted_external'）。
    """
    au = str(author or "").strip()
    if au and (au in whitelist_names or any(len(au) >= 3 and (au in w or w in au) for w in whitelist_names)):
        return {"admitted": True, "status": "whitelist", "retryable": False, "reason": "白名单头部博主"}
    if au and _BATCH_HELPER_CREATOR_RE.search(au):
        return {"admitted": False, "status": "batch_helper_blocked", "retryable": False, "reason": f"批产营销号拦截: {au}"}
    if au in _ANON_CREATOR_NAMES:
        return {"admitted": False, "status": "author_missing", "retryable": True, "reason": "作者信息缺失/未抓到"}
    if creator_fans is None:
        return {"admitted": False, "status": "fans_unknown", "retryable": True, "reason": "粉丝数查询失败/未知（可重试）"}
    if int(creator_fans) < int(min_fans):
        return {
            "admitted": False,
            "status": "low_fans",
            "retryable": False,
            "reason": f"池外博主粉丝数 {int(creator_fans)} 低于门槛 {int(min_fans)}",
        }
    return {"admitted": True, "status": "admitted_external", "retryable": False, "reason": f"池外达标博主（{int(creator_fans)} 粉）"}


def fetch_bilibili_creator_fans(bvid: str, timeout: float = 8.0) -> tuple[int | None, str, str]:
    """通过 B站公开接口查询视频 UP 主真实粉丝数。

    返回 (fans_or_None, mid, author_name)。任何网络/限流/解析失败均返回 fans=None（严禁返回 0）。
    """
    if not bvid:
        return None, "", ""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": f"https://www.bilibili.com/video/{bvid}",
    }
    mid = ""
    author = ""
    try:
        req1 = urllib.request.Request(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=headers)
        with urllib.request.urlopen(req1, timeout=timeout) as resp1:
            d1 = json.loads(resp1.read().decode("utf-8", "replace"))
        if d1.get("code") != 0:
            return None, "", ""
        owner = (d1.get("data") or {}).get("owner") or {}
        mid = str(owner.get("mid") or "").strip()
        author = str(owner.get("name") or "").strip()
        if not mid:
            return None, "", author
    except Exception:
        return None, "", ""

    try:
        req2 = urllib.request.Request(f"https://api.bilibili.com/x/relation/stat?vmid={mid}", headers=headers)
        with urllib.request.urlopen(req2, timeout=timeout) as resp2:
            d2 = json.loads(resp2.read().decode("utf-8", "replace"))
        if d2.get("code") != 0:
            return None, mid, author
        follower = (d2.get("data") or {}).get("follower")
        if follower is None:
            return None, mid, author
        return int(follower), mid, author
    except Exception:
        return None, mid, author


def _card_stability_signature(card: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized stability key fields (fixed items with order + required augments + OR/AND groups)."""
    core_ids = [str(x).strip() for x in (card.get("coreItemIds") or []) if str(x).strip()]
    core_names = [str(x).strip() for x in (card.get("coreItems") or []) if str(x).strip()]
    req_augs = sorted(
        {str(x).strip() for x in (card.get("coreAugments") or card.get("requiredAugments") or []) if str(x).strip()}
    )
    raw_grps = card.get("requiredAugmentGroups") or []
    if isinstance(raw_grps, list) and raw_grps:
        norm_grps = sorted(
            [sorted({str(a).strip() for a in g if str(a).strip()}) for g in raw_grps if isinstance(g, list) and any(str(a).strip() for a in g)]
        )
    else:
        norm_grps = [[a] for a in req_augs]
    return {
        "name": str(card.get("name") or "").strip(),
        "coreItemIds": core_ids,
        "coreItems": core_names,
        "coreAugments": req_augs,
        "requiredAugmentGroups": norm_grps,
    }


def evaluate_extraction_stability(
    run1_cards: list[dict[str, Any]],
    run2_cards: list[dict[str, Any]],
) -> dict[str, Any]:
    """Dual-run stability gate (通用规则).

    Every video is extracted twice independently. A video passes stability ONLY when:
    1. Both runs produce the same non-zero number of cards.
    2. For every aligned card pair, fixed items (`coreItemIds`, preserving exact order)
       and required augments (`coreAugments`, order-insensitive set) match exactly.
    """
    s1 = [_card_stability_signature(c) for c in (run1_cards or []) if isinstance(c, dict)]
    s2 = [_card_stability_signature(c) for c in (run2_cards or []) if isinstance(c, dict)]
    if not s1 or not s2:
        return {
            "stable": False,
            "reason": f"存在空提取结果 (run1={len(s1)}, run2={len(s2)})",
            "diff": {"run1_count": len(s1), "run2_count": len(s2), "mismatches": []},
        }
    if len(s1) != len(s2):
        return {
            "stable": False,
            "reason": f"两次提取拆卡数量不一致 (run1={len(s1)}, run2={len(s2)})",
            "diff": {
                "run1_count": len(s1),
                "run2_count": len(s2),
                "run1": s1,
                "run2": s2,
                "mismatches": [{"field": "card_count", "run1": len(s1), "run2": len(s2)}],
            },
        }
    key_fn = lambda x: (tuple(x["coreAugments"]), tuple(x["coreItemIds"]), tuple(x["coreItems"]))
    s1_sorted = sorted(s1, key=key_fn)
    s2_sorted = sorted(s2, key=key_fn)
    mismatches: list[dict[str, Any]] = []
    reasons: list[str] = []
    for idx, (a, b) in enumerate(zip(s1_sorted, s2_sorted)):
        items_a = a["coreItemIds"] or a["coreItems"]
        items_b = b["coreItemIds"] or b["coreItems"]
        if items_a != items_b:
            same_set = sorted(items_a) == sorted(items_b)
            kind = "固定装备顺序不一致" if same_set else "固定装备集合不一致"
            reasons.append(f"卡#{idx + 1}{kind}")
            mismatches.append({
                "cardIndex": idx,
                "field": "coreItems_order" if same_set else "coreItems",
                "run1": a["coreItems"] or a["coreItemIds"],
                "run2": b["coreItems"] or b["coreItemIds"],
            })
        if a["coreAugments"] != b["coreAugments"]:
            reasons.append(f"卡#{idx + 1}必需符文不一致")
            mismatches.append({
                "cardIndex": idx,
                "field": "coreAugments",
                "run1": a["coreAugments"],
                "run2": b["coreAugments"],
            })
        elif a["requiredAugmentGroups"] != b["requiredAugmentGroups"]:
            reasons.append(f"卡#{idx + 1}必需符文逻辑(或/且)不一致")
            mismatches.append({
                "cardIndex": idx,
                "field": "requiredAugmentGroups",
                "run1": a["requiredAugmentGroups"],
                "run2": b["requiredAugmentGroups"],
            })
    if mismatches:
        return {
            "stable": False,
            "reason": "；".join(reasons),
            "diff": {
                "run1_count": len(s1),
                "run2_count": len(s2),
                "mismatches": mismatches,
            },
        }
    return {
        "stable": True,
        "reason": "",
        "diff": {"run1_count": len(s1), "run2_count": len(s2), "mismatches": []},
    }


MIN_VIDEO_PUBLISH_DATE = "2026-06-22"
MIN_FIXED_CORE_ITEMS = 3

_MECHANISM_TRIVIA_TITLE_RE = re.compile(
    r"(?:机制(?:原理|解析|测试|科普)|伤害(?:测试|对比|计算|实测)|(?:知识|冷知识)?科普|"
    r"实测(?:对比|数据)|哪个伤害更?高|谁伤害更?高|到底出哪个|数值(?:测试|对比)|冷知识|原理(?:解析|讲解))"
)
_MECHANISM_TRIVIA_BODY_RE = re.compile(
    r"(?:测一下伤害|伤害测试|伤害对比|测试一下.{0,12}(?:伤害|机制|触发)|训练营.{0,10}测|"
    r"木桩.{0,10}测|冷知识|机制原理|科普一下|到底能不能触发|能不能触发.{0,8}机制|实验一下|做个测试)"
)
_FULL_BUILD_GUIDE_RE = re.compile(
    r"(?:出装公式|出装顺序|出装教学|完整出装|六神装|后期神装|核心[三四五六3456]件|核心出装|"
    r"出装就来这套|装备就来这套|第二件合成|三大.{0,4}玩法|第一件.{0,60}第二件.{0,60}第三件)"
)


def _format_augment_groups_text(
    groups: list[list[str]] | None,
    flat_augs: list[str] | None = None,
) -> str:
    """Format required_augment_groups into human-readable AND/OR text (e.g. '珠光护手 或 珠光手镯')."""
    clean_groups = [
        [str(a).strip() for a in g if str(a).strip()]
        for g in (groups or [])
        if isinstance(g, list) and any(str(a).strip() for a in g)
    ]
    if clean_groups:
        parts: list[str] = []
        for g in clean_groups:
            if len(g) > 1:
                inner = " 或 ".join(g)
                parts.append(f"({inner})" if len(clean_groups) > 1 else inner)
            else:
                parts.append(g[0])
        return " + ".join(parts)
    clean_flat = [str(a).strip() for a in (flat_augs or []) if str(a).strip()]
    return " + ".join(clean_flat)


def _is_mechanism_or_trivia_video(
    title: str,
    spoken_transcript: str,
    burned_in_ocr: str,
) -> tuple[bool, str]:
    """v5 Rule 3: Reject mechanism principle, damage test, and knowledge trivia videos."""
    t = str(title or "")
    body = f"{spoken_transcript or ''} {burned_in_ocr or ''}"
    combined = f"{t} {body}"
    has_full_guide = bool(_FULL_BUILD_GUIDE_RE.search(combined))
    if _MECHANISM_TRIVIA_TITLE_RE.search(t) and not has_full_guide:
        return True, "标题为机制原理/伤害测试/知识科普类（非完整出装教学）"
    body_hits = list(dict.fromkeys(_MECHANISM_TRIVIA_BODY_RE.findall(body)))
    if len(body_hits) >= 2 and not has_full_guide:
        return True, f"正文为机制测试/伤害对比/科普类（命中：{','.join(body_hits[:2])}）"
    if re.search(r"(?:科研|机制|触发|叠层|上限|原理)", t) and len(body_hits) >= 1 and not has_full_guide:
        return True, "科研/机制验证类视频（未包含完整三件套出装顺序教学）"
    return False, ""

_SINGLE_MATCH_TITLE_RE = re.compile(
    r"(?:当你(?:玩|的)?[^，,。！!]{1,12}拿到(?:了)?|开局拿下|这把[^，,。！!]{1,12}太爽|什么叫你[^，,。！!]{1,12}一[枪箭拳]|玩的最爽的一把)"
)
_SINGLE_MATCH_BODY_RE = re.compile(
    r"(?:宝宝.{0,8}今天来玩|开局拿下|这把.{0,12}(?:杀人|伤害|直接|爽)|哪有小孩天天哭|我真服了|主包这把|这局我们)"
)
_STRUCTURED_GUIDE_CUE_RE = re.compile(
    r"(?:出装公式|出装顺序|第一件|第1件|出装教学|玩法与解析|海斗两分钟|海斗2分钟|海斗异食癖|海斗科研|最详细的解析|怎么出装|核心出装)"
)
_COND_PREREQ_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:没有|无|没刷到|未拿到)\s*(?:CD|cd|CAD|高CD|减CD)\s*(?:类)?(?:海克斯|符文)"), "没有CD类海克斯时"),
    (re.compile(r"(?:没拿到|未拿到|没有|没刷到)\s*秘术冲拳"), "没拿到秘术冲拳时"),
    (re.compile(r"(?:没拿到|未拿到|没刷到|未胡)\s*雷霆战机"), "未胡雷霆战机时"),
    (re.compile(r"(?:没拿到|未拿到|没刷到|没有)\s*([\u4e00-\u9fffA-Za-z0-9]{2,8})\s*(?:海克斯|符文)?时"), ""),
)


def _extract_conditional_route_prerequisite(
    title: str,
    stage_note: str,
    quotes: list[str],
    raw_text: str,
) -> str:
    """Detect negative/conditional prerequisite on a route so it is NEVER mislabeled as '通用'."""
    scope = f"{title} {stage_note} {' '.join(quotes or [])}"
    for pat, fixed_label in _COND_PREREQ_PATTERNS:
        m = pat.search(scope)
        if m:
            if fixed_label:
                return fixed_label
            return m.group(0).strip()[:24]
    if re.search(r"无\s*(?:CD|cd)\s*海克斯", scope):
        return "没有CD类海克斯时"
    return ""


def _is_single_match_commentary(
    title: str,
    spoken_transcript: str,
    burned_in_ocr: str,
    order_incomplete: bool = False,
) -> tuple[bool, str]:
    """Rule 3: Reject single-match gameplay narrations (only admit structured teaching guides)."""
    t = str(title or "")
    body = f"{spoken_transcript or ''} {burned_in_ocr or ''}"
    title_hit = bool(_SINGLE_MATCH_TITLE_RE.search(t))
    body_hits = _SINGLE_MATCH_BODY_RE.findall(body)
    guide_hit = bool(_STRUCTURED_GUIDE_CUE_RE.search(f"{t} {body}"))
    if title_hit and (len(body_hits) >= 1 or order_incomplete) and not guide_hit:
        return True, f"单局实况解说（标题/口播为单局抽卡复盘，非结构化出装教学）"
    if len(body_hits) >= 2 and not guide_hit:
        return True, f"单局实况解说（命中多处单局第一人称复盘词：{','.join(body_hits[:2])}）"
    return False, ""


def evaluate_video_freshness(
    publish_date: str | None,
    min_date: str = MIN_VIDEO_PUBLISH_DATE,
) -> dict[str, Any]:
    """Rule 1: Freshness gate. Only accept videos strictly after min_date (YYYY-MM-DD)."""
    dt = str(publish_date or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt):
        return {
            "admitted": False,
            "status": "date_unknown",
            "retryable": True,
            "publishDate": None,
            "reason": "未查到有效发布日期（记为未知，隔离待重试）",
        }
    if dt > min_date:
        return {
            "admitted": True,
            "status": "fresh",
            "retryable": False,
            "publishDate": dt,
            "reason": f"发布日期 {dt} 晚于门槛 {min_date}",
        }
    return {
        "admitted": False,
        "status": "expired",
        "retryable": False,
        "publishDate": dt,
        "reason": f"发布日期 {dt} 不晚于门槛 {min_date}（移入过期隔离文件）",
    }


def fetch_bilibili_video_publish_date(bvid: str, timeout: float = 8.0) -> str | None:
    """Fetch Bilibili video publish date (YYYY-MM-DD, Asia/Shanghai). Returns None on failure."""
    bvid = str(bvid or "").strip()
    if not bvid:
        return None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.bilibili.com/",
    }
    try:
        req = urllib.request.Request(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            d = json.loads(resp.read().decode("utf-8", "replace"))
        if d.get("code") != 0:
            return None
        ts = (d.get("data") or {}).get("pubdate")
        if not ts:
            return None
        import datetime as _dt
        return _dt.datetime.fromtimestamp(int(ts), _dt.timezone(_dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    except Exception:
        return None



