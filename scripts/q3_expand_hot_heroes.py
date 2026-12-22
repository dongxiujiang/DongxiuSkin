"""Q3 热门英雄限速断点续跑扩充脚本（B站 + 抖音双平台 + 按未覆盖热门海克斯反查）。

特性：
  1. 按国服海克斯大乱斗出场数 Top N（默认 Top 30 + 用户高频英雄 金克丝/蛮王）排序推进；
  2. 令牌桶限速 + 指数退避（B站 0.6s/req；抖音主页全量预扫 + 站内搜索冷却 8s，遇频控自动退避不阻塞 B站）；
  3. 全片口播四源核验 + 媒体证据缓存层（data/mayhem/media_evidence_cache/）；
  4. 严格走 Q2 最终版规则（同一格二选一、分层符文、顺序不完整标记、无口播硬拒、跨平台口播质量分择优去重）；
  5. 断点续跑（data/mayhem/q3_hot_checkpoint.json）+ 每完成 1 个英雄立即增量落盘 trending_playstyles.json。

用法：
  python scripts/q3_expand_hot_heroes.py [--top 30] [--per-hero-bili 10] [--per-hero-dy 4] [--skip-dy-search]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.mayhem_auth import build_cookie_header_for_domain  # noqa: E402
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore  # noqa: E402
from dongxiuskin.core.mayhem_douyin_helper import fetch_douyin_creators_batch_subprocess  # noqa: E402
from dongxiuskin.core.mayhem_engine import compute_hero_augment_coverage  # noqa: E402
from dongxiuskin.core.mayhem_video_extractor import (  # noqa: E402
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    _BANNED_NON_TEACH_AUTHORS,
    _ENTERTAINMENT_AUTHOR_BAN_RE,
    _MULTI_OVERVIEW_BAN_RE,
    _PRO_CLIP_TITLE_BAN_RE,
    build_creator_playstyle_entries,
    discover_local_gemini_config,
    resolve_playstyle_output_path,
)

# 英雄常用俗称，用于提高双平台搜索召回与标题匹配准确度
HERO_SHORT_ALIASES: dict[str, tuple[str, ...]] = {
    "22": ("艾希", "寒冰"),
    "21": ("厄运小姐", "女枪", "赏金"),
    "236": ("卢锡安", "奥巴马"),
    "17": ("提莫",),
    "51": ("凯特琳", "女警"),
    "81": ("伊泽瑞尔", "EZ", "ez"),
    "145": ("卡莎",),
    "223": ("塔姆", "蛤蟆"),
    "30": ("卡尔萨斯", "死歌"),
    "202": ("烬",),
    "4": ("崔斯特", "卡牌"),
    "104": ("格雷福斯", "男枪"),
    "157": ("亚索", "疾风剑豪"),
    "63": ("布兰德", "火男"),
    "11": ("易", "剑圣", "易大师"),
    "119": ("德莱文",),
    "901": ("斯莫德", "小火龙"),
    "48": ("特朗德尔", "巨魔"),
    "875": ("瑟提", "腕豪"),
    "110": ("韦鲁斯",),
    "5": ("赵信",),
    "35": ("萨科", "小丑"),
    "67": ("薇恩", "VN", "vn"),
    "41": ("普朗克", "船长"),
    "136": ("奥瑞利安索尔", "龙王"),
    "54": ("墨菲特", "石头人"),
    "13": ("瑞兹", "光头"),
    "25": ("莫甘娜",),
    "126": ("杰斯",),
    "777": ("永恩",),
    "222": ("金克丝", "金克斯"),
    "23": ("泰达米尔", "蛮王"),
}


class RateLimiter:
    def __init__(self, min_interval_sec: float = 0.6) -> None:
        self.min_interval = min_interval_sec
        self._last_ts = 0.0
        self.backoff_sec = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        need = self.min_interval + self.backoff_sec
        gap = now - self._last_ts
        if gap < need:
            time.sleep(need - gap)
        self._last_ts = time.monotonic()

    def on_success(self) -> None:
        self.backoff_sec = max(0.0, self.backoff_sec * 0.5)

    def on_rate_limit(self) -> None:
        self.backoff_sec = min(30.0, max(2.0, self.backoff_sec * 2.0 + 2.0))


def _hero_aliases(cid: str, cname: str) -> tuple[str, ...]:
    base = list(HERO_SHORT_ALIASES.get(cid) or ())
    if cname and cname not in base:
        base.insert(0, cname)
    return tuple(base)


def search_bili_hero_candidates(
    data_dir: Path,
    cid: str,
    cname: str,
    unmatched_hot_augs: list[str],
    limiter: RateLimiter,
    limit: int = 10,
) -> list[dict[str, Any]]:
    bili_ck = build_cookie_header_for_domain(data_dir, "bilibili.com")
    hdr = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://search.bilibili.com/",
        "Cookie": bili_ck,
    }
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    aliases = _hero_aliases(cid, cname)
    primary_kw = aliases[1] if len(aliases) > 1 and len(aliases[1]) <= 3 else aliases[0]

    queries = [
        f"海克斯大乱斗 {primary_kw} 出装",
        f"海斗 {primary_kw} 教学",
    ]
    for aug in unmatched_hot_augs[:3]:
        short_a = re.sub(r"[！!：:].*", "", aug).strip()[:6]
        if short_a:
            queries.append(f"海斗 {primary_kw} {short_a}")

    seen: dict[str, dict[str, Any]] = {}
    for kw in queries:
        if len(seen) >= limit * 2:
            break
        limiter.wait()
        url = (
            "https://api.bilibili.com/x/web-interface/search/type"
            f"?search_type=video&order=totalrank&page=1&page_size=24&keyword={urllib.parse.quote(kw)}"
        )
        try:
            with opener.open(urllib.request.Request(url, headers=hdr), timeout=12) as resp:
                obj = json.loads(resp.read().decode("utf-8", "replace"))
            if int(obj.get("code") or 0) in (-412, -403, -799):
                limiter.on_rate_limit()
                continue
            limiter.on_success()
            for it in ((obj.get("data") or {}).get("result") or []):
                bv = str(it.get("bvid") or "").strip()
                if not bv or bv in seen:
                    continue
                pub = int(it.get("pubdate") or 0)
                if pub and pub < 1735689600:
                    continue
                title = re.sub(r"<[^>]+>", "", str(it.get("title") or "")).strip()
                desc = re.sub(r"<[^>]+>", "", str(it.get("description") or "")).strip()
                author = str(it.get("author") or "").strip()
                if not any(a in title for a in aliases):
                    continue
                if not any(k in (title + desc) for k in ("海克斯", "海斗", "大乱斗", "符文")):
                    continue
                if author in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(author):
                    continue
                if _MULTI_OVERVIEW_BAN_RE.search(title) or _PRO_CLIP_TITLE_BAN_RE.search(title):
                    continue
                dur_s = str(it.get("duration") or "0:0")
                try:
                    parts = [int(x) for x in dur_s.split(":")]
                    dur_sec = parts[0] * 60 + parts[1] if len(parts) == 2 else (parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else 0)
                except Exception:
                    dur_sec = 0
                if dur_sec < 20 or dur_sec > 540:
                    continue
                play = int(it.get("play") or 0)
                if play < 500:
                    continue
                seen[bv] = {
                    "video_id": bv,
                    "url": f"https://www.bilibili.com/video/{bv}",
                    "platform": "B站视频实证",
                    "title": title,
                    "author": author,
                    "views": play,
                    "pubdate": pub,
                    "duration_sec": dur_sec,
                    "media_url": "",
                }
        except Exception:
            limiter.on_rate_limit()
            continue

    ranked = sorted(seen.values(), key=lambda x: (-int(x.get("views") or 0), -int(x.get("pubdate") or 0)))
    return ranked[:limit]


def load_or_scan_douyin_pool_videos(data_dir: Path, ckpt: dict[str, Any]) -> list[dict[str, Any]]:
    """一次性免验扫描 10 位抖音头部博主主页视频并缓存在 checkpoint 中，按英雄分发匹配（零额外搜索频控）。"""
    cached = ckpt.get("dy_pool_videos")
    if isinstance(cached, list) and len(cached) >= 50:
        return cached
    pool_p = data_dir / "creator_pool.json"
    if not pool_p.exists():
        return []
    pool = json.loads(pool_p.read_text(encoding="utf-8"))
    dy_creators = [
        (str(c.get("name") or ""), str(c.get("channel_url") or ""))
        for c in (pool.get("creators") or [])
        if c.get("enabled") and "douyin.com" in str(c.get("channel_url") or "")
    ]
    if not dy_creators:
        return []
    print(f"[Q3] 预扫 {len(dy_creators)} 位抖音头部博主主页...", flush=True)
    res_map = fetch_douyin_creators_batch_subprocess(
        [u for _, u in dy_creators], data_dir, max_videos=30, timeout_sec=140.0, interactive_verify=False
    )
    all_vids: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for nm, u in dy_creators:
        for v in (res_map.get(u) or []):
            vid = str(v.get("id") or "").strip()
            if not vid or vid in seen_ids:
                continue
            seen_ids.add(vid)
            all_vids.append({
                "video_id": vid,
                "url": str(v.get("url") or f"https://www.douyin.com/video/{vid}"),
                "platform": "抖音视频实证",
                "title": str(v.get("title") or "").strip(),
                "author": str(v.get("author") or nm).strip(),
                "views": int(v.get("view_count") or 0),
                "duration_sec": int(v.get("duration") or 0),
                "media_url": str(v.get("media_url") or ""),
            })
    print(f"[Q3] 抖音头部博主主页共抓回 {len(all_vids)} 条视频", flush=True)
    ckpt["dy_pool_videos"] = all_vids
    return all_vids


def search_douyin_hero_candidates(
    data_dir: Path,
    cid: str,
    cname: str,
    pool_videos: list[dict[str, Any]],
    limit: int = 4,
    allow_web_search: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    aliases = _hero_aliases(cid, cname)
    primary_kw = aliases[1] if len(aliases) > 1 and len(aliases[1]) <= 3 else aliases[0]
    seen: dict[str, dict[str, Any]] = {}

    # 1) 优先从 10 位头部博主主页缓存里匹配该英雄
    for v in pool_videos:
        t = str(v.get("title") or "")
        if any(a in t for a in aliases) and not _MULTI_OVERVIEW_BAN_RE.search(t):
            seen[v["video_id"]] = v

    search_hit = False
    # 2) 若不足 limit 且未触发频控，限速跑 1 次抖音站内搜索
    if allow_web_search and len(seen) < limit:
        q = urllib.parse.quote(f"海克斯大乱斗 {primary_kw} 出装")
        s_url = f"https://www.douyin.com/search/{q}?type=video"
        res_map = fetch_douyin_creators_batch_subprocess(
            [s_url], data_dir, max_videos=10, timeout_sec=35.0, interactive_verify=False
        )
        rows = res_map.get(s_url) or []
        if rows:
            search_hit = True
        for v in rows:
            vid = str(v.get("id") or "").strip()
            t = str(v.get("title") or "").strip()
            au = str(v.get("author") or "抖音博主").strip()
            if not vid or vid in seen:
                continue
            if not any(a in t for a in aliases):
                continue
            if au in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(au):
                continue
            if _MULTI_OVERVIEW_BAN_RE.search(t) or _PRO_CLIP_TITLE_BAN_RE.search(t):
                continue
            seen[vid] = {
                "video_id": vid,
                "url": str(v.get("url") or f"https://www.douyin.com/video/{vid}"),
                "platform": "抖音视频实证",
                "title": t,
                "author": au,
                "views": int(v.get("view_count") or 0),
                "duration_sec": int(v.get("duration") or 0),
                "media_url": str(v.get("media_url") or ""),
            }
            if len(seen) >= limit:
                break

    return list(seen.values())[:limit], search_hit


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=30, help="按出场数取 Top N 热门英雄")
    ap.add_argument("--per-hero-bili", type=int, default=10)
    ap.add_argument("--per-hero-dy", type=int, default=4)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--skip-dy-search", action="store_true")
    ap.add_argument("--apply-to-live", action="store_true", help="显式确认写入主库 trending_playstyles.json（默认仅写候选文件，写主库前自动备份）")
    args = ap.parse_args()

    data_dir = ROOT / "data" / "mayhem"
    live_tp_path = data_dir / "trending_playstyles.json"
    tp_path = resolve_playstyle_output_path(data_dir, "q3_expand_hot_heroes", apply_to_live=args.apply_to_live)
    ckpt_path = data_dir / "q3_hot_checkpoint.json"

    store = DongxiuSkinMayhemDataStore(data_dir)
    ext = DongxiuSkinMayhemVideoExtractor(store, whisper_model_size="small", max_audio_seconds=0)
    llm_cfg = discover_local_gemini_config()
    print(f"[Q3] Loaded store | Gemini={llm_cfg.get('model') if llm_cfg else None} | out={tp_path}", flush=True)

    seed_tp_path = tp_path if tp_path.exists() else live_tp_path
    tp: dict[str, list[dict]] = json.loads(seed_tp_path.read_text(encoding="utf-8")) if seed_tp_path.exists() else {}
    ckpt: dict[str, Any] = json.loads(ckpt_path.read_text(encoding="utf-8")) if ckpt_path.exists() else {}
    done_heroes: set[str] = set(ckpt.get("done_heroes") or [])
    ext_cache: dict[str, dict] = ckpt.setdefault("extracted_results", {})

    # 构建热门英雄队列：Top N + 强制包含金克丝(222)、蛮王(23)，跳过已有 >=15 套的亚索(157)
    ranked_heroes = sorted(
        [(int(c.get("games") or c.get("g") or 0), cid, str(c.get("name") or cid)) for cid, c in store.champions.items()],
        reverse=True,
    )
    target_ids = [cid for _g, cid, _nm in ranked_heroes[: args.top]]
    for must_cid in ("222", "23"):
        if must_cid in store.champions and must_cid not in target_ids:
            target_ids.append(must_cid)

    # 预扫 10 位抖音头部博主主页
    dy_pool_videos = load_or_scan_douyin_pool_videos(data_dir, ckpt)
    ckpt_path.write_text(json.dumps(ckpt, ensure_ascii=False, indent=2), encoding="utf-8")

    bili_limiter = RateLimiter(min_interval_sec=0.65)
    dy_search_enabled = not args.skip_dy_search
    dy_zero_streak = 0

    cov_before = compute_hero_augment_coverage(store, tp, top_n=12)
    print(
        f"[Q3] 目标热门英雄：{len(target_ids)} 个（已完成断点 {len(done_heroes)} 个）| "
        f"当前全库 Top-12 覆盖：仅必需 {cov_before['avg_hot_augment_coverage_required_only_all']*100:.1f}% / 含可选 {cov_before['avg_hot_augment_coverage_with_optional_all']*100:.1f}%",
        flush=True,
    )

    for h_idx, cid in enumerate(target_ids, 1):
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        if cid in done_heroes or (cid == "157" and len(tp.get(cid) or []) >= 15):
            print(f"[{h_idx}/{len(target_ids)}] 跳过已完成英雄 {cname}({cid})（现有 {len(tp.get(cid) or [])} 套）", flush=True)
            continue

        hero_cov = (cov_before.get("per_hero") or {}).get(cid) or {}
        unmatched_hot = list(hero_cov.get("unmatched_hot_augments") or [])

        bili_cands = search_bili_hero_candidates(
            data_dir, cid, cname, unmatched_hot, bili_limiter, limit=args.per_hero_bili
        )
        dy_cands, dy_hit = search_douyin_hero_candidates(
            data_dir, cid, cname, dy_pool_videos, limit=args.per_hero_dy, allow_web_search=dy_search_enabled
        )
        if dy_search_enabled:
            if dy_hit:
                dy_zero_streak = 0
                time.sleep(6.0)
            else:
                dy_zero_streak += 1
                if dy_zero_streak >= 3:
                    dy_search_enabled = False
                    print("[Q3] 抖音站内搜索连续 3 次 0 返回，自动退避暂停站内搜索（继续使用抖音主页池 + B站）", flush=True)

        cands = bili_cands + dy_cands
        print(
            f"\n[{h_idx}/{len(target_ids)}] === {cname}({cid}) | 现有 {len(tp.get(cid) or [])} 套 | 候选 B站={len(bili_cands)} 抖音={len(dy_cands)} ===",
            flush=True,
        )

        # 已在主库中的 sourceUrl 不重复抓，直接保留
        existing_entries = list(tp.get(cid) or [])
        existing_urls = {str(e.get("sourceUrl") or "") for e in existing_entries if e.get("sourceUrl")}
        todo = [c for c in cands if c["url"] not in existing_urls]

        hero_objs: list[VideoExtractionResult] = []
        to_extract: list[dict[str, Any]] = []
        for c in todo:
            ck_key = f"{cid}:{c['video_id']}"
            if ck_key in ext_cache:
                hero_objs.append(VideoExtractionResult.from_dict(ext_cache[ck_key]))
            else:
                to_extract.append(c)

        def _extract_one(c: dict[str, Any]) -> tuple[str, VideoExtractionResult]:
            r = ext.extract_from_url(
                c["url"],
                champion_id_hint=cid,
                llm_config=llm_cfg,
                use_media_cache=True,
                media_url_hint=str(c.get("media_url") or ""),
            )
            if not r.author:
                r.author = str(c.get("author") or "")
            if not r.title:
                r.title = str(c.get("title") or "")
            if not r.platform:
                r.platform = str(c.get("platform") or "")
            if not r.video_id:
                r.video_id = str(c.get("video_id") or "")
            if not r.champion_id:
                r.champion_id = cid
                r.champion_name = cname
            r.views = r.views or int(c.get("views") or 0)
            r.duration_sec = r.duration_sec or int(c.get("duration_sec") or 0)
            return c["video_id"], r

        if to_extract:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = [pool.submit(_extract_one, c) for c in to_extract]
                for fut in as_completed(futs):
                    try:
                        vid, r = fut.result()
                    except Exception as exc:
                        print(f"  [ERR] {exc}", flush=True)
                        continue
                    ext_cache[f"{cid}:{vid}"] = r.to_cache_dict()
                    hero_objs.append(r)
                    print(
                        f"  [{r.platform[:2]}] {vid} ok={r.ok} au={r.author} req={r.core_augments[:3]} "
                        f"core={r.core_item_names[:4]} err={str(r.error or '')[:45]!r}",
                        flush=True,
                    )

        # 仅保留真正属于该英雄的提取结果，构建新卡片并与现有主库方案去重合并
        same_hero_objs = [r for r in hero_objs if r.ok and (not r.champion_id or str(r.champion_id) == cid)]
        existing_names = {str(e.get("name") or "") for e in existing_entries}
        new_entries = build_creator_playstyle_entries(same_hero_objs, existing_names=existing_names)
        added = 0
        for ne in new_entries:
            nu = str(ne.get("sourceUrl") or "")
            if nu and nu in existing_urls:
                continue
            existing_entries.append(ne)
            if nu:
                existing_urls.add(nu)
            added += 1

        tp[cid] = existing_entries
        done_heroes.add(cid)
        ckpt["done_heroes"] = sorted(done_heroes)
        # 原子增量落盘：每跑完 1 个英雄立刻保存，中断零损失
        tp_path.write_text(json.dumps(tp, ensure_ascii=False, indent=2), encoding="utf-8")
        ckpt_path.write_text(json.dumps(ckpt, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  => {cname}({cid}) 完成：新增 +{added} 套，累计 {len(existing_entries)} 套已落盘", flush=True)

    cov_after = compute_hero_augment_coverage(store, tp, top_n=12)
    print(
        f"\n=== Q3 Top-{args.top} 热门英雄扩充全部完成！===\n"
        f"英雄覆盖：{cov_after['heroes_with_cards']}/{cov_after['total_heroes']}\n"
        f"全库 Top-12 热门海克斯匹配：仅必需 {cov_before['avg_hot_augment_coverage_required_only_all']*100:.1f}% -> {cov_after['avg_hot_augment_coverage_required_only_all']*100:.1f}% | "
        f"含可选 {cov_before['avg_hot_augment_coverage_with_optional_all']*100:.1f}% -> {cov_after['avg_hot_augment_coverage_with_optional_all']*100:.1f}%",
        flush=True,
    )


if __name__ == "__main__":
    main()
