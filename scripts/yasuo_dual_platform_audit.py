"""抓取并全片口播提取 B站 + 抖音 最新各 30 条亚索(157)海克斯大乱斗套路，同时记录：
  1) 全量原始提取结果（不隐藏被原逻辑过滤掉的视频，方便人工审核与聚合展示）
  2) 按原来 build_creator_playstyle_entries 逻辑最终留存的方案及每条被过滤的精确原因

用法:
  python scripts/yasuo_dual_platform_audit.py [--platform bili|douyin|both] [--limit 30] [--interactive-dy]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.mayhem_auth import build_cookie_header_for_domain  # noqa: E402
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore  # noqa: E402
from dongxiuskin.core.mayhem_douyin_helper import fetch_douyin_creators_batch_subprocess  # noqa: E402
from dongxiuskin.core.mayhem_video_extractor import (  # noqa: E402
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    _BANNED_NON_TEACH_AUTHORS,
    _ENTERTAINMENT_AUTHOR_BAN_RE,
    _MULTI_OVERVIEW_BAN_RE,
    _PRO_CLIP_TITLE_BAN_RE,
    build_creator_playstyle_entries,
    discover_local_gemini_config,
)

OUT_JSON = Path(r"C:\Users\xiu\.gemini\antigravity\brain\de785315-aeb7-4723-9102-eb3443697e13\scratch\yasuo_60_audit.json")


def fetch_latest_bili_yasuo(data_dir: Path, limit: int = 30) -> list[dict]:
    bili_ck = build_cookie_header_for_domain(data_dir, "bilibili.com")
    hdr = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://search.bilibili.com/",
        "Cookie": bili_ck,
    }
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    queries = (
        "海克斯大乱斗 亚索 出装",
        "海克斯大乱斗 亚索 教学",
        "海克斯大乱斗 亚索",
        "海斗 亚索 出装",
        "海斗 亚索 盾书",
        "海斗 亚索 AP",
        "海斗 亚索 秘术冲拳",
        "海斗 亚索 双刀流",
    )
    seen: dict[str, dict] = {}
    for kw in queries:
        for order in ("pubdate", "totalrank"):
            for pg in (1, 2):
                if pg == 2 and order == "pubdate" and len(seen) >= limit * 2:
                    continue
                url = (
                    "https://api.bilibili.com/x/web-interface/search/type"
                    f"?search_type=video&order={order}&page={pg}&page_size=30&keyword={urllib.parse.quote(kw)}"
                )
                try:
                    with opener.open(urllib.request.Request(url, headers=hdr), timeout=10) as resp:
                        obj = json.loads(resp.read().decode("utf-8", "replace"))
                    for it in ((obj.get("data") or {}).get("result") or []):
                        bv = str(it.get("bvid") or "").strip()
                        if not bv or bv in seen:
                            continue
                        pub = int(it.get("pubdate") or 0)
                        if pub and pub < 1735689600:
                            continue
                        title = re.sub(r"<[^>]+>", "", str(it.get("title") or "")).strip()
                        desc = re.sub(r"<[^>]+>", "", str(it.get("description") or "")).strip()
                        if not any(k in title for k in ("亚索", "疾风剑豪", "托儿索", "AP索", "ap索")):
                            continue
                        if not any(k in (title + desc) for k in ("海克斯", "海斗", "大乱斗", "符文")):
                            continue
                        dur_str = str(it.get("duration") or "0:0")
                        dur_sec = 0
                        try:
                            parts = [int(x) for x in dur_str.split(":")]
                            dur_sec = parts[0] * 60 + parts[1] if len(parts) == 2 else (parts[0] * 3600 + parts[1] * 60 + parts[2] if len(parts) == 3 else 0)
                        except Exception:
                            dur_sec = 0
                        if dur_sec < 20 or dur_sec > 600:
                            continue
                        play = int(it.get("play") or 0)
                        if play < 500:
                            continue
                        seen[bv] = {
                            "video_id": bv,
                            "url": f"https://www.bilibili.com/video/{bv}",
                            "platform": "B站",
                            "title": title,
                            "author": str(it.get("author") or "").strip(),
                            "mid": str(it.get("mid") or "").strip(),
                            "views": play,
                            "pubdate": pub,
                            "pubdate_str": time.strftime("%Y-%m-%d", time.localtime(pub)) if pub else "",
                            "duration_sec": dur_sec,
                        }
                except Exception:
                    continue
                time.sleep(0.18)

    # 按最新投稿时间降序取最新 30 条亚索海克斯大乱斗视频
    ranked = sorted(seen.values(), key=lambda x: (-int(x.get("pubdate") or 0), -int(x.get("views") or 0)))
    return ranked[:limit]


def fetch_latest_douyin_yasuo(data_dir: Path, limit: int = 30, interactive_verify: bool = False) -> list[dict]:
    urls = [
        "https://www.douyin.com/search/%E6%B5%B7%E5%85%8B%E6%96%AF%E5%A4%A7%E4%B9%B1%E6%96%97%20%E4%BA%9A%E7%B4%A2%20%E5%87%BA%E8%A3%85?type=video",
        "https://www.douyin.com/search/%E6%B5%B7%E6%96%97%20%E4%BA%9A%E7%B4%A2%20%E7%9B%BE%E4%B9%A6?type=video",
        "https://www.douyin.com/search/%E6%B5%B7%E6%96%97%20%E4%BA%9A%E7%B4%A2%20%E7%A7%98%E6%9C%AF%E5%86%B2%E6%8B%B3?type=video",
        "https://www.douyin.com/search/%E6%B5%B7%E6%96%97%20%E4%BA%9A%E7%B4%A2%20AP?type=video",
        "https://www.douyin.com/search/%E6%B5%B7%E6%96%97%20%E4%BA%9A%E7%B4%A2%20%E9%BC%93%E5%A3%B0%E6%9A%B4%E8%B5%B7?type=video",
        "https://www.douyin.com/search/%E6%B5%B7%E5%85%8B%E6%96%AF%E5%A4%A7%E4%B9%B1%E6%96%97%20%E4%BA%9A%E7%B4%A2?type=video",
    ]
    res_map = fetch_douyin_creators_batch_subprocess(
        urls, data_dir, max_videos=18, timeout_sec=160.0, interactive_verify=interactive_verify
    )
    seen: dict[str, dict] = {}
    for u in urls:
        for v in (res_map.get(u) or []):
            vid = str(v.get("id") or "").strip()
            if not vid or vid in seen:
                continue
            title = str(v.get("title") or "").strip()
            if title and not any(k in title for k in ("亚索", "疾风剑豪", "AP索", "ap索", "盾书")):
                continue
            seen[vid] = {
                "video_id": vid,
                "url": str(v.get("url") or f"https://www.douyin.com/video/{vid}"),
                "platform": "抖音",
                "title": title,
                "author": str(v.get("author") or "抖音博主").strip(),
                "views": int(v.get("view_count") or 0),
                "pubdate": 0,
                "pubdate_str": "最新",
                "duration_sec": int(v.get("duration") or 0),
            }
            if len(seen) >= limit:
                break
        if len(seen) >= limit:
            break
    return list(seen.values())[:limit]


def diagnose_original_logic_drop_reason(r: VideoExtractionResult, kept_vids: set[str]) -> str:
    if r.video_id in kept_vids:
        return ""
    if not r.ok:
        return f"提取阶段拦截：{r.error or '无有效出装'}"
    if r.author in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(r.author or ""):
        return f"原逻辑拦截：非专职教学/录像切片账号({r.author})"
    if _MULTI_OVERVIEW_BAN_RE.search(r.title or "") or _PRO_CLIP_TITLE_BAN_RE.search(r.title or ""):
        return "原逻辑拦截：多英雄合集/盘点/一图流/主播切片标题"
    if not r.core_augments:
        return "原逻辑拦截：未提取到明确海克斯符文(core_augments=0)"
    if len(r.core_item_ids) < 2:
        if len(r.core_item_ids) == 1 and r.situational_options:
            return f"原逻辑门槛过严误杀：固定核心装仅1件({r.core_item_names[0]})，另有{len(r.situational_options)}件可选补装，被 core>=2 误丢弃"
        return f"原逻辑拦截：必出核心装不足2件({len(r.core_item_ids)}件)"
    return "原逻辑去重或正文出装语境门槛过滤"


def _merge_save_state(state: dict) -> dict:
    """落盘前先重读磁盘上的最新状态并合并，避免多进程/增量运行互相覆盖。"""
    merged = {"bili_candidates": [], "douyin_candidates": [], "extracted": {}, "original_kept": []}
    if OUT_JSON.exists():
        try:
            disk = json.loads(OUT_JSON.read_text(encoding="utf-8"))
            if isinstance(disk, dict):
                merged.update(disk)
        except Exception:
            pass
    if state.get("bili_candidates"):
        merged["bili_candidates"] = state["bili_candidates"]
    if state.get("douyin_candidates"):
        merged["douyin_candidates"] = state["douyin_candidates"]
    m_ext = merged.setdefault("extracted", {})
    for k, v in (state.get("extracted") or {}).items():
        m_ext[k] = v
    if state.get("original_kept") is not None:
        merged["original_kept"] = state["original_kept"]
    OUT_JSON.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", choices=("bili", "douyin", "both"), default="both")
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--interactive-dy", action="store_true")
    args = ap.parse_args()

    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    ext = DongxiuSkinMayhemVideoExtractor(store, whisper_model_size="small", max_audio_seconds=0)
    llm_cfg = discover_local_gemini_config()
    print(f"Loaded store | Gemini={llm_cfg.get('model') if llm_cfg else None}", flush=True)

    state: dict = {"bili_candidates": [], "douyin_candidates": [], "extracted": {}, "original_kept": []}
    if OUT_JSON.exists():
        try:
            state = json.loads(OUT_JSON.read_text(encoding="utf-8"))
        except Exception:
            pass
    extracted_map: dict[str, dict] = state.setdefault("extracted", {})

    cands: list[dict] = []
    if args.platform in ("bili", "both"):
        bili_c = fetch_latest_bili_yasuo(data_dir, limit=args.limit)
        state["bili_candidates"] = bili_c
        print(f"B站最新亚索候选：{len(bili_c)} 条", flush=True)
        cands.extend(bili_c)
    if args.platform in ("douyin", "both"):
        dy_c = fetch_latest_douyin_yasuo(data_dir, limit=args.limit, interactive_verify=args.interactive_dy)
        state["douyin_candidates"] = dy_c
        print(f"抖音最新亚索候选：{len(dy_c)} 条", flush=True)
        cands.extend(dy_c)

    todo = [c for c in cands if c["video_id"] not in extracted_map]
    print(f"待全片口播提取：{len(todo)} 条（已缓存 {len(cands) - len(todo)} 条）", flush=True)

    def _run_one(c: dict) -> tuple[str, dict]:
        vid = c["video_id"]
        # 放开前置作者/标题拦截，确保先把30条都尽量提取出来供用户全量审核，再与原逻辑对比
        res = ext.extract_from_url(c["url"], champion_id_hint="157", llm_config=llm_cfg)
        res.author = c.get("author") or res.author
        res.platform = c["platform"]
        res.views = res.views or int(c.get("views") or 0)
        res.duration_sec = res.duration_sec or int(c.get("duration_sec") or 0)
        if not res.title:
            res.title = c.get("title") or ""
        if not res.video_id:
            res.video_id = vid
        if not res.champion_id:
            res.champion_id = "157"
            res.champion_name = "亚索"
        d = res.to_cache_dict()
        d["pubdate_str"] = c.get("pubdate_str") or ""
        return vid, d

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(_run_one, c) for c in todo]
        for idx, fut in enumerate(as_completed(futs), 1):
            try:
                vid, d = fut.result()
            except Exception as exc:
                print(f"[{idx}/{len(todo)}] ERR: {exc}", flush=True)
                continue
            extracted_map[vid] = d
            print(
                f"[{idx}/{len(todo)}] [{d.get('platform')}] {vid} ok={d.get('ok')} "
                f"au={d.get('author')} augs={d.get('core_augments')} "
                f"core={d.get('core_item_names')} sit={len(d.get('situational_options') or [])} "
                f"err={d.get('error')!r}",
                flush=True,
            )
            if idx % 5 == 0 or idx == len(todo):
                _merge_save_state(state)

    # 先合并磁盘已有数据，再按原来逻辑跑一次 build_creator_playstyle_entries 得出全量留存方案
    state = _merge_save_state(state)
    extracted_map = state.setdefault("extracted", {})
    all_objs = [VideoExtractionResult.from_dict(d) for d in extracted_map.values()]
    orig_entries = build_creator_playstyle_entries(all_objs)
    kept_vids = set()
    for e in orig_entries:
        u = str(e.get("sourceUrl") or "")
        m_bv = re.search(r"BV[0-9A-Za-z]{10}", u)
        m_dy = re.search(r"/video/(\d+)", u)
        if m_bv:
            kept_vids.add(m_bv.group(0))
        elif m_dy:
            kept_vids.add(m_dy.group(1))

    for vid, d in extracted_map.items():
        r = VideoExtractionResult.from_dict(d)
        d["original_logic_kept"] = vid in kept_vids
        d["original_logic_drop_reason"] = diagnose_original_logic_drop_reason(r, kept_vids)

    state["original_kept"] = orig_entries
    _merge_save_state(state)
    ok_n = sum(1 for d in extracted_map.values() if d.get("ok"))
    print(
        f"=== 汇总完成：总提取 {len(extracted_map)} 条 | 提取出有效方案 {ok_n} 条 | 原逻辑最终留存 {len(orig_entries)} 条 ===",
        flush=True,
    )


if __name__ == "__main__":
    main()
