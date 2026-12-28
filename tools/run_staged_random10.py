from __future__ import annotations

import datetime as _dt
import hashlib
import html
import json
import random
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore
from dongxiuskin.core.mayhem_staged_extractor import StagedMayhemVideoPipeline, _ts_to_sec
from dongxiuskin.core.mayhem_video_extractor import (
    discover_local_gemini_config,
    evaluate_creator_admission,
    load_creator_whitelist,
)

TUNED_BVIDS = {
    "BV1QJUYzEEgJ",
    "BV1ga1az6ELj",
    "BV1r8xt62E8h",
    "BV1A8ty6zEtm",
    "BV1Wya369Eww",
    "BV1LgJK6bE4S",
    "BV1y9CvzNELF",
    "BV1bbygzuEyR",
    "BV16typztEey",
    "BV1mRHy6fE8C",
}
SAMPLE_SEED = 2026122210
SAMPLE_SIZE = 10


def _file_sha256_lf(p: Path) -> str:
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def _git_short_head() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "unknown"


def _load_local_pubdate_map() -> dict[str, str]:
    cand_dir = ROOT / "data" / "mayhem" / "candidates"
    pub_map: dict[str, str] = {}
    for p in cand_dir.glob("*.json"):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            stack: list[Any] = [obj]
            while stack:
                cur = stack.pop()
                if isinstance(cur, dict):
                    vid = str(cur.get("video_id") or cur.get("bvid") or cur.get("sourceUrl") or "")
                    m = re.search(r"BV[0-9A-Za-z]{10}", vid)
                    pd = str(cur.get("publishDate") or cur.get("published_date") or "").strip()
                    if m and pd:
                        pub_map[m.group(0)] = pd
                    for v in cur.values():
                        if isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(cur, list):
                    stack.extend(cur)
        except Exception:
            continue
    return pub_map


def _fetch_bili_pubdate(bvid: str) -> str:
    url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
        if int(body.get("code", -1)) == 0:
            ts = int((body.get("data") or {}).get("pubdate") or 0)
            if ts > 0:
                return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except Exception:
        pass
    return ""


