"""统一单进程双平台补抓管线：
1) 补抓用户点名招牌套路（居家办公船长/死歌/寒冰、心之钢/大法师蛮王、踢踏舞寒冰、AP无限夹子金克丝）；
2) 补抓尚未覆盖的其余 173 英雄 B站专职出装教学；
3) 独立子进程扫描 10 位抖音专职出装博主主页并提取（ASR + 全片均匀14帧 WinRT OCR + OpenCV 图标视觉识别）。

共享单把锁写 dedicated_checkpoint.json 与 trending_playstyles.json，绝无并发写冲突。
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.fsutil import atomic_write_json  # noqa: E402
from dongxiuskin.core.mayhem_auth import build_cookie_header_for_domain  # noqa: E402
from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore  # noqa: E402
from dongxiuskin.core.mayhem_video_extractor import (  # noqa: E402
    _BANNED_NON_TEACH_AUTHORS,
    _ENTERTAINMENT_AUTHOR_BAN_RE,
    _MULTI_OVERVIEW_BAN_RE,
    _PRO_CLIP_TITLE_BAN_RE,
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    build_creator_playstyle_entries,
)

LOCK = threading.Lock()

SIGNATURE_QUERIES: list[tuple[str, str]] = [
    ("41", "海克斯大乱斗 居家办公 船长"),
    ("41", "海克斯大乱斗 AP船长"),
    ("23", "海克斯大乱斗 心之钢 蛮王"),
    ("23", "海克斯大乱斗 大法师 蛮王"),
    ("22", "海克斯大乱斗 踢踏舞 寒冰"),
    ("22", "海克斯大乱斗 居家办公 寒冰"),
    ("30", "海克斯大乱斗 居家办公 死歌"),
    ("30", "海克斯大乱斗 死歌 出装"),
    ("222", "海克斯大乱斗 无限夹子 金克丝"),
    ("222", "海克斯大乱斗 AP金克丝"),
]


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def search_signature_bili(ext: DongxiuSkinMayhemVideoExtractor, cid: str, kw: str) -> list[dict]:
    bili_ck = build_cookie_header_for_domain(ext.store.data_dir, "bilibili.com")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://search.bilibili.com/",
        "Cookie": bili_ck or "buvid3=00000000-0000-0000-0000-000000000000infoc;",
    }
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    verified_mids, verified_names = ext._load_verified_creator_index()
    cname = str((ext.store.champions.get(cid) or {}).get("name") or cid)
    url = (
        "https://api.bilibili.com/x/web-interface/search/type"
        "?search_type=video&order=click&page=1&page_size=25&keyword="
        + urllib.parse.quote(kw)
    )
    out: list[dict] = []
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        if int(data.get("code") or 0) != 0:
            return []
        for it in ((data.get("data") or {}).get("result") or []):
            bvid = str(it.get("bvid") or "").strip()
            author = str(it.get("author") or "").strip()
            if not bvid or author in _BANNED_NON_TEACH_AUTHORS or _ENTERTAINMENT_AUTHOR_BAN_RE.search(author):
                continue
            title = re.sub(r"<[^>]+>", "", str(it.get("title") or "")).strip()
            if _MULTI_OVERVIEW_BAN_RE.search(title) or _PRO_CLIP_TITLE_BAN_RE.search(title):
                continue
            if len(ext._count_distinct_champions_in_title(title)) >= 2:
                continue
            play = int(it.get("play") or 0)
            if play < 3000:
                continue
            mid_s = str(it.get("mid") or "").strip()
            is_pool = (mid_s in verified_mids) or (author in verified_names)
            fans = 0
            try:
                with opener.open(urllib.request.Request(f"https://api.bilibili.com/x/relation/stat?vmid={mid_s}", headers=headers), timeout=5) as fr:
                    fans = int((json.loads(fr.read().decode("utf-8", "replace")).get("data") or {}).get("follower") or 0)
            except Exception:
                fans = 0
            if not is_pool and not ((fans >= 200000 and play >= 3000) or (fans >= 45000 and play >= 15000) or (fans >= 35000 and play >= 80000)):
                continue
            out.append({
                "creator_name": author,
                "creator_fans": fans,
                "platform": "B站",
                "video_id": bvid,
                "url": f"https://www.bilibili.com/video/{bvid}",
                "title": title,
                "views": play,
                "duration_sec": 0,
                "champion_id": cid,
                "champion_name": cname,
            })
            if len(out) >= 3:
                break
    except Exception:
        return []
    return out


def main() -> None:
    import argparse
    from dongxiuskin.core.mayhem_video_extractor import resolve_playstyle_output_path

    ap = argparse.ArgumentParser()
    ap.add_argument("--apply-to-live", action="store_true", help="显式确认写入主库 trending_playstyles.json（默认仅写候选文件，写主库前自动备份）")
    args = ap.parse_args()

    data_dir = ROOT / "data" / "mayhem"
    store = DongxiuSkinMayhemDataStore(data_dir)
    ext = DongxiuSkinMayhemVideoExtractor(store, whisper_model_size="base", max_audio_seconds=160)
    tp_path = resolve_playstyle_output_path(data_dir, "backfill_all_platforms", apply_to_live=args.apply_to_live)
    ckpt_path = data_dir / "dedicated_checkpoint.json"
    ckpt = json.loads(ckpt_path.read_text(encoding="utf-8")) if ckpt_path.exists() else {}
    cache: dict[str, dict] = ckpt.setdefault("videos", {})
    bad: dict[str, str] = ckpt.setdefault("rejected", {})

    def flush_trending(tag: str) -> None:
        by_hero: dict[str, list[VideoExtractionResult]] = defaultdict(list)
        for row in list(cache.values()):
            r = VideoExtractionResult.from_dict(row)
            if not r.ok:
                continue
            raw_title = str(r.title or "")
            has_hash = "#" in raw_title
            redet = ext._detect_champion(raw_title, "")
            if len(ext._count_distinct_champions_in_title(raw_title)) >= 2:
                continue
            if has_hash:
                if redet:
                    r.champion_id = redet
                    r.champion_name = str((store.champions.get(redet) or {}).get("name") or redet)
                elif r.champion_id == "89" and "曙光" in raw_title and "蕾欧娜" not in raw_title and "日女" not in raw_title:
                    continue
            elif redet and redet != r.champion_id:
                r.champion_id = redet
                r.champion_name = str((store.champions.get(redet) or {}).get("name") or redet)
            if not r.champion_id:
                continue
            re_res = ext.analyze_text(
                title=r.title, transcript=r.transcript_text, champion_id_hint=r.champion_id,
                source_url=r.source_url, platform=r.platform, video_id=r.video_id,
                author=r.author, creator_fans=r.creator_fans, views=r.views,
                duration_sec=r.duration_sec, transcript_source=r.transcript_source,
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
        log(f"[{tag}] 落盘：{len(tp)}/{len(store.champions)} 英雄，{sum(len(v) for v in tp.values())} 套方案，{dict(plats)}")

    cur_tp = json.loads(tp_path.read_text(encoding="utf-8")) if tp_path.exists() else {}
    missing_cids = [cid for cid in store.champions if cid not in cur_tp]
    log(f"当前已覆盖 {len(cur_tp)}/{len(store.champions)} 英雄，待补抓缺口英雄 {len(missing_cids)} 位 + 招牌套路 + 抖音10位博主")

    # 1) 并行收集：B站招牌套路 + 缺失英雄搜索 + 抖音 10 位博主独立子进程扫描
    bili_cand: dict[str, dict] = {}
    dy_cand: dict[str, dict] = {}

    def collect_bili() -> None:
        for cid, kw in SIGNATURE_QUERIES:
            for item in search_signature_bili(ext, cid, kw):
                bili_cand.setdefault(item["video_id"], item)
            time.sleep(0.3)
        log(f"招牌套路搜索命中 {len(bili_cand)} 条候选")

        def _search_one(cid: str):
            return cid, ext.search_hero_teaching_videos(cid, limit=4)

        with ThreadPoolExecutor(max_workers=3) as sex:
            futs = [sex.submit(_search_one, cid) for cid in missing_cids]
            for idx, fut in enumerate(as_completed(futs), 1):
                try:
                    cid, res = fut.result()
                except Exception:
                    continue
                for r in res:
                    bili_cand.setdefault(r["bvid"], {
                        "creator_name": r["author"], "creator_fans": r["fans"], "platform": "B站",
                        "video_id": r["bvid"], "url": r["url"], "title": r["title"], "views": r["play"],
                        "duration_sec": r["duration_sec"], "champion_id": cid,
                        "champion_name": str(store.champions[cid].get("name") or cid),
                    })
                if idx % 30 == 0 or idx == len(missing_cids):
                    log(f"缺口英雄搜索 {idx}/{len(missing_cids)}，B站累计候选 {len(bili_cand)} 条")

    def collect_dy() -> None:
        pool = json.loads((data_dir / "creator_pool.json").read_text(encoding="utf-8"))
        dy_cs = [c for c in pool["creators"] if c.get("enabled") and c.get("platform") == "抖音" and c.get("channel_url")]
        with ThreadPoolExecutor(max_workers=2) as dex:
            fmap = {dex.submit(ext.fetch_creator_channel_videos, c, 28): c for c in dy_cs}
            for fut in as_completed(fmap):
                c = fmap[fut]
                try:
                    vids = fut.result()
                except Exception as exc:
                    log(f"抖音 {c['name']} 扫描异常: {exc}")
                    continue
                log(f"抖音 {c['name']}: 合格候选 {len(vids)} 条")
                for v in vids:
                    dy_cand.setdefault(v["video_id"] or v["url"], v)

    tb_c = threading.Thread(target=collect_bili)
    td_c = threading.Thread(target=collect_dy)
    tb_c.start()
    td_c.start()
    tb_c.join()
    td_c.join()

    def _is_good_cached(k: str) -> bool:
        row = cache.get(k)
        if not row or not row.get("ok"):
            return False
        # 若此前仅有 <2 件装且尚未做过视觉图标识别，允许重跑一次（利用修复后的全片均匀抽帧）
        if len(row.get("core_item_ids") or []) >= 2:
            return True
        if "icon" in str(row.get("transcript_source") or ""):
            return True
        return False

    bili_todo = [(k, v) for k, v in bili_cand.items() if not _is_good_cached(k) and k not in bad]
    dy_todo = [(k, v) for k, v in dy_cand.items() if not _is_good_cached(k) and k not in bad]
    log(f"开始提取：B站 {len(bili_todo)} 条（8线程） / 抖音 {len(dy_todo)} 条（2线程）")

    def work(item: tuple[str, dict]) -> tuple[str, VideoExtractionResult | None, str]:
        k, v = item
        try:
            res = ext.extract_from_url(v["url"], champion_id_hint=v["champion_id"])
        except Exception as exc:
            return k, None, str(exc)
        if not res.ok:
            return k, None, res.error
        res.author = v.get("creator_name") or res.author
        res.platform = v["platform"]
        res.creator_fans = int(v.get("creator_fans") or 0)
        res.views = res.views or int(v.get("views") or 0)
        res.champion_id = v["champion_id"]
        res.champion_name = v["champion_name"]
        return k, res, ""

    done = [0]
    total_todo = len(bili_todo) + len(dy_todo)

    def run_pool(items: list[tuple[str, dict]], workers: int, label: str) -> None:
        if not items:
            return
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
                        flush_trending(f"进度 {done[0]}/{total_todo}")
        with LOCK:
            atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            flush_trending(f"{label}完成")

    t1 = threading.Thread(target=run_pool, args=(bili_todo, 8, "B站补抓"))
    t2 = threading.Thread(target=run_pool, args=(dy_todo, 2, "抖音补抓"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
    flush_trending("全量补抓全部完成")


if __name__ == "__main__":
    main()
