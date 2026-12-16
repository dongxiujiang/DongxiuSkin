"""DongxiuSkinMayhemLiveSync - 跨版本全自动海克斯大乱斗实时同步引擎。

核心能力：
  1. 无视游戏版本迭代，自动从实时数据源拉取最新版本号、全量现役海克斯符文（含中文效果）、最新装备与热门社区套路；
  2. 自动识别并移除旧版本已下线/已移除的海克斯符文及失效套路，保持本地数据库干净无残留；
  3. 对新抓取的方案自动执行英雄属性与文案一致性校验（AP/AD/坦克/辅助防串味），并严格保护用户自定义套路 custom_playstyles.json；
  4. 全程原子落盘（.tmp -> replace），断网时零影响回退本地缓存。
"""
from __future__ import annotations

import json
import re
import ssl
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .mayhem_bilibili_sync import sync_bilibili_playstyles


LIVE_SEARCH_INDEX_URL = "https://arammayhem.com/search-index/zh-cn.json"
LIVE_COMBO_INDEX_URL = "https://arammayhem.com/zh-cn/combo-index-data.json"
TENCENT_HERO_LIST_URL = "https://game.gtimg.cn/images/lol/act/img/js/heroList/hero_list.js"
TENCENT_ITEMS_URL = "https://game.gtimg.cn/images/lol/act/img/js/items/items.js"

_ALIAS_CANONICAL: dict[str, str] = {
    "任务：钢化你心": "钢化你心",
    "究极九头蛇": "终极九头蛇",
}

_REMOVED_MARKERS: tuple[str, ...] = (
    "已从海克斯大乱斗移除",
    "从海克斯大乱斗移除",
    "已于",
    "已被移除",
)


@dataclass
class LiveSyncSummary:
    ok: bool
    updated: bool
    patch: str = ""
    augments_total: int = 0
    augments_added: int = 0
    augments_removed: int = 0
    builds_total: int = 0
    builds_added: int = 0
    builds_removed: int = 0
    message: str = ""


def _norm_key(s: str) -> str:
    return re.sub(r"[：:!！\s·\-]+", "", s or "").lower()