def _render_html(
    commit_sha: str,
    live_sha: str,
    sampled_bvids: list[str],
    results: list[dict[str, Any]],
    out_html: Path,
) -> None:
    def esc(s: Any) -> str:
        return html.escape(str(s or ""))

    review_items: list[dict[str, Any]] = []
    cards_html: list[str] = []

    passed_videos = 0
    isolated_videos = 0
    rejected_videos = 0

    for v_idx, res in enumerate(results, start=1):
        bvid = res["video_id"]
        s2 = res["stage2_admission"]
        admitted = bool(s2.get("admitted"))
        base_url = f"https://www.bilibili.com/video/{bvid}"
        pub_date = res.get("publish_date") or "未知"
        author = res.get("author") or "未知"
        champ = res.get("champion_name") or "未识别"
        title = res.get("title") or bvid
        model_used = str(res.get("model_used") or ("无(规则拦截)" if not admitted and s2.get("category") == "expired" else "gemini-3.8-flash"))
        model_diff = (model_used not in ("gemini-3.8-flash", "无(规则拦截)"))
        model_pill = (
            f'<span class="meta-pill" style="background:#fef3c7;color:#92400e;">模型：{esc(model_used)}（与默认 gemini-3.8-flash 不同）</span>'
            if model_diff else f'<span class="meta-pill">模型：{esc(model_used)}</span>'
        )

        if not admitted:
            cat = str(s2.get("category") or "rejected")
            is_iso = cat in ("date_unknown", "expired_before_20260622")
            if is_iso:
                isolated_videos += 1
                badge = f'<span class="badge badge-iso">Stage 2 隔离 · {esc(cat)}</span>'
                st_label = f"Stage 2 隔离({cat})"
            else:
                rejected_videos += 1
                badge = f'<span class="badge badge-rej">Stage 2 拒收 · {esc(cat)}</span>'
                st_label = f"Stage 2 拒收({cat})"

            item_idx = len(review_items) + 1
            review_items.append({
                "idx": item_idx,
                "bvid": bvid,
                "champion": champ,
                "title": f"[{st_label}] {title}",
                "status": st_label,
                "url": base_url,
                "aug": "—",
                "core": "—",
                "choices": "—",
                "reason": str(s2.get("reason") or ""),
            })
            quotes = "".join(f"<li>{esc(q)}</li>" for q in (s2.get("evidence_quotes") or []))
            cards_html.append(f"""
<div class="card card-nonpass" data-idx="{item_idx}">
  <div class="card-head">
    <div>
      <span class="seq">抽样 #{v_idx} · 核对项 #{item_idx}</span>
      {badge}
      <span class="meta-pill">{esc(champ)}</span>
      <span class="meta-pill">博主：{esc(author)}</span>
      <span class="meta-pill">发布：{esc(pub_date)}</span>
      {model_pill}
    </div>
    <a class="vid-link" href="{esc(base_url)}" target="_blank">打开原视频 ({esc(bvid)}) ↗</a>
  </div>
  <h3 class="card-title">{esc(title)}</h3>
  <div class="kv"><b>拦截/隔离原因：</b>{esc(s2.get("reason"))}</div>
  {f'<div class="kv"><b>证据原句：</b><ul class="quotes">{quotes}</ul></div>' if quotes else ''}
  <div class="grade-bar" data-idx="{item_idx}">
    <span class="grade-label">判定该拦截/隔离是否合理：</span>
    <button type="button" class="gbtn" data-val="对">对</button>
    <button type="button" class="gbtn" data-val="错">错</button>
    <button type="button" class="gbtn" data-val="不确定">不确定</button>
    <input type="text" class="note-input" placeholder="核对备注（选填）..." />
  </div>
</div>""")
            continue

        s5f = res.get("stage5_route_extractions_final") or {}
        s6f = (res.get("stage6_omission_audit_final") or {}).get("llm_audit") or {}
        routes = s5f.get("routes") or []
        if int(s5f.get("passed_count") or 0) > 0:
            passed_videos += 1
        elif int(s5f.get("isolated_count") or 0) > 0:
            isolated_videos += 1
        else:
            rejected_videos += 1

        if not routes:
            item_idx = len(review_items) + 1
            st_label = "Stage 4/5 未产出路线"
            review_items.append({
                "idx": item_idx,
                "bvid": bvid,
                "champion": champ,
                "title": f"[{st_label}] {title}",
                "status": st_label,
                "url": base_url,
                "aug": "—",
                "core": "—",
                "choices": "—",
                "reason": str(s6f.get("summary") or "Stage 4/5 路线为空"),
            })
            cards_html.append(f"""
<div class="card card-nonpass" data-idx="{item_idx}">
  <div class="card-head">
    <div>
      <span class="seq">抽样 #{v_idx} · 核对项 #{item_idx}</span>
      <span class="badge badge-rej">{st_label}</span>
      <span class="meta-pill">{esc(champ)}</span>
      <span class="meta-pill">博主：{esc(author)}</span>
      <span class="meta-pill">发布：{esc(pub_date)}</span>
      {model_pill}
    </div>
    <a class="vid-link" href="{esc(base_url)}" target="_blank">打开原视频 ({esc(bvid)}) ↗</a>
  </div>
  <h3 class="card-title">{esc(title)}</h3>
  <div class="kv"><b>回查结论：</b>{esc(s6f.get("summary"))}</div>
  <div class="grade-bar" data-idx="{item_idx}">
    <span class="grade-label">核对结果：</span>
    <button type="button" class="gbtn" data-val="对">对</button>
    <button type="button" class="gbtn" data-val="错">错</button>
    <button type="button" class="gbtn" data-val="不确定">不确定</button>
    <input type="text" class="note-input" placeholder="核对备注（选填）..." />
  </div>
</div>""")
            continue

        for r in routes:
            item_idx = len(review_items) + 1
            r_status = str(r.get("status") or "")
            inc = bool(r.get("build_incomplete"))
            if r_status == "passed" and inc:
                badge = '<span class="badge badge-warn">通过 · 出装不完整</span>'
                st_label = "通过·出装不完整"
            elif r_status == "passed":
                badge = '<span class="badge badge-pass">通过</span>'
                st_label = "通过"
            elif r_status.startswith("isolated"):
                badge = f'<span class="badge badge-iso">隔离 · {esc(r_status)}</span>'
                st_label = f"隔离({r_status})"
            else:
                badge = f'<span class="badge badge-rej">拒收 · {esc(r_status)}</span>'
                st_label = f"拒收({r_status})"

            core_items = r.get("core_items") or []
            first_ts = ""
            if core_items and core_items[0].get("ts"):
                first_ts = str(core_items[0]["ts"])
            elif (r.get("route_condition") or {}).get("ts"):
                first_ts = str(r["route_condition"]["ts"])
            t_sec = max(0, _ts_to_sec(first_ts)) if first_ts else 0
            ts_url = f"{base_url}?t={t_sec}" if t_sec > 0 else base_url

            core_str = " → ".join(f"{it['name']}[{it.get('ts','')}]" for it in core_items) or "无"
            aug_txt = str(r.get("augment_condition_text") or "")
            rc_txt = str((r.get("route_condition") or {}).get("text") or "")
            aug_disp = aug_txt or (f"无必需符文（前提：{rc_txt}）" if rc_txt else ("无（通用路线）" if r.get("is_universal_route") else "无"))
            if aug_txt and rc_txt:
                aug_disp = f"{aug_txt} | 前提：{rc_txt}"

            sc_list = r.get("core_slot_choices") or []
            sc_str = "；".join(f"格{c['slot']}:{c['primaryName']}/{c['altName']}({c.get('condition','')})" for c in sc_list) or "无"
            cbo_list = r.get("conditional_build_orders") or []
            cbo_html = "".join(
                f"<li><b>{esc(co['condition'])}</b>：{' → '.join(esc(i['name']) for i in (co.get('items') or []))}</li>"
                for co in cbo_list
            )
            sit_list = r.get("situational_options") or []
            sit_str = "；".join(
                f"{s['name']}(换{s.get('replaceItem') or '补'}：{s.get('condition','')})" for s in sit_list
            ) or "无"
            skill_txt = str((r.get("skill_order") or {}).get("order") or "") or "（未提及）"
            stage_note = str((r.get("core_stage_note") or {}).get("note") or "")

            quotes_raw: list[str] = []
            for it in core_items:
                if it.get("quote") and it["quote"] not in quotes_raw:
                    quotes_raw.append(str(it["quote"]))
            for c in sc_list:
                if c.get("quote") and c["quote"] not in quotes_raw:
                    quotes_raw.append(str(c["quote"]))
            if (r.get("route_condition") or {}).get("quote"):
                q = str(r["route_condition"]["quote"])
                if q not in quotes_raw:
                    quotes_raw.insert(0, q)
            quotes_html = "".join(f"<li>{esc(q)}</li>" for q in quotes_raw[:8])

            review_items.append({
                "idx": item_idx,
                "bvid": bvid,
                "champion": champ,
                "title": f"{champ} - {r.get('style_title')} ({bvid})",
                "status": st_label,
                "url": ts_url,
                "aug": aug_disp,
                "core": core_str,
                "choices": f"同格二选一：{sc_str} | 换装：{sit_str}",
                "reason": str(r.get("reason") or r.get("build_incomplete_note") or ""),
            })

            cards_html.append(f"""
<div class="card {'card-pass' if r_status=='passed' else 'card-nonpass'}" data-idx="{item_idx}">
  <div class="card-head">
    <div>
      <span class="seq">抽样 #{v_idx} · 路线 #{r.get('route_id')} · 核对项 #{item_idx}</span>
      {badge}
      <span class="meta-pill">{esc(champ)}</span>
      <span class="meta-pill">博主：{esc(author)}</span>
      <span class="meta-pill">发布：{esc(pub_date)}</span>
      {model_pill}
    </div>
    <a class="vid-link" href="{esc(ts_url)}" target="_blank">跳转视频 {esc(first_ts or '00:00')} ↗</a>
  </div>
  <h3 class="card-title">{esc(champ)} · {esc(r.get('style_title'))} <span class="sub-t">({esc(title)})</span></h3>
  {f'<div class="kv warn-box"><b>状态说明：</b>{esc(r.get("reason") or r.get("build_incomplete_note"))}</div>' if (r.get("reason") or r.get("build_incomplete_note")) else ''}
  <div class="kv"><b>必需符文 / 前提：</b>{esc(aug_disp)}</div>
  <div class="kv"><b>装备顺序：</b>{esc(core_str)}</div>
  <div class="kv"><b>同格二选一：</b>{esc(sc_str)}</div>
  {f'<div class="kv"><b>条件分支完整顺序：</b><ul class="quotes">{cbo_html}</ul></div>' if cbo_html else ''}
  <div class="kv"><b>换装选项：</b>{esc(sit_str)}</div>
  <div class="kv"><b>主升技能：</b>{esc(skill_txt)}</div>
  {f'<div class="kv"><b>出门/过渡说明：</b>{esc(stage_note)}</div>' if stage_note else ''}
  {f'<div class="kv"><b>原文依据：</b><ul class="quotes">{quotes_html}</ul></div>' if quotes_html else ''}
  <div class="grade-bar" data-idx="{item_idx}">
    <span class="grade-label">核对结果：</span>
    <button type="button" class="gbtn" data-val="对">对</button>
    <button type="button" class="gbtn" data-val="错">错</button>
    <button type="button" class="gbtn" data-val="不确定">不确定</button>
    <input type="text" class="note-input" placeholder="核对备注（选填）..." />
  </div>
</div>""")

    payload_json = json.dumps(review_items, ensure_ascii=False)
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>海克斯大乱斗六阶段抽检核对页（冻结版本 {esc(commit_sha)}）</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; background:#f5f7fa; color:#1f2937; margin:0; padding:24px; }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  .top {{ background:#fff; border:1px solid #e5e7eb; border-radius:12px; padding:18px 22px; margin-bottom:20px; box-shadow:0 1px 3px rgba(0,0,0,.04); }}
  .top h1 {{ margin:0 0 8px; font-size:20px; }}
  .stats {{ font-size:13px; color:#4b5563; line-height:1.8; }}
  .toolbar {{ display:flex; align-items:center; justify-content:space-between; gap:12px; margin-top:12px; padding-top:12px; border-top:1px solid #eef0f3; }}
  .copy-btn {{ background:#2563eb; color:#fff; border:none; border-radius:8px; padding:9px 16px; font-size:14px; font-weight:600; cursor:pointer; }}
  .copy-btn:hover {{ background:#1d4ed8; }}
  .card {{ background:#fff; border:1px solid #e5e7eb; border-radius:12px; padding:16px 20px; margin-bottom:16px; box-shadow:0 1px 3px rgba(0,0,0,.04); }}
  .card-nonpass {{ border-left:4px solid #f59e0b; }}
  .card-pass {{ border-left:4px solid #10b981; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px; }}
  .seq {{ font-weight:700; color:#374151; margin-right:6px; font-size:13px; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; margin-right:6px; }}
  .badge-pass {{ background:#d1fae5; color:#065f46; }}
  .badge-warn {{ background:#fef3c7; color:#92400e; }}
  .badge-iso {{ background:#ffedd5; color:#9a3412; }}
  .badge-rej {{ background:#fee2e2; color:#991b1b; }}
  .meta-pill {{ display:inline-block; background:#f3f4f6; color:#374151; padding:2px 8px; border-radius:6px; font-size:12px; margin-right:5px; }}
  .vid-link {{ color:#2563eb; text-decoration:none; font-size:13px; font-weight:600; }}
  .vid-link:hover {{ text-decoration:underline; }}
  .card-title {{ margin:4px 0 10px; font-size:16px; }}
  .sub-t {{ font-weight:400; color:#6b7280; font-size:13px; }}
  .kv {{ font-size:14px; line-height:1.65; margin:4px 0; }}
  .warn-box {{ background:#fffbeb; border:1px solid #fde68a; border-radius:6px; padding:6px 10px; color:#92400e; }}
  .quotes {{ margin:4px 0 4px 18px; padding:0; font-size:13px; color:#4b5563; }}
  .grade-bar {{ display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin-top:12px; padding-top:10px; border-top:1px dashed #e5e7eb; }}
  .grade-label {{ font-size:13px; font-weight:600; color:#374151; }}
  .gbtn {{ border:1px solid #d1d5db; background:#fff; border-radius:6px; padding:5px 14px; font-size:13px; cursor:pointer; }}
  .gbtn.active-对 {{ background:#10b981; color:#fff; border-color:#10b981; }}
  .gbtn.active-错 {{ background:#ef4444; color:#fff; border-color:#ef4444; }}
  .gbtn.active-不确定 {{ background:#f59e0b; color:#fff; border-color:#f59e0b; }}
  .note-input {{ flex:1; min-width:220px; border:1px solid #d1d5db; border-radius:6px; padding:6px 10px; font-size:13px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <h1>海克斯大乱斗六阶段提取 · 达标博主随机 10 条未调视频核对页</h1>
    <div class="stats">
      冻结代码版本：<code>{esc(commit_sha)}</code> ｜ 抽样种子：<code>{SAMPLE_SEED}</code> ｜ 主库 SHA-256（未改动）：<code>{esc(live_sha)}</code><br/>
      抽中 5 条（全部列出、零重抽）：<code>{esc(", ".join(sampled_bvids))}</code><br/>
      视频级汇总：通过 <b>{passed_videos}</b> 条 / 隔离 <b>{isolated_videos}</b> 条 / 拒收 <b>{rejected_videos}</b> 条 ｜ 核对项总数：<b>{len(review_items)}</b>
    </div>
    <div class="toolbar">
      <div id="progress">已标：0 / {len(review_items)}（对 0 / 错 0 / 不确定 0 / 未标 {len(review_items)}）</div>
      <button class="copy-btn" id="copyBtn" type="button">复制核对结果</button>
    </div>
  </div>
  {"".join(cards_html)}
</div>
<script>
const ITEMS = {payload_json};
const grades = {{}};
const notes = {{}};
function refreshStats() {{
  let ok=0, bad=0, unc=0;
  ITEMS.forEach(it => {{
    const g = grades[it.idx];
    if (g==='对') ok++; else if (g==='错') bad++; else if (g==='不确定') unc++;
  }});
  const un = ITEMS.length - ok - bad - unc;
  document.getElementById('progress').textContent = `已标：${{ok+bad+unc}} / ${{ITEMS.length}}（对 ${{ok}} / 错 ${{bad}} / 不确定 ${{unc}} / 未标 ${{un}}）`;
}}
document.querySelectorAll('.grade-bar').forEach(bar => {{
  const idx = Number(bar.dataset.idx);
  bar.querySelectorAll('.gbtn').forEach(btn => {{
    btn.addEventListener('click', () => {{
      const v = btn.dataset.val;
      if (grades[idx] === v) {{
        delete grades[idx];
        btn.className = 'gbtn';
      }} else {{
        grades[idx] = v;
        bar.querySelectorAll('.gbtn').forEach(b => b.className = 'gbtn');
        btn.className = 'gbtn active-' + v;
      }}
      refreshStats();
    }});
  }});
  bar.querySelector('.note-input').addEventListener('input', e => {{
    notes[idx] = e.target.value;
  }});
}});
document.getElementById('copyBtn').addEventListener('click', async () => {{
  let ok=0, bad=0, unc=0;
  ITEMS.forEach(it => {{
    const g = grades[it.idx];
    if (g==='对') ok++; else if (g==='错') bad++; else if (g==='不确定') unc++;
  }});
  const un = ITEMS.length - ok - bad - unc;
  const lines = [`# 六阶段达标博主随机 10 条抽检核对结果（冻结版本 {esc(commit_sha)}，共 ${{ITEMS.length}} 项：对 ${{ok}} / 错 ${{bad}} / 不确定 ${{unc}} / 未标 ${{un}}）`, ''];
  ITEMS.forEach(it => {{
    const g = grades[it.idx] || '未标';
    lines.push(`${{it.idx}}. [${{g}}] [${{it.status}}] ${{it.title}}`);
    lines.push(`  - 必需符文/前提：${{it.aug}}`);
    lines.push(`  - 装备顺序：${{it.core}}`);
    lines.push(`  - 二选一/换装：${{it.choices}}`);
    if (it.reason) lines.push(`  - 系统说明：${{it.reason}}`);
    lines.push(`  - 视频链接：${{it.url}}`);
    lines.push(`  - 核对备注：${{(notes[it.idx] || '').trim() || '无'}}`);
  }});
  const text = lines.join('\\n');
  try {{
    await navigator.clipboard.writeText(text);
    const btn = document.getElementById('copyBtn');
    btn.textContent = '已复制到剪贴板 ✓';
    setTimeout(() => btn.textContent = '复制核对结果', 1800);
  }} catch (e) {{
    prompt('请手动复制以下核对结果：', text);
  }}
}});
</script>
</body>
</html>"""
    out_html.write_text(doc, encoding="utf-8")


def main() -> None:
    out_dir = ROOT / "data" / "mayhem" / "candidates" / "staged_pipeline"
    out_dir.mkdir(parents=True, exist_ok=True)
    log_p = out_dir / "random10.log"
    manifest_p = out_dir / "random10_manifest.json"
    if not manifest_p.exists():
        log_p.write_text("", encoding="utf-8")

    def log(msg: str) -> None:
        with log_p.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")

    commit_sha = _git_short_head()
    live_p = ROOT / "data" / "mayhem" / "trending_playstyles.json"
    live_sha_before = _file_sha256_lf(live_p)
    log(f"START/RESUME commit={commit_sha} live_sha_before={live_sha_before}")

    cache_dir = ROOT / "data" / "mayhem" / "media_evidence_cache"
    if manifest_p.exists():
        manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
        sampled = list(manifest.get("sampled_bvids") or [])
        log(f"RESUMED_FROM_MANIFEST ({len(sampled)}): {sampled}")
    else:
        wl_names = load_creator_whitelist(ROOT / "data" / "mayhem")
        fans_cache_p = ROOT / "data" / "mayhem" / "candidates" / "creator_fans_lookup_cache.json"
        fans_cache = json.loads(fans_cache_p.read_text(encoding="utf-8")) if fans_cache_p.exists() else {}
        pool: list[str] = []
        for f in sorted(cache_dir.glob("BV*.json")):
            if f.stem in TUNED_BVIDS:
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                spoken = str(d.get("spoken_transcript") or d.get("transcript_text") or "")
                if len(spoken.strip()) < 50:
                    continue
                au = str(d.get("author") or "").strip()
                fc = (fans_cache.get(au) or {}).get("fans")
                if fc is None and d.get("creator_fans") is not None:
                    fc = int(d["creator_fans"])
                if evaluate_creator_admission(au, fc, wl_names)["admitted"]:
                    pool.append(f.stem)
            except Exception:
                continue

        rng = random.Random(SAMPLE_SEED)
        sampled = rng.sample(pool, min(SAMPLE_SIZE, len(pool)))
        manifest_p.write_text(
            json.dumps(
                {
                    "frozen_commit": commit_sha,
                    "seed": SAMPLE_SEED,
                    "pool_size": len(pool),
                    "excluded_tuned": sorted(TUNED_BVIDS),
                    "sampled_bvids": sampled,
                    "drawn_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        log(f"SAMPLED ({len(sampled)}/{len(pool)}): {sampled}")

    pub_map = _load_local_pubdate_map()
    store = DongxiuSkinMayhemDataStore(ROOT / "data" / "mayhem")
    store.load_local()
    llm_cfg = discover_local_gemini_config()
    llm_cfg["model"] = "gemini-3.8-flash"
    active_model = str(llm_cfg.get("model") or "gemini-3.8-flash")
    log(f"ACTIVE_MODEL={active_model} (baseline=gemini-3.8-flash)")
    pipeline = StagedMayhemVideoPipeline(store, llm_cfg)
    fans_cache_p2 = ROOT / "data" / "mayhem" / "candidates" / "creator_fans_lookup_cache.json"
    fans_cache_map = json.loads(fans_cache_p2.read_text(encoding="utf-8")) if fans_cache_p2.exists() else {}

    def _has_llm_failure(r: dict[str, Any]) -> str:
        s2 = r.get("stage2_admission") or {}
        if s2.get("category") == "llm_unavailable" or "LLM 无响应" in str(s2.get("reason") or ""):
            return f"Stage2: {s2.get('reason')}"
        for s5k in ("stage5_route_extractions_initial", "stage5_route_extractions_final"):
            for rt in ((r.get(s5k) or {}).get("routes") or []):
                if "LLM 无响应" in str(rt.get("reason") or ""):
                    return f"{s5k} R{rt.get('route_id')}: {rt.get('reason')}"
        for s6k in ("stage6_omission_audit_initial", "stage6_omission_audit_final"):
            summ = str(((r.get(s6k) or {}).get("llm_audit") or {}).get("summary") or "")
            if "LLM 无响应" in summ:
                return f"{s6k}: {summ}"
        return ""

    results: list[dict[str, Any]] = []
    for bvid in sampled:
        save_p = out_dir / f"rand10_{bvid}.json"
        if save_p.exists():
            res = json.loads(save_p.read_text(encoding="utf-8"))
            s2_cat = (res.get("stage2_admission") or {}).get("category")
            is_rule = s2_cat in ("expired", "discussion_or_argument", "wrong_game_mode") or str(s2_cat or "").startswith("creator_")
            if not res.get("model_used"):
                res["model_used"] = "无(规则拦截)" if is_rule else "gemini-3.8-flash"
            if not res.get("execution_source"):
                res["execution_source"] = "规则拦截" if is_rule else "脚本调用"
                save_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            results.append(res)
            log(f"SKIP_CHECKPOINT {bvid} (already saved, source={res['execution_source']}, model={res['model_used']})")
            continue
        ev = json.loads((cache_dir / f"{bvid}.json").read_text(encoding="utf-8"))
        if ev.get("creator_fans") is None:
            _au2 = str(ev.get("author") or "").strip()
            if (fans_cache_map.get(_au2) or {}).get("fans") is not None:
                ev["creator_fans"] = int(fans_cache_map[_au2]["fans"])
        pub_date = pub_map.get(bvid) or _fetch_bili_pubdate(bvid)
        log(f"RUNNING {bvid} pub_date={pub_date or 'UNKNOWN'} model={active_model} title={str(ev.get('title',''))[:40]}")
        res = pipeline.run_on_cached_evidence(ev, publish_date=pub_date, save_path=None)
        fail_msg = _has_llm_failure(res)
        if fail_msg:
            log(f"PAUSED_LLM_FAILURE {bvid} model={active_model} reason={fail_msg}")
            sys.exit(2)
        s2_cat_now = (res.get("stage2_admission") or {}).get("category")
        is_rule_now = (not res["stage2_admission"].get("admitted")) and (
            s2_cat_now in ("expired", "discussion_or_argument", "wrong_game_mode") or str(s2_cat_now or "").startswith("creator_")
        )
        res["execution_source"] = "规则拦截" if is_rule_now else "脚本调用"
        res["model_used"] = "无(规则拦截)" if is_rule_now else active_model
        save_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append(res)
        s5f = res.get("stage5_route_extractions_final") or {}
        log(
            f"DONE {bvid} source={res['execution_source']} elapsed={res['elapsed_sec']}s model={res['model_used']} admitted={res['stage2_admission']['admitted']} "
            f"cat={res['stage2_admission']['category']} pass={s5f.get('passed_count',0)} "
            f"iso={s5f.get('isolated_count',0)} rej={s5f.get('rejected_count',0)}"
        )

    live_sha_after = _file_sha256_lf(live_p)
    out_html = out_dir / f"review_random10_{commit_sha}.html"
    _render_html(commit_sha, live_sha_after, sampled, results, out_html)

    summary_p = out_dir / "random10_summary.json"
    summary_p.write_text(
        json.dumps(
            {
                "frozen_commit": commit_sha,
                "seed": SAMPLE_SEED,
                "live_sha_before": live_sha_before,
                "live_sha_after": live_sha_after,
                "sampled_bvids": sampled,
                "review_html": str(out_html.relative_to(ROOT)),
                "videos": [
                    {
                        "bvid": r["video_id"],
                        "title": r["title"],
                        "author": r["author"],
                        "champion": r["champion_name"],
                        "publish_date": r["publish_date"],
                        "model_used": r.get("model_used") or "gemini-3.8-flash",
                        "admitted": r["stage2_admission"]["admitted"],
                        "category": r["stage2_admission"]["category"],
                        "stage2_reason": r["stage2_admission"]["reason"],
                        "passed_count": (r.get("stage5_route_extractions_final") or {}).get("passed_count", 0),
                        "incomplete_passed_count": (r.get("stage5_route_extractions_final") or {}).get("incomplete_passed_count", 0),
                        "isolated_count": (r.get("stage5_route_extractions_final") or {}).get("isolated_count", 0),
                        "rejected_count": (r.get("stage5_route_extractions_final") or {}).get("rejected_count", 0),
                        "final_audit_pass": ((r.get("stage6_omission_audit_final") or {}).get("llm_audit") or {}).get("audit_pass"),
                    }
                    for r in results
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    log(f"ALL_DONE live_sha_after={live_sha_after} html={out_html.name}")


if __name__ == "__main__":
    main()
