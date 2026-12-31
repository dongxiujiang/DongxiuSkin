"""DongxiuSkinMayhemBilibiliSync - B站海克斯大乱斗热门套路自动抓取与结构化解析。

免登录直连 B站公开搜索接口（国内无代理秒连），从视频与专栏中：
  1. 自动过滤云顶/金铲铲、工具推广与泛盘点噪声；
  2. 结合国服全量英雄名/外号 + 现役 311 海克斯符文库 + 国服装备库，精准提取
     (英雄, 核心海克斯, 装备, 玩法摘要, B站原链接)；
  3. 自动执行防串味配装补全与去重，无缝合入 trending_playstyles.json。
"""
from __future__ import annotations

import json
import re
import ssl
import time
import urllib.parse
import urllib.request
from typing import Any, Callable

from dongxiuskin.core.mayhem_build_audit import (
    score_build_confidence,
    sort_and_tag_playstyles,
)

BILI_SEARCH_API = "https://api.bilibili.com/x/web-interface/search/type"

# 高信噪比通用搜索词（已移除抖音关键词，仅保留 B站海克斯大乱斗高纯度搜索词）
BILI_VIDEO_QUERIES: tuple[str, ...] = (
    "海克斯大乱斗 黑科技",
    "海克斯大乱斗 套路",
    "海克斯大乱斗 居家办公",
    "海克斯大乱斗 4.0",
    "符文大乱斗 黑科技",
    "海克斯大乱斗 出装推荐",
)
BILI_ARTICLE_QUERIES: tuple[str, ...] = (
    "海克斯大乱斗 套路",
    "海克斯大乱斗 攻略",
)

# 按英雄定位（对应 data/mayhem/champions.json 的 6 个标准 roles 标签）适配的高价值质变银色海克斯。
# 全部条目均经 data/mayhem/augments.json 核实为 silver；97 个棱彩与 125 个金色海克斯仍按 rarity 全量纳入搜索。
SILVER_AUGMENTS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "mage": (
        "纯粹主义者 - 术师",
        "巫师式思考",
        "冰寒",
        "侵蚀",
        "没法力，没问题",
        "防护面纱",
        "由心及物",
        "升级：中娅",
        "帽上加帽",
        "巫妖大脑",
        "魔法转物理",
    ),
    "marksman": (
        "台风",
        "灵巧",
        "点亮他们！",
        "由暴生急",
        "升级：收集者",
        "万用瞄准镜",
        "远射天资",
        "快中求稳",
        "物理转魔法",
    ),
    "fighter": (
        "唯快不破",
        "旋转至胜",
        "暗影疾奔",
        "升级：死亡之舞",
        "升级：弯刀",
        "渴血",
        "虹吸",
        "可靠武器",
        "霸符兄弟",
        "重量级打击手",
        "扇巴掌",
        "大力",
    ),
    "assassin": (
        "唯快不破",
        "杀意翻涌",
        "残暴之力",
        "闪闪现现",
        "闪光弹",
        "暗影疾奔",
        "升级：收集者",
        "刃下生风",
    ),
    "tank": (
        "坚不可破",
        "坚若磐石",
        "双重防御",
        "会心防御",
        "冰霜幽灵",
        "折磨者",
        "升级：荆棘之甲",
        "升级：献祭",
        "史莱姆时间",
        "退敌力场",
        "自适应防护",
        "孤勇者",
        "负重爆气",
        "保持坚定",
    ),
    "support": (
        "主玩辅助",
        "急救用具",
        "加固护盾",
        "强力护盾",
        "天音爆",
        "灵魂乐流",
        "秘术卫士",
        "音之屏障",
        "蓝色屏障",
        "水果化",
        "溺水之赠礼",
        "砸开那颗蛋",
    ),
    "universal": (
        "下雪天",
        "大师铸就",
        "终极循环往复",
        "终极不可阻挡",
        "质变：黄金阶",
        "逃跑计划",
        "家园卫士",
        "速度恶魔",
    ),
}

