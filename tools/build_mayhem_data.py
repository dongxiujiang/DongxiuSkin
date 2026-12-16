"""build_mayhem_data.py - 海克斯大乱斗（ARAM: Mayhem）自动化数据构建管道。

功能：
  1. 自动从多镜像拉取最新版本的海克斯大乱斗统计数据（来源：github.com/czgreat/aramhex-data，CC BY-NC 4.0）
  2. 计算贝叶斯平滑胜率与相对梯度（S/A/B/C/D），避免低样本虚高
  3. 自动为所有海克斯强化打上机制标签，并融合强联动核心装规则表
  4. 产出紧凑、客户端秒读的 JSON 数据包 + manifest.json（含版本号与 SHA-256 校验）

用法：
  python tools/build_mayhem_data.py --out data/mayhem
"""
from __future__ import annotations

import argparse
import hashlib
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UPSTREAM_REPO = "czgreat/aramhex-data"
UPSTREAM_MIRRORS: tuple[str, ...] = (
    f"https://fastly.jsdelivr.net/gh/{UPSTREAM_REPO}@main/{{rel}}",
    f"https://cdn.jsdelivr.net/gh/{UPSTREAM_REPO}@main/{{rel}}",
    f"https://ghfast.top/https://raw.githubusercontent.com/{UPSTREAM_REPO}/main/{{rel}}",
    f"https://raw.githubusercontent.com/{UPSTREAM_REPO}/main/{{rel}}",
)

HEX_BRAWL_REPO = "wanwulizhi/hex-brawl-assistant"
HEX_BRAWL_MIRRORS: tuple[str, ...] = (
    f"https://fastly.jsdelivr.net/gh/{HEX_BRAWL_REPO}@main/{{rel}}",
    f"https://cdn.jsdelivr.net/gh/{HEX_BRAWL_REPO}@main/{{rel}}",
    f"https://ghfast.top/https://raw.githubusercontent.com/{HEX_BRAWL_REPO}/main/{{rel}}",
    f"https://raw.githubusercontent.com/{HEX_BRAWL_REPO}/main/{{rel}}",
)

# 贝叶斯平滑先验权重（样本数小于 k 时向英雄基准胜率收缩）
BAYESIAN_K = 300.0

# 关键词 -> 海克斯机制标签（自动覆盖每个版本新增的海克斯，无需人工逐个维护）
TAG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "crit_ability": ("珠光", "暴击", "法爆", "易损", "裁决", "处决", "致命"),
    "onhit": ("攻速", "普攻", "平A", "特效", "双刀", "秘术冲拳", "踢踏", "连击", "拔剑", "神射手", "飓风", "迅捷", "灵魂虹吸", "全能"),
    "haste": ("急速", "冷却", "尤里卡", "循环", "基本功", "刷新", "递归", "魔法飞弹", "炼狱导管", "加速"),
    "hp_stack": ("巨人", "歌利亚", "生命", "钢化", "心之钢", "泰坦", "体型", "巨像", "坚韧", "坦克", "护甲", "魔抗", "反伤", "荆棘"),
    "shield_heal": ("护盾", "治疗", "回复", "吸血", "奶", "急救", "圣杯", "救赎", "复苏", "灵魂", "不朽", "护卫"),
    "burn_dot": ("灼烧", "燃烧", "点燃", "持续", "毒素", "折磨", "面具", "炼狱", "火", "流血"),
    "ap_burst": ("法强", "法术", "魔力", "巫师", "奥术", "大帽", "爆发", "彗星", "闪电", "星界", "法穿"),
    "ad_burst": ("攻击力", "穿甲", "物理", "刺客", "斩杀", "收割", "狂战士", "饮血", "利刃"),
    "item_haste": ("发明家", "装备", "主动", "被动", "棱彩", "锻造", "铁砧"),
    "mobility": ("移速", "位移", "闪现", "冲刺", "幽灵", "飞毛腿", "追击", "幻影"),
    "ult_combo": ("终极", "大招", "觉醒", "刷新"),
}

