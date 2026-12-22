"""抖音专职出装博主专项补抓脚本（单会话批量扫主页 + 话题剥离防误判 + 16 帧图标/OCR 补全）。

用法: python -u scripts/backfill_douyin_library.py [--per-creator 40] [--workers 2]
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.fsutil import atomic_write_json  # noqa: E402
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore  # noqa: E402
from dongxiuskin.core.mayhem_douyin_helper import fetch_douyin_creators_batch_subprocess  # noqa: E402
from dongxiuskin.core.mayhem_video_extractor import (  # noqa: E402
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    build_creator_playstyle_entries,
)

LOCK = threading.Lock()


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-creator", type=int, default=40)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--apply-to-live", action="store_true", help="显式确认写入主库 trending_playstyles.json（默认仅写候选文件，写主库前自动备份）")
    args = ap.parse_args()

    from dongxiuskin.core.mayhem_video_extractor import resolve_playstyle_output_path

    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    ext = DongxiuSkinMayhemVideoExtractor(store, whisper_model_size="base", max_audio_seconds=180)
    tp_path = resolve_playstyle_output_path(data_dir, "backfill_douyin_library", apply_to_live=args.apply_to_live)
    ckpt_path = data_dir / "dedicated_checkpoint.json"

    ckpt = json.loads(ckpt_path.read_text(encoding="utf-8")) if ckpt_path.exists() else {}
    cache: dict[str, dict] = ckpt.setdefault("videos", {})
    bad: dict[str, str] = ckpt.setdefault("rejected", {})

    pool = json.loads((data_dir / "creator_pool.json").read_text(encoding="utf-8"))
    dy_cs = [c for c in pool["creators"] if c.get("enabled") and c.get("platform") == "抖音" and c.get("channel_url")]
    url_to_creator = {str(c["channel_url"]).strip(): c for c in dy_cs}
    log(f"独立子进程并行扫描 {len(dy_cs)} 位抖音专职出装博主主页（防单号风控串联，每号最多 {args.per_creator} 条）...")

    cand: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=2) as scan_ex:
        fut_map = {
            scan_ex.submit(ext.fetch_creator_channel_videos, c, args.per_creator): c
            for c in dy_cs
        }
        for fut in as_completed(fut_map):
            creator = fut_map[fut]
            try:
                vids = fut.result()
            except Exception as exc:  # noqa: BLE001
                log(f"抖音 {creator['name']} 扫描异常: {exc}")
                continue
            log(f"抖音 {creator['name']}: 合格候选 {len(vids)} 条")
            for v in vids:
                cand.setdefault(v["video_id"] or v["url"], v)

    # 只提取尚未成功拿到 >=1 海克斯 + >=2 装备的视频
    def _is_done(vid_key: str) -> bool:
        row = cache.get(vid_key)
        if not row or not row.get("ok"):
            return False
        return bool(row.get("core_augments")) and len(row.get("core_item_ids") or []) >= 2

    todo = [(k, v) for k, v in cand.items() if not _is_done(k)]
    log(f"抖音候选共 {len(cand)} 条，待提取/补全 {len(todo)} 条（并发 {args.workers}）")

    def flush_trending(tag: str) -> None:
        by_hero: dict[str, list[VideoExtractionResult]] = defaultdict(list)
        for row in list(cache.values()):
            r = VideoExtractionResult.from_dict(row)
            if not r.ok:
                continue
            raw_title = str(r.title or "")
            has_hashtag = "#" in raw_title
            redetected = ext._detect_champion(raw_title, "")
            if len(ext._count_distinct_champions_in_title(raw_title)) >= 2:
                continue
            if has_hashtag:
                if redetected:
                    r.champion_id = redetected
                    r.champion_name = str((store.champions.get(redetected) or {}).get("name") or redetected)
                elif r.champion_id == "89" and "曙光" in raw_title and "蕾欧娜" not in raw_title and "日女" not in raw_title:
                    continue
            elif redetected and redetected != r.champion_id:
                r.champion_id = redetected
                r.champion_name = str((store.champions.get(redetected) or {}).get("name") or redetected)
            if r.champion_id:
                re_res = ext.analyze_text(
                    title=r.title,
                    transcript=r.transcript_text,
                    champion_id_hint=r.champion_id,
                    source_url=r.source_url,
                    platform=r.platform,
                    video_id=r.video_id,
                    author=r.author,
                    creator_fans=r.creator_fans,
                    views=r.views,
                    duration_sec=r.duration_sec,
                    transcript_source=r.transcript_source,
                    visual_item_ids=r.core_item_ids if "icon" in (r.transcript_source or "") else None,
                )
                by_hero[re_res.champion_id].append(re_res)
        tp: dict[str, list[dict]] = {}
        plats: Counter = Counter()
        for cid, rs in by_hero.items():
            es = build_creator_playstyle_entries(rs)
            if es:
                tp[cid] = es
                for e in es:
                    plats[e["platform"]] += 1
        atomic_write_json(tp_path, tp, ensure_ascii=False, indent=2)
        log(f"[{tag}] 已落盘：{len(tp)}/{len(store.champions)} 英雄，{sum(len(v) for v in tp.values())} 套方案，{dict(plats)}")

    def work(item: tuple[str, dict]) -> tuple[str, VideoExtractionResult | None, str]:
        k, v = item
        try:
            res = ext.extract_from_url(v["url"], champion_id_hint=v["champion_id"])
        except Exception as exc:  # noqa: BLE001
            return k, None, str(exc)
        if not res.ok:
            return k, None, res.error
        res.author = v.get("creator_name") or res.author
        res.platform = "抖音"
        res.creator_fans = int(v.get("creator_fans") or 0)
        res.views = res.views or int(v.get("views") or 0)
        res.champion_id = v["champion_id"]
        res.champion_name = v["champion_name"]
        return k, res, ""

    done = 0
    if todo:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for fut in as_completed([ex.submit(work, it) for it in todo]):
                k, res, err = fut.result()
                with LOCK:
                    done += 1
                    if res is None:
                        bad[k] = err[:120]
                    else:
                        cache[k] = res.to_cache_dict()
                    if done % 10 == 0:
                        atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                        flush_trending(f"抖音补抓 {done}/{len(todo)}")
    atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
    flush_trending("抖音补抓完成")


if __name__ == "__main__":
    main()