# 全职业质变银色海克斯去重总表（兼容旧调用与测试校验）
GAMECHANGING_SILVER_AUGMENTS: tuple[str, ...] = tuple(
    dict.fromkeys(
        name
        for names in SILVER_AUGMENTS_BY_ROLE.values()
        for name in names
    )
)


def get_role_matched_silvers(roles: Any) -> set[str]:
    """根据英雄 roles 列表返回适配的高价值银色海克斯集合；无定位时回退到通用质变银色。"""
    matched: set[str] = set()
    if isinstance(roles, (list, tuple, set)):
        for role in roles:
            key = str(role or "").strip().lower()
            if key in SILVER_AUGMENTS_BY_ROLE:
                matched.update(SILVER_AUGMENTS_BY_ROLE[key])
    if not matched:
        matched.update(SILVER_AUGMENTS_BY_ROLE["universal"])
    return matched

# 必须包含的大乱斗语境词
_ARAM_CONTEXT_RE = re.compile(r"(海克斯大乱斗|符文大乱斗|海斗|大乱斗)")

# 强排除噪声词（云顶/金铲铲、纯工具宣传、全英雄泛盘点/全符文详解）
_EXCLUDE_KEYWORDS: tuple[str, ...] = (
    "云顶", "金铲铲", "铲子", "弈士", "羁绊", "吃鸡",
    "小程序", "网站", "一图流", "全英雄", "全位置", "全类型",
    "入门介绍", "避雷指南", "符文测评", "深度解析", "评级", "梯度",
    "排行榜", "T0榜单", "合集", "盘点", "汇总", "攻略站", "官网",
    "全网最细", "掌握金色", "掌握银色", "掌握棱彩", "符文详解",
)

# 比较/被击杀语境前缀（如"比寒冰还爽"、"吊打盖伦"），避免误把对比英雄当主角
_COMPARE_PREFIX_RE = re.compile(r"(比|打|吊打|暴打|克制|秒杀|爆杀|按着|单杀|完爆)$")

# 国服玩家高频英雄外号 -> 对应官方中文名（或别名）
_CN_CHAMP_NICKNAMES: dict[str, str] = {
    "狼母": "安蓓萨",
    "女警": "凯特琳",
    "金克斯": "金克丝",
    "人马": "赫卡里姆",
    "酒桶": "古拉加斯",
    "沙皇": "阿兹尔",
    "火男": "布兰德",
    "寒冰": "艾希",
    "卡牌": "崔斯特",
    "vn": "薇恩",
    "ez": "伊泽瑞尔",
    "伊泽": "伊泽瑞尔",
    "盲僧": "李青",
    "瞎子": "李青",
    "女枪": "厄运小姐",
    "赏金": "厄运小姐",
    "男枪": "格雷福斯",
    "老鼠": "图奇",
    "大嘴": "克格莫",
    "轮子妈": "希维尔",
    "狗头": "内瑟斯",
    "鳄鱼": "雷克顿",
    "大虫子": "科加斯",
    "石头人": "墨菲特",
    "机器人": "布里茨",
    "死歌": "卡尔萨斯",
    "光辉": "拉克丝",
    "发条": "奥莉安娜",
    "小法": "维迦",
    "炸弹人": "吉格斯",
    "吸血鬼": "弗拉基米尔",
    "船长": "普朗克",
    "诺手": "德莱厄斯",
    "剑圣": "易",
    "猴子": "孙悟空",
    "男刀": "泰隆",
    "鱼人": "菲兹",
    "小鱼人": "菲兹",
    "冰女": "丽桑卓",
    "龙王": "奥瑞利安·索尔",
    "稻草人": "费德提克",
    "乌鸦": "斯维因",
    "铁男": "莫德凯撒",
    "炼金": "辛吉德",
    "腕豪": "瑟提",
    "剑魔": "亚托克斯",
    "破败王": "佛耶戈",
    "月男": "厄斐琉斯",
    "奥巴马": "卢锡安",
    "小炮": "崔丝塔娜",
    "飞机": "库奇",
    "日女": "蕾欧娜",
    "牛头": "阿利斯塔",
    "风女": "迦娜",
    "琴女": "娑娜",
    "奶妈": "索拉卡",
    "猫咪": "悠米",
    "大眼": "维克兹",
    "蚂蚱": "玛尔扎哈",
    "凤凰": "艾尼维亚",
    "冰鸟": "艾尼维亚",
    "猪妹": "瑟庄妮",
    "木木": "阿木木",
    "螳螂": "卡兹克",
    "狮子狗": "雷恩加尔",
    "寡妇": "伊芙琳",
    "小丑": "萨科",
    "妖姬": "乐芙兰",
    "狐狸": "阿狸",
    "皎月": "黛安娜",
    "球女": "辛德拉",
    "岩雀": "塔莉垭",
    "青钢影": "卡蜜尔",
    "雪人": "努努和威朗普",
    "努努": "努努和威朗普",
    "时光": "基兰",
    "梦魇": "魔腾",
    "大头": "黑默丁格",
    "滑板鞋": "卡莉丝塔",
    "剑姬": "菲奥娜",
    "刀妹": "艾瑞莉娅",
    "蛮王": "泰达米尔",
    "瑞文": "锐雯",
    "皇子": "嘉文四世",
    "卡特": "卡特琳娜",
    "大树": "茂凯",
    "翠神": "艾翁",
    "狗熊": "沃利贝尔",
    "狼人": "沃里克",
    "豹女": "奈德丽",
    "蜘蛛": "伊莉丝",
    "蛇女": "卡西奥佩娅",
    "奶蛇": "卡西奥佩娅",
    "蝎子": "斯卡纳",
    "龙女": "希瓦娜",
    "琴魔": "萨勒芬妮",
    "歌姬": "萨勒芬妮",
    "洗脚妹": "尼菈",
    "小火龙": "斯莫德",
    "双城": "",
}

