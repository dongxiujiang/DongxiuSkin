"""全量抖音 10 位垂直头部博主深度滚动 + 多线程 ASR/关键帧 OCR 全英雄提取管线。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.core.fsutil import atomic_write_json
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_douyin_helper import fetch_douyin_creators_batch_subprocess
from dongxiuskin.core.mayhem_video_extractor import DongxiuSkinMayhemVideoExtractor
from scripts.extract_all_173_champions import _flush_library

OVERVIEW_BAN_RE = re.compile(
    r"(一图流|全方位攻略|英雄池|陷阱|盘点|合集|十大|五个|排行|梯度|全英雄|全位置|"
    r"通用出装|公式出装|避坑|蓝本|版本答案|别再出|各个位置|怎么出装|更新公告|大更新|线下解说|决赛)"
)
AUG_HINT_RE = re.compile(
    r"(大法师|居家办公|心之钢|钢门|虚幻武器|牙仙子|珠光|踢踏舞|双刀|回归基本功|死亡之环|炼狱|小蜜蜂|"
    r"冲拳|坦克引擎|蛋白粉|装甲|命运|终极刷新|循环|亮剑|歌利亚|尤里卡|王冠|无限|法爆|AP|穿甲|核爆|核弹|"
    r"电刀|爆音|奶枪|种田|变大|双烧|暴击|叠角龙|雪球|易损|残暴|连拨|魔转物|物转法|红蓝|全能|针插垫|单曲红人|翻倍时间|伤不过三)",
    re.I,
)


def main() -> None:
    cpu_cnt = os.cpu_count() or 8
    default_workers = max(4, min(10, int(cpu_cnt * 0.35)))

    ap = argparse.ArgumentParser()
    ap.add_argument("--per-creator", type=int, default=60)
    ap.add_argument("--max-extract", type=int, default=160)
    ap.add_argument("--workers", type=int, default=default_workers)
    ap.add_argument("--whisper-model", default="base")
    args = ap.parse_args()

    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    store.load_local()
    ext = DongxiuSkinMayhemVideoExtractor(
        store,
        whisper_model_size=args.whisper_model,
        max_audio_seconds=120,
    )

    pool = json.loads((data_dir / "creator_pool.json").read_text(encoding="utf-8"))
    dy_creators = [c for c in pool["creators"] if c.get("enabled") and "douyin.com" in str(c.get("channel_url") or "")]
    allowed_dy = {str(c.get("name") or "") for c in dy_creators}

    t0 = time.time()
    print(f"=== 抖音 10 位垂直头部深度滚动抓取启动 (独立隔离会话 · 每人最多 {args.per_creator} 条) ===", flush=True)
    from dongxiuskin.core.mayhem_douyin_helper import fetch_douyin_user_videos_subprocess

    batch_map: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="DyScan") as scan_ex:
        fut_map = {
            scan_ex.submit(
                fetch_douyin_user_videos_subprocess,
                c["channel_url"],
                data_dir,
                args.per_creator,
                38.0,
            ): c
            for c in dy_creators
        }
        for fut in as_completed(fut_map):
            c = fut_map[fut]
            try:
                batch_map[c["channel_url"]] = fut.result() or []
            except Exception:
                batch_map[c["channel_url"]] = []
    print(f"深度滚动扫描耗时: {time.time() - t0:.1f}s", flush=True)

    all_vids = []
    for c in dy_creators:
        raw = batch_map.get(c["channel_url"], [])
        vids = ext.fetch_creator_channel_videos(c, max_videos=args.per_creator, prefetched_raw_entries=raw)
        print(f"  {c['name']:<16} | 抓到={len(raw):2d} | 识别英雄={len(vids):2d}", flush=True)
        all_vids.extend(vids)

    # 严格预筛：仅保留单英雄 + 符文驱动 + 非一图流/盘点
    filtered = []
    seen_vid = set()
    for v in all_vids:
        vk = v["video_id"] or v["url"]
        if vk in seen_vid:
            continue
        title = str(v.get("title") or "")
        if OVERVIEW_BAN_RE.search(title):
            continue
        if not AUG_HINT_RE.search(title):
            continue
        seen_vid.add(vk)
        filtered.append(v)

    # 优先高赞 + 教学向视频
    teach_re = re.compile(r"(出装|教学|玩法|焚诀|焚决|攻略)")
    filtered.sort(key=lambda v: (-(1 if teach_re.search(v["title"]) else 0), -int(v.get("priority") or 0), -int(v.get("views") or 0)))

    ckpt_path = data_dir / "multi_creator_checkpoint.json"
    ckpt = json.loads(ckpt_path.read_text(encoding="utf-8")) if ckpt_path.exists() else {}
    cached_videos: dict[str, dict] = ckpt.setdefault("videos", {})

    todo = [v for v in filtered if (v["video_id"] or v["url"]) not in cached_videos][: args.max_extract]
    heroes_covered = len({v["champion_id"] for v in filtered})
    print(
        f"\n筛选后符合符文驱动的抖音视频: {len(filtered)} 条（覆盖 {heroes_covered} 位英雄）| 本轮待解析新视频: {len(todo)} 条 | 并发线程: {args.workers}",
        flush=True,
    )

    state_lock = threading.Lock()
    done = 0
    ok_builds = 0

    def _run_one(v: dict) -> tuple[dict, bool, int]:
        vk = v["video_id"] or v["url"]
        res = ext.extract_from_url(v["url"], champion_id_hint=v["champion_id"])
        item_cnt = len(res.core_item_ids) if res.ok else 0
        with state_lock:
            if res.ok:
                cached_videos[vk] = {
                    "ok": True,
                    "source_url": res.source_url,
                    "platform": "抖音",
                    "video_id": res.video_id,
                    "title": res.title,
                    "author": v["creator_name"] or res.author,
                    "creator_fans": 0,
                    "views": res.views or v["views"],
                    "duration_sec": res.duration_sec or v["duration_sec"],
                    "transcript_source": res.transcript_source,
                    "transcript_text": res.transcript_text[:2000],
                    "champion_id": res.champion_id or v["champion_id"],
                    "champion_name": res.champion_name or v["champion_name"],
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
            else:
                cached_videos[vk] = {
                    "ok": False,
                    "source_url": v["url"],
                    "platform": "抖音",
                    "video_id": v["video_id"],
                    "champion_id": v["champion_id"],
                    "author": v["creator_name"],
                    "error": res.error,
                }
        return v, bool(res.ok and res.core_augments and (item_cnt >= 2 or res.skill_order)), item_cnt

    with ThreadPoolExecutor(max_workers=args.workers, thread_name_prefix="DouyinAll") as ex:
        futs = [ex.submit(_run_one, v) for v in todo]
        for fut in as_completed(futs):
            v, is_strong, ic = fut.result()
            done += 1
            if is_strong:
                ok_builds += 1
            if done % 10 == 0 or done == len(todo) or is_strong:
                print(
                    f"  [{done:3d}/{len(todo)} | {time.time() - t0:5.1f}s] {v['champion_name']:<6} | {v['creator_name']:<12} | 装备={ic} | {'✅入库' if is_strong else '跳过'}",
                    flush=True,
                )
            if done % 15 == 0 or done == len(todo):
                with state_lock:
                    ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
                    atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                    h_cnt, b_cnt, plats = _flush_library(store, ext, cached_videos, 30000, allowed_dy)
                print(f"   >>> [双平台合库进度] {h_cnt}/173 位英雄 | 共 {b_cnt} 套 | {plats}", flush=True)

    with state_lock:
        h_cnt, b_cnt, plats = _flush_library(store, ext, cached_videos, 30000, allowed_dy)
    print(f"\n=== 抖音全英雄深度提取完成 ({time.time() - t0:.1f}s) ===\n已覆盖英雄: {h_cnt}/173 | 总实证方案: {b_cnt} | {plats}", flush=True)


if __name__ == "__main__":
    main()