# 强机制联动海克斯 -> 推荐置顶/核心装备规则（按中文名关键字匹配，跨版本通用）
CURATED_SYNERGY_RULES: list[dict[str, Any]] = [
    {
        "augment_keywords": ["珠光护手"],
        "boost_tags": ["crit_ability", "ap_burst"],
        "recommended_items": ["3031", "4645"],  # 无尽之刃 / 影焰
        "reason": "技能可暴击，出无尽之刃/影焰收益翻倍",
    },
    {
        "augment_keywords": ["大法师"],
        "boost_tags": ["haste", "ap_burst", "burn_dot"],
        "recommended_items": ["3118", "4005", "6653", "4628"],  # 残疫 / 帝国指令 / 兰德里 / 视界专注
        "reason": "无限刷技能CD，配残疫/帝国指令/兰德里远程无限消耗",
    },
    {
        "augment_keywords": ["小蜜蜂", "虚幻武器", "炼狱导管", "魔法飞弹", "侵蚀"],
        "boost_tags": ["burn_dot", "haste"],
        "recommended_items": ["3118", "6653", "2503", "3116"],  # 残疫 / 兰德里 / 黯炎火炬 / 冰杖
        "reason": "高频触发灼烧与特效，残疫+双面具折磨拉满",
    },
    {
        "augment_keywords": ["无限循环往复", "循环往复", "尤里卡", "回归基本功", "面包和奶酪", "纯粹主义者"],
        "boost_tags": ["haste", "ap_burst"],
        "recommended_items": ["3118", "4629", "3089", "4005"],  # 残疫 / 星界驱驰 / 大帽 / 帝国指令
        "reason": "超高技能急速，技能无缝衔接打满拉扯",
    },
    {
        "augment_keywords": ["亮出你的剑"],
        "boost_tags": ["onhit", "ad_crit"],
        "recommended_items": ["3153", "3124", "3085", "3031"],  # 破败 / 羊刀 / 飓风 / 无尽
        "reason": "射手变近战获巨额属性，破败/飓风/攻速特效质变",
    },
    {
        "augment_keywords": ["狙神飞星", "老练狙神"],
        "boost_tags": ["haste", "burn_dot"],
        "recommended_items": ["3118", "4005", "4628"],  # 残疫 / 帝国指令 / 视界专注
        "reason": "超远距离命中刷新冷却，居家办公远程消耗神器",
    },
    {
        "augment_keywords": ["歌利亚巨人", "巨像", "钢化你心"],
        "boost_tags": ["hp_stack"],
        "recommended_items": ["3084", "3075", "3068"],  # 心之钢 / 荆棘之甲 / 日炎圣盾
        "reason": "高额生命值加成，优先叠心之钢等生命收益装",
    },
    {
        "augment_keywords": ["尖端发明家"],
        "boost_tags": ["item_haste", "hp_stack"],
        "recommended_items": ["3084", "2502", "3118", "3157"],  # 心之钢 / 无尽绝望 / 残疫 / 中娅
        "reason": "装备冷却大幅缩减，心之钢/无尽绝望/主动装质变",
    },
    {
        "augment_keywords": ["秘术冲拳", "双刀流", "踢踏舞", "台风", "神射手"],
        "boost_tags": ["onhit"],
        "recommended_items": ["3124", "3153", "3115", "3091"],  # 羊刀 / 破败 / 纳什 / 智慧末刃
        "reason": "高频攻击特效联动，优先攻速特效件",
    },
    {
        "augment_keywords": ["易损"],
        "boost_tags": ["crit_ability", "burn_dot"],
        "recommended_items": ["6653", "2503", "3031"],  # 兰德里 / 黯炎火炬 / 无尽
        "reason": "装备与持续伤害可暴击，灼烧装与暴击收益拉满",
    },
    {
        "augment_keywords": ["急救用具", "神圣干预", "护盾"],
        "boost_tags": ["shield_heal"],
        "recommended_items": ["3107", "3222", "6617"],  # 救赎 / 米凯尔 / 月石
        "reason": "强化治疗与护盾数值，优先功能辅助核心装",
    },
    {
        "augment_keywords": ["物法皆修", "全能"],
        "boost_tags": ["onhit", "ap_burst"],
        "recommended_items": ["3124", "3115", "3089"],  # 羊刀 / 纳什 / 大帽
        "reason": "双修属性转化，混伤特效装收益最高",
    },
]