# B站高频海克斯简称 -> 标准海克斯名称（仅在目标存在于现役符文池时生效）
_BILI_AUGMENT_ALIASES: dict[str, str] = {
    "暴击导弹": "暴击飞弹",
    "无限飞弹": "暴击飞弹",
    "导弹": "暴击飞弹",
    "飞弹": "暴击飞弹",
    "珠光": "珠光护手",
    "秘术": "秘术冲拳",
    "冲拳": "秘术冲拳",
    "钢化": "钢化你心",
    "心之钢任务": "钢化你心",
    "连拨": "连拨击锤",
    "双发": "双发快射",
    "全凭身法": "全凭身法",
    "雪球": "终极雪球",
    "大法师": "大法师",
    "巫师帽": "巫师帽",
    "扇巴掌": "扇巴掌",
    "居家办公": "作弊：我能回城！",
    "踢踏舞": "踢踏舞",
    "无限夹子": "面包和奶酪",
    "无限大招": "终极刷新",
    "尤里卡": "尤里卡",
    "回归基本功": "回归基本功",
    "一板一眼": "一板一眼",
    "接二连三": "接二连三",
    "闪电打击": "闪电打击",
    "登峰造极": "登峰造极",
    "由暴生急": "由暴生急",
    "法术暴击": "珠光护手",
    "慢炖": "慢炖",
    "坦克引擎": "坦克引擎",
    "精准奇才": "精准奇才",
    "虚空裂隙": "虚空裂隙",
    "罪恶快感": "罪恶快感！",
    "属性叠属性": "属性叠属性！",
}


def _strip_html(text: str) -> str:
    s = re.sub(r"<[^>]+>", "", text or "")
    s = s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
    return re.sub(r"\s+", " ", s).strip()


def _clean_build_title(title: str) -> str:
    s = _strip_html(title)
    # 剥离抖音/B站标题尾部的 #话题标签 与 @提及
    s = re.sub(r"\s*#[^\s#]+", "", s)
    s = re.sub(r"\s*@[^\s@#]+", "", s)
    # 去除常见前缀标签【海克斯大乱斗4.0】/「最新科研」等
    s = re.sub(r"^[\s【\[\(「]*(海克斯大乱斗|符文大乱斗|海斗)[^】\]\)」]*[】\]\)」\|｜:\-—\s]*", "", s)
    s = re.sub(r"[｜\|]\s*(海克斯大乱斗|符文大乱斗|海斗).*$", "", s)
    s = s.strip(" ！!？?·|-—#")
    if len(s) > 26:
        s = s[:25].rstrip(" ，,！!？?·|-—") + "…"
    return s