def _clean_desc(raw: str) -> str:
    if not raw:
        return ""
    s = raw.replace("[br/]", " ").replace("<br>", " ").replace("<br/>", " ")
    s = re.sub(r"\[/?[a-zA-Z0-9_:=# -]+\]", "", s)
    s = re.sub(r"</?[a-zA-Z0-9_:=#'\" -]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _infer_augment_tags(name: str, desc: str) -> list[str]:
    text = f"{name} {desc}"
    tags: list[str] = []
    if any(k in text for k in ("暴击", "珠光", "飞弹", "由暴生急")):
        tags.append("crit_ability")
    if any(k in text for k in ("攻击速度", "攻速", "普攻", "普通攻击", "命中", "特效", "箭矢", "连拨", "砍伤", "闪电打击", "接二连三", "一板一眼")):
        tags.append("onhit")
    if any(k in text for k in ("技能急速", "冷却", "重置", "刷新", "大招", "雪球")):
        tags.append("haste")
    if any(k in text for k in ("生命值", "护甲", "魔抗", "心之钢", "荆棘", "定身", "缚地", "击退", "坦", "回复")):
        tags.append("hp_stack")
    if any(k in text for k in ("治疗", "护盾", "友军", "米凯尔", "圣火", "全能吸血")):
        tags.append("shield_heal")
    if any(k in text for k in ("灼烧", "持续伤害", "燃烧", "辣椒油", "慢炖", "折磨")):
        tags.append("burn_dot")
    if any(k in text for k in ("法术强度", "魔法伤害", "法穿", "巫师帽", "帽子", "精准弹幕", "虚空裂痕", "虚空地带")):
        tags.append("ap_burst")
    if any(k in text for k in ("攻击力", "物理伤害", "护甲穿透", "穿甲", "处决", "狂妄", "九头蛇", "弯刀", "残暴")):
        tags.append("ad_burst")
    if any(k in text for k in ("移动速度", "移速", "冲刺", "草丛", "传送")):
        tags.append("mobility")
    if not tags:
        tags.append("haste")
    return list(dict.fromkeys(tags))


def _fetch_json(url: str, timeout: float = 15.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DongxiuSkin-Mayhem/2.0"},
    )
    last_err: Exception | None = None
    for ctx in (ssl.create_default_context(), ssl._create_unverified_context()):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    raise RuntimeError(f"请求 {url} 失败: {last_err}")


def _atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.parent / f".{path.name}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _infer_champ_profile(champ: dict[str, Any]) -> str:
    pure_ap = {"3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157", "3115", "3100"}
    pure_ad = {"3031", "6676", "3036", "3153", "6672", "6696", "3142", "6610", "6333", "3071"}
    tank_ids = {"3084", "2502", "6665", "3075", "3068", "3065", "3083"}
    sup_ids = {"6617", "3107", "6621", "3504", "4005", "3222"}
    ap_c = ad_c = tk_c = sp_c = 0
    for b in (champ.get("core_builds") or []):
        for x in (b.get("items") or []):
            s = str(x)
            if s in pure_ap:
                ap_c += 2
            if s in pure_ad:
                ad_c += 2
            if s in tank_ids:
                tk_c += 1
            if s in sup_ids:
                sp_c += 2
    if sp_c >= 4 and sp_c >= max(ad_c, ap_c):
        return "support"
    if ad_c >= 4 and ad_c >= ap_c * 2:
        return "ad"
    if ap_c >= 4 and ap_c >= ad_c * 2:
        return "ap"
    if tk_c >= 3 and ad_c < 4 and ap_c < 4:
        return "tank"
    return "hybrid"


def _pick_coherent_core_items(
    champ: dict[str, Any],
    aug_names: list[str],
    desc: str,
    valid_items: set[str],
) -> list[str]:
    prof = _infer_champ_profile(champ)
    text = (" ".join(aug_names) + " " + desc).lower()

    def _keep(ids: list[str]) -> list[str]:
        return [i for i in ids if i in valid_items]

    if any(k in text for k in ("巫师帽", "法强", "纯ap", "出ap", "全ap", "魔法伤害", "精准奇才", "虚空裂隙", "法穿")) and not any(k in text for k in ("双修", "物法", "转ad")):
        return _keep(["3118", "3089", "4645", "3135", "3157"])
    if any(k in text for k in ("钢化你心", "心之钢", "慢炖", "荆棘之甲", "坦克引擎", "变大", "纯肉", "肉装")) and "打肉" not in text:
        return _keep(["3084", "2502", "6665", "3075", "3068"])
    if any(k in text for k in ("月石", "救赎", "圣火", "激光治疗", "米凯尔", "主玩辅助", "护盾流", "奶妈")):
        return _keep(["6617", "3107", "6621", "3504", "3157"])
    if any(k in text for k in ("暴击飞弹", "由暴生急", "暴击流", "纯暴击")):
        return _keep(["3031", "6676", "3036", "3094", "3085"] if prof != "ap" else ["4645", "3089", "3135", "3118", "3157"])
    if any(k in text for k in ("连拨击锤", "砍伤", "闪电打击", "接二连三", "登峰造极")):
        return _keep(["3115", "3100", "3089", "4645", "3157"] if prof == "ap" else ["3153", "3124", "3085", "6672", "3036"])

    cbuilds = champ.get("core_builds") or []
    if cbuilds and cbuilds[0].get("items"):
        base = _keep([str(x) for x in cbuilds[0]["items"]])
        if len(base) >= 3:
            return base[:5]
    if prof == "ap":
        return _keep(["3118", "4645", "3089", "3135", "3157"])
    if prof == "tank":
        return _keep(["3084", "2502", "6665", "3075", "3065"])
    if prof == "support":
        return _keep(["6617", "3107", "6621", "3504", "3157"])
    return _keep(["3031", "6676", "3036", "3153", "6333"])


def _sync_tencent_cn_official(
    champs_map: dict[str, dict[str, Any]],
    items_map: dict[str, dict[str, Any]],
    timeout: float = 10.0,
) -> tuple[bool, str, int, int]:
    """直连腾讯国服官方 CDN（game.gtimg.cn）同步英雄与装备基础库（国内免代理直连）。

    Returns:
        (ok, cn_patch, champs_touched, items_touched)
    """
    cn_patch = ""
    champs_touched = 0
    items_touched = 0
    any_ok = False

    # 1) 国服官方英雄列表（alias / 中文名 / 称号 / 搜索关键词 / 官方头像直链）
    try:
        hero_data = _fetch_json(TENCENT_HERO_LIST_URL, timeout=timeout)
        if isinstance(hero_data, dict):
            cn_patch = str(hero_data.get("version") or "").strip()
            for h in (hero_data.get("hero") or []):
                hid = str(h.get("heroId") or "").strip()
                alias = str(h.get("alias") or "").strip()
                if not hid:
                    continue
                cn_title = str(h.get("name") or "").strip()   # 腾讯表 name=称号（如 圣枪游侠）
                cn_name = str(h.get("title") or "").strip()   # 腾讯表 title=英雄名（如 卢锡安）
                cn_kw = str(h.get("keywords") or "").strip()
                icon_url = f"https://game.gtimg.cn/images/lol/act/img/champion/{alias}.png" if alias else ""
                if hid in champs_map:
                    ch = champs_map[hid]
                    changed = False
                    if alias and ch.get("alias") != alias:
                        ch["alias"] = alias
                        changed = True
                    if cn_kw and ch.get("keywords") != cn_kw:
                        ch["keywords"] = cn_kw
                        changed = True
                    if icon_url and ch.get("icon") != icon_url:
                        ch["icon"] = icon_url
                        changed = True
                    if changed:
                        champs_touched += 1
                elif cn_name:
                    champs_map[hid] = {
                        "id": int(hid) if hid.isdigit() else hid,
                        "name": cn_name,
                        "title": cn_title or cn_name,
                        "alias": alias,
                        "keywords": cn_kw,
                        "icon": icon_url,
                        "games": 0,
                        "win_rate": 50.0,
                        "tier": "B",
                        "augments": {},
                        "core_builds": [],
                    }
                    champs_touched += 1
            any_ok = True
    except Exception:
        pass

    # 2) 国服官方装备库（官方中文名 + 腾讯 CDN 图标直链）
    try:
        items_data = _fetch_json(TENCENT_ITEMS_URL, timeout=timeout)
        if isinstance(items_data, dict):
            if not cn_patch:
                cn_patch = str(items_data.get("version") or "").strip()
            for it in (items_data.get("items") or []):
                iid = str(it.get("itemId") or "").strip()
                iname = str(it.get("name") or "").strip()
                if not iid or not iname:
                    continue
                icon_url = str(it.get("iconPath") or f"https://game.gtimg.cn/images/lol/act/img/item/{iid}.png").strip()
                if icon_url.startswith("http://"):
                    icon_url = "https://" + icon_url[7:]
                try:
                    price = int(it.get("price") or 0)
                except (TypeError, ValueError):
                    price = 0
                if iid in items_map:
                    cur = items_map[iid]
                    changed = False
                    if cur.get("name") != iname:
                        cur["name"] = iname
                        changed = True
                    if icon_url and not str(cur.get("icon") or "").startswith("https://game.gtimg.cn/"):
                        cur["icon"] = icon_url
                        changed = True
                    if changed:
                        items_touched += 1
                else:
                    items_map[iid] = {
                        "id": iid,
                        "name": iname,
                        "icon": icon_url,
                        "category": "complete_equipment" if price >= 1800 else "component",
                        "total": price,
                        "tags": [],
                    }
                    items_touched += 1
            any_ok = True
    except Exception:
        pass

    return any_ok, cn_patch, champs_touched, items_touched


def sync_live_mayhem_data(data_dir: Path, force: bool = False) -> LiveSyncSummary:
    """从腾讯国服官方 CDN + 实时海克斯数据源同步最新版本、全量符文、热门方案，并自动清理旧版本已移除内容。"""
    data_dir = Path(data_dir)
    manifest_p = data_dir / "manifest.json"
    augs_p = data_dir / "augments.json"
    items_p = data_dir / "items.json"
    champs_p = data_dir / "champions.json"
    rules_p = data_dir / "synergy_rules.json"
    tp_p = data_dir / "trending_playstyles.json"

    if not (manifest_p.exists() and augs_p.exists() and items_p.exists() and champs_p.exists()):
        return LiveSyncSummary(False, False, message="本地基础数据包不完整，无法增量同步")

    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    aug_map: dict[str, dict[str, Any]] = json.loads(augs_p.read_text(encoding="utf-8"))
    items_map: dict[str, dict[str, Any]] = json.loads(items_p.read_text(encoding="utf-8"))
    champs_map: dict[str, dict[str, Any]] = json.loads(champs_p.read_text(encoding="utf-8"))
    rules_raw: dict[str, Any] = json.loads(rules_p.read_text(encoding="utf-8")) if rules_p.exists() else {"rules": []}
    tp_raw: dict[str, Any] = json.loads(tp_p.read_text(encoding="utf-8")) if tp_p.exists() else {}
    tp_is_wrapped = isinstance(tp_raw, dict) and "playstyles" in tp_raw and isinstance(tp_raw["playstyles"], dict)
    tp_map: dict[str, list[dict[str, Any]]] = tp_raw["playstyles"] if tp_is_wrapped else tp_raw

    # 0) 优先直连腾讯国服官方 CDN（免代理，国内秒开）
    cn_ok, cn_patch, cn_champs_touched, cn_items_touched = _sync_tencent_cn_official(champs_map, items_map, timeout=10.0)
    old_cn_patch = str(manifest.get("cn_patch") or "")
    cn_changed = bool(cn_ok and (cn_champs_touched > 0 or cn_items_touched > 0 or (cn_patch and cn_patch != old_cn_patch)))

    # 1) 拉取海外海克斯实时符文与热门套路索引（国内无代理超时时优雅降级，不阻断国服同步）
    sidx: dict[str, Any] | None = None
    live_err: str = ""
    try:
        sidx = _fetch_json(LIVE_SEARCH_INDEX_URL, timeout=12.0)
    except Exception as exc:  # noqa: BLE001
        live_err = str(exc)

    if sidx is None:
        # 海外源不可达时，依然直连 B站公开搜索抓取最新国服热门套路
        bili_ok, bili_added = sync_bilibili_playstyles(
            champs_map, aug_map, items_map, tp_map, _pick_coherent_core_items, timeout=10.0
        )
        b_total = sum(len(v) for v in tp_map.values() if isinstance(v, list))
        if cn_ok or bili_ok:
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if cn_patch:
                manifest["cn_patch"] = cn_patch
            if cn_ok:
                manifest["cn_sync_at"] = now_iso
            if bili_ok:
                manifest["bili_sync_at"] = now_iso
            manifest["trending_count"] = b_total
            if cn_changed or bili_added > 0 or force:
                _atomic_write_json(items_p, items_map)
                _atomic_write_json(champs_p, champs_map)
                _atomic_write_json(tp_p, tp_raw)
                _atomic_write_json(manifest_p, manifest)
            disp_p = cn_patch or str(manifest.get("live_patch") or manifest.get("patch") or "")
            bili_txt = f" · +{bili_added} B站方案" if bili_added else ""
            return LiveSyncSummary(
                ok=True,
                updated=bool(cn_changed or bili_added > 0),
                patch=disp_p,
                augments_total=len(aug_map),
                builds_total=b_total,
                builds_added=bili_added,
                message=f"已直连国服官方+B站同步 v{disp_p}（{len(aug_map)} 符文 · {b_total} 套方案{bili_txt}）",
            )
        return LiveSyncSummary(False, False, message=f"拉取实时版本数据失败: {live_err}")

    live_patch = str(sidx.get("patch") or "").strip()
    online_augs = list(sidx.get("augments") or [])
    online_combos = list(sidx.get("combos") or [])
    online_items = list(sidx.get("items") or [])
    online_champs = list(sidx.get("champions") or [])

    old_live_patch = str(manifest.get("live_patch") or "")
    old_live_sig = str(manifest.get("live_sig") or "")
    new_live_sig = f"{live_patch}:{len(online_augs)}:{len(online_combos)}:{len(online_items)}"

    # 判断是否需要刷新 B站热门套路（首次同步 / 距离上次 B站同步超过 6 小时 / 手动强制更新）
    bili_due = force or not manifest.get("bili_sync_at")
    if not bili_due:
        try:
            last_bili = datetime.strptime(str(manifest["bili_sync_at"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            bili_due = (datetime.now(timezone.utc) - last_bili).total_seconds() >= 6 * 3600
        except Exception:
            bili_due = True

    if not force and not cn_changed and not bili_due and old_live_sig == new_live_sig and old_live_patch == live_patch:
        b_total = sum(len(v) for v in tp_map.values() if isinstance(v, list))
        cn_tag = f" · 国服 v{cn_patch}" if cn_patch else ""
        return LiveSyncSummary(
            ok=True,
            updated=False,
            patch=live_patch or str(manifest.get("patch") or ""),
            augments_total=len(aug_map),
            builds_total=b_total,
            message=f"已是最新 v{live_patch or manifest.get('patch')}{cn_tag}（{len(aug_map)} 符文 · {b_total} 套热门方案）",
        )

    # 拉取社区黑科技全量索引（失败不阻断主同步）
    combo_cards: list[dict[str, Any]] = []
    try:
        cidx = _fetch_json(LIVE_COMBO_INDEX_URL, timeout=12.0)
        if isinstance(cidx, dict):
            combo_cards = list(cidx.get("cards") or [])
    except Exception:
        combo_cards = []

    # 1) 同步新增装备（补全缺失 ID）
    for oi in online_items:
        icon = str(oi.get("icon") or "")
        m_id = re.search(r"/(\d+)\.png", icon)
        if not m_id:
            continue
        iid = m_id.group(1)
        zh_i = str((oi.get("name") or {}).get("zh-CN") or "").strip()
        if iid and zh_i and iid not in items_map:
            items_map[iid] = {
                "id": iid,
                "name": zh_i,
                "icon": f"https://game.gtimg.cn/images/lol/act/img/item/{iid}.png",
                "category": "complete_equipment",
                "total": 3000,
                "tags": [],
            }
    valid_item_ids = set(items_map.keys())

    # 2) 同步最新海克斯符文 & 移除旧版本已下线符文
    existing_by_norm = {_norm_key(v.get("name", "")): k for k, v in aug_map.items()}
    removed_names_norm: set[str] = set()
    active_online_slugs: set[str] = set()
    aug_slug_to_zh: dict[str, str] = {}
    augs_added = 0

    for oa in online_augs:
        slug = str(oa.get("id") or "").strip()
        zh = str((oa.get("name") or {}).get("zh-CN") or "").strip()
        desc = _clean_desc(str((oa.get("description") or {}).get("zh-CN") or ""))
        if not zh:
            continue
        canon_zh = _ALIAS_CANONICAL.get(zh, zh)
        nk = _norm_key(canon_zh)

        if any(m in desc for m in _REMOVED_MARKERS):
            removed_names_norm.add(nk)
            continue

        if slug:
            active_online_slugs.add(f"am_{slug}")
            aug_slug_to_zh[slug] = canon_zh

        rar = str(oa.get("rarity") or "gold").lower()
        if rar not in ("silver", "gold", "prismatic"):
            rar = "gold"

        if nk in existing_by_norm:
            aid = existing_by_norm[nk]
            if desc and len(desc) > 12 and "版本加入海克斯大乱斗" not in desc:
                aug_map[aid]["desc"] = desc
        else:
            new_id = f"am_{slug or nk}"
            while new_id in aug_map:
                new_id += "_x"
            aug_map[new_id] = {
                "id": new_id,
                "name": canon_zh,
                "rarity": rar,
                "tags": _infer_augment_tags(canon_zh, desc),
                "desc": desc or f"海克斯大乱斗强化符文【{canon_zh}】。",
            }
            existing_by_norm[nk] = new_id
            augs_added += 1

    # 移除已标明下线的旧版本符文 + 在新版本在线池中消失的旧 am_* 符文
    removed_aug_ids: list[str] = []
    removed_aug_names: set[str] = set()
    for aid, info in list(aug_map.items()):
        aname = str(info.get("name") or "")
        nk = _norm_key(aname)
        is_explicit_removed = nk in removed_names_norm
        is_stale_online = aid.startswith("am_") and active_online_slugs and (aid not in active_online_slugs)
        if is_explicit_removed or is_stale_online:
            removed_aug_ids.append(aid)
            removed_aug_names.add(aname)
            aug_map.pop(aid, None)

    # 同步清理 champions.json 里引用了已移除符文的统计项
    if removed_aug_ids:
        rem_set = set(removed_aug_ids)
        for ch in champs_map.values():
            c_augs = ch.get("augments")
            if isinstance(c_augs, dict):
                for raid in rem_set:
                    c_augs.pop(raid, None)

    valid_aug_names = {str(v.get("name") or "") for v in aug_map.values() if v.get("name")}

    # 3) 同步 synergy_rules.json：清理已移除关键词 + 确保 100% 现役符文全覆盖
    rules = list(rules_raw.get("rules") or [])
    if removed_aug_names:
        for r in rules:
            kws = r.get("augment_keywords") or []
            r["augment_keywords"] = [k for k in kws if k not in removed_aug_names]

    tag_to_rule_idx: dict[str, int] = {}
    for idx, r in enumerate(rules):
        for bt in (r.get("boost_tags") or []):
            tag_to_rule_idx.setdefault(bt, idx)

    for v in aug_map.values():
        aname = str(v.get("name") or "")
        if not aname:
            continue
        if any(any(kw in aname for kw in (r.get("augment_keywords") or [])) for r in rules):
            continue
        t_idx = next((tag_to_rule_idx[t] for t in (v.get("tags") or []) if t in tag_to_rule_idx), len(rules) - 1)
        if 0 <= t_idx < len(rules):
            rules[t_idx].setdefault("augment_keywords", []).append(aname)
    rules_raw["rules"] = rules

    # 4) 清理旧版本失效套路 + 增量拉取最新热门套路
    zh_to_cid: dict[str, str] = {}
    for cid, ch in champs_map.items():
        for k in (ch.get("name"), ch.get("title"), ch.get("alias")):
            if k:
                zh_to_cid[_norm_key(str(k))] = cid

    en_to_cid: dict[str, str] = {}
    for oc in online_champs:
        en_id = re.sub(r"[^a-zA-Z0-9]+", "", str(oc.get("championId") or oc.get("id") or "")).lower()
        zh_n = _norm_key(str((oc.get("name") or {}).get("zh-CN") or ""))
        zh_t = _norm_key(str((oc.get("title") or {}).get("zh-CN") or ""))
        cid = zh_to_cid.get(zh_t) or zh_to_cid.get(zh_n)
        if en_id and cid:
            en_to_cid[en_id] = cid

    builds_removed = 0
    for cid, plist in list(tp_map.items()):
        if not isinstance(plist, list):
            continue
        cleaned_list: list[dict[str, Any]] = []
        for p in plist:
            c_augs = [_ALIAS_CANONICAL.get(a, a) for a in (p.get("coreAugments") or [])]
            o_augs = [_ALIAS_CANONICAL.get(a, a) for a in (p.get("optionalAugments") or [])]
            # 若核心符文全部被移除，则下线该旧套路
            if c_augs and all(a in removed_aug_names for a in c_augs):
                builds_removed += 1
                continue
            p["coreAugments"] = [a for a in c_augs if a in valid_aug_names]
            p["optionalAugments"] = [a for a in o_augs if a in valid_aug_names]
            p["coreItemIds"] = [str(i) for i in (p.get("coreItemIds") or []) if str(i) in valid_item_ids]
            if not p["coreItemIds"] and cid in champs_map:
                p["coreItemIds"] = _pick_coherent_core_items(
                    champs_map[cid], p["coreAugments"], str(p.get("summary") or ""), valid_item_ids
                )
            cleaned_list.append(p)
        tp_map[cid] = cleaned_list

    builds_added = 0
    # 4a) 合并 search-index combos
    for c in online_combos:
        ckey = re.sub(r"[^a-zA-Z0-9]+", "", str(c.get("championId") or "")).lower()
        cid = en_to_cid.get(ckey)
        if not cid or cid not in champs_map:
            continue
        aug_names = [aug_slug_to_zh.get(aid, "") for aid in (c.get("augmentIds") or [])]
        aug_names = [a for a in aug_names if a in valid_aug_names]
        desc = _clean_desc(str((c.get("desc") or {}).get("zh-CN") or ""))
        if not aug_names or not desc:
            continue
        plist = tp_map.setdefault(cid, [])
        primary = aug_names[0]
        if any(primary in (p.get("coreAugments") or []) or primary in str(p.get("name") or "") for p in plist):
            continue
        cname = str(champs_map[cid].get("name") or cid)
        tier = str(c.get("tier") or "S")
        plist.append({
            "id": f"am_combo_{cid}_{c.get('slug', builds_added)}",
            "name": f"{primary}·{cname}热门流",
            "platform": "抖音·B站热门",
            "hotTag": "T0上分" if tier in ("S+", "S") else "黑科技",
            "summary": desc,
            "coreAugments": aug_names[:3],
            "optionalAugments": [],
            "coreItemIds": _pick_coherent_core_items(champs_map[cid], aug_names, desc, valid_item_ids),
            "whenToUse": f"抽到【{' / '.join(aug_names[:2])}】即可直接成型",
            "whenNotToUse": "",
        })
        builds_added += 1

    # 4b) 合并 combo-index-data.json 社区最新黑科技卡片
    for card in combo_cards:
        ckey = re.sub(r"[^a-zA-Z0-9]+", "", str(card.get("championId") or "")).lower()
        cid = en_to_cid.get(ckey)
        if not cid or cid not in champs_map:
            continue
        aug_slug = str(card.get("augmentId") or "")
        primary = aug_slug_to_zh.get(aug_slug, "")
        if not primary or primary not in valid_aug_names:
            continue
        title = str(card.get("title") or "").strip()
        desc = _clean_desc(str(card.get("description") or card.get("summary") or ""))
        if not title or not desc:
            continue
        plist = tp_map.setdefault(cid, [])
        if any(p.get("name") == title or primary in (p.get("coreAugments") or []) for p in plist):
            continue
        plist.append({
            "id": f"am_card_{cid}_{card.get('id', builds_added)}",
            "name": title,
            "platform": "抖音·B站热门",
            "hotTag": "黑科技",
            "summary": desc,
            "coreAugments": [primary],
            "optionalAugments": [],
            "coreItemIds": _pick_coherent_core_items(champs_map[cid], [primary], f"{title} {desc}", valid_item_ids),
            "whenToUse": f"抽到【{primary}】即可直接成型",
            "whenNotToUse": "",
        })
        builds_added += 1

    # 4c) 同步 B站公开搜索海克斯大乱斗热门套路（国内免代理直连）
    bili_ok = False
    bili_added = 0
    if bili_due:
        bili_ok, bili_added = sync_bilibili_playstyles(
            champs_map, aug_map, items_map, tp_map, _pick_coherent_core_items, timeout=10.0
        )
        builds_added += bili_added

    # 5) 原子写回全部数据文件 + 更新 manifest.json（保留上游 patch 供增量比对，live_patch 展示最新实时版本，cn_patch 记录国服官方版本）
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if live_patch:
        manifest["live_patch"] = live_patch
    if cn_patch:
        manifest["cn_patch"] = cn_patch
        manifest["cn_sync_at"] = now_iso
    if bili_ok:
        manifest["bili_sync_at"] = now_iso
    manifest["live_sig"] = new_live_sig
    manifest["live_sync_at"] = now_iso
    manifest["augments_count"] = len(aug_map)
    manifest["trending_count"] = sum(len(v) for v in tp_map.values() if isinstance(v, list))

    _atomic_write_json(augs_p, aug_map)
    _atomic_write_json(items_p, items_map)
    _atomic_write_json(champs_p, champs_map)
    _atomic_write_json(rules_p, rules_raw)
    _atomic_write_json(tp_p, tp_raw)
    _atomic_write_json(manifest_p, manifest)

    builds_total = manifest["trending_count"]
    disp_patch = str(manifest.get("live_patch") or live_patch or manifest.get("patch") or "")
    parts = [f"v{disp_patch}"]
    if cn_patch:
        parts.append(f"国服 v{cn_patch}")
    parts.extend([f"{len(aug_map)} 符文", f"{builds_total} 套方案"])
    diff_parts: list[str] = []
    if augs_added:
        diff_parts.append(f"+{augs_added} 符文")
    if removed_aug_ids:
        diff_parts.append(f"-{len(removed_aug_ids)} 旧符文")
    if builds_added:
        diff_parts.append(f"+{builds_added} 新方案")
    if builds_removed:
        diff_parts.append(f"-{builds_removed} 旧方案")
    diff_txt = f"（{' / '.join(diff_parts)}）" if diff_parts else ""

    return LiveSyncSummary(
        ok=True,
        updated=True,
        patch=disp_patch,
        augments_total=len(aug_map),
        augments_added=augs_added,
        augments_removed=len(removed_aug_ids),
        builds_total=builds_total,
        builds_added=builds_added,
        builds_removed=builds_removed,
        message=f"已同步最新 {' · '.join(parts)}{diff_txt}",
    )
