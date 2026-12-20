"""全 173 英雄海克斯大乱斗教学视频批量提取与实证校验管线（断点续跑 / 限速防风控 / 零造假审计）。

用法示例：
  1. 先试跑 5 个英雄并产出审计报告（不改写主库）：
     python scripts/sync_all_champions_video_pipeline.py --champions 23,41,22,30,222 --per-hero 1
  2. 全量 173 英雄断点续跑并合入 trending_playstyles.json：
     python scripts/sync_all_champions_video_pipeline.py --all --per-hero 1 --resume --apply

质量红线：
  - 仅入库经真实字幕或本地离线中文 ASR 转写、且至少命中 1 个现役海克斯 + (2件国服装备或明确技能加点) 的记录；
  - 每条记录强制附带原视频 URL、转写来源(subtitle/asr)与逐字稿原文证据句；
  - 绝不覆盖已逐帧人工核验的 bili_verified_* 条目。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.core.fsutil import atomic_write_json
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_video_extractor import DongxiuSkinMayhemVideoExtractor


def run_pipeline(
    champion_ids: list[str],
    per_hero: int = 1,
    whisper_model: str = "small",
    rate_limit_sec: float = 2.0,
    resume: bool = True,
    apply_to_store: bool = False,
) -> dict:
    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    store.load_local()
    extractor = DongxiuSkinMayhemVideoExtractor(store, whisper_model_size=whisper_model, max_audio_seconds=270)

    ckpt_path = data_dir / "video_pipeline_checkpoint.json"
    audit_path = data_dir / "video_pipeline_audit.md"
    ckpt: dict = {}
    if resume and ckpt_path.exists():
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        except Exception:
            ckpt = {}

    done_map: dict[str, list[dict]] = ckpt.setdefault("champions", {})
    stats = {"processed": 0, "skipped_cached": 0, "videos_extracted": 0, "accepted": 0, "rejected_low_evidence": 0, "failed": 0}

    for idx, cid in enumerate(champion_ids, start=1):
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        if resume and cid in done_map:
            stats["skipped_cached"] += 1
            print(f"[{idx}/{len(champion_ids)}] 跳过已缓存英雄 {cname}({cid}) ({len(done_map[cid])} 条)", flush=True)
            continue

        print(f"\n[{idx}/{len(champion_ids)}] 正在检索 {cname}({cid}) B站海克斯教学视频...", flush=True)
        videos = extractor.search_hero_teaching_videos(cid, limit=max(per_hero * 2, 3))
        if not videos:
            print(f"  [WARN] 未检索到候选视频（可能触发B站限流或暂无教学），暂不写入缓存以便下次续跑重试", flush=True)
            time.sleep(max(rate_limit_sec, 3.0))
            continue
        hero_entries: list[dict] = []
        picked_count = 0

        for v in videos:
            if picked_count >= per_hero:
                break
            bvid = v["bvid"]
            print(f"  -> 提取 {bvid} ({v['play']}播, {v['duration_sec']}s): {v['title']}", flush=True)
            res = extractor.extract_from_url(v["url"], champion_id_hint=cid)
            stats["videos_extracted"] += 1
            if not res.ok:
                stats["failed"] += 1
                print(f"     [FAIL] {res.error}", flush=True)
                time.sleep(rate_limit_sec)
                continue

            # 严守零造假入库门槛：必须有海克斯且至少提取出 2 件真实装备或明确加点
            has_evidence = bool(res.core_augments) and (len(res.core_item_ids) >= 2 or bool(res.skill_order))
            if has_evidence:
                entry = res.to_playstyle_entry()
                hero_entries.append(entry)
                stats["accepted"] += 1
                picked_count += 1
                print(
                    f"     [OK/{res.transcript_source}] 海克斯={res.core_augments} | "
                    f"装备={res.core_item_names} | 加点={res.skill_order or '(未提)'}",
                    flush=True,
                )
            else:
                stats["rejected_low_evidence"] += 1
                print(
                    f"     [SKIP 证据不足] 海克斯={res.core_augments} | 装备={res.core_item_names} | 加点={res.skill_order or '(无)'}",
                    flush=True,
                )
            time.sleep(rate_limit_sec)

        done_map[cid] = hero_entries
        stats["processed"] += 1
        ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
        ckpt["stats"] = stats
        atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)

    # 输出可读 Markdown 审计报告（含每个视频原文链接与证据句）
    lines = [
        f"# 海克斯大乱斗视频提取审计报告 ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})",
        "",
        f"- 覆盖英雄：{len(done_map)} 位 | 本轮新处理：{stats['processed']} | 缓存跳过：{stats['skipped_cached']}",
        f"- 视频转写：{stats['videos_extracted']} | 达标收录：{stats['accepted']} | 证据不足过滤：{stats['rejected_low_evidence']} | 失败：{stats['failed']}",
        "",
        "| 英雄 | 套路名称 | 核心海克斯 | 实证装备 | 技能加点 | 来源链接 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for cid, entries in done_map.items():
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        for e in entries:
            inames = [str((store.items.get(str(i)) or {}).get("name") or i) for i in (e.get("coreItemIds") or [])]
            lines.append(
                f"| {cname}({cid}) | {e.get('name','')} | {' / '.join(e.get('coreAugments') or [])} | "
                f"{' + '.join(inames) or '(未口播完整装)'} | {e.get('skillOrder') or '(未提)'} | {e.get('sourceUrl','')} |"
            )
    audit_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n审计报告已写入：{audit_path}", flush=True)

    if apply_to_store:
        tp_path = data_dir / "trending_playstyles.json"
        tp = json.loads(tp_path.read_text(encoding="utf-8"))
        added_total = 0
        for cid, entries in done_map.items():
            if not entries:
                continue
            cur = list(tp.get(cid) or [])
            existing_urls = {str(x.get("sourceUrl") or "") for x in cur}
            existing_ids = {str(x.get("id") or "") for x in cur}
            for e in entries:
                if e.get("id") in existing_ids or (e.get("sourceUrl") and e.get("sourceUrl") in existing_urls):
                    continue
                # 保留逐帧人工验证的 bili_verified_* 置顶，其余视频实证追加其后
                insert_at = 0
                while insert_at < len(cur) and str(cur[insert_at].get("id") or "").startswith("bili_verified_"):
                    insert_at += 1
                cur.insert(insert_at, e)
                existing_ids.add(str(e.get("id") or ""))
                existing_urls.add(str(e.get("sourceUrl") or ""))
                added_total += 1
            tp[cid] = cur
        atomic_write_json(tp_path, tp, ensure_ascii=False, indent=2)
        print(f"已将 {added_total} 条视频实证套路合入 {tp_path}（已保护全部 bili_verified_* 条目）。", flush=True)

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="海克斯大乱斗全英雄教学视频转文本批量提取管线")
    parser.add_argument("--champions", type=str, default="", help="逗号分隔英雄ID，例如 23,41,22,30,222")
    parser.add_argument("--all", action="store_true", help="运行全部 173 位英雄（建议配合 --resume）")
    parser.add_argument("--limit", type=int, default=0, help="限制最多处理多少位英雄（用于分批试跑）")
    parser.add_argument("--per-hero", type=int, default=1, help="每位英雄最多提取几条达标教学视频")
    parser.add_argument("--model", type=str, default="base", help="faster-whisper 模型尺寸 (base/small/medium)")
    parser.add_argument("--rate-limit", type=float, default=2.0, help="每次请求间隔秒数（防 412）")
    parser.add_argument("--resume", action="store_true", help="从 checkpoint 断点续跑")
    parser.add_argument("--apply", action="store_true", help="将达标结果合入 data/mayhem/trending_playstyles.json")
    args = parser.parse_args()

    store = DongxiuSkinMayhemDataStore(ROOT / "data" / "mayhem")
    store.load_local()

    if args.champions:
        cids = [x.strip() for x in args.champions.split(",") if x.strip() in store.champions]
    elif args.all:
        # 按出场热度排序，优先抓取玩家最常选的热门英雄
        cids = sorted(store.champions.keys(), key=lambda c: -int((store.champions[c] or {}).get("games") or 0))
    else:
        cids = ["23", "41", "22", "30", "222"]

    if args.limit > 0:
        cids = cids[: args.limit]

    run_pipeline(
        champion_ids=cids,
        per_hero=args.per_hero,
        whisper_model=args.model,
        rate_limit_sec=args.rate_limit,
        resume=args.resume,
        apply_to_store=args.apply,
    )


if __name__ == "__main__":
    main()