def _bili_search(search_type: str, keyword: str, page_size: int = 20, timeout: float = 10.0) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "search_type": search_type,
        "keyword": keyword,
        "order": "totalrank",
        "page": 1,
        "page_size": page_size,
    })
    url = f"{BILI_SEARCH_API}?{params}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Referer": "https://search.bilibili.com/",
        "Cookie": "buvid3=12345678-1234-1234-1234-123456789012infoc",
    }
    ctx = ssl._create_unverified_context()
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        if resp.status != 200:
            return []
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    if payload.get("code") != 0:
        return []
    return list((payload.get("data") or {}).get("result") or [])


def _build_champion_matcher(champs_map: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """构建 (关键词小写, champion_id) 列表，按关键词长度降序排列防短词误抢。"""
    name_to_cid: dict[str, str] = {}
    kw_to_cid: dict[str, str] = {}

    for cid, ch in champs_map.items():
        name = str(ch.get("name") or "").strip()
        title = str(ch.get("title") or "").strip()
        if name:
            name_to_cid[name] = cid
            if len(name) >= 2:
                kw_to_cid[name.lower()] = cid
        if title and len(title) >= 2:
            kw_to_cid[title.lower()] = cid
        # 接入腾讯 hero_list.js 官方 keywords（过滤掉过短单字与英文纯字母误匹配）
        raw_kw = str(ch.get("keywords") or "")
        for tok in raw_kw.split(","):
            t = tok.strip()
            if len(t) >= 2 and re.search(r"[\u4e00-\u9fff]", t):
                kw_to_cid.setdefault(t.lower(), cid)

    for nick, target_name in _CN_CHAMP_NICKNAMES.items():
        if not target_name:
            continue
        cid = name_to_cid.get(target_name)
        if cid:
            kw_to_cid[nick.lower()] = cid

    # 按长度降序排列
    return sorted(kw_to_cid.items(), key=lambda x: len(x[0]), reverse=True)


def _extract_primary_champion(title: str, matcher: list[tuple[str, str]]) -> str:
    """仅从标题中提取主角英雄（避免误抓简介里 UP 主推广其他视频的英雄，同时排除'比XX还爽'对比客串）。"""
    low = title.lower()
    hits: list[tuple[int, int, str]] = []  # (pos, -len, cid)
    for kw, cid in matcher:
        if kw.isascii():
            m = re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low)
            if not m:
                continue
            pos = m.start()
        else:
            pos = low.find(kw)
            if pos < 0:
                continue
        prefix = title[max(0, pos - 3):pos]
        if _COMPARE_PREFIX_RE.search(prefix):
            continue
        hits.append((pos, -len(kw), cid))
    if hits:
        hits.sort()
        return hits[0][2]
    return ""


def _extract_augments(
    text: str,
    valid_aug_names: set[str],
    sorted_aug_names: list[str],
) -> list[str]:
    found: list[str] = []
    # 1) 精确匹配现役海克斯名称（长词优先）
    for aname in sorted_aug_names:
        clean_a = aname.rstrip("！!")
        if len(clean_a) < 2:
            continue
        if aname in text or (len(clean_a) >= 3 and clean_a in text):
            if aname not in found:
                found.append(aname)
                if len(found) >= 3:
                    return found
    # 2) B站常见简称映射
    for alias, target in _BILI_AUGMENT_ALIASES.items():
        if target in valid_aug_names and target not in found and alias in text:
            found.append(target)
            if len(found) >= 3:
                return found
    return found