# 装备属性关键词 -> 所属流派标签（用于把英雄备选装备分流派归类）
ITEM_ARCHETYPE_HINTS: dict[str, tuple[str, ...]] = {
    "ap_burst": ("帽", "法杖", "影焰", "卢登", "风暴狂涌", "恶意", "视界", "中娅", "女妖", "巫妖"),
    "burn_dot": ("兰德里", "折磨", "火炬", "冰杖", "面具", "残疫"),
    "onhit": ("羊刀", "鬼索", "破败", "纳什", "智慧末刃", "界弓", "海妖", "飓风", "幻影之舞", "电刀"),
    "ad_crit": ("无尽", "收集者", "迅刃", "夺萃", "多米尼克", "凡性", "饮血", "不朽盾弓", "火炮", "岚切"),
    "ad_burst": ("幽梦", "夜之锋刃", "赛瑞尔达", "星蚀", "黑切", "青龙刀", "死亡之舞", "血手", "贪欲", "亵渎"),
    "hp_stack": ("心之钢", "无尽绝望", "狂徒", "日炎", "璀璨", "荆棘", "兰顿", "自然之力", "振奋", "深渊", "千变者", "贾修", "败魔"),
    "shield_heal": ("月石", "救赎", "流水", "炽热香炉", "海力亚", "黎明核心", "米凯尔", "鸟盾"),
}


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    return ctx


def _fetch_bytes_from(mirrors: tuple[str, ...], rel_path: str, timeout: float = 25.0) -> bytes:
    last_err: Exception | None = None
    unverified_ctx = ssl._create_unverified_context()
    for tmpl in mirrors:
        url = tmpl.format(rel=rel_path.lstrip("/"))
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "DongxiuSkin-MayhemBuilder/1.0"},
        )
        for ctx in (_ssl_context(), unverified_ctx):
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                    if resp.status == 200:
                        return resp.read()
            except Exception as exc:  # noqa: BLE001
                last_err = exc
    raise RuntimeError(f"无法拉取 {rel_path}: {last_err}")


def _fetch_bytes(rel_path: str, timeout: float = 25.0) -> bytes:
    return _fetch_bytes_from(UPSTREAM_MIRRORS, rel_path, timeout=timeout)


def _fetch_json(rel_path: str, timeout: float = 25.0) -> Any:
    raw = _fetch_bytes(rel_path, timeout=timeout)
    return json.loads(raw.decode("utf-8"))


