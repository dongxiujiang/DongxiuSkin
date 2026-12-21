"""重建专职出装博主实证方案库（B站 + 抖音，全 173 英雄，多线程并保持 >=20% CPU 空余）。

用法: python scripts/rebuild_dedicated_library.py [--wipe] [--per-creator 60] [--per-hero 5] [--bili-workers 10] [--dy-workers 3]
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.fsutil import atomic_write_json  # noqa: E402
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore  # noqa: E402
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
    ap.add_argument("--wipe", action="store_true")
    ap.add_argument("--per-creator", type=int, default=180)
    ap.add_argument("--per-hero", type=int, default=12)
    ap.add_argument("--bili-workers", type=int, default=10)
    ap.add_argument("--dy-workers", type=int, default=4)
    ap.add_argument("--skip-search", action="store_true")
    ap.add_argument("--refresh-candidates", action="store_true")
    ap.add_argument("--reverify-order", action="store_true")
    ap.add_argument("--interactive-dy-verify", action="store_true")
    ap.add_argument("--local-only", action="store_true")
    ap.add_argument("--batch-llm-verify", action="store_true")
    ap.add_argument("--batch-size", type=int, default=8)
    args = ap.parse_args()

    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    ext = DongxiuSkinMayhemVideoExtractor(store, whisper_model_size="base", max_audio_seconds=150)
    tp_path = data_dir / "trending_playstyles.json"
    ckpt_path = data_dir / "dedicated_checkpoint.json"
    if args.wipe:
        atomic_write_json(tp_path, {}, ensure_ascii=False, indent=2)
        if ckpt_path.exists():
            ckpt_path.unlink()
        log("已清空旧实证方案库与旧缓存")
    ckpt = json.loads(ckpt_path.read_text(encoding="utf-8")) if ckpt_path.exists() else {}
    cache: dict[str, dict] = ckpt.setdefault("videos", {})
    bad: dict[str, str] = ckpt.setdefault("rejected", {})
    saved_cand: dict[str, dict] = ckpt.setdefault("candidates", {})

    def flush_trending(tag: str = "") -> tuple[int, int, dict[str, int]]:
        by_hero: dict[str, list[VideoExtractionResult]] = defaultdict(list)
        for row in list(cache.values()):
            r = VideoExtractionResult.from_dict(row)
            if not r.ok:
                continue
            # 复核剥离 #话题 后的真实英雄归属，彻底杜绝 #英雄联盟曙光预约 误归蕾欧娜(89) 等历史脏缓存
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
                # 已经过本机 Gemini 闭集语义核验的结果原样保留（仅过滤掉非法斗魂装），避免被离线正则回退覆盖！
                if "llm" in (r.transcript_source or ""):
                    valid_iids = [
                        iid for iid in (r.core_item_ids or [])
                        if iid in store.items
                        and str(store.items[iid].get("name") or "") not in ext._ARENA_ONLY_ITEM_NAMES
                    ]
                    r.core_item_ids = valid_iids[:6]
                    r.core_item_names = [str(store.items[i].get("name") or i) for i in r.core_item_ids]
                    by_hero[r.champion_id].append(r)
                else:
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
        total_entries = sum(len(v) for v in tp.values())
        if tag:
            log(f"[{tag}] 已落盘：{len(tp)}/{len(store.champions)} 英雄，{total_entries} 套方案，{dict(plats)}")
        return len(tp), total_entries, dict(plats)

    if cache and args.reverify_order:
        from dongxiuskin.core.mayhem_video_extractor import discover_local_gemini_config

        llm_cfg = discover_local_gemini_config()
        if llm_cfg:
            re_targets = [
                (k, row) for k, row in list(cache.items())
                if row.get("ok") and not row.get("order_v2_verified")
            ]
            log(f"使用本机 Gemini({llm_cfg.get('model')}) 重校存量 {len(re_targets)} 条方案的出装先后顺序...")

            def _reverify_one(pair):
                k_one, row_one = pair
                r_old = VideoExtractionResult.from_dict(row_one)
                # 将原有已核验的装备作为参考提示，交由 Neon(gemini-3.8-flash) 严格按第1件→第6件合成先后顺序重排
                prev_items_names = [
                    str((store.items.get(str(i)) or {}).get("name") or "")
                    for i in (r_old.core_item_ids or [])
                    if str(i) in store.items
                ]
                refined = ext._refine_with_optional_llm(
                    llm_cfg,
                    cname=r_old.champion_name,
                    title=r_old.title,
                    transcript=(r_old.transcript_text or "")[:3600],
                    burned_in_ocr="",
                    pasted_items=prev_items_names,
                    hud_items=[],
                )
                return k_one, r_old, refined

            re_done = 0
            with ThreadPoolExecutor(max_workers=6) as ex:
                for fut in as_completed([ex.submit(_reverify_one, it) for it in re_targets]):
                    try:
                        k_one, r_old, refined = fut.result()
                    except Exception:
                        continue
                    with LOCK:
                        re_done += 1
                        if refined and refined.get("core_item_ids"):
                            valid_iids = [
                                str(i) for i in refined["core_item_ids"]
                                if str(i) in store.items
                                and str(store.items[str(i)].get("name") or "") not in ext._ARENA_ONLY_ITEM_NAMES
                            ][:6]
                            if len(valid_iids) >= 2:
                                r_old.core_item_ids = valid_iids
                                r_old.core_item_names = [str(store.items[i].get("name") or i) for i in valid_iids]
                        row_new = r_old.to_cache_dict()
                        row_new["order_v2_verified"] = True
                        cache[k_one] = row_new
                        if re_done % 40 == 0:
                            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                            log(f"存量出装顺序重校进度 {re_done}/{len(re_targets)}")
            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            flush_trending("存量出装顺序重校完成")

    if cache:
        flush_trending("断点预写")

    pool = json.loads((data_dir / "creator_pool.json").read_text(encoding="utf-8"))
    creators = [c for c in pool["creators"] if c.get("enabled")]
    cand: dict[str, dict] = {}

    if saved_cand and not args.refresh_candidates:
        cand = dict(saved_cand)
        log(f"复用已缓存候选列表 {len(cand)} 条（跳过重复扫主页）")
    else:
        # 1) 博主主页
        def scan_bili(c):
            return c, ext.fetch_creator_channel_videos(c, max_videos=args.per_creator)

        bili_cs = [c for c in creators if c["platform"] == "B站"]
        dy_cs = [c for c in creators if c["platform"] == "抖音"]
        with ThreadPoolExecutor(max_workers=3) as ex:
            for fut in as_completed([ex.submit(scan_bili, c) for c in bili_cs]):
                try:
                    c, vids = fut.result()
                except Exception as e:  # noqa: BLE001
                    log(f"B站主页扫描失败 {e}")
                    continue
                log(f"B站 {c['name']}: {len(vids)} 条候选")
                for v in vids:
                    v["fans"] = int(c.get("fans") or 0)
                    cand.setdefault(v["video_id"] or v["url"], v)

        from dongxiuskin.core.mayhem_douyin_helper import fetch_douyin_creators_batch_subprocess

        dy_batch = fetch_douyin_creators_batch_subprocess(
            [str(c.get("channel_url") or "") for c in dy_cs],
            data_dir,
            max_videos=args.per_creator,
            interactive_verify=args.interactive_dy_verify,
        )
        for c in dy_cs:
            raw_list = dy_batch.get(str(c.get("channel_url") or ""), [])
            vids = ext.fetch_creator_channel_videos(c, max_videos=args.per_creator, prefetched_raw_entries=raw_list)
            log(f"抖音 {c['name']}: {len(vids)} 条候选")
            for v in vids:
                v["fans"] = int(c.get("fans") or 0)
                cand.setdefault(v["video_id"] or v["url"], v)

        # 2) 逐英雄 B站 定向搜索（含同符文多博主不同理解与冷门英雄阶梯补量）
        if not args.skip_search:
            def search(cid):
                return cid, ext.search_hero_teaching_videos(cid, limit=args.per_hero, relaxed_for_niche=True)

            with ThreadPoolExecutor(max_workers=3) as ex:
                futs = [ex.submit(search, cid) for cid in store.champions]
                for n, fut in enumerate(as_completed(futs), 1):
                    try:
                        cid, res = fut.result()
                    except Exception:  # noqa: BLE001
                        continue
                    for r in res:
                        cand.setdefault(r["bvid"], {
                            "creator_name": r["author"], "creator_fans": r["fans"], "platform": "B站",
                            "video_id": r["bvid"], "url": r["url"], "title": r["title"], "views": r["play"],
                            "duration_sec": r["duration_sec"], "champion_id": cid,
                            "champion_name": store.champions[cid].get("name", cid), "fans": r["fans"],
                        })
                    if n % 30 == 0:
                        log(f"英雄搜索 {n}/{len(store.champions)}，候选累计 {len(cand)}")
        ckpt["candidates"] = cand
        atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
        log(f"已缓存候选视频共 {len(cand)} 条（已提取 {len(cache)}）")

    # 3) 提取
    todo = [(k, v) for k, v in cand.items() if k not in cache and k not in bad]
    done = [0]

    def work(item):
        k, v = item
        try:
            res = ext.extract_from_url(
                v["url"],
                champion_id_hint=v["champion_id"],
                use_local_llm=(not args.local_only),
            )
        except Exception as e:  # noqa: BLE001
            return k, None, str(e)
        if not res.ok:
            return k, None, res.error
        res.author = v.get("creator_name") or res.author
        res.platform = v["platform"]
        res.creator_fans = int(v.get("creator_fans") or v.get("fans") or 0)
        res.views = res.views or int(v.get("views") or 0)
        # 尊重视频真实主角英雄，绝不把别的英雄视频强行覆写到搜索提示英雄上
        if not res.champion_id or res.champion_id not in store.champions:
            res.champion_id = v["champion_id"]
        res.champion_name = str((store.champions.get(res.champion_id) or {}).get("name") or v["champion_name"])
        return k, res, ""

    bili_todo = [t for t in todo if t[1]["platform"] != "抖音"]
    dy_todo = [t for t in todo if t[1]["platform"] == "抖音"]
    log(f"待提取 B站 {len(bili_todo)} / 抖音 {len(dy_todo)}")

    def run(items, workers, label):
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for fut in as_completed([ex.submit(work, it) for it in items]):
                k, res, err = fut.result()
                with LOCK:
                    done[0] += 1
                    if res is None:
                        bad[k] = err[:120]
                    else:
                        cache[k] = res.to_cache_dict()
                    if done[0] % 15 == 0:
                        atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                        log(f"进度 {done[0]}/{len(todo)}")
                    if done[0] % 30 == 0:
                        flush_trending(f"增量 {done[0]}/{len(todo)}")
        with LOCK:
            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            flush_trending(f"{label}完成")

    t1 = threading.Thread(target=run, args=(bili_todo, args.bili_workers, "B站"))
    t2 = threading.Thread(target=run, args=(dy_todo, args.dy_workers, "抖音"))
    t1.start(); t2.start(); t1.join(); t2.join()
    atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)

    # 3.5) 批量 Neon 语义核验（8条合1请求，把 450 次请求压成 ~55 次，避免上游 503 限流）
    if args.batch_llm_verify:
        import re as _re
        from dongxiuskin.core.mayhem_video_extractor import AUGMENT_SLANG_TO_NAME, discover_local_gemini_config

        llm_cfg = discover_local_gemini_config()
        if llm_cfg:
            pending_keys = [
                k for k, row in list(cache.items())
                if row.get("ok") and ("llm" not in str(row.get("transcript_source") or ""))
            ]
            bsz = max(2, min(12, int(args.batch_size or 8)))
            log(f"开始批量 Neon({llm_cfg.get('model')}) 语义核验：共 {len(pending_keys)} 条，每批 {bsz} 条（共 {(len(pending_keys)+bsz-1)//bsz} 次请求）...")
            done_b = 0
            for start_i in range(0, len(pending_keys), bsz):
                chunk_keys = pending_keys[start_i : start_i + bsz]
                batch_rows = []
                for k_one in chunk_keys:
                    rw = cache[k_one]
                    batch_rows.append({
                        "key": k_one,
                        "champion_name": rw.get("champion_name") or "",
                        "title": rw.get("title") or "",
                        "burned_in_ocr": rw.get("burned_in_ocr") or "",
                        "transcript_text": rw.get("transcript_text") or "",
                        "pasted_item_names": rw.get("pasted_item_names") or rw.get("core_item_names") or [],
                        "hud_item_names": rw.get("hud_item_names") or [],
                    })
                res_map = ext.refine_batch_with_gemini(llm_cfg, batch_rows)
                for k_one in chunk_keys:
                    done_b += 1
                    obj = res_map.get(k_one)
                    if not obj:
                        continue
                    r_old = VideoExtractionResult.from_dict(cache[k_one])
                    if obj.get("is_valid_single_hero_build") is False:
                        bad[k_one] = f"已过滤非单英雄出装视频：{str(obj.get('reject_reason') or '')[:80]}"
                        cache.pop(k_one, None)
                        continue
                    llm_c = str(obj.get("champion_name") or "").strip()
                    if llm_c:
                        rcid = ext._detect_champion(llm_c, "")
                        if rcid and rcid in store.champions:
                            r_old.champion_id = rcid
                            r_old.champion_name = str(store.champions[rcid].get("name") or rcid)
                    if obj.get("core_augments"):
                        c_augs = []
                        for a in obj["core_augments"]:
                            a_s = AUGMENT_SLANG_TO_NAME.get(str(a).strip(), str(a).strip())
                            if a_s in ext._valid_aug_names and a_s not in ext._RANDOMIZER_AUGS and a_s not in c_augs:
                                c_augs.append(a_s)
                        if c_augs:
                            r_old.core_augments = c_augs[:4]
                    if obj.get("core_item_ids"):
                        v_iids = [
                            str(i) for i in obj["core_item_ids"]
                            if str(i) in store.items
                            and str(store.items[str(i)].get("name") or "") not in ext._ARENA_ONLY_ITEM_NAMES
                        ][:6]
                        if v_iids:
                            r_old.core_item_ids = v_iids
                            r_old.core_item_names = [str(store.items[i].get("name") or i) for i in v_iids]
                    sk = str(obj.get("skill_order") or "").strip()
                    if sk and _re.search(r"(?:一级|1级|主\s*[QWEqwe]|副\s*[QWEqwe]|不学|不点|点满|满级\s*[QWEqwe]|加点)", f"{r_old.title}。{r_old.transcript_text}"):
                        r_old.skill_order = sk
                    if obj.get("skill_tip"):
                        r_old.skill_tip = str(obj["skill_tip"]).strip()
                    if obj.get("style_title") and (len(r_old.style_name) < 4 or len(r_old.style_name) > 22):
                        r_old.style_name = str(obj["style_title"]).strip()
                    if "llm" not in (r_old.transcript_source or ""):
                        r_old.transcript_source = f"{r_old.transcript_source}+llm" if r_old.transcript_source else "llm"
                    row_n = r_old.to_cache_dict()
                    row_n["order_v2_verified"] = True
                    cache[k_one] = row_n
                atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                log(f"批量 Neon 核验进度 {done_b}/{len(pending_keys)}（本批命中 {len(res_map)}/{len(chunk_keys)}）")
                if done_b % 32 == 0:
                    flush_trending(f"批量核验 {done_b}/{len(pending_keys)}")
                time.sleep(1.5)

    # 4) 最终入库
    flush_trending("全部完成")


if __name__ == "__main__":
    main()