def _extract_items(text: str, items_map: dict[str, dict[str, Any]]) -> list[str]:
    found: list[str] = []
    seen_names: set[str] = set()
    # 仅匹配完整成装（价格 >= 1800 或 category == complete_equipment），同名优先标准 4 位 ID
    candidates: list[tuple[int, int, str, str]] = []
    for iid, info in items_map.items():
        iname = str(info.get("name") or "").strip()
        if len(iname) < 2:
            continue
        cat = str(info.get("category") or "")
        total = int(info.get("total") or 0)
        if cat == "complete_equipment" or total >= 1800:
            is_std = 0 if (iid.isdigit() and len(iid) == 4) else 1
            candidates.append((-len(iname), is_std, iname, iid))
    candidates.sort()
    for _, _, iname, iid in candidates:
        if iname in text and iname not in seen_names and iid not in found:
            found.append(iid)
            seen_names.add(iname)
            if len(found) >= 5:
                break
    return found


def explain_hero_augment_queries(
    champs_map: dict[str, dict[str, Any]],
    aug_map: dict[str, dict[str, Any]],
    max_heroes: int = 15,
    max_augs_per_hero: int = 3,
    max_total: int = 45,
) -> list[dict[str, Any]]:
    """可解释的 B站搜索词规划器：返回每条查询的英雄、海克斯、来源与价值分明细。

    规则（不再死板按“每英雄保底 1 个银色”硬塞配额）：
      1) 资格筛选：棱彩/金色全量候选；银色需满足「定位适配池」或「单英雄实测异常质变
         （tier 为 S/S+ 或 胜率增益 ≥ +2.5% 且样本非 low）」才允许进入候选，普通小符文直接过滤。
      2) 统一价值排序：跨稀有度按【胜率增益 × 样本置信度 + 梯队加权 + 极小稀有度平局偏向】排序。
    """
    def _hero_rank(item: tuple[str, dict[str, Any]]) -> tuple[float, float, str]:
        cid, c = item
        pop = float(c.get("pick_rate") or c.get("pickRate") or 0.0)
        games = float(c.get("games") or c.get("g") or 0.0)
        return (-pop, -games, str(cid))

    def _is_silver_outlier(stat: dict[str, Any] | None, base_wr: float) -> bool:
        if not isinstance(stat, dict) or bool(stat.get("low")):
            return False
        tier = str(stat.get("t") or "").strip().upper()
        swr = float(stat.get("swr") or stat.get("wr") or 0.0)
        games = int(stat.get("g") or 0)
        if tier in ("S+", "S") and (games == 0 or games >= 500):
            return True
        if swr > 0 and (swr - base_wr) >= 0.025 and (games == 0 or games >= 500):
            return True
        return False

    def _classify_source(
        info: dict[str, Any],
        hero_silvers: set[str],
        stat: dict[str, Any] | None,
        base_wr: float,
    ) -> str:
        name = str(info.get("name") or "").strip()
        if not name:
            return ""
        rarity = str(info.get("rarity") or "").strip().lower()
        if rarity in ("gold", "prismatic", "金色", "棱彩", "彩色"):
            return "gold_or_prismatic"
        if rarity in ("silver", "银色"):
            if _is_silver_outlier(stat, base_wr):
                return "outlier_silver"
            if name in hero_silvers:
                return "role_silver"
        return ""

    def _value_score(
        info: dict[str, Any],
        stat: dict[str, Any] | None,
        base_wr: float,
    ) -> tuple[float, float]:
        rarity = str(info.get("rarity") or "").strip().lower()
        tie_bias = (
            0.003 if rarity in ("prismatic", "棱彩", "彩色")
            else (0.002 if rarity in ("gold", "金色") else 0.0)
        )
        if not isinstance(stat, dict) or not stat:
            return tie_bias, 0.0
        swr = float(stat.get("swr") or stat.get("wr") or 0.0)
        delta = (swr - base_wr) if swr > 0 else 0.0
        games = int(stat.get("g") or 0)
        conf = min(1.0, (games / 5000.0) ** 0.25) if games > 0 else 0.85
        if bool(stat.get("low")):
            conf *= 0.7
        tier = str(stat.get("t") or "").strip().upper()
        tier_bonus = (
            0.015 if tier == "S+"
            else (0.010 if tier == "S" else (0.004 if tier == "A" else 0.0))
        )
        return delta * conf + tier_bonus + tie_bias, delta

    ranked_heroes = sorted(champs_map.items(), key=_hero_rank)[: max(0, int(max_heroes))]
    plan: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(entry: dict[str, Any]) -> bool:
        q = re.sub(r"\s+", " ", str(entry.get("query") or "")).strip()
        if not q or q in seen:
            return False
        if len(plan) >= max_total:
            return True
        seen.add(q)
        entry["query"] = q
        plan.append(entry)
        return len(plan) >= max_total

    for _cid, champ in ranked_heroes:
        hero_name = str(champ.get("name") or champ.get("title") or "").strip()
        if not hero_name:
            continue
        if _add({
            "query": f"{hero_name}海克斯大乱斗套路",
            "hero": hero_name,
            "augment": "",
            "rarity": "",
            "source": "hero_overview",
            "score": 0.0,
            "delta_wr": 0.0,
            "tier": "",
            "games": int(champ.get("games") or 0),
        }):
            break

        base_wr = float(champ.get("win_rate") or 0.5)
        hero_silvers = get_role_matched_silvers(champ.get("roles"))
        champ_augs = champ.get("augments") or {}
        candidates: list[tuple[float, str, dict[str, Any]]] = []
        if isinstance(champ_augs, dict) and champ_augs:
            for aid, stat in champ_augs.items():
                ainfo = aug_map.get(str(aid)) or {}
                st = stat if isinstance(stat, dict) else None
                src = _classify_source(ainfo, hero_silvers, st, base_wr)
                if not src:
                    continue
                aname = str(ainfo.get("name") or "").strip()
                sc, delta = _value_score(ainfo, st, base_wr)
                candidates.append((-sc, aname, {
                    "hero": hero_name,
                    "augment": aname,
                    "rarity": str(ainfo.get("rarity") or "").strip().lower(),
                    "source": src,
                    "score": round(sc, 5),
                    "delta_wr": round(delta, 4),
                    "tier": str((st or {}).get("t") or "").strip().upper(),
                    "games": int((st or {}).get("g") or 0),
                }))
        else:
            for _aid, ainfo in aug_map.items():
                src = _classify_source(ainfo, hero_silvers, None, base_wr)
                if not src:
                    continue
                aname = str(ainfo.get("name") or "").strip()
                sc, delta = _value_score(ainfo, None, base_wr)
                candidates.append((-sc, aname, {
                    "hero": hero_name,
                    "augment": aname,
                    "rarity": str(ainfo.get("rarity") or "").strip().lower(),
                    "source": src,
                    "score": round(sc, 5),
                    "delta_wr": round(delta, 4),
                    "tier": "",
                    "games": 0,
                }))

        candidates.sort(key=lambda x: (x[0], x[1]))
        picked: list[dict[str, Any]] = []
        picked_names: set[str] = set()
        for _neg_sc, aname, meta in candidates:
            if aname not in picked_names:
                picked_names.add(aname)
                picked.append(meta)
            if len(picked) >= max_augs_per_hero:
                break

        for meta in picked:
            if _add({**meta, "query": f"{hero_name} {meta['augment']} 出装推荐"}):
                return plan
            if _add({**meta, "query": f"{hero_name} {meta['augment']}"}):
                return plan

    for kw_silver in ("唯快不破", "纯粹主义者 - 术师"):
        if _add({
            "query": f"海克斯大乱斗 {kw_silver} 出装推荐",
            "hero": "",
            "augment": kw_silver,
            "rarity": "silver",
            "source": "global_fallback_silver",
            "score": 0.0,
            "delta_wr": 0.0,
            "tier": "",
            "games": 0,
        }):
            break
    return plan


