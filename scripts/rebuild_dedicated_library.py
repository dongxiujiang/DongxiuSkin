"""重建专职出装博主实证方案库 V2.1（0:00~片尾全片口播 + 简介/置顶 + 高清RapidOCR + 四源二分必出vs可选 + 游戏护航双缓冲）。

用法:
  python scripts/rebuild_dedicated_library.py --v2-full-spoken --gaming-safe --staging [--seed-file <json>] [--limit 0]
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re as _re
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
    AUGMENT_SLANG_TO_NAME,
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    _STARTER_GUARDIAN_ITEMS,
    build_creator_playstyle_entries,
    discover_local_gemini_config,
    is_lol_game_active,
)

LOCK = threading.Lock()


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _enable_low_priority_process() -> None:
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
        except Exception:
            pass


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
    ap.add_argument("--batch-size", type=int, default=2)
    ap.add_argument("--v2-full-spoken", action="store_true", help="启用0:00~片尾全片语音(whisper-small)+简介置顶+高清RapidOCR+必出/可选二分")
    ap.add_argument("--gaming-safe", action="store_true", help="游戏护航静默模式：零弹窗、零GPU争抢、低优先级、限速600KB/s、<=3并发")
    ap.add_argument("--staging", action="store_true", help="（兼容旧参数）写入候选目录，不影响主库")
    ap.add_argument("--apply-to-live", action="store_true", help="显式确认写入主库 trending_playstyles.json（默认仅写候选文件，写主库前自动备份）")
    ap.add_argument("--seed-file", type=str, default="", help="预导入已完成的 V2.1 黄金基准提取结果 JSON，免重复下载")
    ap.add_argument("--upgrade-v1", action="store_true", help="将存量 videos 升级补齐 0:00~片尾全片口播+简介置顶+四源必出/可选二分")
    ap.add_argument("--limit", type=int, default=0, help="限制本轮最多提取条数（0为全量）")
    args = ap.parse_args()

    gaming_mode = bool(args.gaming_safe or os.environ.get("DXSKIN_GAMING_SAFE") == "1" or is_lol_game_active())
    if gaming_mode:
        os.environ["DXSKIN_GAMING_SAFE"] = "1"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        _enable_low_priority_process()
        args.bili_workers = min(args.bili_workers, 3)
        args.dy_workers = min(args.dy_workers, 2)
        args.interactive_dy_verify = False
        log(f"🛡️ 游戏护航静默模式已开启（BELOW_NORMAL 优先级 | 0% GPU 争抢 | 并发 B站={args.bili_workers}/抖音={args.dy_workers} | 零弹窗）")

    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    whisper_sz = "small" if args.v2_full_spoken else "base"
    max_aud_sec = 0 if args.v2_full_spoken else 150
    ext = DongxiuSkinMayhemVideoExtractor(store, whisper_model_size=whisper_sz, max_audio_seconds=max_aud_sec)

    from dongxiuskin.core.mayhem_video_extractor import resolve_playstyle_output_path

    cand_name = "trending_playstyles.v2_staging.json" if args.staging else "rebuild_dedicated_library_candidate.json"
    tp_path = resolve_playstyle_output_path(
        data_dir,
        "rebuild_dedicated_library",
        apply_to_live=bool(args.apply_to_live and not args.staging),
        candidate_filename=cand_name,
    )
    ckpt_path = data_dir / "dedicated_checkpoint.json"
    if args.wipe:
        atomic_write_json(tp_path, {}, ensure_ascii=False, indent=2)
        if ckpt_path.exists() and not args.staging:
            ckpt_path.unlink()
        log(f"已清空目标方案库 {tp_path.name}")

    ckpt = json.loads(ckpt_path.read_text(encoding="utf-8")) if ckpt_path.exists() else {}
    cache_bucket_name = "v2_videos" if args.v2_full_spoken else "videos"
    bad_bucket_name = "v2_rejected" if args.v2_full_spoken else "rejected"
    cache: dict[str, dict] = ckpt.setdefault(cache_bucket_name, {})
    bad: dict[str, str] = ckpt.setdefault(bad_bucket_name, {})
    saved_cand: dict[str, dict] = ckpt.setdefault("candidates", {})

    if args.seed_file and Path(args.seed_file).exists():
        seed_data = json.loads(Path(args.seed_file).read_text(encoding="utf-8"))
        seeded_n = 0
        for k_s, row_s in (seed_data or {}).items():
            if k_s in cache or k_s in bad:
                continue
            cand_meta = saved_cand.get(k_s) or {}
            if row_s.get("ok"):
                if cand_meta.get("creator_name"):
                    row_s["author"] = cand_meta["creator_name"]
                if cand_meta.get("platform"):
                    row_s["platform"] = cand_meta["platform"]
                if cand_meta.get("creator_fans") or cand_meta.get("fans"):
                    row_s["creator_fans"] = int(cand_meta.get("creator_fans") or cand_meta.get("fans") or 0)
                row_s["v2_full_spoken"] = True
                cache[k_s] = row_s
                seeded_n += 1
            else:
                bad[k_s] = str(row_s.get("error") or "rejected")[:120]
        if seeded_n:
            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            log(f"已从黄金基准预导入 {seeded_n} 条 V2.1 全片口播提取结果")

    if args.v2_full_spoken and args.upgrade_v1:
        v1_pool: dict[str, dict] = ckpt.get("videos") or {}
        v1_targets = [(k, rw) for k, rw in list(v1_pool.items()) if k not in cache and k not in bad and rw.get("ok")]
        if v1_targets:
            log(f"开始将存量 {len(v1_targets)} 条方案升级为 V2.1（补齐 0:00~片尾完整口播 + 简介置顶省流 + 2025上线门禁）...")

            def _upgrade_one(pair):
                k1, rw1 = pair
                surl = str(rw1.get("source_url") or "")
                is_dy = ("douyin.com" in surl) or ("抖音" in str(rw1.get("platform") or ""))
                if is_dy or not str(k1).startswith("BV"):
                    # 抖音存量视频一般 <120s，保留完整转写与视觉特征并交由后续 V2.1 四源 Neon 二分重审
                    r_dy = VideoExtractionResult.from_dict(rw1)
                    r_dy.spoken_transcript = r_dy.transcript_text
                    r_dy.transcribed_duration_sec = float(r_dy.duration_sec or 60.0)
                    r_dy.transcript_source = str(r_dy.transcript_source or "asr").replace("+llm", "")
                    return k1, r_dy.to_cache_dict(), ""
                b_info = ext.fetch_bili_full_spoken_and_meta(str(k1))
                if not b_info.get("ok"):
                    return k1, None, str(b_info.get("error") or "bili_meta_fail")
                r_up = VideoExtractionResult.from_dict(rw1)
                r_up.title = b_info["title"] or r_up.title
                r_up.description = b_info["description"]
                r_up.author_notes = b_info["author_notes"]
                r_up.duration_sec = int(b_info["duration_sec"] or r_up.duration_sec or 0)
                r_up.views = int(b_info["views"] or r_up.views or 0)
                full_sp = str(b_info["spoken_transcript"] or "").strip()
                if full_sp:
                    r_up.spoken_transcript = full_sp
                    r_up.transcript_text = "\n".join(x for x in (b_info["description"], b_info["author_notes"], r_up.burned_in_ocr, full_sp) if x)
                    r_up.transcribed_duration_sec = float(b_info["transcribed_duration_sec"] or r_up.duration_sec or 0.0)
                else:
                    r_up.spoken_transcript = r_up.transcript_text
                # 移除旧版 +llm 标记，统一送入 V2.1 全片无截断 Neon 二分核验（提取 core_stage_note + situational_options）
                base_src = "asr+subtitle" if (b_info.get("used_asr") and b_info.get("used_sub")) else ("asr" if b_info.get("used_asr") else "subtitle")
                if r_up.burned_in_ocr:
                    base_src += "+ocr"
                if r_up.pasted_item_names:
                    base_src += "+icon"
                r_up.transcript_source = base_src
                return k1, r_up.to_cache_dict(), ""

            up_done = 0
            with ThreadPoolExecutor(max_workers=3 if gaming_mode else 6) as ex:
                for fut in as_completed([ex.submit(_upgrade_one, it) for it in v1_targets]):
                    k1, row_up, err_up = fut.result()
                    with LOCK:
                        up_done += 1
                        if row_up is None:
                            bad[k1] = err_up[:120]
                        else:
                            row_up["v2_full_spoken"] = True
                            cache[k1] = row_up
                        if up_done % 40 == 0:
                            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                            log(f"存量全片口播补齐进度 {up_done}/{len(v1_targets)}（有效 {len(cache)} / 剔除旧片 {len(bad)}）")
            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            log(f"存量全片口播补齐完成：有效 {len(cache)} 条，剔除 {len(bad)} 条")

    def flush_trending(tag: str = "") -> tuple[int, int, dict[str, int]]:
        by_hero: dict[str, list[VideoExtractionResult]] = defaultdict(list)
        for row in list(cache.values()):
            r = VideoExtractionResult.from_dict(row)
            if not r.ok:
                continue
            raw_title = str(r.title or "")
            if len(ext._count_distinct_champions_in_title(raw_title)) >= 2:
                continue
            redetected = ext._detect_champion(raw_title, "")
            if "#" in raw_title:
                if redetected:
                    r.champion_id = redetected
                    r.champion_name = str((store.champions.get(redetected) or {}).get("name") or redetected)
                elif r.champion_id == "89" and "曙光" in raw_title and "蕾欧娜" not in raw_title and "日女" not in raw_title:
                    continue
            elif redetected and redetected != r.champion_id:
                r.champion_id = redetected
                r.champion_name = str((store.champions.get(redetected) or {}).get("name") or redetected)
            if not r.champion_id:
                continue
            valid_iids = [
                iid for iid in (r.core_item_ids or [])
                if iid in store.items
                and iid not in _STARTER_GUARDIAN_ITEMS
                and str(store.items[iid].get("name") or "") not in ext._ARENA_ONLY_ITEM_NAMES
            ]
            r.core_item_ids = valid_iids[:6]
            r.core_item_names = [str(store.items[i].get("name") or i) for i in r.core_item_ids]
            core_set = set(r.core_item_ids)
            r.situational_options = [
                o for o in (r.situational_options or [])
                if isinstance(o, dict) and str(o.get("itemId") or "") in store.items and str(o.get("itemId") or "") not in core_set
            ]
            if len(r.core_item_ids) >= 2:
                by_hero[r.champion_id].append(r)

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
            log(f"[{tag}] 已落盘 -> {tp_path.name}：{len(tp)}/{len(store.champions)} 英雄，{total_entries} 套方案，{dict(plats)}")
        return len(tp), total_entries, dict(plats)

    if cache:
        flush_trending("断点预写")

    pool = json.loads((data_dir / "creator_pool.json").read_text(encoding="utf-8"))
    creators = [c for c in pool["creators"] if c.get("enabled")]
    cand: dict[str, dict] = {}

    if saved_cand and not args.refresh_candidates:
        cand = dict(saved_cand)
        log(f"复用已缓存候选列表 {len(cand)} 条（跳过重复扫主页）")
    else:
        def scan_bili(c):
            return c, ext.fetch_creator_channel_videos(c, max_videos=args.per_creator)

        bili_cs = [c for c in creators if c["platform"] == "B站"]
        dy_cs = [c for c in creators if c["platform"] == "抖音"]
        with ThreadPoolExecutor(max_workers=2 if gaming_mode else 3) as ex:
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

        if not gaming_mode or args.dy_workers > 0:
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

        if not args.skip_search:
            def search(cid):
                return cid, ext.search_hero_teaching_videos(cid, limit=args.per_hero, relaxed_for_niche=True)

            with ThreadPoolExecutor(max_workers=2 if gaming_mode else 3) as ex:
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

    # 按优先度排序：优先保证所有英雄至少先各出 1~2 套高质量实证方案，再补全同英雄多博主全量卡片
    all_todo = [(k, v) for k, v in cand.items() if k not in cache and k not in bad]
    by_cid_queue: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for kv in all_todo:
        by_cid_queue[str(kv[1].get("champion_id") or "")].append(kv)
    for lst in by_cid_queue.values():
        lst.sort(key=lambda kv: -int(kv[1].get("views") or 0))
    interleaved_todo: list[tuple[str, dict]] = []
    round_idx = 0
    while True:
        added_round = False
        for cid_k in sorted(by_cid_queue.keys()):
            lst = by_cid_queue[cid_k]
            if round_idx < len(lst):
                interleaved_todo.append(lst[round_idx])
                added_round = True
        if not added_round:
            break
        round_idx += 1

    todo = interleaved_todo[: args.limit] if args.limit > 0 else interleaved_todo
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
        if not res.champion_id or res.champion_id not in store.champions:
            res.champion_id = v["champion_id"]
        res.champion_name = str((store.champions.get(res.champion_id) or {}).get("name") or v["champion_name"])
        return k, res, ""

    bili_todo = [t for t in todo if t[1]["platform"] != "抖音"]
    dy_todo = [t for t in todo if t[1]["platform"] == "抖音"]
    log(f"待全片提取 B站 {len(bili_todo)} / 抖音 {len(dy_todo)}（总 {len(todo)} 条）")

    def run(items, workers, label):
        if not items or workers <= 0:
            return
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for fut in as_completed([ex.submit(work, it) for it in items]):
                k, res, err = fut.result()
                with LOCK:
                    done[0] += 1
                    if res is None:
                        bad[k] = err[:120]
                    else:
                        d_row = res.to_cache_dict()
                        d_row["v2_full_spoken"] = bool(args.v2_full_spoken)
                        cache[k] = d_row
                    if done[0] % 10 == 0:
                        atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                        log(f"进度 {done[0]}/{len(todo)}（成功 {len(cache)} / 过滤 {len(bad)}）")
                    if done[0] % 25 == 0:
                        flush_trending(f"增量 {done[0]}/{len(todo)}")
        with LOCK:
            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            flush_trending(f"{label}完成")

    if gaming_mode:
        # 游戏护航模式下串行分池执行，杜绝 B站+抖音线程叠加推高 CPU/带宽峰值
        run(bili_todo, args.bili_workers, "B站")
        run(dy_todo, args.dy_workers, "抖音")
    else:
        t1 = threading.Thread(target=run, args=(bili_todo, args.bili_workers, "B站"))
        t2 = threading.Thread(target=run, args=(dy_todo, args.dy_workers, "抖音"))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
    atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)

    # 3.5) 批量 Neon/Pro 四源全片长文本核验（每次仅 1~2 条完整口播，零 950 字截断）
    if args.batch_llm_verify:
        llm_cfg = discover_local_gemini_config()
        if llm_cfg:
            pending_keys = [
                k for k, row in list(cache.items())
                if row.get("ok") and ("llm" not in str(row.get("transcript_source") or ""))
            ]
            bsz = max(1, min(4, int(args.batch_size or 3)))
            chunks_all = [pending_keys[i : i + bsz] for i in range(0, len(pending_keys), bsz)]
            log(f"开始四源全片 Neon({llm_cfg.get('model')}) 并发核验：共 {len(pending_keys)} 条，每批 {bsz} 条（共 {len(chunks_all)} 批，3 路受控并发）...")
            done_b = 0

            def _verify_chunk(chunk_keys: list[str]) -> tuple[list[str], dict[str, dict]]:
                batch_rows = []
                for k_one in chunk_keys:
                    rw = cache.get(k_one) or {}
                    if not rw:
                        continue
                    batch_rows.append({
                        "key": k_one,
                        "champion_name": rw.get("champion_name") or "",
                        "title": rw.get("title") or "",
                        "description": rw.get("description") or "",
                        "author_notes": rw.get("author_notes") or "",
                        "burned_in_ocr": rw.get("burned_in_ocr") or "",
                        "spoken_transcript": rw.get("spoken_transcript") or rw.get("transcript_text") or "",
                        "transcript_text": rw.get("transcript_text") or "",
                        "pasted_item_names": rw.get("pasted_item_names") or [],
                        "hud_item_names": rw.get("hud_item_names") or [],
                    })
                return chunk_keys, ext.refine_batch_with_gemini(llm_cfg, batch_rows)

            with ThreadPoolExecutor(max_workers=3) as bex:
                bfuts = [bex.submit(_verify_chunk, ck) for ck in chunks_all]
                for b_idx, bfut in enumerate(as_completed(bfuts), 1):
                    try:
                        chunk_keys, res_map = bfut.result()
                    except Exception:
                        continue
                    with LOCK:
                        for k_one in chunk_keys:
                            done_b += 1
                            obj = res_map.get(k_one)
                            if not obj or k_one not in cache:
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
                                    and str(i) not in _STARTER_GUARDIAN_ITEMS
                                    and str(store.items[str(i)].get("name") or "") not in ext._ARENA_ONLY_ITEM_NAMES
                                ][:6]
                                if v_iids:
                                    r_old.core_item_ids = v_iids
                                    r_old.core_item_names = [str(store.items[i].get("name") or i) for i in v_iids]
                            if obj.get("core_stage_note"):
                                r_old.core_stage_note = str(obj["core_stage_note"]).strip()[:160]
                            if obj.get("parsed_situational_options"):
                                r_old.situational_options = list(obj["parsed_situational_options"])[:6]
                            else:
                                cset = set(r_old.core_item_ids)
                                r_old.situational_options = [o for o in (r_old.situational_options or []) if o.get("itemId") not in cset]
                            sk = str(obj.get("skill_order") or "").strip()
                            if sk and _re.search(r"(?:一级|1级|主\s*[QWEqwe]|副\s*[QWEqwe]|不学|不点|点满|满级\s*[QWEqwe]|加点)", f"{r_old.title}。{r_old.transcript_text}"):
                                r_old.skill_order = sk
                            if obj.get("skill_tip"):
                                r_old.skill_tip = str(obj["skill_tip"]).strip()
                            if obj.get("style_title") and (len(r_old.style_name) < 4 or len(r_old.style_name) > 22):
                                r_old.style_name = str(obj["style_title"]).strip()
                            if obj.get("evidence_summary"):
                                ev_s = str(obj["evidence_summary"]).strip()[:160]
                                if ev_s and ev_s not in r_old.evidence_quotes:
                                    r_old.evidence_quotes.insert(0, ev_s)
                            if "llm" not in (r_old.transcript_source or ""):
                                r_old.transcript_source = f"{r_old.transcript_source}+llm" if r_old.transcript_source else "llm"
                            row_n = r_old.to_cache_dict()
                            row_n["v2_full_spoken"] = bool(args.v2_full_spoken)
                            cache[k_one] = row_n
                        if b_idx % 8 == 0 or b_idx == len(chunks_all):
                            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
                            log(f"四源全片 Neon 核验进度 {done_b}/{len(pending_keys)}（有效 {len(cache)} / 过滤 {len(bad)}）")
                        if b_idx % 24 == 0:
                            flush_trending(f"批量核验 {done_b}/{len(pending_keys)}")

    flush_trending("全部完成")


if __name__ == "__main__":
    main()
