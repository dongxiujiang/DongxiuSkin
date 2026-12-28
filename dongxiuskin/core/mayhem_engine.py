"""DongxiuSkinMayhemEngine - 海克斯大乱斗词典模糊匹配、协同评分与多流派动态出装引擎。

数据源：完全基于开源社区真实数据驱动（无手写硬编码凑数）：
  - czgreat/aramhex-data（国服 1,566 万场海克斯大乱斗实时统计）
  - wanwulizhi/hex-brawl-assistant（海斗大师社区流派套路库 playstyles.json + 1,038 套出装）
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .mayhem_data import DongxiuSkinMayhemDataStore

_NOISE_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")

# 常见中文游戏字体 OCR 形近/同音混淆字归一表（仅用于闭集海克斯词库模糊消歧）
_OCR_CONFUSION_MAP = str.maketrans({
    "凌": "棱",
    "暂": "斩",
    "朱": "珠",
    "练": "炼",
    "欲": "狱",
    "户": "护",
    "讯": "迅",
    "织": "炽",
    "迭": "叠",
    "曜": "耀",
    "嗜": "噬",
    "奕": "弈",
    "烈": "冽",
    "驱": "躯",
    "换": "焕",
    "红": "虹",
    "毫": "豪",
    "憾": "撼",
    "密": "秘",
    "蜜": "秘",
    "末": "未",
    "已": "己",
    "巳": "己",
    "拔": "拨",
    "博": "搏",
    "搏": "搏",
    "辨": "辩",
    "瓣": "辩",
    "贯": "贯",
    "冠": "冠",
    "竞": "竟",
    "茶": "荼",
    "徒": "徒",
    "陡": "徒",
    "戊": "戌",
    "戌": "戌",
    "戍": "戌",
    "軍": "重",
    "嘯": "叽",
    "爪": "抓",
})


def _normalize_ocr_text(text: str) -> str:
    return _clean_text(text).translate(_OCR_CONFUSION_MAP)

TIER_RANK: dict[str, int] = {"S": 5, "A": 4, "B": 3, "C": 2, "D": 1}

TAG_LABELS_ZH: dict[str, str] = {
    "crit_ability": "暴击技能",
    "onhit": "攻速特效",
    "haste": "极速冷却",
    "hp_stack": "生命坦度",
    "shield_heal": "护盾治疗",
    "burn_dot": "灼烧持续",
    "ap_burst": "法强爆发",
    "ad_crit": "暴击输出",
    "ad_burst": "穿甲爆发",
    "item_haste": "装备冷却",
    "mobility": "高机动",
    "ult_combo": "大招联动",
}

DEFAULT_BOOT_BY_STYLE: dict[str, str] = {
    "ap_burst": "3020",
    "burn_dot": "3020",
    "haste": "3158",
    "shield_heal": "3158",
    "ad_crit": "3006",
    "onhit": "3006",
    "ad_burst": "3158",
    "hp_stack": "3111",
}


def format_situational_short_tag(condition: str, item_name: str = "", compact: bool = False) -> tuple[str, str]:
    """将博主口播的可选补装触发条件归一为醒目场景短签，返回 (短签文本, 主题色Hex)。"""
    raw = str(condition or "").strip()
    iname = str(item_name or "").strip()
    prefix = "选·" if compact else "可选·"
    blob = f"{raw} {iname}"

    # 优先依据口播条件精准归类（AP多 / AD暴击多 / 缺吸血 / 打肉缺伤 / 怕控制 / 重伤 / 破盾 / 保命等）
    rules: tuple[tuple[tuple[str, ...], str, str], ...] = (
        (("AP多", "ap多", "法伤多", "法师多", "魔法伤害多", "魔抗", "自然之力", "败魔", "饮魔刀", "玛莫提乌斯"), "AP多", "#0369a1"),
        (("暴击多", "暴击", "兰顿"), "暴击/AD多", "#b45309"),
        (("AD多", "ad多", "菜刀", "物理伤害多", "物理多", "护甲", "冰霜之心", "荆棘之甲"), "AD多", "#b45309"),
        (("怕控制", "解控", "控制多", "水银"), "怕控制", "#7c3aed"),
        (("减治疗", "重伤", "回血多", "打奶", "凡性", "莫雷洛"), "重伤", "#be123c"),
        (("女妖", "夜之锋刃", "白盾", "高额护盾", "破盾", "巨蛇之牙"), "破盾", "#c2410c"),
        (("缺吸血", "吸血", "续航"), "缺吸血", "#047857"),
        (("会心", "治疗", "振奋"), "回血/会心", "#047857"),
        (("缺伤害", "打肉", "坦克多", "前排多", "穿透", "大穿", "多米尼克", "虚空之杖"), "打肉/缺伤", "#be123c"),
        (("长手多", "长手"), "长手多", "#4338ca"),
        (("短手多", "近战多", "短手"), "近战多", "#4338ca"),
        (("保命", "防切", "防秒", "沙漏", "复活", "中娅", "守护天使"), "保命", "#6d28d9"),
        (("无纯粹", "没有纯粹"), "无纯粹选", "#6366f1"),
        (("压缩", "冷却", "减CD", "极速"), "补冷却", "#0f766e"),
    )
    for kws, label, color in rules:
        if any(k in raw for k in kws):
            short_lbl = label.replace("暴击/AD多", "暴击多").replace("打肉/缺伤", "打肉").replace("回血/会心", "回血") if compact else label
            return f"{prefix}{short_lbl}", color
    # 次级：若口播条件较泛（如“按阵容选”），结合装备本身定位提示
    for kws, label, color in rules:
        if any(k in blob for k in kws):
            short_lbl = label.replace("暴击/AD多", "暴击多").replace("打肉/缺伤", "打肉").replace("回血/会心", "回血") if compact else label
            return f"{prefix}{short_lbl}", color

    cleaned = re.sub(
        r"^(?:第[0-9四五六]件(?:开始|起|后)?|后续|后面|口播提及|时间轴HUD(?:显示)?|对面|敌方|拿到|需要|想要|追求|想)+",
        "",
        raw,
    )
    cleaned = re.sub(r"(?:时出|时补出|时考虑|时可选|可选|可替换|备选|补出|选择|作为备选装备|时)$", "", cleaned).strip("，,。；;、：: ")
    if cleaned:
        lim = 3 if compact else 5
        return f"{prefix}{cleaned[:lim]}", "#4f46e5"
    return (f"{prefix}看阵容"), "#4f46e5"


def _clean_text(text: str) -> str:
    return _NOISE_RE.sub("", text or "").strip()


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _text_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
        return 0.72 + 0.25 * (len(shorter) / max(len(longer), 1))
    dist = _levenshtein(a, b)
    return max(0.0, 1.0 - dist / max(len(a), len(b)))


@dataclass
class AugmentMatch:
    augment_id: str
    name: str
    rarity: str
    confidence: float
    raw_text: str = ""


@dataclass
class AugmentCardAdvice:
    slot_index: int
    augment_id: str
    name: str
    rarity: str
    tier: str
    win_rate: float
    smoothed_wr: float
    games: int
    score: float
    recommended: bool = False
    reason: str = ""
    synergy_with: list[str] = field(default_factory=list)
    reroll_suggested: bool = False
    conflict_warning: str = ""
    matches_locked_style: bool = False


@dataclass
class BuildItemAdvice:
    item_id: str
    name: str
    icon_url: str
    is_boot: bool = False
    owned: bool = False
    is_next: bool = False
    synergy_reason: str = ""
    alt_item_id: str = ""
    alt_name: str = ""


@dataclass
class PlaystyleBuild:
    style_id: str
    title: str
    badge: str
    summary: str
    key_augments: list[str]
    items: list[BuildItemAdvice]
    tags: list[str] = field(default_factory=list)
    win_rate: float = 0.0
    pick_rate: float = 0.0
    when_to_use: str = ""
    when_not_to_use: str = ""
    source: str = "多站整合"
    platform: str = ""
    hot_tag: str = ""
    matched_augments: list[str] = field(default_factory=list)
    match_score: float = 0.0
    skill_order: str = ""
    skill_tip: str = ""
    situational_items: list[BuildItemAdvice] = field(default_factory=list)
    source_url: str = ""
    creator_name: str = ""
    prerequisite_tags: list[str] = field(default_factory=list)
    core_stage_note: str = ""
    optional_augments: list[str] = field(default_factory=list)
    time_range: str = ""
    risk_flags: list[str] = field(default_factory=list)
    core_slot_choices: list[dict[str, Any]] = field(default_factory=list)
    order_incomplete: bool = False
    user_verified: bool = False


@dataclass
class DynamicBuildAdvice:
    champion_id: str
    champion_name: str
    archetype_label: str
    picked_augments: list[dict[str, str]]
    items: list[BuildItemAdvice]
    notes: list[str] = field(default_factory=list)
    active_style_id: str = ""
    playstyles: list[PlaystyleBuild] = field(default_factory=list)
    skill_order: str = ""
    skill_tip: str = ""
    situational_items: list[BuildItemAdvice] = field(default_factory=list)
    locked_style_id: str = ""
    creator_name: str = ""
    platform: str = ""
    prerequisite_tags: list[str] = field(default_factory=list)
    source_url: str = ""
    is_verified: bool = False
    user_verified: bool = False
    is_stat_fallback: bool = False
    core_stage_note: str = ""
class DongxiuSkinMayhemEngine:
    """海克斯大乱斗核心推荐引擎（完全由社区统计与海斗大师流派库驱动）。"""

    def __init__(self, store: DongxiuSkinMayhemDataStore) -> None:
        self.store = store

    def match_augment_text(
        self,
        ocr_text: str,
        hint_rarity: str = "",
        min_confidence: float = 0.56,
    ) -> AugmentMatch | None:
        raw_stripped = (ocr_text or "").strip().replace("!", "！").replace(" ", "")
        cleaned = _clean_text(ocr_text)
        if not cleaned:
            return None
        norm_q = cleaned.translate(_OCR_CONFUSION_MAP)

        best: AugmentMatch | None = None
        best_score = 0.0
        for aug_id, info in self.store.augments.items():
            name = str(info.get("name") or "")
            rarity = str(info.get("rarity") or "silver")
            cname = _clean_text(name)
            if not cname:
                continue
            # 单字海克斯（如“邦！”）仅在精确命中时匹配，避免单字噪音误触发
            if len(cleaned) < 2 or len(cname) < 2:
                if raw_stripped == name.replace("!", "！").replace(" ", "") or cleaned == cname:
                    return AugmentMatch(
                        augment_id=str(aug_id),
                        name=name,
                        rarity=rarity,
                        confidence=1.0,
                        raw_text=ocr_text,
                    )
                continue

            sim_raw = _text_similarity(cleaned, cname)
            norm_c = cname.translate(_OCR_CONFUSION_MAP)
            sim_norm = _text_similarity(norm_q, norm_c)
            # 若 OCR 漏掉“叠”字（如“属性属性！”→“属性叠属性！”），补一次去“叠”等价比对
            if "叠" in cname and "叠" not in cleaned:
                sim_die = _text_similarity(cleaned, cname.replace("叠", "")) * 0.97
            else:
                sim_die = 0.0
            # 形近字归一化匹配给极轻微折扣，确保精确原字始终高于形近替字
            sim = max(sim_raw, sim_norm * 0.985, sim_die)

            # 同名仅标点不同时（如“罪恶快感” vs “罪恶快感！”），精确标点优先
            if cleaned == cname and raw_stripped == name.replace("!", "！").replace(" ", ""):
                sim = 1.0
            elif cleaned == cname:
                sim = min(sim, 0.99)

            # 长度差异过大时抑制短词误包含（例如长描述句里恰好出现 2 字海克斯名）
            if len(cleaned) > len(cname) + 4 and len(cname) <= 3:
                sim *= 0.72

            bonus = 0.04 if (hint_rarity and hint_rarity == rarity and sim < 0.99) else 0.0
            score = min(1.0, sim + bonus)
            if score > best_score:
                best_score = score
                best = AugmentMatch(
                    augment_id=str(aug_id),
                    name=name,
                    rarity=rarity,
                    confidence=round(score, 3),
                    raw_text=ocr_text,
                )

        if best and best.confidence >= min_confidence:
            return best
        return None

    def _augment_tags(self, aug_id: str) -> set[str]:
        info = self.store.augments.get(str(aug_id)) or {}
        return {t for t in (info.get("tags") or []) if not str(t).startswith("tier_")}

    def get_augment_synergy_hint(self, champion_id: int | str, augment_id: str) -> str:
        cid = str(champion_id)
        aid = str(augment_id)
        parts: list[str] = []

        champ_aug_items = self.store.augment_items.get(cid) or {}
        for entry in (champ_aug_items.get(aid) or [])[:2]:
            iid = str(entry.get("item") or "")
            iname = str((self.store.items.get(iid) or {}).get("name") or "")
            delta = float(entry.get("delta") or 0.0)
            if iname and delta >= 0.008:
                parts.append(f"{iname}(+{delta * 100:.1f}%)")

        if not parts:
            aname = str((self.store.augments.get(aid) or {}).get("name") or "")
            for rule in self.store.synergy_rules:
                kws = rule.get("augment_keywords") or []
                if any(kw in aname for kw in kws):
                    inames = [
                        str((self.store.items.get(str(iid)) or {}).get("name") or "")
                        for iid in (rule.get("recommended_items") or [])[:2]
                    ]
                    inames = [n for n in inames if n]
                    if inames:
                        parts.extend(inames)
                        break

        return " / ".join(parts[:2]) if parts else "-"

    def _get_conflict_exclusions(self, picked_ids: list[str]) -> tuple[set[str], set[str], list[str]]:
        """根据已选海克斯返回 (互斥海克斯名集合, 互斥装备ID集合, 冲突提示列表)。"""
        picked_names = {
            str((self.store.augments.get(str(pid)) or {}).get("name") or "")
            for pid in picked_ids
        }
        ex_augs: set[str] = set()
        ex_items: set[str] = set()
        notes: list[str] = []
        for rule in getattr(self.store, "conflict_rules", []):
            trigger = str(rule.get("augment") or "")
            if trigger and any(trigger in pn for pn in picked_names):
                for ea in (rule.get("exclude_augments") or []):
                    ex_augs.add(str(ea))
                for ei in (rule.get("exclude_items") or []):
                    ex_items.add(str(ei))
                r_txt = str(rule.get("reason") or "")
                if r_txt and r_txt not in notes:
                    notes.append(r_txt)
        return ex_augs, ex_items, notes

    def _classify_archetype(
        self,
        champ: dict[str, Any],
        item_ids: list[str] | None = None,
        tags: list[str] | None = None,
    ) -> str:
        """精确区分当前路线定位：tank / bruiser / ap / ad_onhit / ad_crit / support。"""
        iset = {str(x) for x in (item_ids or [])}
        tset = set(tags or [])
        if not iset and (champ.get("core_builds") or []):
            first_b = champ["core_builds"][0]
            iset = {str(x) for x in (first_b.get("items") or [])}
            tset |= set(first_b.get("tags") or [])

        support_items = {"3107", "3222", "6617", "3504", "4005"}
        tank_items = {"3084", "3083", "2502", "3075", "3068", "3065", "6665", "3143"}
        bruiser_items = {"3078", "6610", "6333", "3053", "3071", "3074", "3748", "6631", "3161"}
        ap_items = {"3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157", "3116", "4628", "4629", "4633", "3115", "3100"}
        onhit_items = {"3124", "3153", "6672", "3091", "3085"}
        crit_items = {"3031", "3032", "6676", "3036", "3508", "6675", "6673"}

        if len(iset & support_items) >= 2 or ("shield_heal" in tset and len(iset & support_items) >= 1):
            return "support"
        if len(iset & tank_items) >= 2:
            return "tank"
        if len(iset & ap_items) >= 2:
            return "ap"
        if len(iset & bruiser_items) >= 2:
            return "bruiser"
        if len(iset & onhit_items) >= 2 and "3031" not in iset:
            return "ad_onhit"
        if len(iset & crit_items) >= 1 or len(iset & onhit_items) >= 1:
            return "ad_crit"
        dmg = self._champion_damage_profile(champ)
        if dmg == "ap":
            return "ap"
        if dmg == "ad":
            return "ad_crit"
        return "bruiser"

    def _resolve_rule_items(self, rule: dict[str, Any], archetype: str) -> list[str]:
        """按英雄/路线定位解析规则联动装备，杜绝远程出心之钢、蛮王出残疫等缝合怪。"""
        if rule.get("melee_only_for_auto") and archetype not in ("tank", "bruiser"):
            return []
        arch_map = rule.get("archetype_items") or {}
        if isinstance(arch_map, dict) and archetype in arch_map:
            return [str(x) for x in (arch_map.get(archetype) or []) if str(x) in self.store.items]
        if isinstance(arch_map, dict) and "default" in arch_map:
            return [str(x) for x in (arch_map.get("default") or []) if str(x) in self.store.items]
        return [str(x) for x in (rule.get("recommended_items") or []) if str(x) in self.store.items]

    def _build_situational_items(
        self,
        archetype: str,
        core_item_ids: list[str],
        owned_set: set[str],
        excluded_items: set[str],
        explicit_ids: list[str] | None = None,
    ) -> list[BuildItemAdvice]:
        """生成 2-3 件情境替换装（打肉 / 重伤 / 保命），避免死板 6 件套模板。"""
        core_set = {str(x) for x in core_item_ids}
        label_map = {
            "3036": "打肉穿透",
            "3033": "重伤打奶",
            "3135": "打魔抗穿透",
            "3165": "法系重伤",
            "3157": "防切保命",
            "6673": "防秒护盾",
            "6333": "物理防秒",
            "3075": "反伤重伤",
            "3143": "防暴击",
            "6665": "双抗拉满",
            "3065": "抗法增疗",
            "3153": "打高血量",
            "2503": "补灼烧CD",
            "4645": "斩杀脆皮",
            "3089": "极限法强",
            "3084": "叠血拉满",
            "4629": "拉扯移速",
            "3222": "解控保排",
            "2517": "极限急速",
            "3100": "爆发替代",
            "3158": "前期CD鞋",
            "6675": "半肉暴击",
            "3031": "暴击爆发",
            "3748": "血量转AD",
            "6676": "残血斩杀",
            "6696": "刷新大招",
        }
        defaults_by_arch: dict[str, list[str]] = {
            "ap": ["3157", "3135", "3165"],
            "ad_crit": ["3036", "3033", "6673"],
            "ad_onhit": ["3153", "3033", "6673"],
            "bruiser": ["6333", "3033", "3053"],
            "tank": ["3075", "6665", "3143"],
            "support": ["3222", "3107", "3157"],
        }
        candidates = list(explicit_ids or []) + defaults_by_arch.get(archetype, ["3157", "3033", "3036"])
        out: list[BuildItemAdvice] = []
        seen: set[str] = set()
        for raw_id in candidates:
            iid = str(raw_id)
            if iid in core_set or iid in seen or iid in excluded_items or iid not in self.store.items:
                continue
            seen.add(iid)
            meta = self.store.items.get(iid) or {}
            out.append(
                BuildItemAdvice(
                    item_id=iid,
                    name=str(meta.get("name") or f"装备#{iid}"),
                    icon_url=str(meta.get("icon") or ""),
                    is_boot=False,
                    owned=iid in owned_set,
                    is_next=False,
                    synergy_reason=label_map.get(iid, "情境替换"),
                )
            )
            if len(out) >= 3:
                break
        return out

    def recommend_augments(
        self,
        champion_id: int | str,
        candidate_ids: list[str],
        picked_ids: list[str] | None = None,
        locked_style_id: str = "",
    ) -> list[AugmentCardAdvice]:
        cid = str(champion_id)
        champ = self.store.champions.get(cid) or {}
        base_wr = float(champ.get("win_rate") or 0.5)
        champ_augs: dict[str, dict[str, Any]] = champ.get("augments") or {}

        picked = [str(x) for x in (picked_ids or []) if str(x) in self.store.augments]
        picked_tags: set[str] = set()
        for pid in picked:
            picked_tags.update(self._augment_tags(pid))

        excluded_augs, _, _ = self._get_conflict_exclusions(picked)

        # 若玩家锁定了目标流派（赌海克斯模式），三选一围绕该流派核心海克斯与标签评估
        locked_style: PlaystyleBuild | None = None
        if locked_style_id:
            for ps in self.recommend_playstyles(cid, picked_ids=picked):
                if ps.style_id == locked_style_id:
                    locked_style = ps
                    break

        locked_key_augs = list(locked_style.key_augments) if locked_style else []
        locked_tag_set = set(locked_style.tags) if locked_style else set()
        if locked_style is not None:
            locked_arch = self._classify_archetype(
                champ,
                item_ids=[it.item_id for it in locked_style.items if not it.is_boot],
                tags=locked_style.tags,
            )
            if locked_arch not in ("tank", "bruiser"):
                locked_tag_set.discard("hp_stack")

        results: list[AugmentCardAdvice] = []
        any_locked_hit = False
        for idx, raw_aid in enumerate(candidate_ids):
            aid = str(raw_aid)
            ainfo = self.store.augments.get(aid) or {}
            aname = str(ainfo.get("name") or f"海克斯#{aid}")
            rarity = str(ainfo.get("rarity") or "silver")
            stat = champ_augs.get(aid) or {}

            games = int(stat.get("g") or 0)
            wr = float(stat.get("wr") or base_wr)
            swr = float(stat.get("swr") or base_wr)
            tier = str(stat.get("t") or "B")

            ctags = self._augment_tags(aid)
            overlap = ctags & picked_tags
            synergy_names: list[str] = []
            if overlap:
                for pid in picked:
                    if self._augment_tags(pid) & overlap:
                        pname = str((self.store.augments.get(pid) or {}).get("name") or "")
                        if pname and pname not in synergy_names:
                            synergy_names.append(pname)
            synergy_bonus = min(len(overlap) * 0.012, 0.028)

            conflict_warning = ""
            conflict_penalty = 0.0
            if any(ea in aname or aname in ea for ea in excluded_augs):
                conflict_warning = "与已选海克斯冲突(避坑)"
                conflict_penalty = -0.35

            matches_locked = False
            locked_bonus = 0.0
            if locked_style is not None:
                if any(ka and (ka in aname or aname in ka) for ka in locked_key_augs):
                    matches_locked = True
                    any_locked_hit = True
                    locked_bonus = 0.25
                elif ctags & locked_tag_set:
                    locked_bonus = 0.06

            score = swr + synergy_bonus + locked_bonus + conflict_penalty
            reason_parts: list[str] = []
            if conflict_warning:
                reason_parts.append(f"⚠️ {conflict_warning}")
            elif matches_locked and locked_style is not None:
                short_st = locked_style.title.split("·")[0]
                reason_parts.append(f"🎯 命中【{short_st}】核心必拿")
            elif locked_bonus > 0 and locked_style is not None:
                short_st = locked_style.title.split("·")[0]
                reason_parts.append(f"契合【{short_st}】思路")

            delta_wr = (wr - base_wr) * 100.0 if games >= 200 else (swr - base_wr) * 100.0
            if games >= 200:
                sign = "+" if delta_wr >= 0 else ""
                reason_parts.append(f"胜率{wr * 100:.1f}%({sign}{delta_wr:.1f}%)")
            elif games > 0:
                reason_parts.append(f"参考胜率{swr * 100:.1f}%")
            else:
                reason_parts.append("冷门/新海克斯")

            if synergy_names and not conflict_warning:
                reason_parts.append(f"联动【{synergy_names[0]}】")
            elif tier == "S" and not conflict_warning and not matches_locked:
                reason_parts.append("版本S级")

            results.append(
                AugmentCardAdvice(
                    slot_index=idx,
                    augment_id=aid,
                    name=aname,
                    rarity=rarity,
                    tier=tier,
                    win_rate=round(wr, 4),
                    smoothed_wr=round(swr, 4),
                    games=games,
                    score=round(score, 4),
                    recommended=False,
                    reason=" · ".join(reason_parts),
                    synergy_with=synergy_names,
                    reroll_suggested=False,
                    conflict_warning=conflict_warning,
                    matches_locked_style=matches_locked,
                )
            )

        if results:
            non_conflict = [c for c in results if not c.conflict_warning]
            pool = non_conflict if non_conflict else results
            best_card = max(pool, key=lambda x: (x.score, TIER_RANK.get(x.tier, 0), x.games))

            # Reroll 判定：① 锁定赌套路模式且 3 张都未命中目标核心且无 S 级救场卡；② 随缘模式但 3 张全弱（最高仅 C/D 且平滑胜率 < 48.5%）
            should_reroll = False
            if locked_style is not None and not any_locked_hit and best_card.tier != "S" and best_card.smoothed_wr < 0.525:
                should_reroll = True
                reroll_msg = "未出目标海克斯建议刷新"
            elif locked_style is None and TIER_RANK.get(best_card.tier, 0) <= TIER_RANK["C"] and best_card.smoothed_wr < 0.485:
                should_reroll = True
                reroll_msg = "三张偏弱建议刷新"
            else:
                reroll_msg = ""

            if should_reroll:
                for c in results:
                    c.reroll_suggested = True
                best_card.reason = f"🔄 {reroll_msg} · {best_card.reason}"
            else:
                best_card.recommended = True

        return results

    def _champion_native_items(self, champ: dict[str, Any]) -> set[str]:
        native: set[str] = set()
        for b in (champ.get("core_builds") or []):
            for iid in (b.get("items") or []):
                native.add(str(iid))
        for iid in (champ.get("flex_items") or []):
            native.add(str(iid))
        return native

    def _champion_damage_profile(self, champ: dict[str, Any]) -> str:
        """基于英雄真实统计出装池与定位，判断其核心伤害属性：ad / ap / tank / support / hybrid。"""
        pure_ap = {
            "3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157",
            "3116", "4628", "4629", "4633", "4646", "3003", "3100", "3115",
        }
        pure_ad = {
            "3031", "6676", "3036", "3032", "3094", "3153", "6672", "3072",
            "6675", "6696", "6694", "3142", "126697", "3814", "6698", "6699",
            "6610", "6333", "3071", "3074", "3161", "3053", "3078",
        }
        tank_ids = {"3084", "2501", "2502", "3083", "3075", "3068", "6665", "3065", "3110", "3143"}
        sup_ids = {"6617", "3107", "6621", "3504", "4005", "3222", "3190"}

        ad_c = ap_c = tank_c = sup_c = 0
        for b in (champ.get("core_builds") or []):
            for raw in (b.get("items") or []):
                iid = str(raw)
                if iid in pure_ad:
                    ad_c += 2
                if iid in pure_ap:
                    ap_c += 2
                if iid in tank_ids:
                    tank_c += 1
                if iid in sup_ids:
                    sup_c += 2
        for raw in (champ.get("flex_items") or [])[:8]:
            iid = str(raw)
            if iid in pure_ad:
                ad_c += 1
            if iid in pure_ap:
                ap_c += 1
            if iid in tank_ids:
                tank_c += 1
            if iid in sup_ids:
                sup_c += 1

        if sup_c >= 4 and sup_c >= max(ad_c, ap_c):
            return "support"
        if ad_c >= 4 and ap_c == 0:
            return "ad"
        if ap_c >= 4 and ad_c == 0:
            return "ap"
        if ad_c >= ap_c * 3 and ad_c >= 4:
            return "ad"
        if ap_c >= ad_c * 3 and ap_c >= 4:
            return "ap"
        if tank_c >= 4 and ad_c < 4 and ap_c < 4:
            return "tank"
        roles = {str(r).lower() for r in (champ.get("roles") or [])}
        if "marksman" in roles and ap_c < 3:
            return "ad"
        if "mage" in roles and ad_c < 3:
            return "ap"
        if "tank" in roles and ad_c < 3 and ap_c < 3:
            return "tank"
        return "hybrid"

    def _pick_coherent_boot(
        self,
        champ: dict[str, Any],
        style_tags: list[str],
        preferred_boot: str = "",
        core_items: list[str] | None = None,
    ) -> str:
        if preferred_boot and preferred_boot in self.store.items:
            return preferred_boot
        profile = self._champion_damage_profile(champ)
        core_set = {str(x) for x in (core_items or [])}
        ap_check = {"3089", "4645", "3118", "6655", "6653", "2503", "3135", "4646", "3115"}
        ad_check = {"3031", "6676", "3153", "3124", "3085", "6672", "3032", "6696", "126697"}
        has_ap_core = bool(core_set & ap_check)
        has_ad_core = bool(core_set & ad_check)

        # 若核心装与英雄属性明确偏向物理/法术，优先避开跨属性鞋子（如 AD 易大师绝不推法师之靴，AP 流派绝不推 AD/肉鞋）
        if has_ap_core and not has_ad_core:
            if "3020" in self.store.items:
                return "3020"
            if "3158" in self.store.items:
                return "3158"
        if has_ad_core and not has_ap_core and profile == "ap":
            if "3006" in self.store.items:
                return "3006"
        for tg in style_tags:
            b = DEFAULT_BOOT_BY_STYLE.get(tg)
            if not b or b not in self.store.items:
                continue
            if b == "3020" and profile == "ad" and not has_ap_core:
                continue
            if b == "3006" and profile == "ap" and not has_ad_core:
                continue
            return b
        for b_id in (champ.get("boots") or []):
            bid = str(b_id)
            meta = self.store.items.get(bid) or {}
            if bid in self.store.items and "boots" in (meta.get("tags") or []):
                return bid
        if profile == "ad" and "3006" in self.store.items:
            return "3006"
        if profile == "tank" and "3111" in self.store.items:
            return "3111"
        return "3020" if "3020" in self.store.items else ""

    def _is_boot_item(self, item_id: str) -> bool:
        s = str(item_id)
        if s in {"3006", "3020", "3047", "3111", "3158", "3009", "3010", "3013"}:
            return True
        meta = self.store.items.get(s) or {}
        return "boots" in (meta.get("tags") or [])

    def _assemble_six_items(
        self,
        champ: dict[str, Any],
        core_items: list[str],
        style_tags: list[str],
        owned_set: set[str],
        preferred_boot: str = "",
        reason_map: dict[str, str] | None = None,
    ) -> list[BuildItemAdvice]:
        reason_map = reason_map or {}
        explicit_no_boot_six = (
            not preferred_boot
            and len(core_items) >= 6
            and not any(self._is_boot_item(str(x)) for x in core_items[:6])
        )
        if not preferred_boot and not explicit_no_boot_six:
            for iid in core_items:
                if self._is_boot_item(str(iid)) and str(iid) in self.store.items:
                    preferred_boot = str(iid)
                    break
        boot_id = "" if explicit_no_boot_six else self._pick_coherent_boot(champ, style_tags, preferred_boot=preferred_boot, core_items=core_items)

        ordered: list[str] = []
        for iid in core_items:
            s = str(iid)
            if s != boot_id and not self._is_boot_item(s) and s in self.store.items and s not in ordered:
                ordered.append(s)

        style_tag_set = set(style_tags)
        ap_ids = {"3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157", "3116", "4628", "4629", "4646", "3100", "3115", "3102", "3165"}
        ad_ids = {"3031", "6676", "3036", "3033", "3032", "3094", "3153", "6672", "3072", "6696", "6694", "3142", "3814", "6610", "6333", "3071", "3053", "3078", "3508", "3046", "3087", "3124", "3302"}
        tank_ids = {"3084", "2502", "6665", "3075", "3068", "3065", "3083", "3110", "3143"}
        sup_ids = {"6617", "3107", "6621", "3504", "4005", "3222", "123430"}

        core_ap_cnt = sum(1 for x in ordered if x in ap_ids)
        core_ad_cnt = sum(1 for x in ordered if x in ad_ids)
        core_tank_cnt = sum(1 for x in ordered if x in tank_ids)
        core_sup_cnt = sum(1 for x in ordered if x in sup_ids)

        build_arch = ""
        if core_ap_cnt >= 2 and core_ad_cnt == 0:
            build_arch = "ap"
        elif core_ad_cnt >= 2 and core_ap_cnt == 0:
            build_arch = "ad"
        elif core_sup_cnt >= 2 and core_ad_cnt <= 1 and core_ap_cnt <= 1:
            build_arch = "support"
        elif core_tank_cnt >= 2 and core_ad_cnt == 0 and core_ap_cnt == 0:
            build_arch = "tank"

        flex_pool = [
            str(x) for x in (champ.get("flex_items") or [])
            if str(x) in self.store.items and str(x) != boot_id and str(x) not in ordered
        ]
        # 若该套路本身是跨属性玩法（如 AD 英雄的纯 AP 流 / AP 英雄的纯 AD 流），补齐装绝不混入反向属性装
        if build_arch == "ap":
            flex_pool = [x for x in flex_pool if x not in ad_ids]
            fallback_pad = ["3089", "4645", "3135", "3157", "4646", "6653", "2503", "3118", "4628"]
        elif build_arch == "ad":
            flex_pool = [x for x in flex_pool if x not in ap_ids]
            fallback_pad = ["3031", "6676", "3036", "6333", "3153", "3071", "3142"]
        elif build_arch == "tank":
            flex_pool = [x for x in flex_pool if x not in ap_ids and x not in ad_ids]
            fallback_pad = ["3084", "2502", "6665", "3075", "3065", "3083"]
        elif build_arch == "support":
            flex_pool = [x for x in flex_pool if x not in ad_ids]
            fallback_pad = ["6617", "3107", "6621", "3504", "3065"]
        else:
            fallback_pad = []

        if style_tag_set:
            matched = [x for x in flex_pool if set(self.store.items[x].get("tags") or []) & style_tag_set]
            others = [x for x in flex_pool if x not in matched]
            flex_pool = matched + others

        for iid in fallback_pad:
            if iid in self.store.items and iid != boot_id and iid not in ordered and iid not in flex_pool:
                flex_pool.append(iid)

        for iid in flex_pool:
            if len(ordered) >= 5:
                break
            ordered.append(iid)

        final_pairs: list[tuple[str, bool]] = []
        if boot_id:
            if ordered:
                final_pairs.append((ordered[0], False))
                final_pairs.append((boot_id, True))
                for iid in ordered[1:5]:
                    final_pairs.append((iid, False))
            else:
                final_pairs.append((boot_id, True))
        else:
            for iid in ordered[:6]:
                final_pairs.append((iid, False))

        out: list[BuildItemAdvice] = []
        next_marked = False
        for iid, is_boot in final_pairs[:6]:
            meta = self.store.items.get(iid) or {}
            owned = iid in owned_set
            is_next = False
            if not owned and not next_marked:
                is_next = True
                next_marked = True
            out.append(
                BuildItemAdvice(
                    item_id=iid,
                    name=str(meta.get("name") or f"装备#{iid}"),
                    icon_url=str(meta.get("icon") or ""),
                    is_boot=is_boot,
                    owned=owned,
                    is_next=is_next,
                    synergy_reason=reason_map.get(iid, ""),
                )
            )
        return out

    def _name_core_build(self, items: list[str], tags: list[str], idx: int) -> tuple[str, str]:
        iset = set(items)
        if "4005" in iset and "3118" in iset:
            return "帝国残疫·远程消耗流", "高频技能挂帝国指令与残疫，超远距离持续消耗压血线。"
        if "6653" in iset and "2503" in iset:
            return "双面具·持续灼烧流", "兰德里+黯炎火炬双重百分比灼烧，持续拉扯伤害拉满。"
        if "3084" in iset:
            return "心之钢·巨像血魔流", "叠心之钢层数，中后期高血量高承伤。"
        if "3031" in iset or "3032" in iset:
            return "传统暴击·走A输出流", "高暴击高攻速持续平A，正面团战融化前排。"
        if "3124" in iset or "3153" in iset or "3115" in iset:
            return "攻速特效·高频触发流", "高攻速高频触发攻击特效，配合特效海克斯输出爆炸。"
        if "3089" in iset and ("3118" in iset or "4645" in iset or "6655" in iset):
            return "法强爆发·秒杀流", "高额法强与法穿，一套技能瞬间蒸发敌方后排。"
        if "6696" in iset or "3142" in iset or "3814" in iset:
            return "穿甲爆发·刺客收割流", "高穿甲配合技能急速，一套连招瞬秒脆皮。"
        if "6617" in iset or "3107" in iset or "3504" in iset:
            return "奶盾辅助·保排功能流", "强化护盾与治疗数值，团战极致保排。"
        primary = TAG_LABELS_ZH.get(tags[0], "主流") if tags else "主流"
        return f"{primary}·方案{idx + 1}", "基于国服大乱斗高胜率对局统计的主流稳定出装。"

    def _top_augments_for_tags(self, champ: dict[str, Any], target_tags: list[str], limit: int = 4) -> list[str]:
        champ_augs: dict[str, dict[str, Any]] = champ.get("augments") or {}
        tset = set(target_tags)
        scored: list[tuple[float, str]] = []
        for aid, stat in champ_augs.items():
            ainfo = self.store.augments.get(aid)
            if not ainfo:
                continue
            atags = self._augment_tags(aid)
            overlap = len(atags & tset)
            swr = float(stat.get("swr") or 0.5)
            scored.append((swr + overlap * 0.03, str(ainfo.get("name") or "")))
        scored.sort(key=lambda x: -x[0])
        return [name for _, name in scored[:limit] if name]

    def _resolve_item_ids_from_names(self, names_or_ids: list[Any]) -> list[str]:
        out: list[str] = []
        for x in names_or_ids:
            s = str(x).strip()
            if not s:
                continue
            if s in self.store.items:
                out.append(s)
                continue
            for iid, meta in self.store.items.items():
                if s == meta.get("name") or s in str(meta.get("name") or ""):
                    out.append(iid)
                    break
        return out

    def recommend_playstyles(
        self,
        champion_id: int | str,
        picked_ids: list[str] | None = None,
        owned_item_ids: list[int | str] | None = None,
    ) -> list[PlaystyleBuild]:
        """完全基于海斗大师社区套路库 (playstyles.json) + 国服真实多套出装生成流派。"""
        cid = str(champion_id)
        champ = self.store.champions.get(cid) or {}
        owned_set = {str(x) for x in (owned_item_ids or []) if str(x)}
        picked = [str(x) for x in (picked_ids or []) if str(x) in self.store.augments]

        styles: list[PlaystyleBuild] = []
        seen_signatures: set[tuple[str, ...]] = set()
        _, excluded_items, _ = self._get_conflict_exclusions(picked)

        def _attach_meta(
            style_obj: PlaystyleBuild,
            raw_combo: dict[str, Any] | None = None,
        ) -> PlaystyleBuild:
            item_ids = [it.item_id for it in style_obj.items if not it.is_boot]
            arch = self._classify_archetype(champ, item_ids=item_ids, tags=style_obj.tags)
            # 严守零造假：仅在数据中明确写入了已核验/用户录入的 skillOrder 时展示加点，绝不按规则盲猜
            style_obj.skill_order = str((raw_combo or {}).get("skillOrder") or "").strip()
            style_obj.skill_tip = str((raw_combo or {}).get("skillTip") or "").strip()
            style_obj.source_url = str((raw_combo or {}).get("sourceUrl") or "").strip()
            creators_list = list((raw_combo or {}).get("creators") or [])
            style_obj.creator_name = str(
                (raw_combo or {}).get("creator")
                or (creators_list[0] if creators_list else "")
            ).strip()
            explicit_prereqs = [str(x) for x in ((raw_combo or {}).get("prerequisiteTags") or []) if str(x).strip()]
            if not explicit_prereqs and style_obj.source_url:
                aug_joined = " ".join(style_obj.key_augments)
                if "纯粹主义者" in aug_joined:
                    explicit_prereqs.append("⚡ 需纯粹主义者")
                else:
                    explicit_prereqs.append("✓ 无纯粹主义可用")
                if "回归基本功" in aug_joined:
                    explicit_prereqs.append("🚫 回归基本功(禁R)")
                if "作弊：我能回城" in aug_joined or "居家办公" in style_obj.title:
                    explicit_prereqs.append("🏠 居家办公")
                if "大法师" in aug_joined:
                    explicit_prereqs.append("🧙 大法师体系")
                if any(k in aug_joined or k in style_obj.title for k in ("法转物", "物转法", "魔法转物理", "物理转魔法", "物理转法术", "魔转物")):
                    explicit_prereqs.append("🔮 需法转物/物转法")
            style_obj.prerequisite_tags = explicit_prereqs
            style_obj.core_stage_note = str((raw_combo or {}).get("coreStageNote") or "").strip()

            core_id_set = {it.item_id for it in style_obj.items}
            raw_sit_opts = (raw_combo or {}).get("situationalOptions") or []
            explicit_sit_opts: list[BuildItemAdvice] = []
            if isinstance(raw_sit_opts, list):
                seen_sit: set[str] = set()
                for opt in raw_sit_opts:
                    if not isinstance(opt, dict):
                        continue
                    sid = str(opt.get("itemId") or "").strip()
                    if not sid and opt.get("name"):
                        resolved = self._resolve_item_ids_from_names([opt.get("name")])
                        sid = resolved[0] if resolved else ""
                    if not sid or sid not in self.store.items or sid in core_id_set or sid in excluded_items or sid in seen_sit:
                        continue
                    seen_sit.add(sid)
                    s_info = self.store.items.get(sid) or {}
                    cond = str(opt.get("condition") or "看对面阵容选").strip()
                    explicit_sit_opts.append(
                        BuildItemAdvice(
                            item_id=sid,
                            name=str(s_info.get("name") or opt.get("name") or f"装备#{sid}"),
                            icon_url=str(s_info.get("icon") or ""),
                            is_boot=bool(s_info.get("is_boot")),
                            owned=sid in owned_set,
                            is_next=False,
                            synergy_reason=cond,
                        )
                    )

            explicit_sit = [str(x) for x in ((raw_combo or {}).get("situationalItemIds") or [])]
            if explicit_sit_opts:
                style_obj.situational_items = explicit_sit_opts[:6]
            elif style_obj.source_url and not explicit_sit:
                # 严守零造假：博主原视频实证卡未明示情境替换装时绝不自动套模板生成公式替换装
                style_obj.situational_items = []
            else:
                style_obj.situational_items = self._build_situational_items(
                    arch,
                    item_ids,
                    owned_set,
                    excluded_items,
                    explicit_ids=[x for x in explicit_sit if x not in core_id_set],
                )
            return style_obj

        # -1) 最高优先级载入用户自定义/收藏套路 (custom_playstyles.json)
        for combo in (self.store.custom_playstyles.get(cid) or []):
            c_id = str(combo.get("id") or f"custom_{len(styles)}")
            c_name = str(combo.get("name") or "我的套路")
            key_augs = list(combo.get("coreAugments") or [])
            opt_augs = list(combo.get("optionalAugments") or [])
            core_item_ids = [
                str(x) for x in (combo.get("coreItemIds") or [])
                if str(x) in self.store.items
            ]
            if not core_item_ids and combo.get("coreItems"):
                core_item_ids = self._resolve_item_ids_from_names(list(combo.get("coreItems") or []))
            inferred_tags: list[str] = []
            for iid in core_item_ids:
                for tg in (self.store.items.get(iid, {}).get("tags") or []):
                    if tg != "boots" and tg not in inferred_tags:
                        inferred_tags.append(tg)
            if not core_item_ids and (champ.get("core_builds") or []):
                core_item_ids = [str(x) for x in (champ["core_builds"][0].get("items") or [])]
                inferred_tags = list(champ["core_builds"][0].get("tags") or [])
            built_items = self._assemble_six_items(champ, core_item_ids, inferred_tags, owned_set)
            styles.append(
                _attach_meta(
                    PlaystyleBuild(
                        style_id=c_id,
                        title=c_name,
                        badge="我的套路",
                        summary=str(combo.get("summary") or ""),
                        key_augments=key_augs,
                        optional_augments=opt_augs,
                        time_range=str(combo.get("timeRange") or ""),
                        risk_flags=list(combo.get("riskFlags") or []),
                        core_slot_choices=list(combo.get("coreSlotChoices") or []),
                        order_incomplete=bool(combo.get("orderIncomplete")),
                        items=built_items,
                        tags=inferred_tags,
                        when_to_use=str(combo.get("whenToUse") or ""),
                        when_not_to_use=str(combo.get("whenNotToUse") or ""),
                        source="我的收藏",
                        platform="我的套路",
                        hot_tag="自定义",
                        user_verified=bool(combo.get("userVerified", True)),
                    ),
                    combo,
                )
            )

        # 0) 优先载入抖音/B站与社区真实爆火黑科技库 (trending_playstyles.json，防上游覆盖)
        # 同时支持跨英雄通用定位流派（如 role:enchanter 软辅通用流派，选到任意奶盾软辅自动浮现）
        _ENCHANTER_CIDS = frozenset({
            "16", "117", "37", "40", "267", "902", "147", "43", "350",
            "44", "427", "888", "25", "99", "432", "143", "497", "26", "61",
        })
        _trending_combos: list[dict[str, Any]] = list(self.store.trending_playstyles.get(cid) or [])
        _seen_tids = {str(c.get("id") or "") for c in _trending_combos if c.get("id")}
        _role_keys: list[str] = []
        if cid in _ENCHANTER_CIDS:
            _role_keys.append("role:enchanter")
        _champ_roles = [str(r).lower() for r in ((self.store.champions.get(cid) or {}).get("roles") or [])]
        if "support" in _champ_roles:
            _role_keys.append("role:support")
        for _rk in _role_keys:
            for _rc in (self.store.trending_playstyles.get(_rk) or []):
                _rid = str(_rc.get("id") or "")
                if _rid and _rid in _seen_tids:
                    continue
                if _rid:
                    _seen_tids.add(_rid)
                _trending_combos.append(_rc)

        for combo in _trending_combos:
            c_id = str(combo.get("id") or f"trending_{len(styles)}")
            c_name = str(combo.get("name") or "抖音·B站热门")
            platform = str(combo.get("platform") or "抖音·B站热门")
            hot_tag = str(combo.get("hotTag") or "热门套路")
            key_augs = list(combo.get("coreAugments") or [])
            opt_augs = list(combo.get("optionalAugments") or [])
            core_item_ids = [
                str(x) for x in (combo.get("coreItemIds") or [])
                if str(x) in self.store.items
            ]
            if not core_item_ids and combo.get("coreItems"):
                core_item_ids = self._resolve_item_ids_from_names(list(combo.get("coreItems") or []))

            inferred_tags: list[str] = []
            for iid in core_item_ids:
                for tg in (self.store.items.get(iid, {}).get("tags") or []):
                    if tg != "boots" and tg not in inferred_tags:
                        inferred_tags.append(tg)
            # 严守零掺假：带原视频链接的 B站/抖音 实证套路绝不用 AramHex 统计装偷偷补满 6 件，
            # 视频提取出几件就原样展示几件，保证点开「原视频验真」100% 与主播一致！
            has_video_src = bool(str(combo.get("sourceUrl") or "").strip())
            if has_video_src and core_item_ids:
                slot_choice_map: dict[int, dict[str, Any]] = {}
                for sc in (combo.get("coreSlotChoices") or []):
                    if isinstance(sc, dict):
                        try:
                            slot_choice_map[int(sc.get("slotIndex", -1))] = sc
                        except Exception:
                            pass
                built_items = []
                next_marked = False
                for s_idx, iid in enumerate(core_item_ids[:6]):
                    info = self.store.items.get(iid) or {}
                    owned = iid in owned_set
                    is_next = (not owned) and (not next_marked)
                    if is_next:
                        next_marked = True
                    sc_info = slot_choice_map.get(s_idx) or {}
                    built_items.append(
                        BuildItemAdvice(
                            item_id=iid,
                            name=str(info.get("name") or f"装备#{iid}"),
                            icon_url=str(info.get("icon") or ""),
                            is_boot=bool(info.get("is_boot")),
                            owned=owned,
                            is_next=is_next,
                            synergy_reason="",
                            alt_item_id=str(sc_info.get("altItemId") or ""),
                            alt_name=str(sc_info.get("altName") or ""),
                        )
                    )
            else:
                if not core_item_ids and (champ.get("core_builds") or []):
                    core_item_ids = [str(x) for x in (champ["core_builds"][0].get("items") or [])]
                    inferred_tags = list(champ["core_builds"][0].get("tags") or [])
                built_items = self._assemble_six_items(champ, core_item_ids, inferred_tags, owned_set)
            styles.append(
                _attach_meta(
                    PlaystyleBuild(
                        style_id=c_id,
                        title=c_name,
                        badge=hot_tag,
                        summary=str(combo.get("summary") or ""),
                        key_augments=key_augs,
                        optional_augments=opt_augs,
                        time_range=str(combo.get("timeRange") or ""),
                        risk_flags=list(combo.get("riskFlags") or []),
                        core_slot_choices=list(combo.get("coreSlotChoices") or []),
                        order_incomplete=bool(combo.get("orderIncomplete")),
                        items=built_items,
                        tags=inferred_tags,
                        when_to_use=str(combo.get("whenToUse") or ""),
                        when_not_to_use=str(combo.get("whenNotToUse") or ""),
                        source=platform,
                        platform=platform,
                        hot_tag=hot_tag,
                        user_verified=bool(combo.get("userVerified", False)),
                    ),
                    combo,
                )
            )

        # 1) 载入海斗大师真实社区套路库 (wanwulizhi/hex-brawl-assistant playstyles.json)
        for combo in (self.store.playstyles.get(cid) or []):
            c_id = str(combo.get("id") or f"community_{len(styles)}")
            c_name = str(combo.get("name") or "社区套路")
            c_type = str(combo.get("type") or "playstyle")
            badge = "社区套路" if c_type == "playstyle" else "社区流派"
            key_augs = list(combo.get("coreAugments") or [])
            opt_augs = list(combo.get("optionalAugments") or [])
            core_item_ids = self._resolve_item_ids_from_names(list(combo.get("coreItems") or []))

            # 若社区套路未硬指定具体装备，则从该英雄最契合的统计 core_builds 补全
            inferred_tags: list[str] = []
            for iid in core_item_ids:
                for tg in (self.store.items.get(iid, {}).get("tags") or []):
                    if tg != "boots" and tg not in inferred_tags:
                        inferred_tags.append(tg)
            # 严守零掺假：带原视频链接的 B站/抖音 实证套路绝不用 AramHex 统计装偷偷补满 6 件，
            # 视频提取出几件就原样展示几件，保证点开「原视频验真」100% 与主播一致！
            has_video_src = bool(str(combo.get("sourceUrl") or "").strip())
            if has_video_src and core_item_ids:
                slot_choice_map: dict[int, dict[str, Any]] = {}
                for sc in (combo.get("coreSlotChoices") or []):
                    if isinstance(sc, dict):
                        try:
                            slot_choice_map[int(sc.get("slotIndex", -1))] = sc
                        except Exception:
                            pass
                built_items = []
                next_marked = False
                for s_idx, iid in enumerate(core_item_ids[:6]):
                    info = self.store.items.get(iid) or {}
                    owned = iid in owned_set
                    is_next = (not owned) and (not next_marked)
                    if is_next:
                        next_marked = True
                    sc_info = slot_choice_map.get(s_idx) or {}
                    built_items.append(
                        BuildItemAdvice(
                            item_id=iid,
                            name=str(info.get("name") or f"装备#{iid}"),
                            icon_url=str(info.get("icon") or ""),
                            is_boot=bool(info.get("is_boot")),
                            owned=owned,
                            is_next=is_next,
                            synergy_reason="",
                            alt_item_id=str(sc_info.get("altItemId") or ""),
                            alt_name=str(sc_info.get("altName") or ""),
                        )
                    )
            else:
                if not core_item_ids and (champ.get("core_builds") or []):
                    core_item_ids = [str(x) for x in (champ["core_builds"][0].get("items") or [])]
                    inferred_tags = list(champ["core_builds"][0].get("tags") or [])
                built_items = self._assemble_six_items(champ, core_item_ids, inferred_tags, owned_set)
            styles.append(
                _attach_meta(
                    PlaystyleBuild(
                        style_id=c_id,
                        title=c_name,
                        badge=badge,
                        summary=str(combo.get("summary") or ""),
                        key_augments=key_augs,
                        optional_augments=opt_augs,
                        time_range=str(combo.get("timeRange") or ""),
                        risk_flags=list(combo.get("riskFlags") or []),
                        core_slot_choices=list(combo.get("coreSlotChoices") or []),
                        order_incomplete=bool(combo.get("orderIncomplete")),
                        items=built_items,
                        tags=inferred_tags,
                        when_to_use=str(combo.get("whenToUse") or ""),
                        when_not_to_use=str(combo.get("whenNotToUse") or ""),
                        source="海斗大师",
                    ),
                    combo,
                )
            )

        # 1.5) 若玩家已选海克斯，为已选符文组合生成按英雄定位分流的专属联动出装（杜绝缝合怪与冲突装）
        if picked:
            champ_aug_items = self.store.augment_items.get(cid) or {}
            dmg_profile = self._champion_damage_profile(champ)
            base_arch = self._classify_archetype(champ)
            native_items = self._champion_native_items(champ)
            pure_ap_ids = {
                "3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157",
                "3116", "4628", "4629", "4633", "4646", "3003", "3100", "4005", "6617",
            }
            pure_ad_ids = {
                "3031", "6676", "3036", "3032", "3094", "3153", "6672", "3072",
                "6675", "6696", "6694", "3142", "126697", "3814", "6698", "6699",
                "6610", "6333", "3071", "3074", "3161", "3053", "3078",
                "3085", "3124", "3087", "3046",
            }
            tank_only_ids = {"3084", "2502", "3083", "3068", "3075"}

            def _item_fits_profile(iid_s: str) -> bool:
                if iid_s in excluded_items:
                    return False
                if iid_s in tank_only_ids and base_arch not in ("tank", "bruiser") and iid_s not in native_items:
                    return False
                if iid_s in native_items:
                    return True
                if dmg_profile == "ad" and iid_s in pure_ap_ids:
                    return False
                if dmg_profile == "ap" and iid_s in pure_ad_ids:
                    return False
                return True

            def _collect_single_aug(pid_one: str) -> tuple[str, list[str], dict[str, str], list[str], list[str]]:
                pname_one = str((self.store.augments.get(pid_one) or {}).get("name") or "")
                items_one: list[str] = []
                reasons_one: dict[str, str] = {}
                tags_one = list(self._augment_tags(pid_one))
                notes_one: list[str] = []
                if not pname_one:
                    return "", items_one, reasons_one, tags_one, notes_one
                for entry in (champ_aug_items.get(pid_one) or []):
                    iid = str(entry.get("item") or "")
                    delta = float(entry.get("delta") or 0.0)
                    if iid in self.store.items and delta >= 0.008 and _item_fits_profile(iid):
                        if iid not in items_one:
                            items_one.append(iid)
                        reasons_one[iid] = f"因【{pname_one}】胜率+{delta * 100:.1f}%"
                for rule in self.store.synergy_rules:
                    kws = rule.get("augment_keywords") or []
                    if any(kw in pname_one for kw in kws):
                        r_txt = str(rule.get("reason") or "")
                        if r_txt and f"【{pname_one}】{r_txt}" not in notes_one:
                            notes_one.append(f"【{pname_one}】{r_txt}")
                        r_boosts = list(rule.get("boost_tags") or [])
                        for bt in r_boosts:
                            if dmg_profile == "ad" and bt == "ap_burst":
                                continue
                            if dmg_profile == "ap" and bt == "ad_burst":
                                continue
                            if bt not in tags_one:
                                tags_one.append(bt)
                        for iid_s in self._resolve_rule_items(rule, base_arch):
                            if iid_s in self.store.items and _item_fits_profile(iid_s):
                                if iid_s not in items_one:
                                    items_one.append(iid_s)
                                reasons_one.setdefault(iid_s, f"因【{pname_one}】机制联动")
                if dmg_profile == "ad":
                    tags_one = [t for t in tags_one if t != "ap_burst"]
                elif dmg_profile == "ap":
                    tags_one = [t for t in tags_one if t != "ad_burst"]
                if not items_one and (champ.get("core_builds") or []):
                    for iid in (champ["core_builds"][0].get("items") or [])[:3]:
                        iid_s = str(iid)
                        if iid_s in self.store.items and iid_s not in excluded_items and iid_s not in items_one:
                            items_one.append(iid_s)
                            reasons_one.setdefault(iid_s, f"适配【{pname_one}】高胜率核心装")
                return pname_one, items_one, reasons_one, tags_one, notes_one

            syn_items: list[str] = []
            syn_reasons: dict[str, str] = {}
            syn_tags: list[str] = []
            syn_notes: list[str] = []
            matched_pnames: list[str] = []
            per_aug_bundles: list[tuple[str, str, list[str], dict[str, str], list[str], list[str]]] = []

            for pid in picked:
                pname, a_items, a_reasons, a_tags, a_notes = _collect_single_aug(pid)
                if not pname:
                    continue
                per_aug_bundles.append((pid, pname, a_items, a_reasons, a_tags, a_notes))
                for tg in a_tags:
                    if tg not in syn_tags:
                        syn_tags.append(tg)
                for nt in a_notes:
                    if nt not in syn_notes:
                        syn_notes.append(nt)
                for iid in a_items:
                    if iid not in syn_items:
                        syn_items.append(iid)
                    if iid not in syn_reasons and iid in a_reasons:
                        syn_reasons[iid] = a_reasons[iid]
                if a_items and pname not in matched_pnames:
                    matched_pnames.append(pname)

            # 仅在没有任何真实社区/统计套路命中已选海克斯时，才生成 1 套动态补齐方案（不再刷屏单符文路线）
            has_real_match = False
            picked_name_set = {str((self.store.augments.get(pid) or {}).get("name") or "") for pid in picked}
            for s in styles:
                if any(pn and any(pn in ka or ka in pn for ka in s.key_augments) for pn in picked_name_set):
                    has_real_match = True
                    break

            if syn_items and not has_real_match:
                combo_seed = [x for x in syn_items if x not in excluded_items]
                for b in (champ.get("core_builds") or [])[:1]:
                    for iid in (b.get("items") or []):
                        if str(iid) in self.store.items and str(iid) not in excluded_items and str(iid) not in combo_seed:
                            combo_seed.append(str(iid))
                built_syn = self._assemble_six_items(champ, combo_seed, syn_tags, owned_set, reason_map=syn_reasons)
                title_p = " + ".join(matched_pnames[:3]) if matched_pnames else "已选海克斯"
                styles.insert(
                    0,
                    _attach_meta(
                        PlaystyleBuild(
                            style_id="dynamic_picked_synergy",
                            title=f"⚡【{title_p}】符文联动补齐方案",
                            badge="动态补齐",
                            summary="；".join(syn_notes[:3]) if syn_notes else f"围绕你已选的【{title_p}】动态补齐的联动 6 件套。",
                            key_augments=matched_pnames,
                            items=built_syn,
                            tags=syn_tags,
                            source="按符文动态推荐",
                            matched_augments=list(matched_pnames),
                            match_score=100.0,
                        )
                    ),
                )

        # 2) 载入融合后的多站高胜率出装 (AramHex + DeepARAM 全量去重，最多 8 套)
        for idx, b in enumerate(champ.get("core_builds") or []):
            b_items = [str(x) for x in (b.get("items") or []) if str(x) in self.store.items and str(x) not in excluded_items]
            if len(b_items) < 2:
                continue
            b_tags = list(b.get("tags") or [])
            built_items = self._assemble_six_items(champ, b_items, b_tags, owned_set)
            sig = tuple(sorted(it.item_id for it in built_items[:3]))
            if sig in seen_signatures:
                continue
            seen_signatures.add(sig)
            title, summary = self._name_core_build(b_items, b_tags, idx)
            win_r = float(b.get("win") or 0.0)
            pick_r = float(b.get("pick") or 0.0)
            src = str(b.get("source") or "AramHex")
            styles.append(
                _attach_meta(
                    PlaystyleBuild(
                        style_id=f"core_{idx}",
                        title=title,
                        badge="高胜率推荐" if win_r >= float(champ.get("win_rate") or 0.5) else "热门出装",
                        summary=summary,
                        key_augments=self._top_augments_for_tags(champ, b_tags, limit=4),
                        items=built_items,
                        tags=b_tags,
                        win_rate=win_r,
                        pick_rate=pick_r,
                        source=src,
                    )
                )
            )

        if not styles:
            styles.append(
                _attach_meta(
                    PlaystyleBuild(
                        style_id="default",
                        title="标准高胜率流",
                        badge="版本推荐",
                        summary="当前版本综合胜率最高的稳健出装路线。",
                        key_augments=self._top_augments_for_tags(champ, [], limit=4),
                        items=self._assemble_six_items(champ, [], [], owned_set),
                        tags=[],
                        source="AramHex",
                    )
                )
            )

        if picked:
            picked_pairs = [
                (pid, str((self.store.augments.get(pid) or {}).get("name") or ""), self._augment_tags(pid))
                for pid in picked
            ]
            champ_aug_items = self.store.augment_items.get(cid) or {}
            exact_counts: dict[int, int] = {}
            for s in styles:
                if s.style_id == "dynamic_picked_synergy" or s.style_id.startswith("dynamic_aug_"):
                    exact_counts[id(s)] = 0
                    continue
                matched_names: list[str] = []
                exact_n = 0
                score = s.win_rate
                s_tag_set = set(s.tags)
                s_item_set = {it.item_id for it in s.items}
                for pid, pn, ptags in picked_pairs:
                    if not pn:
                        continue
                    def _norm_aug(s_nm: str) -> str:
                        return re.sub(r"[\s！!]+", "", str(s_nm or "").strip())

                    pn_norm = _norm_aug(pn)
                    pid_str = str(pid or "").strip()
                    exact_req = any(
                        (pn_norm and _norm_aug(ka) == pn_norm) or (pid_str and str(ka).strip() == pid_str)
                        for ka in s.key_augments
                    )
                    exact_opt = (not exact_req) and any(
                        (pn_norm and _norm_aug(oa) == pn_norm) or (pid_str and str(oa).strip() == pid_str)
                        for oa in (getattr(s, "optional_augments", None) or [])
                    )
                    tag_overlap = len(s_tag_set & ptags)
                    stat_item_hit = any(
                        str(e.get("item") or "") in s_item_set and float(e.get("delta") or 0.0) >= 0.005
                        for e in (champ_aug_items.get(pid) or [])
                    )
                    rule_item_hit = any(
                        any(kw in pn for kw in (r.get("augment_keywords") or []))
                        and any(str(iid) in s_item_set for iid in (r.get("recommended_items") or []))
                        for r in self.store.synergy_rules
                    )
                    if exact_req:
                        matched_names.append(pn)
                        exact_n += 1
                        score += 3.0
                    elif exact_opt:
                        matched_names.append(pn)
                        score += 1.5
                    elif stat_item_hit:
                        matched_names.append(pn)
                        score += 1.8
                    elif rule_item_hit:
                        matched_names.append(pn)
                        score += 1.4
                    elif tag_overlap > 0:
                        matched_names.append(pn)
                        score += tag_overlap * 0.9
                s.matched_augments = matched_names
                s.match_score = round(score, 3)
                exact_counts[id(s)] = exact_n

            def _is_verified(s: PlaystyleBuild) -> bool:
                return bool(s.source_url) or s.platform in ("B站实证", "抖音实证", "我的套路")

            def _sort_bucket(s: PlaystyleBuild) -> int:
                ex = exact_counts.get(id(s), 0)
                if _is_verified(s):
                    if ex > 0:
                        return 0
                    return 1 if s.matched_augments else 2
                if s.source == "我的收藏" and ex > 0:
                    return 0
                if ex > 0 and s.source in ("抖音·B站热门", "社区套路", "海斗大师"):
                    return 3
                if s.style_id == "dynamic_picked_synergy":
                    return 8 if any(_is_verified(x) for x in styles) else 4
                if s.style_id.startswith("core_") or s.source in ("AramHex",):
                    return 9
                return 5

            styles.sort(
                key=lambda s: (
                    0 if s.user_verified else 1,
                    _sort_bucket(s),
                    -exact_counts.get(id(s), 0),
                    -len(s.matched_augments),
                    -s.match_score,
                    -s.win_rate,
                )
            )
        else:
            styles.sort(key=lambda s: (0 if s.user_verified else 1))

        # 合并 6 件套完全相同的重复方案（有多少独特出装就全量推荐多少，不截断）
        deduped: list[PlaystyleBuild] = []
        sig_index: dict[tuple[str, ...], int] = {}
        for s in styles:
            sig = tuple(sorted(it.item_id for it in s.items))
            # 博主实证卡绝不跨博主/跨视频合并（仅统计类卡片之间去重）
            if s.source_url or s.platform in ("B站实证", "抖音实证", "我的套路"):
                deduped.append(s)
                continue
            if sig in sig_index:
                existing = deduped[sig_index[sig]]
                if s.source and s.source not in existing.source:
                    existing.source = f"{existing.source} · {s.source}"
                if s.platform and not existing.platform:
                    existing.platform = s.platform
                if s.hot_tag and not existing.hot_tag:
                    existing.hot_tag = s.hot_tag
                if s.win_rate > existing.win_rate:
                    existing.win_rate = s.win_rate
                for ka in s.key_augments:
                    if ka not in existing.key_augments:
                        existing.key_augments.append(ka)
                for ma in s.matched_augments:
                    if ma not in existing.matched_augments:
                        existing.matched_augments.append(ma)
            else:
                sig_index[sig] = len(deduped)
                deduped.append(s)

        # 各英雄实证卡标题去重（同名自动追加博主名）
        used_titles: set[str] = set()
        for s in deduped:
            if s.title in used_titles and (s.source_url or s.platform == "我的套路"):
                tag = (s.creator_name or "博主")[:8]
                new_t = f"{s.title}（{tag}）"
                n = 2
                while new_t in used_titles:
                    new_t = f"{s.title}（{tag}·#{n}）"
                    n += 1
                s.title = new_t
            used_titles.add(s.title)
        return deduped

    def recommend_build(
        self,
        champion_id: int | str,
        picked_ids: list[str] | None = None,
        owned_item_ids: list[int | str] | None = None,
        preferred_style_id: str = "",
        lock_style: bool = False,
    ) -> DynamicBuildAdvice:
        cid = str(champion_id)
        champ = self.store.champions.get(cid) or {}
        cname = str(champ.get("name") or f"英雄#{cid}")
        picked = [str(x) for x in (picked_ids or []) if str(x) in self.store.augments]
        owned_set = {str(x) for x in (owned_item_ids or []) if str(x)}
        _, excluded_items, conflict_notes = self._get_conflict_exclusions(picked)

        picked_infos = [
            {
                "id": pid,
                "name": str((self.store.augments.get(pid) or {}).get("name") or pid),
                "rarity": str((self.store.augments.get(pid) or {}).get("rarity") or "silver"),
            }
            for pid in picked
        ]

        playstyles = self.recommend_playstyles(cid, picked_ids=picked, owned_item_ids=owned_item_ids)

        def _verified(ps: PlaystyleBuild) -> bool:
            return bool(ps.source_url) or ps.platform in ("B站实证", "抖音实证", "我的套路")

        has_verified = any(_verified(p) for p in playstyles)
        active_style = next(
            (p for p in playstyles if p.user_verified),
            next((p for p in playstyles if _verified(p)), playstyles[0]),
        )
        locked_id = ""
        if preferred_style_id:
            for ps in playstyles:
                if ps.style_id == preferred_style_id:
                    active_style = ps
                    if lock_style:
                        locked_id = ps.style_id
                    break
        active_verified = _verified(active_style)
        is_stat_fallback = (not has_verified) and not active_verified

        reason_map: dict[str, str] = {}
        promoted: list[tuple[float, str, str]] = []
        notes: list[str] = []
        if locked_id:
            target_hint = " / ".join(active_style.key_augments[:3]) if active_style.key_augments else "目标海克斯"
            notes.append(f"🔒 已锁定【{active_style.title}】· 死等目标：{target_hint}")
        if active_style.core_stage_note:
            notes.append(f"🧭 {active_style.core_stage_note}")
        if active_style.summary:
            notes.append(active_style.summary)
        for cn in conflict_notes:
            if cn not in notes:
                notes.append(f"⚠️ {cn}")

        champ_aug_items = self.store.augment_items.get(cid) or {}
        style_item_ids = [
            it.item_id for it in active_style.items
            if not it.is_boot and it.item_id not in excluded_items
        ]
        style_arch = self._classify_archetype(champ, item_ids=style_item_ids, tags=active_style.tags)

        # 若玩家锁定了特定套路（如 AP居家办公船长 / AP无限夹子金克丝 / 心之钢蛮王），
        # 严格保持该套路的纯粹出装体系，绝不被通用 AD/AP 统计装强行篡改！
        if not locked_id:
            dmg_profile = "ap" if style_arch == "ap" else ("ad" if style_arch in ("ad_crit", "ad_onhit") else self._champion_damage_profile(champ))
            native_items = self._champion_native_items(champ)
            pure_ap_ids = {
                "3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157",
                "3116", "4628", "4629", "4633", "4646", "3003", "3100", "4005", "6617",
            }
            pure_ad_ids = {
                "3031", "6676", "3036", "3032", "3094", "3153", "6672", "3072",
                "6675", "6696", "6694", "3142", "126697", "3814", "6698", "6699",
                "6610", "6333", "3071", "3074", "3161", "3053", "3078",
            }
            tank_only_ids = {"3084", "2502", "3083", "3068", "3075"}

            for pinfo in picked_infos:
                pid = pinfo["id"]
                pname = pinfo["name"]
                for entry in (champ_aug_items.get(pid) or []):
                    iid = str(entry.get("item") or "")
                    delta = float(entry.get("delta") or 0.0)
                    g = int(entry.get("g") or 0)
                    if iid in self.store.items and iid not in excluded_items and delta >= 0.012 and g >= 40:
                        if iid in tank_only_ids and style_arch not in ("tank", "bruiser") and iid not in style_item_ids:
                            continue
                        if dmg_profile == "ad" and iid in pure_ap_ids and iid not in native_items:
                            continue
                        if dmg_profile == "ap" and iid in pure_ad_ids and iid not in native_items:
                            continue
                        promoted.append((0.8 + delta * 5.0, iid, f"因【{pname}】胜率+{delta * 100:.1f}%"))

                for rule in self.store.synergy_rules:
                    kws = rule.get("augment_keywords") or []
                    if any(kw in pname for kw in kws):
                        r_reason = str(rule.get("reason") or f"与【{pname}】强联动")
                        note_line = f"【{pname}】{r_reason}"
                        if note_line not in notes:
                            notes.append(note_line)
                        for iid_s in self._resolve_rule_items(rule, style_arch):
                            if iid_s in self.store.items and iid_s not in excluded_items:
                                if iid_s in tank_only_ids and style_arch not in ("tank", "bruiser") and iid_s not in style_item_ids:
                                    continue
                                if dmg_profile == "ad" and iid_s in pure_ap_ids and iid_s not in native_items:
                                    continue
                                if dmg_profile == "ap" and iid_s in pure_ad_ids and iid_s not in native_items:
                                    continue
                                in_style = iid_s in style_item_ids
                                is_override = any(k in pname for k in ("珠光护手", "歌利亚巨人", "尖端发明家", "大法师", "亮出你的剑"))
                                if in_style or is_override:
                                    promoted.append((1.2 if in_style else 0.95, iid_s, f"因【{pname}】推荐"))

        promoted.sort(key=lambda x: -x[0])
        merged_core: list[str] = []
        p_count = 0
        for _, iid, reason in promoted:
            if iid not in reason_map:
                reason_map[iid] = reason
            if iid not in merged_core and p_count < 2:
                merged_core.append(iid)
                p_count += 1
        for iid in style_item_ids:
            if iid not in merged_core:
                merged_core.append(iid)

        boot_from_style = next((it.item_id for it in active_style.items if it.is_boot), "")
        if active_verified:
            # 零补装：博主实证方案原样展示视频里的装备，不足 6 件保持缺少，由玩家局内自行决定
            final_items = []
            next_marked = False
            for it in active_style.items:
                owned = it.item_id in owned_set
                is_next = (not owned) and (not next_marked)
                if is_next:
                    next_marked = True
                final_items.append(
                    BuildItemAdvice(
                        item_id=it.item_id, name=it.name, icon_url=it.icon_url,
                        is_boot=it.is_boot, owned=owned, is_next=is_next, synergy_reason="",
                    )
                )
        else:
            final_items = self._assemble_six_items(
                champ,
                merged_core,
                active_style.tags,
                owned_set,
                preferred_boot=boot_from_style,
                reason_map=reason_map,
            )
        if is_stat_fallback:
            notes.insert(0, "📊 当前英雄暂无博主实证，临时展示统计参考")

        return DynamicBuildAdvice(
            champion_id=cid,
            champion_name=cname,
            archetype_label=(f"📊统计·{active_style.title}" if is_stat_fallback else active_style.title),
            picked_augments=picked_infos,
            items=final_items,
            notes=notes[:3],
            active_style_id=active_style.style_id,
            playstyles=playstyles,
            skill_order=active_style.skill_order,
            skill_tip=active_style.skill_tip,
            situational_items=list(active_style.situational_items),
            locked_style_id=locked_id,
            creator_name=active_style.creator_name,
            platform=active_style.platform,
            prerequisite_tags=list(active_style.prerequisite_tags),
            source_url=active_style.source_url,
            is_verified=active_verified,
            user_verified=bool(active_style.user_verified),
            is_stat_fallback=is_stat_fallback,
            core_stage_note=active_style.core_stage_note,
        )


def _normalize_augment_exact_key(name: str) -> str:
    """规范化海克斯全名用于精确匹配（去除空白与尾部感叹号，杜绝“虹吸”误命中“灵魂虹吸”）。"""
    return re.sub(r"[\s！!]+", "", str(name or "").strip())


def compute_hero_augment_coverage(
    store: DongxiuSkinMayhemDataStore,
    trending_data: dict[str, Any] | None = None,
    top_n: int = 12,
) -> dict[str, Any]:
    """双维度、双口径覆盖率算法（全名/ID 精确匹配，严禁子串误命中）：
    1) 英雄维度：有多少英雄拥有至少 1 套实证套路；
    2) 热门海克斯维度（Top N S+A 级）：分别统计「仅必需符文(coreAugments)」与「含可选符文(coreAugments + optionalAugments)」的匹配率。
    """
    lib = trending_data if isinstance(trending_data, dict) else (store.trending_playstyles or {})
    total_heroes = len(store.champions)
    heroes_with_cards = 0
    per_hero: dict[str, dict[str, Any]] = {}
    all_req_ratios: list[float] = []
    all_opt_ratios: list[float] = []
    cov_req_ratios: list[float] = []
    cov_opt_ratios: list[float] = []

    for cid, cinfo in store.champions.items():
        cards = [c for c in (lib.get(cid) or []) if isinstance(c, dict)]
        if cards:
            heroes_with_cards += 1
        raw_augs = cinfo.get("augments")
        aug_rows: list[tuple[str, str, float]] = []
        if isinstance(raw_augs, dict):
            for aid, ainfo in raw_augs.items():
                if not isinstance(ainfo, dict):
                    continue
                tier = str(ainfo.get("t") or ainfo.get("tier") or "").upper()
                wr = float(ainfo.get("wr") or ainfo.get("win_rate") or ainfo.get("winRate") or 0.0)
                aug_rows.append((str(aid), tier, wr))
        elif isinstance(raw_augs, list):
            for ainfo in raw_augs:
                if not isinstance(ainfo, dict):
                    continue
                aid = str(ainfo.get("id") or ainfo.get("augment_id") or "")
                tier = str(ainfo.get("t") or ainfo.get("tier") or "").upper()
                wr = float(ainfo.get("wr") or ainfo.get("win_rate") or ainfo.get("winRate") or 0.0)
                aug_rows.append((aid, tier, wr))

        hot_pool = [r for r in aug_rows if r[1] in ("S", "A")]
        if not hot_pool:
            hot_pool = aug_rows
        hot_pool.sort(key=lambda x: -x[2])
        top_pairs: list[tuple[str, str]] = []
        seen_top: set[str] = set()
        for aid, _tier, _wr in hot_pool[:top_n]:
            nm = str((store.augments.get(aid) or {}).get("name") or "").strip()
            nk = _normalize_augment_exact_key(nm)
            if nm and nk not in seen_top:
                seen_top.add(nk)
                top_pairs.append((aid, nm))

        card_req_keys: set[str] = set()
        card_opt_keys: set[str] = set()
        for c in cards:
            for a in (c.get("coreAugments") or []):
                k = _normalize_augment_exact_key(str(a))
                if k:
                    card_req_keys.add(k)
            for a in (c.get("optionalAugments") or []):
                k = _normalize_augment_exact_key(str(a))
                if k:
                    card_opt_keys.add(k)
        all_card_keys = card_req_keys | card_opt_keys

        matched_req = [
            nm for aid, nm in top_pairs
            if _normalize_augment_exact_key(nm) in card_req_keys or aid in card_req_keys
        ]
        matched_with_opt = [
            nm for aid, nm in top_pairs
            if _normalize_augment_exact_key(nm) in all_card_keys or aid in all_card_keys
        ]
        denom = len(top_pairs)
        req_ratio = (len(matched_req) / denom) if denom > 0 else 0.0
        opt_ratio = (len(matched_with_opt) / denom) if denom > 0 else 0.0
        all_req_ratios.append(req_ratio)
        all_opt_ratios.append(opt_ratio)
        if cards:
            cov_req_ratios.append(req_ratio)
            cov_opt_ratios.append(opt_ratio)
        per_hero[cid] = {
            "name": str(cinfo.get("name") or cid),
            "card_count": len(cards),
            "top_hot_count": denom,
            "matched_hot_required_count": len(matched_req),
            "matched_hot_required_augments": matched_req,
            "hot_augment_coverage_required_only": round(req_ratio, 4),
            "matched_hot_count": len(matched_with_opt),
            "matched_hot_augments": matched_with_opt,
            "unmatched_hot_augments": [nm for _aid, nm in top_pairs if nm not in matched_with_opt],
            "hot_augment_coverage": round(opt_ratio, 4),
            "hot_augment_coverage_with_optional": round(opt_ratio, 4),
        }

    return {
        "top_n": top_n,
        "total_heroes": total_heroes,
        "heroes_with_cards": heroes_with_cards,
        "hero_coverage_ratio": round(heroes_with_cards / total_heroes, 4) if total_heroes else 0.0,
        "avg_hot_augment_coverage_required_only_all": round(sum(all_req_ratios) / len(all_req_ratios), 4) if all_req_ratios else 0.0,
        "avg_hot_augment_coverage_with_optional_all": round(sum(all_opt_ratios) / len(all_opt_ratios), 4) if all_opt_ratios else 0.0,
        "avg_hot_augment_coverage_required_only_covered": (
            round(sum(cov_req_ratios) / len(cov_req_ratios), 4) if cov_req_ratios else 0.0
        ),
        "avg_hot_augment_coverage_with_optional_covered": (
            round(sum(cov_opt_ratios) / len(cov_opt_ratios), 4) if cov_opt_ratios else 0.0
        ),
        "avg_hot_augment_coverage_all": round(sum(all_opt_ratios) / len(all_opt_ratios), 4) if all_opt_ratios else 0.0,
        "avg_hot_augment_coverage_covered_heroes": (
            round(sum(cov_opt_ratios) / len(cov_opt_ratios), 4) if cov_opt_ratios else 0.0
        ),
        "per_hero": per_hero,
    }