def build_hero_augment_queries(
    champs_map: dict[str, dict[str, Any]],
    aug_map: dict[str, dict[str, Any]],
    max_heroes: int = 15,
    max_augs_per_hero: int = 3,
    max_total: int = 45,
) -> list[str]:
    """生成热门英雄 ×（金/彩 + 高价值银色）的精准 B站搜索词列表（复用 explain_hero_augment_queries）。"""
    return [
        item["query"]
        for item in explain_hero_augment_queries(
            champs_map,
            aug_map,
            max_heroes=max_heroes,
            max_augs_per_hero=max_augs_per_hero,
            max_total=max_total,
        )
    ]


def format_query_plan_lines(plan: list[dict[str, Any]]) -> list[str]:
    """将 explain_hero_augment_queries() 结果格式化为可读干跑预览行，便于抓前核对搜索配额。"""
    lines: list[str] = []
    for idx, item in enumerate(plan, 1):
        src = str(item.get("source") or "")
        if src == "hero_overview":
            tag = "英雄总览"
        elif src == "gold_or_prismatic":
            tag = "棱彩" if item.get("rarity") in ("prismatic", "棱彩", "彩色") else "金色"
        elif src == "outlier_silver":
            tag = "银色质变"
        elif src == "role_silver":
            tag = "银色定位"
        else:
            tag = "兜底银色"
        delta = float(item.get("delta_wr") or 0.0)
        delta_txt = f"{delta * 100:+.2f}%" if item.get("augment") and delta != 0.0 else ""
        tier = str(item.get("tier") or "")
        meta = " ".join(x for x in (tag, tier, delta_txt) if x)
        lines.append(f"{idx:2d}. [{meta}] {item.get('query', '')}")
    return lines