def _fetch_hex_brawl_json(rel_path: str, timeout: float = 20.0) -> Any:
    raw = _fetch_bytes_from(HEX_BRAWL_MIRRORS, rel_path, timeout=timeout)
    return json.loads(raw.decode("utf-8"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def infer_augment_tags(name: str, rarity: str = "") -> list[str]:
    tags: list[str] = []
    for tag, kws in TAG_KEYWORDS.items():
        if any(kw in name for kw in kws):
            tags.append(tag)
    if rarity in ("silver", "gold", "prismatic"):
        tags.append(f"tier_{rarity}")
    return tags


def infer_item_tags(name: str, types: list[str] | None = None, total: int = 0) -> list[str]:
    tags: list[str] = []
    for tag, kws in ITEM_ARCHETYPE_HINTS.items():
        if any(kw in name for kw in kws):
            tags.append(tag)
    for t in (types or []):
        low = str(t).lower().strip()
        # 严格精确匹配 Boots（避免误匹配 NonbootsMovement 如电刃/巫妖！）
        if low == "boots" and (total == 0 or total <= 1500):
            if "boots" not in tags:
                tags.append("boots")
        elif "crit" in low and "ad_crit" not in tags:
            tags.append("ad_crit")
        elif "attackspeed" in low and "onhit" not in tags:
            tags.append("onhit")
        elif "spelldamage" in low and "ap_burst" not in tags:
            tags.append("ap_burst")
        elif "health" in low and "hp_stack" not in tags:
            tags.append("hp_stack")
    return tags


def compute_tier(smoothed_wr: float, baseline_wr: float) -> str:
    delta = smoothed_wr - baseline_wr
    if delta >= 0.032:
        return "S"
    if delta >= 0.012:
        return "A"
    if delta >= -0.010:
        return "B"
    if delta >= -0.030:
        return "C"
    return "D"


def build_dataset(out_dir: Path, check_only: bool = False) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    existing_manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            existing_manifest = {}

    print("[1/6] 正在获取最新版本索引 latest.json ...")
    latest = _fetch_json("latest.json")
    patch = str(latest.get("patch") or "unknown")
    seq = int(latest.get("seq") or 0)
    base_path = str(latest.get("path") or "").strip("/")
    snapshot_at = str(latest.get("snapshot_at") or "")
    upstream_files: dict[str, str] = latest.get("files") or {}

    if check_only and existing_manifest.get("patch") == patch and existing_manifest.get("seq") == seq:
        print(f"[SKIP] 当前已是最新版本 patch={patch} seq={seq}，无需重新构建。")
        return existing_manifest

    def fetch_verified(rel_name: str) -> Any:
        raw = _fetch_bytes(f"{base_path}/{rel_name}", timeout=30.0)
        expected_entry = upstream_files.get(rel_name)
        expected_sha = expected_entry.get("sha256") if isinstance(expected_entry, dict) else expected_entry
        if expected_sha and _sha256_bytes(raw) != str(expected_sha):
            raise RuntimeError(f"SHA-256 校验失败: {rel_name}")
        return json.loads(raw.decode("utf-8"))

    print(f"[2/6] 拉取版本 {patch} (seq={seq}) 的英雄、海克斯与装备元数据 ...")
    augments_raw: dict[str, dict] = fetch_verified("augments.json")
    heroes_raw: dict[str, dict] = fetch_verified("heroes.json")
    hero_augments_raw: dict[str, dict[str, dict]] = fetch_verified("hero_augments.json")
    item_meta_raw: dict[str, dict] = fetch_verified("item_metadata.json") if "item_metadata.json" in upstream_files else {}

    print("[3/6] 拉取核心三件套与装备推荐统计 ...")
    core_builds_raw: dict[str, list[dict]] = fetch_verified("core_builds.json") if "core_builds.json" in upstream_files else {}
    hero_items_raw: dict[str, dict[str, dict]] = fetch_verified("hero_item_recommendations.json") if "hero_item_recommendations.json" in upstream_files else {}
    if not hero_items_raw and "hero_items.json" in upstream_files:
        hero_items_raw = fetch_verified("hero_items.json")

    print("[4/6] 拉取多站数据（AramHex 联动 + 海斗大师套路 + DeepARAM 出装 + ARAMGG 评级）...")
    hero_aug_items_raw: dict[str, dict[str, dict]] = (
        fetch_verified("hero_augment_items.json") if "hero_augment_items.json" in upstream_files else {}
    )
    hex_brawl_playstyles_raw: list[dict[str, Any]] = []
    hex_brawl_builds_raw: list[dict[str, Any]] = []
    hex_brawl_champs_raw: list[dict[str, Any]] = []
    aramgg_raw: dict[str, Any] = {}
    try:
        hex_brawl_playstyles_raw = _fetch_hex_brawl_json("public/data/playstyles.json")
        hex_brawl_builds_raw = _fetch_hex_brawl_json("public/data/builds.json")
        hex_brawl_champs_raw = _fetch_hex_brawl_json("public/data/champions.json")
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] 海斗大师社区套路拉取失败: {exc}")
    try:
        aramgg_raw = _fetch_hex_brawl_json("data/raw/aramgg-augments.json")
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] ARAMGG 评级数据拉取失败: {exc}")

    # 英雄官方职业定位与拼音/外号索引 {champ_id: {roles, alias, keywords}}
    champ_meta_by_id: dict[str, dict[str, Any]] = {}
    for entry in hex_brawl_champs_raw:
        cid_s = str(entry.get("id") or "")
        if cid_s:
            champ_meta_by_id[cid_s] = {
                "roles": list(entry.get("roles") or []),
                "alias": str(entry.get("alias") or ""),
                "keywords": str(entry.get("keywords") or ""),
            }

    # 整理海斗大师社区流派库 {champ_id: [combo, ...]}、DeepARAM 1038 套出装、ARAMGG 评级
    playstyles_by_champ: dict[str, list[dict[str, Any]]] = {}
    for entry in hex_brawl_playstyles_raw:
        cid_s = str(entry.get("championId") or "")
        combos = entry.get("combos") or []
        if cid_s and combos:
            playstyles_by_champ[cid_s] = combos

    hex_builds_by_champ: dict[str, list[dict[str, Any]]] = {}
    for entry in hex_brawl_builds_raw:
        cid_s = str(entry.get("championId") or "")
        blist = entry.get("builds") or []
        if cid_s and blist:
            hex_builds_by_champ[cid_s] = blist

    # ARAMGG {champ_id: {aug_id: "T1"}}
    aramgg_tiers_by_champ: dict[str, dict[str, str]] = {}
    for cid_s, cdata in (aramgg_raw.get("champions") or {}).items():
        if not isinstance(cdata, dict):
            continue
        tmap: dict[str, str] = {}
        for a in (cdata.get("augments") or []):
            aid = str(a.get("augmentId") or a.get("cdragonId") or "")
            t = str(a.get("tier") or "")
            if aid and t:
                tmap[aid] = t
        if tmap:
            aramgg_tiers_by_champ[str(cid_s)] = tmap

    print("[5/6] 正在清洗、平滑与聚合数据 ...")
    # 5.1 augments.json
    augments_out: dict[str, dict[str, Any]] = {}
    for aug_id, info in augments_raw.items():
        name = str(info.get("name") or "").strip()
        rarity = str(info.get("rarity") or "silver").lower()
        if not name:
            continue
        augments_out[str(aug_id)] = {
            "id": str(aug_id),
            "name": name,
            "rarity": rarity,
            "tags": infer_augment_tags(name, rarity),
        }

    # 5.2 items.json
    items_out: dict[str, dict[str, Any]] = {}
    boot_ids: set[str] = set()
    # 标准二级鞋 ID 白名单兜底（法穿/攻速/水银/铁板/CD/三速/共生鞋）
    TIER2_BOOTS = {"3020", "3006", "3111", "3047", "3158", "3009", "3010", "3013"}
    for item_id, info in item_meta_raw.items():
        iid_s = str(item_id)
        name = str(info.get("name") or "").strip()
        types = list(info.get("types") or [])
        category = str(info.get("category") or "other")
        total = int(info.get("total") or 0)
        icon = str(info.get("icon") or f"https://game.gtimg.cn/images/lol/act/img/item/{iid_s}.png")
        tags = infer_item_tags(name, types, total=total)
        is_t2_boot = (iid_s in TIER2_BOOTS) or ("boots" in tags and 800 <= total <= 1500)
        if is_t2_boot:
            boot_ids.add(iid_s)
            if "boots" not in tags:
                tags.append("boots")
        items_out[iid_s] = {
            "id": iid_s,
            "name": name,
            "icon": icon,
            "category": category,
            "total": total,
            "tags": tags,
        }

    # 5.3 champions.json
    champions_out: dict[str, dict[str, Any]] = {}
    for champ_id, hinfo in heroes_raw.items():
        cid = str(champ_id)
        base_wr = float(hinfo.get("win_rate") or 0.5)
        h_augs_raw = hero_augments_raw.get(cid) or {}
        h_augs_out: dict[str, dict[str, Any]] = {}
        for aug_id, astat in h_augs_raw.items():
            games = int(astat.get("games") or 0)
            wins = int(astat.get("wins") or 0)
            if games <= 0:
                continue
            raw_wr = float(astat.get("win_rate") or (wins / games))
            smoothed = (wins + base_wr * BAYESIAN_K) / (games + BAYESIAN_K)
            tier = compute_tier(smoothed, base_wr)
            h_augs_out[str(aug_id)] = {
                "g": games,
                "w": wins,
                "wr": round(raw_wr, 4),
                "swr": round(smoothed, 4),
                "t": tier,
                "low": bool(astat.get("low_sample", games < 200)),
                "agg": (aramgg_tiers_by_champ.get(cid) or {}).get(str(aug_id), ""),
            }

        # 融合多站核心三件套（AramHex 全部 core_builds + DeepARAM/海斗大师 全部去重出装，最多保留 8 套）
        builds_clean: list[dict[str, Any]] = []
        for b in (core_builds_raw.get(cid) or [])[:6]:
            b_items = [str(x) for x in (b.get("items") or []) if str(x) in items_out or str(x).isdigit()]
            if len(b_items) >= 2:
                tag_counts: dict[str, int] = {}
                for iid in b_items:
                    for tg in (items_out.get(iid, {}).get("tags") or []):
                        if tg != "boots":
                            tag_counts[tg] = tag_counts.get(tg, 0) + 1
                builds_clean.append({
                    "items": b_items,
                    "games": int(b.get("games") or 0),
                    "win": round(float(b.get("win") or base_wr), 4),
                    "pick": round(float(b.get("pick") or 0.0), 4),
                    "tags": sorted(tag_counts.keys(), key=lambda k: -tag_counts[k])[:3],
                    "source": "AramHex",
                })

        # 融合海斗大师 / DeepARAM 的全量不同流派出装（保留不同路线，不再过早截断）
        seen_core_sets = {tuple(sorted(b["items"])) for b in builds_clean}
        for hb in (hex_builds_by_champ.get(cid) or []):
            hb_items = [str(x) for x in (hb.get("items") or []) if str(x) in items_out and str(x) not in boot_ids]
            if len(hb_items) < 2:
                continue
            sig = tuple(sorted(hb_items))
            if sig in seen_core_sets:
                continue
            seen_core_sets.add(sig)
            tag_counts = {}
            for iid in hb_items:
                for tg in (items_out.get(iid, {}).get("tags") or []):
                    if tg != "boots":
                        tag_counts[tg] = tag_counts.get(tg, 0) + 1
            builds_clean.append({
                "items": hb_items,
                "games": 0,
                "win": round(float(hb.get("winRate") or base_wr * 100.0) / 100.0, 4),
                "pick": round(float(hb.get("pickRate") or 0.0) / 100.0, 4),
                "tags": sorted(tag_counts.keys(), key=lambda k: -tag_counts[k])[:3],
                "source": "DeepARAM",
            })
            if len(builds_clean) >= 8:
                break

        # 备选高出场率+高胜率成装 + 鞋子（按出场率与平滑胜率综合排序，彻底剔除冷门奇葩散件）
        hero_games = max(1, int(hinfo.get("games") or 1))
        min_item_games = max(250, int(hero_games * 0.012))
        item_stats = hero_items_raw.get(cid) or {}
        boots_ranked: list[tuple[float, str]] = []
        flex_ranked: list[tuple[float, str]] = []
        for iid, istat in item_stats.items():
            iid_s = str(iid)
            if iid_s not in items_out:
                continue
            g = int(istat.get("games") or 0)
            w = int(istat.get("wins") or 0)
            if g < 80:
                continue
            swr = (w + base_wr * 300.0) / (g + 300.0)
            pick_ratio = g / hero_games
            if iid_s in boot_ids:
                boots_ranked.append((pick_ratio * 2.5 + swr, iid_s))
            elif items_out[iid_s].get("total", 0) >= 2200 and g >= min_item_games:
                # 兼顾主流度（防止50场冷门装备排在前面）与真实胜率
                score = swr * 0.65 + min(pick_ratio, 0.45) * 1.4
                flex_ranked.append((score, iid_s))

        # 若某些极冷门英雄样本偏少导致 flex 不足，降级放宽门槛补齐
        if len(flex_ranked) < 6:
            for iid, istat in item_stats.items():
                iid_s = str(iid)
                if iid_s in boot_ids or iid_s not in items_out:
                    continue
                if items_out[iid_s].get("total", 0) < 2200:
                    continue
                g = int(istat.get("games") or 0)
                if g >= 50 and all(x[1] != iid_s for x in flex_ranked):
                    flex_ranked.append((g / hero_games, iid_s))

        boots_ranked.sort(key=lambda x: -x[0])
        flex_ranked.sort(key=lambda x: -x[0])

        cmeta = champ_meta_by_id.get(cid) or {}
        champions_out[cid] = {
            "id": cid,
            "name": str(hinfo.get("name") or ""),
            "title": str(hinfo.get("title") or ""),
            "alias": str(cmeta.get("alias") or ""),
            "roles": list(cmeta.get("roles") or []),
            "keywords": str(cmeta.get("keywords") or ""),
            "games": int(hinfo.get("games") or 0),
            "win_rate": round(base_wr, 4),
            "core_builds": builds_clean,
            "boots": [x[1] for x in boots_ranked[:3]],
            "flex_items": [x[1] for x in flex_ranked[:14]],
            "augments": h_augs_out,
        }

    # 5.4 augment_items.json（精简提取每个 英雄×海克斯 的高收益联动装备，控制包体）
    aug_items_out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for cid, aug_map in hero_aug_items_raw.items():
        if not isinstance(aug_map, dict):
            continue
        cid_s = str(cid)
        c_out: dict[str, list[dict[str, Any]]] = {}
        for aug_id, entry in aug_map.items():
            if not isinstance(entry, dict):
                continue
            item_list = entry.get("items") or []
            picked_items: list[dict[str, Any]] = []
            for it in item_list:
                iid = str(it.get("item") or "")
                g = int(it.get("games") or 0)
                w = int(it.get("wins") or 0)
                if not iid or g < 30:
                    continue
                wr = w / g
                ctrl = it.get("control") or {}
                cg = int(ctrl.get("games") or 0)
                cw = int(ctrl.get("wins") or 0)
                cwr = (cw / cg) if cg > 0 else 0.5
                delta = wr - cwr
                picked_items.append({
                    "item": iid,
                    "g": g,
                    "wr": round(wr, 4),
                    "delta": round(delta, 4),
                })
            # 按胜率增益与样本排序，最多保留前 4 件联动装
            picked_items.sort(key=lambda x: -(x["delta"] + min(x["g"] / 50000.0, 0.015)))
            if picked_items:
                c_out[str(aug_id)] = picked_items[:4]
        if c_out:
            aug_items_out[cid_s] = c_out

    # 5.5 写出所有 JSON 文件 + manifest.json
    print(f"[6/6] 正在写入输出目录 {out_dir} ...")
    payloads: dict[str, Any] = {
        "augments.json": augments_out,
        "items.json": items_out,
        "champions.json": champions_out,
        "augment_items.json": aug_items_out,
        "playstyles.json": playstyles_by_champ,
        "synergy_rules.json": {
            "rules": CURATED_SYNERGY_RULES,
            "tag_keywords": {k: list(v) for k, v in TAG_KEYWORDS.items()},
        },
    }

    files_meta: dict[str, dict[str, Any]] = {}
    for fname, obj in payloads.items():
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        tmp_path = out_dir / f".{fname}.tmp"
        dst_path = out_dir / fname
        tmp_path.write_bytes(raw)
        tmp_path.replace(dst_path)
        files_meta[fname] = {
            "sha256": _sha256_bytes(raw),
            "size": len(raw),
        }

    manifest = {
        "schema_version": 1,
        "patch": patch,
        "seq": seq,
        "snapshot_at": snapshot_at,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_attribution": "统计数据来源于 github.com/czgreat/aramhex-data (CC BY-NC 4.0)",
        "counts": {
            "champions": len(champions_out),
            "augments": len(augments_out),
            "items": len(items_out),
            "augment_item_champions": len(aug_items_out),
        },
        "files": files_meta,
    }
    m_raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    tmp_m = out_dir / ".manifest.json.tmp"
    tmp_m.write_bytes(m_raw)
    tmp_m.replace(manifest_path)

    total_kb = sum(v["size"] for v in files_meta.values()) / 1024.0
    print(
        f"[OK] 构建完成！patch={patch} seq={seq} | "
        f"英雄={len(champions_out)} 海克斯={len(augments_out)} 装备={len(items_out)} | "
        f"总计 {total_kb:.1f} KB"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="构建海克斯大乱斗标准化数据包")
    parser.add_argument("--out", default="data/mayhem", help="输出目录（默认 data/mayhem）")
    parser.add_argument("--check-only", action="store_true", help="若版本未变化则跳过构建")
    args = parser.parse_args()
    t0 = time.time()
    try:
        build_dataset(Path(args.out), check_only=args.check_only)
        print(f"耗时: {time.time() - t0:.2f}s")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] 构建失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
