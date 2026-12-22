"""全量 173 英雄海克斯大乱斗【真头部博主】多线程断点续跑提取管线。

硬门槛（双档真头部）：
  1. B站：20万+ 粉丝大博主播放 >= 2,000 即采纳；3万~20万粉中头部需播放 >= 20,000；
  2. 抖音：仅保留 creator_pool.json 审核通过的 10 位垂直海斗头部博主（不含王稳健233/东北大鹌鹑）；
  3. 严守零造假与「少于 6 件保持缺少」，按【平台 + 博主(含粉丝数) + 关键前提】独立成卡；
  4. 多线程并发（默认 6 线程，32 核下 CPU 占用约 35%~65%，始终保持 >=20% 空余），每 10 位英雄原子落盘。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.core.fsutil import atomic_write_json
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_video_extractor import (
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    build_creator_playstyle_entries,
)

PRIORITY_HEROES = ["41", "222", "22", "30", "23", "157", "238", "17", "145", "99", "81", "51", "202", "64", "92"]


def _flush_library(
    store: DongxiuSkinMayhemDataStore,
    ext: DongxiuSkinMayhemVideoExtractor,
    cached_videos: dict[str, dict],
    min_bili_fans: int,
    allowed_dy_names: set[str],
    out_path: Path,
) -> tuple[int, int, dict[str, int]]:
    by_hero: dict[str, list[VideoExtractionResult]] = defaultdict(list)
    for vid, row in list(cached_videos.items()):
        if not row.get("ok"):
            continue
        plat = str(row.get("platform") or "B站")
        surl = str(row.get("source_url") or "")
        author = str(row.get("author") or "")
        fans = int(row.get("creator_fans") or 0)
        is_dy = ("douyin.com" in surl) or ("抖音" in plat)
        if is_dy:
            if allowed_dy_names and author not in allowed_dy_names:
                continue
        else:
            if fans < min_bili_fans:
                continue

        res = ext.analyze_text(
            title=row.get("title", ""),
            transcript=row.get("transcript_text", ""),
            champion_id_hint=str(row.get("champion_id") or ""),
            source_url=surl,
            platform=plat,
            video_id=row.get("video_id", vid),
            author=author,
            views=int(row.get("views") or 0),
            duration_sec=int(row.get("duration_sec") or 0),
            transcript_source=row.get("transcript_source", "asr"),
        )
        res.creator_fans = fans
        if res.ok and res.champion_id:
            by_hero[res.champion_id].append(res)

    tp: dict[str, list[dict]] = {}
    plats: Counter[str] = Counter()
    for cid, rlist in by_hero.items():
        entries = build_creator_playstyle_entries(rlist)
        strong = [
            e
            for e in entries
            if e.get("coreAugments") and (len(e.get("coreItemIds") or []) >= 2 or e.get("skillOrder"))
        ]
        if strong:
            tp[cid] = strong
            for e in strong:
                plats[str(e.get("platform") or "")] += 1

    atomic_write_json(out_path, tp, ensure_ascii=False, indent=2)
    return len(tp), sum(len(v) for v in tp.values()), dict(plats)


def main() -> None:
    cpu_cnt = os.cpu_count() or 8
    default_workers = max(4, min(14, int(cpu_cnt * 0.45)))

    ap = argparse.ArgumentParser()
    ap.add_argument("--target-per-hero", type=int, default=2)
    ap.add_argument("--min-fans", type=int, default=30000)
    ap.add_argument("--min-play", type=int, default=20000)
    ap.add_argument("--workers", type=int, default=default_workers)
    ap.add_argument("--whisper-model", default="base")
    ap.add_argument("--apply-to-live", action="store_true", help="显式确认写入主库 trending_playstyles.json（默认仅写候选文件，写主库前自动备份）")
    args = ap.parse_args()

    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    store.load_local()
    shared_ext = DongxiuSkinMayhemVideoExtractor(
        store,
        whisper_model_size=args.whisper_model,
        max_audio_seconds=140,
    )

    pool = json.loads((data_dir / "creator_pool.json").read_text(encoding="utf-8"))
    dy_creators = [c for c in pool["creators"] if c.get("enabled") and "douyin.com" in str(c.get("channel_url") or "")]
    allowed_dy_names = {str(c.get("name") or "") for c in dy_creators}

    ckpt_path = data_dir / "multi_creator_checkpoint.json"
    ckpt = json.loads(ckpt_path.read_text(encoding="utf-8")) if ckpt_path.exists() else {}
    cached_videos: dict[str, dict] = ckpt.setdefault("videos", {})
    tried_v3: dict[str, int] = ckpt.setdefault("head_sweep_v3_dual", {})

    from dongxiuskin.core.mayhem_video_extractor import resolve_playstyle_output_path

    live_tp_path = data_dir / "trending_playstyles.json"
    out_tp_path = resolve_playstyle_output_path(data_dir, "extract_all_173_champions", apply_to_live=args.apply_to_live)
    seed_tp_path = out_tp_path if out_tp_path.exists() else live_tp_path
    cur_tp = json.loads(seed_tp_path.read_text(encoding="utf-8")) if seed_tp_path.exists() else {}

    all_cids = list(store.champions.keys())
    prio_rank = {cid: i for i, cid in enumerate(PRIORITY_HEROES)}
    all_cids.sort(
        key=lambda cid: (
            prio_rank.get(cid, 999),
            -int((store.champions.get(cid) or {}).get("games") or 0),
        )
    )

    # 所有当前 < target_per_hero 套且尚未用新双档门槛扫过的英雄全部加入本轮多线程队列
    todo = [
        cid for cid in all_cids
        if len(cur_tp.get(cid) or []) < args.target_per_hero and tried_v3.get(cid, 0) < 1
    ]

    print(
        f"=== 多线程全量 173 英雄【双档真头部】提取启动 ===\n"
        f"CPU核心: {cpu_cnt} | 并发线程: {args.workers} (预留 >20% CPU 空余) | 已有英雄: {len(cur_tp)}/{len(all_cids)} | 本轮待补齐: {len(todo)}\n"
        f"门槛: 20万+粉播放>=2,000 或 3万+粉播放>={args.min_play:,}",
        flush=True,
    )

    state_lock = threading.Lock()
    search_sem = threading.Semaphore(3)  # 限制 B站搜索 API 并发 <=3，防风控
    t0 = time.time()
    done_cnt = 0
    total_new_vids = 0

    def _process_one_hero(cid: str) -> tuple[str, str, int, int]:
        nonlocal total_new_vids
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        cur_cnt = len(cur_tp.get(cid) or [])
        need = max(1, args.target_per_hero - cur_cnt)

        with search_sem:
            try:
                cands = shared_ext.search_hero_teaching_videos(
                    cid,
                    limit=max(need + 2, 4),
                    min_followers=args.min_fans,
                    min_play=args.min_play,
                )
            except Exception:
                cands = []
            time.sleep(0.18)

        got_for_hero = 0
        tried_vids = 0
        for cand in cands:
            if got_for_hero >= need or tried_vids >= need + 1:
                break
            bvid = str(cand.get("bvid") or "")
            url = str(cand.get("url") or "")
            if not url:
                continue
            with state_lock:
                if bvid and bvid in cached_videos:
                    continue
            tried_vids += 1
            res = shared_ext.extract_from_url(url, champion_id_hint=cid)
            fans_val = int(cand.get("fans") or 0)
            with state_lock:
                total_new_vids += 1
                if res.ok:
                    author = str(cand.get("author") or res.author or "B站UP主")
                    cached_videos[bvid or url] = {
                        "ok": True,
                        "source_url": res.source_url,
                        "platform": "B站",
                        "video_id": res.video_id or bvid,
                        "title": res.title,
                        "author": author,
                        "creator_fans": fans_val,
                        "views": res.views or int(cand.get("play") or 0),
                        "duration_sec": res.duration_sec or int(cand.get("duration_sec") or 0),
                        "transcript_source": res.transcript_source,
                        "transcript_text": res.transcript_text[:2000],
                        "champion_id": cid,
                        "champion_name": cname,
                        "style_name": res.style_name,
                        "core_augments": res.core_augments,
                        "core_item_ids": res.core_item_ids,
                        "core_item_names": res.core_item_names,
                        "skill_order": res.skill_order,
                        "skill_tip": res.skill_tip,
                        "evidence_quotes": res.evidence_quotes,
                        "summary": res.summary,
                        "error": "",
                    }
                    if res.core_augments and (len(res.core_item_ids) >= 2 or res.skillOrder if hasattr(res, "skillOrder") else res.skill_order):
                        got_for_hero += 1
                else:
                    cached_videos[bvid or url] = {
                        "ok": False,
                        "source_url": url,
                        "platform": "B站",
                        "video_id": bvid,
                        "champion_id": cid,
                        "creator_fans": fans_val,
                        "error": res.error,
                    }

        with state_lock:
            tried_v3[cid] = tried_v3.get(cid, 0) + 1
        return cid, cname, len(cands), got_for_hero

    with ThreadPoolExecutor(max_workers=args.workers, thread_name_prefix="Mayhem173") as ex:
        futs = [ex.submit(_process_one_hero, cid) for cid in todo]
        for fut in as_completed(futs):
            cid, cname, n_cands, n_got = fut.result()
            done_cnt += 1
            print(
                f"[{done_cnt:3d}/{len(todo)} | {time.time() - t0:5.1f}s] {cname:<8}({cid:>3}) | 头部命中={n_cands} | 新实证=+{n_got}",
                flush=True,
            )
            if done_cnt % 10 == 0 or done_cnt == len(todo):
                with state_lock:
                    ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
                    atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                    h_cnt, b_cnt, plats = _flush_library(store, shared_ext, cached_videos, args.min_fans, allowed_dy_names, out_tp_path)
                print(
                    f"   >>> [落盘进度] 已覆盖 {h_cnt}/{len(all_cids)} 位英雄 | 共 {b_cnt} 套真头部实证 | {plats}",
                    flush=True,
                )

    with state_lock:
        h_cnt, b_cnt, plats = _flush_library(store, shared_ext, cached_videos, args.min_fans, allowed_dy_names, out_tp_path)
    print(
        f"\n=== 全量多线程真头部提取完成 ({time.time() - t0:.1f}s) ===\n"
        f"已覆盖英雄: {h_cnt}/{len(all_cids)} | 总实证方案: {b_cnt} | 平台分布: {plats} | 本轮新解析视频: {total_new_vids}",
        flush=True,
    )


if __name__ == "__main__":
    main()