def sync_bilibili_playstyles(
    champs_map: dict[str, dict[str, Any]],
    aug_map: dict[str, dict[str, Any]],
    items_map: dict[str, dict[str, Any]],
    tp_map: dict[str, list[dict[str, Any]]],
    pick_coherent_items: Callable[[dict[str, Any], list[str], str, set[str]], list[str]],
    timeout: float = 10.0,
    targeted_queries: bool = True,
    max_targeted_queries: int = 30,
) -> tuple[bool, int]:
    """从 B站公开搜索抓取海克斯大乱斗热门套路并增量写入 tp_map。

    Returns:
        (ok, added_count)
    """
    valid_aug_names = {str(v.get("name") or "") for v in aug_map.values() if v.get("name")}
    sorted_aug_names = sorted(valid_aug_names, key=len, reverse=True)
    valid_item_ids = set(items_map.keys())
    champ_matcher = _build_champion_matcher(champs_map)

    existing_ids: set[str] = set()
    for plist in tp_map.values():
        if isinstance(plist, list):
            for p in plist:
                pid = str(p.get("id") or "")
                if pid:
                    existing_ids.add(pid)

    raw_items: list[tuple[str, dict[str, Any]]] = []
    any_ok = False

    video_queries = list(BILI_VIDEO_QUERIES)
    if targeted_queries and max_targeted_queries > 0:
        for q in build_hero_augment_queries(champs_map, aug_map, max_total=max_targeted_queries):
            if q not in video_queries:
                video_queries.append(q)

    for kw in video_queries:
        try:
            res = _bili_search("video", kw, page_size=25, timeout=timeout)
            any_ok = True
            for it in res:
                raw_items.append(("video", it))
            time.sleep(0.12)
        except Exception:
            continue

    for kw in BILI_ARTICLE_QUERIES:
        try:
            res = _bili_search("article", kw, page_size=15, timeout=timeout)
            any_ok = True
            for it in res:
                raw_items.append(("article", it))
            time.sleep(0.12)
        except Exception:
            continue

    if not any_ok:
        return False, 0

    seen_keys: set[str] = set()
    added = 0

    for kind, item in raw_items:
        if kind == "video":
            bvid = str(item.get("bvid") or "").strip()
            if not bvid or bvid in seen_keys:
                continue
            seen_keys.add(bvid)
            pid = f"bili_{bvid}"
            if pid in existing_ids:
                continue
            play = int(item.get("play") or 0)
            if play < 1500:
                continue
            title = _strip_html(str(item.get("title") or ""))
            desc = _strip_html(str(item.get("description") or ""))
            author = str(item.get("author") or "").strip()
            src_url = f"https://www.bilibili.com/video/{bvid}"
            hot_tag = "B站热播" if play >= 30000 else "B站黑科技"
            stat_txt = f"{play / 10000:.1f}万播放" if play >= 10000 else f"{play}播放"
        else:
            cvid = str(item.get("id") or "").strip()
            if not cvid or f"cv{cvid}" in seen_keys:
                continue
            seen_keys.add(f"cv{cvid}")
            pid = f"bili_cv{cvid}"
            if pid in existing_ids:
                continue
            view = int(item.get("view") or 0)
            if view < 500:
                continue
            title = _strip_html(str(item.get("title") or ""))
            desc = _strip_html(str(item.get("desc") or ""))
            author = str(item.get("author") or "").strip()
            src_url = f"https://www.bilibili.com/read/cv{cvid}"
            hot_tag = "B站攻略"
            stat_txt = f"{view / 10000:.1f}万阅读" if view >= 10000 else f"{view}阅读"

        full_text = f"{title} {desc}"
        if not _ARAM_CONTEXT_RE.search(full_text):
            continue
        if any(ex in full_text for ex in _EXCLUDE_KEYWORDS):
            continue

        cid = _extract_primary_champion(title, champ_matcher)
        if not cid or cid not in champs_map:
            continue

        # 符文优先从标题提取，避免误抓简介里推广其他视频的符文
        augs = _extract_augments(title, valid_aug_names, sorted_aug_names)
        if not augs and "▶" not in desc and "BV1" not in desc:
            augs = _extract_augments(desc, valid_aug_names, sorted_aug_names)
        if not augs:
            continue

        clean_title = _clean_build_title(title)
        if len(clean_title) < 4:
            cname = str(champs_map[cid].get("name") or cid)
            clean_title = f"{augs[0]}·{cname}B站套路"

        plist = tp_map.setdefault(cid, [])
        # 同英雄若已有同主符文的 B站套路或同名套路则跳过防重复刷屏
        if any(
            p.get("name") == clean_title
            or (str(p.get("id") or "").startswith("bili_") and augs[0] in (p.get("coreAugments") or []))
            for p in plist
        ):
            continue

        item_text = title if ("▶" in desc or "BV1" in desc) else full_text
        explicit_items = _extract_items(item_text, items_map)
        # 严格防造假：只有原文显式提及至少 2 件真实装备时才写入核心装备，绝不再用模板瞎猜 5 件出装
        if len(explicit_items) >= 2:
            core_items = explicit_items[:6]
            when_use = f"抽到【{' / '.join(augs[:2])}】即可成型（装备提取自原帖）"
        else:
            core_items = []
            when_use = f"抽到【{' / '.join(augs[:2])}】可玩，原帖未写明完整出装，请点原视频核对实机出装"

        meta_prefix = f"B站 UP主「{author}」({stat_txt})" if author else f"B站热门({stat_txt})"
        desc_snip = desc[:90].strip() if desc and desc != "-" and desc != author else ""
        summary = f"{meta_prefix}：{clean_title}" + (f" | {desc_snip}" if desc_snip else "")
        evidence_quotes = [f"{title} | {desc_snip}" if desc_snip else title]

        skill_m = re.search(r"主([QWEqwe])副([QWEqwe])", full_text)
        skill_order = f"主{skill_m.group(1).upper()}副{skill_m.group(2).upper()} · 有R点R" if skill_m else ""

        new_entry: dict[str, Any] = {
            "id": pid,
            "name": clean_title,
            "platform": "B站热门",
            "hotTag": hot_tag,
            "summary": summary,
            "coreAugments": augs[:3],
            "optionalAugments": [],
            "coreItemIds": core_items,
            "evidenceQuotes": evidence_quotes,
            "skillOrder": skill_order,
            "whenToUse": when_use,
            "whenNotToUse": "",
            "sourceUrl": src_url,
        }
        rep = score_build_confidence(new_entry)
        new_entry["confidence"] = rep.score
        new_entry["confidenceGrade"] = rep.grade
        new_entry["confidenceReasons"] = list(rep.reasons)
        new_entry["lowConfidence"] = rep.grade in ("C", "D")
        plist.append(new_entry)
        tp_map[cid] = sort_and_tag_playstyles(plist)
        existing_ids.add(pid)
        added += 1

    return True, added
