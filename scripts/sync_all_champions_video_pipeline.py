"""海克斯大乱斗多平台头部主播定向抓取 + 多主播交叉对比验证 + 全英雄批处理管线。

两种运行模式：
  1. --mode creators（默认推荐）：
     直连 data/mayhem/creator_pool.json 中的 B站/抖音 多名头部海斗教学主播主页，
     绕开匿名搜索 API 限流，按英雄聚合多位主播视频 -> 本地离线中文 ASR 转写 -> 多主播交叉对比验真 ->
     生成 multi_creator_audit.md 对比确认表（含每位主播原链接、共识装备、差异对比）。
  2. --mode search：
     针对尚未被头部主播池覆盖的英雄，低速搜索 B 站补齐。

用法示例：
  # 试跑：从 5 位头部教学主播最新各拉 10 个视频，优先转写前 8 条教学视频并生成多主播对比表
  python scripts/sync_all_champions_video_pipeline.py --mode creators --per-creator 10 --max-transcribe 8
  # 确认对比表后合入主库（绝不覆盖 bili_verified_* 条目）：
  python scripts/sync_all_champions_video_pipeline.py --mode creators --per-creator 25 --max-transcribe 120 --resume --apply
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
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
    cross_verify_hero_extractions,
    resolve_playstyle_output_path,
)


def _apply_verified_to_store(
    data_dir: Path,
    hero_entries_map: dict[str, list[dict]],
    apply_to_live: bool = False,
) -> tuple[int, Path]:
    live_tp_path = data_dir / "trending_playstyles.json"
    tp_path = resolve_playstyle_output_path(
        data_dir,
        "sync_all_champions_video_pipeline",
        apply_to_live=apply_to_live,
    )
    seed_path = tp_path if tp_path.exists() else live_tp_path
    tp = json.loads(seed_path.read_text(encoding="utf-8")) if seed_path.exists() else {}
    added_total = 0
    for cid, entries in hero_entries_map.items():
        if not entries:
            continue
        cur = list(tp.get(cid) or [])
        existing_urls = {str(x.get("sourceUrl") or "") for x in cur}
        existing_ids = {str(x.get("id") or "") for x in cur}
        for e in entries:
            if e.get("id") in existing_ids or (e.get("sourceUrl") and e.get("sourceUrl") in existing_urls):
                continue
            insert_at = 0
            while insert_at < len(cur) and str(cur[insert_at].get("id") or "").startswith("bili_verified_"):
                insert_at += 1
            cur.insert(insert_at, e)
            existing_ids.add(str(e.get("id") or ""))
            existing_urls.add(str(e.get("sourceUrl") or ""))
            added_total += 1
        tp[cid] = cur
    atomic_write_json(tp_path, tp, ensure_ascii=False, indent=2)
    return added_total, tp_path


def run_creators_pipeline(
    per_creator: int = 12,
    max_transcribe: int = 10,
    whisper_model: str = "base",
    rate_limit_sec: float = 1.5,
    cookies_from_browser: str = "",
    resume: bool = True,
    apply_to_store: bool = False,
) -> dict:
    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    store.load_local()
    extractor = DongxiuSkinMayhemVideoExtractor(
        store,
        whisper_model_size=whisper_model,
        max_audio_seconds=240,
        cookies_from_browser=cookies_from_browser,
    )

    pool_path = data_dir / "creator_pool.json"
    pool_cfg = json.loads(pool_path.read_text(encoding="utf-8"))
    creators = [c for c in (pool_cfg.get("creators") or []) if c.get("enabled") and c.get("channel_url")]
    creators.sort(key=lambda c: -int(c.get("priority") or 0))

    ckpt_path = data_dir / "multi_creator_checkpoint.json"
    audit_path = data_dir / "multi_creator_audit.md"
    ckpt: dict = {}
    if resume and ckpt_path.exists():
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        except Exception:
            ckpt = {}
    cached_videos: dict[str, dict] = ckpt.setdefault("videos", {})

    # 1) 扫描全部启用头部主播的最新视频池，按英雄聚合
    by_hero: dict[str, list[dict]] = defaultdict(list)
    print(f"=== 步骤1：扫描 {len(creators)} 位头部教学主播最新投稿（每位最多 {per_creator} 条）===", flush=True)
    for c_idx, c in enumerate(creators):
        if c_idx > 0:
            time.sleep(1.5)
        vids = extractor.fetch_creator_channel_videos(c, max_videos=per_creator)
        # 批处理跳过 >15 分钟的长直播录像（体积 50MB+ 且口播密度低）
        short_vids = [v for v in vids if int(v.get("duration_sec") or 0) <= 900]
        print(f"  [{c['platform']}] {c['name']}: 识别到 {len(short_vids)} 条教学/短实况视频（过滤 {len(vids) - len(short_vids)} 条长录像）", flush=True)
        for v in short_vids:
            by_hero[v["champion_id"]].append(v)

    # 2) 优先挑「多位不同主播共同覆盖」的英雄，以及教学时长适中（45s~600s）的视频进行转写
    hero_rank = sorted(
        by_hero.keys(),
        key=lambda cid: (
            -len({v["creator_id"] for v in by_hero[cid]}),
            -max(int(v.get("views") or 0) for v in by_hero[cid]),
        ),
    )
    multi_hero_cnt = sum(1 for cid in hero_rank if len({v["creator_id"] for v in by_hero[cid]}) >= 2)
    print(f"\n共覆盖 {len(hero_rank)} 位英雄（其中 {multi_hero_cnt} 位英雄被 ≥2 位头部主播共同覆盖，优先交叉验证）", flush=True)

    transcribed_now = 0
    hero_raw_results: dict[str, list[VideoExtractionResult]] = defaultdict(list)

    for cid in hero_rank:
        vids = sorted(
            by_hero[cid],
            key=lambda v: (
                -(1 if 45 <= int(v.get("duration_sec") or 0) <= 600 else 0),
                -int(v.get("priority") or 0),
                -int(v.get("views") or 0),
            ),
        )
        # 每位英雄最多从 2 位不同主播各取 1 条最优教学视频用于交叉对比
        picked_creators: set[str] = set()
        for v in vids:
            if len(picked_creators) >= 2:
                break
            if v["creator_id"] in picked_creators:
                continue
            vid_key = v["video_id"] or v["url"]
            if resume and vid_key in cached_videos:
                cv = cached_videos[vid_key]
                res = VideoExtractionResult(**cv)
                hero_raw_results[cid].append(res)
                picked_creators.add(v["creator_id"])
                continue
            if transcribed_now >= max_transcribe:
                continue

            print(
                f"\n  [{transcribed_now + 1}/{max_transcribe}] {v['champion_name']}({cid}) | "
                f"{v['creator_name']} | {v['video_id']} ({v['duration_sec']}s): {v['title']}",
                flush=True,
            )
            res = extractor.extract_from_url(v["url"], champion_id_hint=cid)
            transcribed_now += 1
            if res.ok:
                cached_videos[vid_key] = {
                    "ok": res.ok,
                    "source_url": res.source_url,
                    "platform": v["platform"],
                    "video_id": res.video_id,
                    "title": res.title,
                    "author": v["creator_name"] or res.author,
                    "views": res.views or v["views"],
                    "duration_sec": res.duration_sec or v["duration_sec"],
                    "transcript_source": res.transcript_source,
                    "transcript_text": res.transcript_text[:2000],
                    "champion_id": cid,
                    "champion_name": v["champion_name"],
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
                res.author = v["creator_name"] or res.author
                res.platform = v["platform"]
                hero_raw_results[cid].append(res)
                picked_creators.add(v["creator_id"])
                print(
                    f"     -> [OK] 海克斯={res.core_augments} | 装备={res.core_item_names} | 加点={res.skill_order or '(未提)'}",
                    flush=True,
                )
                ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
                atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            else:
                print(f"     -> [FAIL] {res.error}", flush=True)
            time.sleep(rate_limit_sec)

    # 3) 多主播交叉对比验证 & 产出 Markdown 对比确认表
    verified_by_hero: dict[str, list[dict]] = {}
    consensus_count = 0
    accepted_count = 0
    for cid, res_list in hero_raw_results.items():
        entries = cross_verify_hero_extractions(res_list)
        # 严格零造假门槛：必须命中海克斯且有 >=2 件真实装备或明确加点
        strong = [e for e in entries if e.get("coreAugments") and (len(e.get("coreItemIds") or []) >= 2 or e.get("skillOrder"))]
        if strong:
            verified_by_hero[cid] = strong
            accepted_count += len(strong)
            consensus_count += sum(1 for e in strong if int(e.get("creatorCount") or 1) >= 2)

    lines = [
        f"# 海克斯大乱斗·多平台头部主播交叉对比验证报告 ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})",
        "",
        f"- 扫描头部主播：{len(creators)} 位 | 覆盖英雄：{len(hero_rank)} 位（其中 {multi_hero_cnt} 位被 ≥2 位主播覆盖）",
        f"- 本轮新转写：{transcribed_now} 条 | 累计缓存转写：{len(cached_videos)} 条 | 达标可入库：{accepted_count} 套（其中 🏆 多主播共识：{consensus_count} 套）",
        "",
        "| 英雄 | 验证等级 | 涉及主播 | 核心海克斯 | 交叉实证装备 | 技能加点 | 原视频验真链接 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for cid, entries in verified_by_hero.items():
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        for e in entries:
            inames = [str((store.items.get(str(i)) or {}).get("name") or i) for i in (e.get("coreItemIds") or [])]
            badge = f"🏆 {e.get('creatorCount', 1)}主播共识" if int(e.get("creatorCount") or 1) >= 2 else "✅ 单主播实证"
            urls = " / ".join(e.get("sourceUrls") or [e.get("sourceUrl", "")])
            lines.append(
                f"| {cname}({cid}) | {badge} | {' / '.join(e.get('creators') or [])} | "
                f"{' / '.join(e.get('coreAugments') or [])} | {' + '.join(inames) or '(见原视频)'} | "
                f"{e.get('skillOrder') or '(未提)'} | {urls} |"
            )
    audit_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n多主播对比验证报告已写入：{audit_path}", flush=True)

    if verified_by_hero:
        added, out_tp = _apply_verified_to_store(data_dir, verified_by_hero, apply_to_live=apply_to_store)
        print(f"已写入 {added} 套多主播实证套路到 {out_tp}。", flush=True)

    return {
        "creators_scanned": len(creators),
        "heroes_discovered": len(hero_rank),
        "multi_creator_heroes": multi_hero_cnt,
        "transcribed_now": transcribed_now,
        "accepted": accepted_count,
        "consensus": consensus_count,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="海克斯大乱斗多平台头部主播视频转文本与交叉对比验证管线")
    parser.add_argument("--mode", choices=("creators", "search"), default="creators", help="抓取模式：creators(推荐) 或 search")
    parser.add_argument("--per-creator", type=int, default=12, help="每位头部主播扫描最新多少条视频")
    parser.add_argument("--max-transcribe", type=int, default=10, help="本轮最多执行本地ASR转写的视频数")
    parser.add_argument("--model", type=str, default="base", help="faster-whisper 模型尺寸 (base/small)")
    parser.add_argument("--rate-limit", type=float, default=1.5, help="每次转写间隔秒数")
    parser.add_argument("--cookies-from-browser", type=str, default="", help="可选：edge/chrome，用于读取抖音等需登录Cookie频道")
    parser.add_argument("--resume", action="store_true", help="从 checkpoint 断点续跑")
    parser.add_argument("--apply-to-live", action="store_true", help="显式确认合入主库 trending_playstyles.json（默认仅写候选文件，写主库前自动备份）")
    args = parser.parse_args()

    if args.mode == "creators":
        run_creators_pipeline(
            per_creator=args.per_creator,
            max_transcribe=args.max_transcribe,
            whisper_model=args.model,
            rate_limit_sec=args.rate_limit,
            cookies_from_browser=args.cookies_from_browser,
            resume=args.resume,
            apply_to_store=args.apply_to_live,
        )


if __name__ == "__main__":
    main()
