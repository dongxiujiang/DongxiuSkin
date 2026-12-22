from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

from .mayhem_data import DongxiuSkinMayhemDataStore
from .mayhem_video_extractor import (
    AUGMENT_SLANG_TO_NAME,
    MIN_FIXED_CORE_ITEMS,
    DongxiuSkinMayhemVideoExtractor,
    _GEMINI_API_SEM,
    _STARTER_GUARDIAN_ITEMS,
    _format_augment_groups_text,
    _is_mechanism_or_trivia_video,
    _is_single_match_commentary,
    evaluate_creator_admission,
    evaluate_video_freshness,
    is_item_available_in_aram_mayhem,
    load_creator_whitelist,
    normalize_spoken_gaming_text,
)

_TS_LINE_RE = re.compile(r"^\[(\d{1,2}):(\d{2})\]\s*(.*)$")
_TS_INLINE_RE = re.compile(r"\[(\d{1,2}):(\d{2})\]")
_RANGE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[-~至到]\s*(\d{1,2}):(\d{2})")

_HEX_ARAM_SCOPE_RE = re.compile(
    r"海克斯大乱斗|海斗|大乱斗|嚎哭深渊|极地大乱斗|乱斗小课堂|乱斗骚套路|海斗小课堂|海斗骚套路",
    re.I,
)
_TFT_TITLE_SCOPE_RE = re.compile(
    r"云顶之弈|金铲铲之战|金铲铲|\bTFT\b|弈士|福星临门|双城之战|巨龙之巢|赛博之城|天选福星",
    re.I,
)
_TFT_BODY_SCOPE_RE = re.compile(
    r"云顶之弈|金铲铲之战|金铲铲|\bTFT\b|羁绊|[1-5一二三四五]费卡|三星五费|三星四费|追三|D牌|搜牌|拉人口|[789]人口|选秀|野怪回合|弈子|小小英雄|城邦",
    re.I,
)
_PC_HEX_EXPLICIT_RE = re.compile(
    r"海克斯大乱斗|海斗|端游|PC端|嚎哭深渊|乱斗小课堂|海斗小课堂|海斗骚套路|海斗2分钟|海斗两分钟",
    re.I,
)
_WILD_RIFT_TITLE_RE = re.compile(
    r"英雄联盟手游|LOL手游|符文大乱斗|Wild\s*Rift|激斗峡谷|\bLOLM\b|手游大乱斗",
    re.I,
)
_WILD_RIFT_BODY_RE = re.compile(
    r"英雄联盟手游|LOL手游|符文大乱斗|Wild\s*Rift|激斗峡谷|\bLOLM\b|手游大乱斗|符文乱斗|附魔鞋|金身附魔|推推棒附魔",
    re.I,
)
_DISCUSSION_ARGUMENT_TITLE_RE = re.compile(
    r"(?:论[^，,。！!]{1,24}为什么|为什么[^，,。！!]{1,18}(?:最暴力|最强|最猛|这么强|这么猛|不行|不能玩|不推荐|必玩)|浅谈|探讨|聊聊[^，,。！!]{1,14}为什么)"
)
_EXPLICIT_GUIDE_TITLE_RE = re.compile(
    r"(?:出装教学|出装攻略|出装公式|完整出装|保姆级教学|全攻略|出装顺序)"
)
_NON_DUPLICATE_CONCLUSION_RE = re.compile(
    r"(?:不属于重复|不是重复|不构成重复|不判定为重复|不应(?:合并|判定)为重复|无需合并|并非重复|不重复卡|结论[：:是为]*不重复|不合并为重复|不判为重复)"
)


def _is_discussion_or_argument_video(title: str) -> tuple[bool, str]:
    """通用规则：讨论、论证、评析类标题（如“论……为什么”）不按出装教学收录。"""
    t = str(title or "").strip()
    if not t:
        return False, ""
    if _EXPLICIT_GUIDE_TITLE_RE.search(t):
        return False, ""
    m = _DISCUSSION_ARGUMENT_TITLE_RE.search(t)
    if m:
        return True, f"标题属于讨论/论证类内容（命中「{m.group(0)}」），非系统出装教学"
    return False, ""


def _is_tft_or_wrong_mode_video(
    title: str,
    description: str,
    spoken_transcript: str,
    burned_in_ocr: str,
) -> tuple[bool, str]:
    """按视频整体内容判断是否为云顶之弈/金铲铲（TFT）或英雄联盟手游（含符文大乱斗）视频。
    重要约束：端游海克斯大乱斗（嚎哭深渊 5v5）视频里只是顺口提到“云顶/金铲铲/TFT/手游/符文大乱斗”的，绝不能拒收。
    """
    t = str(title or "")
    body = f"{description or ''}\n{spoken_transcript or ''}\n{burned_in_ocr or ''}"

    # 1. 英雄联盟手游 / 符文大乱斗拦截（注意：不得因“大乱斗”子串误放行“符文大乱斗”）
    title_has_pc_hex = bool(_PC_HEX_EXPLICIT_RE.search(t))
    title_has_wr = bool(_WILD_RIFT_TITLE_RE.search(t))
    if title_has_wr and not title_has_pc_hex:
        return True, "标题整体指向英雄联盟手游/符文大乱斗，非英雄联盟端游国服海克斯大乱斗（嚎哭深渊 5v5）"

    pc_hex_hits = len(_PC_HEX_EXPLICIT_RE.findall(f"{t}\n{body}"))
    wr_matches = [m.group(0) for m in _WILD_RIFT_BODY_RE.finditer(f"{t}\n{body}")]
    if pc_hex_hits == 0 and len(wr_matches) >= 2:
        sample = "、".join(sorted(set(wr_matches))[:4])
        return True, f"全片无端游海克斯大乱斗上下文且多次指向英雄联盟手游/符文大乱斗（{sample}），判定为非本模式视频"

    # 2. 云顶之弈 / 金铲铲拦截
    title_has_hex = bool(_HEX_ARAM_SCOPE_RE.search(t)) and not title_has_wr
    title_has_tft = bool(_TFT_TITLE_SCOPE_RE.search(t))
    if title_has_tft and not title_has_hex:
        return True, "标题整体指向云顶之弈/金铲铲（TFT），非英雄联盟国服海克斯大乱斗（嚎哭深渊 5v5）"

    hex_hits = len(_HEX_ARAM_SCOPE_RE.findall(f"{t}\n{body}"))
    tft_matches = [m.group(0).lower() for m in _TFT_BODY_SCOPE_RE.finditer(f"{t}\n{body}")]
    if hex_hits == 0 and len(tft_matches) >= 3 and len(set(tft_matches)) >= 2:
        sample = "、".join(sorted(set(tft_matches))[:4])
        return True, f"全片无海克斯大乱斗上下文且高频出现云顶/金铲铲术语（{sample}），判定为非本模式视频"
    return False, ""


def _ts_to_sec(mm_ss: str) -> int:
    m = re.search(r"(\d{1,2}):(\d{2})", str(mm_ss or ""))
    if not m:
        return -1
    return int(m.group(1)) * 60 + int(m.group(2))


def _sec_to_ts(sec: int) -> str:
    s = max(0, int(sec))
    return f"{s // 60:02d}:{s % 60:02d}"


def _parse_timestamped_lines(text: str) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    cur_sec = 0
    for raw in str(text or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        m = _TS_LINE_RE.match(s)
        if m:
            cur_sec = int(m.group(1)) * 60 + int(m.group(2))
            lines.append({"sec": cur_sec, "ts": _sec_to_ts(cur_sec), "text": m.group(3).strip()})
        else:
            lines.append({"sec": cur_sec, "ts": _sec_to_ts(cur_sec), "text": s})
    return lines


def _slice_lines_by_ranges(
    lines: list[dict[str, Any]],
    time_ranges: list[str],
    pad_sec: int = 18,
) -> str:
    if not lines:
        return ""
    windows: list[tuple[int, int]] = []
    for tr in (time_ranges or []):
        m = _RANGE_RE.search(str(tr or ""))
        if m:
            s0 = int(m.group(1)) * 60 + int(m.group(2))
            s1 = int(m.group(3)) * 60 + int(m.group(4))
            if s1 < s0:
                s0, s1 = s1, s0
            windows.append((max(0, s0 - pad_sec), s1 + pad_sec))
        else:
            single = _ts_to_sec(str(tr or ""))
            if single >= 0:
                windows.append((max(0, single - pad_sec), single + pad_sec + 30))
    if not windows:
        return "\n".join(f"[{x['ts']}] {x['text']}" for x in lines)
    picked: list[str] = []
    for x in lines:
        sec = int(x["sec"])
        if any(w0 <= sec <= w1 for w0, w1 in windows):
            picked.append(f"[{x['ts']}] {x['text']}")
    if not picked:
        return "\n".join(f"[{x['ts']}] {x['text']}" for x in lines)
    return "\n".join(picked)


def _try_parse_json_dict(content: str) -> dict[str, Any] | None:
    text = str(content or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{[\s\S]*\}", text)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def _call_llm_json(llm_config: dict[str, str], prompt: str, timeout: int = 90) -> dict[str, Any] | None:
    """Reuse local Gemini / OpenAI-compatible JSON transport with temperature=0 and JSON-validated fallback."""
    api_url = str(llm_config.get("api_url") or "").strip().rstrip("/")
    api_key = str(llm_config.get("api_key") or "").strip()
    provider = str(llm_config.get("provider") or "").strip().lower()
    model = str(llm_config.get("model") or ("gemini-3.8-flash" if provider == "gemini" else "deepseek-chat")).strip()
    if not api_url or not api_key:
        return None

    is_gemini = (
        (provider == "gemini")
        or ("127.0.0.1" in api_url and "/chat/completions" not in api_url)
        or ("generativelanguage.googleapis.com" in api_url)
    )
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if is_gemini:
        min_neon = {"gemini-3.8-flash", "gemini-3.1-pro", "gemini-3.1-pro-enhanced", "gemini-3.5-flash-thinking"}
        first_mdl = model if model in min_neon else "gemini-3.8-flash"
        models_to_try = list(dict.fromkeys([first_mdl, "gemini-3.8-flash", "gemini-3.1-pro", "gemini-3.5-flash-thinking"]))
        with _GEMINI_API_SEM:
            for attempt in range(2):
                for mdl in models_to_try:
                    endpoint = f"{api_url}/v1beta/models/{mdl}:generateContent"
                    payload = json.dumps(
                        {
                            "contents": [{"parts": [{"text": prompt}]}],
                            "generationConfig": {
                                "temperature": 0.0,
                                "responseMimeType": "application/json",
                            },
                        }
                    ).encode("utf-8")
                    req = urllib.request.Request(
                        endpoint,
                        data=payload,
                        headers={
                            "Content-Type": "application/json",
                            "x-goog-api-key": api_key,
                            "Authorization": f"Bearer {api_key}",
                        },
                        method="POST",
                    )
                    try:
                        with direct_opener.open(req, timeout=timeout) as resp:
                            body = json.loads(resp.read().decode("utf-8", "replace"))
                        content = str(
                            ((((body.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text"))
                            or ""
                        )
                        parsed = _try_parse_json_dict(content)
                        if parsed is not None:
                            return parsed
                    except Exception:
                        continue
                if attempt == 0:
                    time.sleep(1.5)
        return None
    else:
        endpoint = api_url if api_url.endswith("/chat/completions") else f"{api_url}/chat/completions"
        payload = json.dumps(
            {
                "model": model,
                "temperature": 0.0,
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        for attempt in range(3):
            try:
                with direct_opener.open(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8", "replace"))
                content = str(((body.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                parsed = _try_parse_json_dict(content)
                if parsed is not None:
                    return parsed
            except Exception:
                pass
            if attempt < 2:
                time.sleep(1.5)
        return None


class StagedMayhemVideoPipeline:
    """六阶段海克斯大乱斗视频提取流水线（通用规则，零视频特判，全中间产物落盘）。

    Stage 1: 全文转写整理（保留逐句时间戳与画面硬字幕/贴图原文）
    Stage 2: 收录判断（时效 + 机制科普/伤害测试拦截 + 单局实况拦截 + LLM 教学分类）
    Stage 3: 按时间切节点（肯定/否定并存必拆分，否定仅作用于所述路线）
    Stage 4: 列方案目录（仅用于定位：路线数、触发条件、时间段、关联节点）
    Stage 5: 逐套从原文和对应画面提取（装备/顺序/符文必附时间戳；二选一按装备名挂格子；
             通用别名+拼音匹配有歧义拒收；多路线且有明确条件的 <3 件保留并标出装不完整；
             条件分支补全完整顺序）
    Stage 6: 回查遗漏 → 若未通过则仅自动复核一轮（回原文取证）→ 复查仍不通过则隔离该套路
    """

    def __init__(
        self,
        store: DongxiuSkinMayhemDataStore,
        llm_config: dict[str, str],
        creator_whitelist: set[str] | None = None,
    ) -> None:
        self.store = store
        self.extractor = DongxiuSkinMayhemVideoExtractor(store)
        self.llm_config = dict(llm_config)
        self._creator_whitelist: set[str] = (
            set(creator_whitelist)
            if creator_whitelist is not None
            else load_creator_whitelist(store.data_dir)
        )
        self._valid_augs_list = sorted(
            a for a in self.extractor._valid_aug_names if a not in self.extractor._RANDOMIZER_AUGS
        )
        self._valid_items_list = sorted(
            k for k, v in self.extractor._name_to_item_id.items() if v not in _STARTER_GUARDIAN_ITEMS
        )

    def _resolve_aug_name(self, raw_a: str) -> str:
        s = str(raw_a or "").strip()
        if not s:
            return ""
        mapped = self.extractor._aug_aliases.get(s, AUGMENT_SLANG_TO_NAME.get(s, s))
        if mapped in self.extractor._valid_aug_names and mapped not in self.extractor._RANDOMIZER_AUGS:
            return mapped
        return ""

    # ------------------------------------------------------------------
    # Stage 1: 全文转写整理
    # ------------------------------------------------------------------
    def run_stage1_transcript(self, evidence: dict[str, Any], publish_date: str = "") -> dict[str, Any]:
        title = normalize_spoken_gaming_text(str(evidence.get("title") or ""))
        description = normalize_spoken_gaming_text(str(evidence.get("description") or ""))
        author_notes = normalize_spoken_gaming_text(str(evidence.get("author_notes") or ""))
        spoken_raw = normalize_spoken_gaming_text(
            str(evidence.get("spoken_transcript") or evidence.get("transcript_text") or "")
        )
        ocr_raw = normalize_spoken_gaming_text(str(evidence.get("burned_in_ocr") or ""))
        spoken_lines = _parse_timestamped_lines(spoken_raw)
        ocr_lines = _parse_timestamped_lines(ocr_raw)

        cid = str(evidence.get("champion_id") or "").strip()
        if not cid or cid not in self.store.champions:
            cid = self.extractor._detect_champion(title, f"{description}\n{ocr_raw}\n{spoken_raw}")
        cname = str((self.store.champions.get(cid) or {}).get("name") or evidence.get("champion_name") or "")

        raw_fans = evidence.get("creator_fans")
        creator_fans: int | None = None
        if raw_fans is not None and str(raw_fans).strip() != "":
            try:
                creator_fans = int(raw_fans)
            except Exception:
                creator_fans = None

        return {
            "video_id": str(evidence.get("video_id") or ""),
            "source_url": str(evidence.get("source_url") or ""),
            "title": title,
            "author": str(evidence.get("author") or ""),
            "creator_fans": creator_fans,
            "publish_date": str(publish_date or evidence.get("published_date") or "").strip(),
            "duration_sec": int(evidence.get("duration_sec") or 0),
            "champion_id": cid,
            "champion_name": cname,
            "description": description,
            "author_notes": author_notes,
            "pasted_item_names": list(evidence.get("pasted_item_names") or []),
            "hud_item_names": list(evidence.get("hud_item_names") or []),
            "spoken_line_count": len(spoken_lines),
            "ocr_line_count": len(ocr_lines),
            "spoken_lines": spoken_lines,
            "ocr_lines": ocr_lines,
            "spoken_transcript": "\n".join(f"[{x['ts']}] {x['text']}" for x in spoken_lines),
            "burned_in_ocr": "\n".join(f"[{x['ts']}] {x['text']}" for x in ocr_lines),
        }

    # ------------------------------------------------------------------
    # Stage 2: 收录判断
    # ------------------------------------------------------------------
    def run_stage2_admission(self, s1: dict[str, Any]) -> dict[str, Any]:
        creator_gate = evaluate_creator_admission(
            author=str(s1.get("author") or ""),
            creator_fans=s1.get("creator_fans"),
            whitelist_names=self._creator_whitelist,
        )
        fresh = evaluate_video_freshness(s1.get("publish_date") or None)
        is_wrong_mode, wrong_mode_reason = _is_tft_or_wrong_mode_video(
            s1["title"], s1["description"], s1["spoken_transcript"], s1["burned_in_ocr"]
        )
        is_discussion, discussion_reason = _is_discussion_or_argument_video(s1["title"])
        is_mech, mech_reason = _is_mechanism_or_trivia_video(
            s1["title"], s1["spoken_transcript"], s1["burned_in_ocr"]
        )
        is_single, single_reason = _is_single_match_commentary(
            s1["title"], s1["spoken_transcript"], s1["burned_in_ocr"], order_incomplete=False
        )
        verbal_ids, _, _, _ = self.extractor._extract_items_and_negations(
            s1["title"], f"{s1['description']}\n{s1['author_notes']}\n{s1['burned_in_ocr']}\n{s1['spoken_transcript']}"
        )
        gates = {
            "creator_admission": creator_gate,
            "freshness": fresh,
            "wrong_game_mode_rule": {"triggered": is_wrong_mode, "reason": wrong_mode_reason},
            "discussion_argument_rule": {"triggered": is_discussion, "reason": discussion_reason},
            "mechanism_or_trivia_rule": {"triggered": is_mech, "reason": mech_reason},
            "single_match_rule": {"triggered": is_single, "reason": single_reason},
            "verbal_item_count": len(verbal_ids),
        }

        if not creator_gate["admitted"]:
            return {
                "admitted": False,
                "category": f"creator_{creator_gate['status']}",
                "reason": f"博主准入拦截：{creator_gate['reason']}",
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }
        if not fresh["admitted"]:
            return {
                "admitted": False,
                "category": fresh["status"],
                "reason": fresh["reason"],
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }
        if is_wrong_mode:
            return {
                "admitted": False,
                "category": "wrong_game_mode",
                "reason": f"规则拦截：{wrong_mode_reason}",
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }
        if is_discussion:
            return {
                "admitted": False,
                "category": "discussion_or_argument",
                "reason": f"规则拦截：{discussion_reason}",
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }
        if is_mech:
            return {
                "admitted": False,
                "category": "mechanism_or_trivia",
                "reason": f"规则拦截：{mech_reason}",
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }
        if is_single:
            return {
                "admitted": False,
                "category": "single_match_commentary",
                "reason": f"规则拦截：{single_reason}",
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }
        if not verbal_ids:
            return {
                "admitted": False,
                "category": "no_verbal_items",
                "reason": "全片口播/简介/硬字幕未提及具体成装",
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }

        prompt = (
            "你是英雄联盟端游国服【海克斯大乱斗（嚎哭深渊 5v5）】视频收录审核员。"
            "本项目**只做英雄联盟端游国服海克斯大乱斗（嚎哭深渊 5v5）**，与英雄联盟手游（含符文大乱斗/LOLM/Wild Rift）、云顶之弈、金铲铲之战（TFT）、召唤师峡谷排位、2v2v2v2 斗魂竞技场等其他平台或模式无关。"
            "请仅判断该视频是否属于**值得收录的英雄联盟端游海克斯大乱斗单英雄海克斯搭配出装教学推荐**。\n"
            "【收录标准（通用规则）】：\n"
            "- 收录 (`admitted: true`, `category: \"build_guide\"`)：围绕单个英雄在英雄联盟端游海克斯大乱斗（嚎哭深渊 5v5）中的玩法，讲解英雄与海克斯符文搭配形成玩法的结构化出装教学/攻略（给出了具体成装出装顺序）。\n"
            "- 拒收 (`admitted: false`)：\n"
            "  1. `wrong_game_mode`：视频整体主体不是英雄联盟端游海克斯大乱斗（例如英雄联盟手游/符文大乱斗、云顶之弈、金铲铲之战/TFT、召唤师峡谷排位、2v2v2v2 斗魂竞技场等）。**重要反例**：必须按视频整体内容判断——如果视频主体是端游海克斯大乱斗（嚎哭深渊 5v5）出装教学，只是顺口提到「手游」「符文大乱斗」「云顶」「金铲铲」「TFT」（如类比海克斯名称或顺口调侃），**绝不能拒收**！\n"
            "  2. `discussion_or_argument`：讨论、论证、评析类视频（如「论……为什么……」「为什么……最暴力/最强」「聊聊/探讨某套路为什么强或弱」等以论证观点、分析原因或展示效果为主，而非系统教授完整成装出装顺序）。\n"
            "  3. `mechanism_or_trivia`：机制原理讲解、伤害/数值测试、冷知识科普、技能触发原理/科研演示（核心目的是讲机制/科普/测伤害，而非系统教完整出装顺序）。\n"
            "  4. `single_match_commentary`：单局实况录像、针对某一局随机抽到的海克斯做的第一人称局内解说/爽局复盘。\n"
            "  5. `multi_hero_overview`：多英雄合集/盘点/榜单。\n"
            "  6. `non_build_other`：未讲具体成装出装顺序、纯整活/娱乐。\n\n"
            f"视频标题：{s1['title']}\n"
            f"参考英雄：{s1['champion_name'] or '未知'}\n"
            f"视频简介/置顶：{s1['description'] or '无'} {s1['author_notes'] or ''}\n"
            f"全片口播转写：\n{s1['spoken_transcript'][:8000]}\n"
            f"画面硬字幕OCR：\n{s1['burned_in_ocr'][:2500] or '无'}\n\n"
            '严格输出纯 JSON：{"admitted":true,"category":"build_guide|wrong_game_mode|discussion_or_argument|mechanism_or_trivia|single_match_commentary|multi_hero_overview|non_build_other",'
            '"reason":"一句话说明判断依据","evidence_quotes":["[MM:SS] 关键原句1","[MM:SS] 关键原句2"]}'
        )
        llm_j = _call_llm_json(self.llm_config, prompt)
        if not llm_j:
            return {
                "admitted": False,
                "category": "llm_unavailable",
                "reason": "收录判断阶段 LLM 无响应",
                "evidence_quotes": [],
                "gates": gates,
                "llm_judgment": None,
            }
        admitted = bool(llm_j.get("admitted")) and str(llm_j.get("category") or "") == "build_guide"
        return {
            "admitted": admitted,
            "category": str(llm_j.get("category") or "unknown"),
            "reason": str(llm_j.get("reason") or ""),
            "evidence_quotes": [str(q).strip()[:160] for q in (llm_j.get("evidence_quotes") or []) if str(q).strip()][:4],
            "gates": gates,
            "llm_judgment": llm_j,
        }

    # ------------------------------------------------------------------
    # Stage 3: 按时间切节点（肯定/否定并存必拆分，否定仅作用于所述路线）
    # ------------------------------------------------------------------
    def run_stage3_timeline_nodes(self, s1: dict[str, Any]) -> dict[str, Any]:
        prompt = (
            "你是英雄联盟【海克斯大乱斗】视频时间轴切分专家。\n"
            "请按时间先后顺序，把下方全片带时间戳的口播转写和画面硬字幕切分成**关键信息节点**。\n"
            "【切分铁律（通用规则）】：\n"
            "1. 每个节点必须标明准确起止时间 `start_ts`、`end_ts`（格式 MM:SS，必须与 `raw_quote` 里的真实时间戳一致，严禁误填 `00:00`），以及节点类型 `node_type`（仅限：条件、符文、出装、换装、加点、节奏/过渡、反例/避坑）和 `target_route_hint`（该节点作用的路线/体系，如“AD路线”“AP路线”“全体”）。\n"
            "2. **【肯定与否定并存必拆开】**：如果同一段话里同时包含“对路线 A 成立（肯定）”和“对路线 B 不成立（否定）”（例如「如果是路线A，出X和Y没问题；但对于路线B来说不行」），**必须拆成两条独立节点**！\n"
            "   - 肯定部分标为 `出装`/`条件`（`target_route_hint` 写路线 A）；\n"
            "   - 否定部分标为 `反例/避坑`（`target_route_hint` 写路线 B），否定只作用于路线 B，绝不能把路线 A 的合法出装吞进反例！\n"
            "3. 只要博主切换了前提条件（如「没拿到某海克斯」切到「拿到某海克斯」、「7级前有X」切到「否则」），必须切出新节点。\n"
            "4. `summary` 仅作简短定位标签（18字内）；`raw_quote` 必须摘录对应带 `[MM:SS]` 原句。\n\n"
            f"视频标题：{s1['title']}\n"
            f"英雄：{s1['champion_name']}\n"
            f"简介/置顶：{s1['description'] or '无'} {s1['author_notes'] or ''}\n"
            f"全片口播转写：\n{s1['spoken_transcript'][:11000]}\n"
            f"画面硬字幕OCR：\n{s1['burned_in_ocr'][:3500] or '无'}\n\n"
            '严格输出纯 JSON：{"nodes":[{"node_id":1,"start_ts":"00:10","end_ts":"00:35","node_type":"条件|符文|出装|换装|加点|节奏/过渡|反例/避坑","target_route_hint":"适用路线或体系","summary":"简短定位标签","raw_quote":"[00:10] 原文关键句"}]}'
        )
        res = _call_llm_json(self.llm_config, prompt)
        nodes_out: list[dict[str, Any]] = []
        for idx, n in enumerate((res or {}).get("nodes") or [], start=1):
            if not isinstance(n, dict):
                continue
            raw_q = str(n.get("raw_quote") or "").strip()[:200]
            st = str(n.get("start_ts") or "").strip()
            ed = str(n.get("end_ts") or st).strip()
            st_sec = _ts_to_sec(st)
            ed_sec = _ts_to_sec(ed)
            m_qts = _TS_INLINE_RE.search(raw_q)
            if m_qts:
                q_sec = int(m_qts.group(1)) * 60 + int(m_qts.group(2))
                if (st_sec <= 0 and q_sec > 15) or (ed_sec > 0 and st_sec == 0 and ed_sec - q_sec < 60 and q_sec > 15):
                    st_sec = q_sec
                    st = _sec_to_ts(st_sec)
            if ed_sec < st_sec:
                ed_sec = st_sec
                ed = st
            nodes_out.append({
                "node_id": int(n.get("node_id") or idx),
                "start_ts": st or "00:00",
                "end_ts": ed or st or "00:00",
                "start_sec": max(0, st_sec),
                "end_sec": max(0, ed_sec),
                "node_type": str(n.get("node_type") or "出装").strip(),
                "target_route_hint": str(n.get("target_route_hint") or "").strip()[:30],
                "summary": str(n.get("summary") or "").strip()[:60],
                "raw_quote": raw_q,
            })
        return {"node_count": len(nodes_out), "nodes": nodes_out}

    # ------------------------------------------------------------------
    # Stage 4: 列方案目录（仅用于定位）
    # ------------------------------------------------------------------
    def run_stage4_route_catalog(self, s1: dict[str, Any], s3: dict[str, Any]) -> dict[str, Any]:
        nodes_text = "\n".join(
            f"- 节点#{n['node_id']} [{n['start_ts']}-{n['end_ts']}] ({n['node_type']}|对象:{n.get('target_route_hint') or '未标'}) {n['summary']} | {n['raw_quote']}"
            for n in (s3.get("nodes") or [])
        )
        prompt = (
            "你是英雄联盟【海克斯大乱斗】出装方案目录整理专家。\n"
            "请结合下方时间节点，列出该视频中讲解的**每一套有明确出装内容的方案目录**。\n"
            "【重要原则（通用规则）】：\n"
            "1. **目录只用于定位，不要展开具体装备清单！** 每套只需给出：`route_id`、`title`、`condition_summary`、`has_conditional_order`、`time_ranges`、`node_ids`。\n"
            "2. **精准关联时间段（含父级前提节点）**：每套方案的 `time_ranges` 必须精确覆盖**真正讲该套出装的节点**！如果某条分支在某段话里被肯定了具体装备，必须把讲出装的时间点收入 `time_ranges`；如果多条子路线共享同一个前导前提节点（例如先交代「拿到A或B海克斯下的出装」，随后分讲子路线1和子路线2），**必须把该前导前提节点的时间段也一并纳入每条子路线的 `time_ranges` 和 `node_ids`**，确保单套提取能直接读到必需符文原文。\n"
            "3. **拆套与合并边界（严防单格换装误拆卡）**：\n"
            "   - **严禁因单格换装/尾件选择单独拆卡**：只影响某 1 个装备格的条件替换或收尾选择（例如「第4件求容错换X」「最后一件有某海克斯或想达某效果选Y，否则选Z」），必须并入已有方案的同格二选一或换装项，**不要单独列成一套新方案**！\n"
            "   - **必须分开列出**：装备先后顺序不同、核心海克斯前提不同或伤害体系不同的路线（如「无某海克斯AP」「有某海克斯AP」「有某海克斯AD」，或「前期有X先做A→B→C」vs「无X先做C→B→A」），必须分开保留（即使某条支线只提了 2 件装备也要列入目录）。\n"
            "   - 纯优缺点点评、未讲任何装备的段落不要单独列成一套出装方案。\n\n"
            f"视频标题：{s1['title']}\n"
            f"英雄：{s1['champion_name']}\n"
            f"时间轴节点：\n{nodes_text}\n\n"
            '严格输出纯 JSON：{"route_count":2,"routes":[{"route_id":1,"title":"方案简短标题","condition_summary":"触发条件(仅用于定位)","has_conditional_order":false,"time_ranges":["01:15-01:55"],"node_ids":[3,4]}]}'
        )
        res = _call_llm_json(self.llm_config, prompt)
        routes_out: list[dict[str, Any]] = []
        for idx, r in enumerate((res or {}).get("routes") or [], start=1):
            if not isinstance(r, dict):
                continue
            tr_list = [str(t).strip() for t in (r.get("time_ranges") or []) if str(t).strip()]
            nids = [int(x) for x in (r.get("node_ids") or []) if str(x).isdigit()]
            routes_out.append({
                "route_id": int(r.get("route_id") or idx),
                "title": str(r.get("title") or "").strip()[:40],
                "condition_summary": str(r.get("condition_summary") or "").strip()[:100],
                "has_conditional_order": bool(r.get("has_conditional_order")),
                "time_ranges": tr_list,
                "node_ids": nids,
            })
        return {"route_count": len(routes_out), "routes": routes_out}

    # ------------------------------------------------------------------
    # Stage 5 helper: Normalize & validate a single route's LLM output
    # ------------------------------------------------------------------
    def _validate_route_payload(
        self,
        s1: dict[str, Any],
        route: dict[str, Any],
        raw_out: dict[str, Any],
        total_catalog_routes: int,
    ) -> dict[str, Any]:
        tr_list = route.get("time_ranges") or []
        resolved_items: list[dict[str, Any]] = []
        item_errors: list[str] = []
        seen_iids: set[str] = set()
        for it in (raw_out.get("core_items") or []):
            if not isinstance(it, dict):
                continue
            raw_nm = str(it.get("name") or "").strip()
            if not raw_nm:
                continue
            iid, std_nm, st = self.extractor.resolve_item_strict(raw_nm, video_id=s1["video_id"])
            if iid in _STARTER_GUARDIAN_ITEMS:
                continue
            if st == "ambiguous":
                item_errors.append(f"同音/拼音歧义拒收:{std_nm}")
                continue
            if st == "unrecognized" or not iid or not is_item_available_in_aram_mayhem(self.store.items.get(iid)):
                item_errors.append(f"无法解析装备:{raw_nm}({st})")
                continue
            if iid in seen_iids:
                continue
            seen_iids.add(iid)
            resolved_items.append({
                "slot": len(resolved_items) + 1,
                "itemId": iid,
                "name": std_nm,
                "raw_name": raw_nm,
                "resolve_status": st,
                "ts": str(it.get("ts") or "").strip(),
                "quote": str(it.get("quote") or "").strip()[:160],
            })

        resolved_groups: list[list[dict[str, str]]] = []
        flat_augs: list[str] = []
        aug_errors: list[str] = []
        for grp in (raw_out.get("required_augment_groups") or []):
            grp_list = grp if isinstance(grp, list) else [grp]
            clean_g: list[dict[str, str]] = []
            for a_obj in grp_list:
                if isinstance(a_obj, dict):
                    raw_a = str(a_obj.get("name") or "").strip()
                    ts_a = str(a_obj.get("ts") or "").strip()
                    q_a = str(a_obj.get("quote") or "").strip()[:160]
                else:
                    raw_a, ts_a, q_a = str(a_obj or "").strip(), "", ""
                if not raw_a:
                    continue
                std_a = self._resolve_aug_name(raw_a)
                if not std_a:
                    aug_errors.append(f"依赖当前版本已移除或不存在的海克斯:{raw_a}")
                    continue
                if not any(x["name"] == std_a for x in clean_g):
                    clean_g.append({"name": std_a, "ts": ts_a, "quote": q_a})
                if std_a not in flat_augs:
                    flat_augs.append(std_a)
            if clean_g:
                resolved_groups.append(clean_g)

        for rem_a in (raw_out.get("removed_or_unknown_augments") or []):
            raw_rem = str(rem_a.get("name") if isinstance(rem_a, dict) else rem_a or "").strip()
            if raw_rem and not self._resolve_aug_name(raw_rem):
                msg = f"依赖当前版本已移除或不存在的海克斯:{raw_rem}"
                if msg not in aug_errors:
                    aug_errors.append(msg)

        group_names_only = [[x["name"] for x in g] for g in resolved_groups]
        aug_cond_text = _format_augment_groups_text(group_names_only, flat_augs)

        rc_obj = raw_out.get("route_condition") if isinstance(raw_out.get("route_condition"), dict) else {"text": str(raw_out.get("route_condition") or "")}
        route_cond_text = str(rc_obj.get("text") or "").strip()
        if route_cond_text and not re.search(r"(?:没拿到|未拿到|没有|未获得|无)", route_cond_text):
            for slang_k, canon_nm in AUGMENT_SLANG_TO_NAME.items():
                if canon_nm not in self.extractor._valid_aug_names and (
                    (len(slang_k) >= 2 and slang_k in route_cond_text) or (len(canon_nm) >= 2 and canon_nm in route_cond_text)
                ):
                    msg = f"依赖当前版本已移除或不存在的海克斯:{canon_nm}"
                    if msg not in aug_errors:
                        aug_errors.append(msg)
        is_univ = bool(raw_out.get("is_universal_route")) and not route_cond_text and not flat_augs

        # Rule 2: 二选一严格按装备名挂到对应格子（先按 primary itemId 定位，绝不盲信 LLM 的 slot_index）
        slot_choices: list[dict[str, Any]] = []
        seen_choice_pairs: set[tuple[int, str]] = set()
        for ch in (raw_out.get("core_slot_choices") or []):
            if not isinstance(ch, dict):
                continue
            p_raw = str(ch.get("primary") or "").strip()
            a_raw = str(ch.get("alt") or "").strip()
            p_iid, p_std, p_st = self.extractor.resolve_item_strict(p_raw, video_id=s1["video_id"])
            a_iid, a_std, a_st = self.extractor.resolve_item_strict(a_raw, video_id=s1["video_id"])
            if a_st == "ambiguous":
                item_errors.append(f"二选一备选装备歧义:{a_std}")
                continue
            if not a_iid or a_st == "unrecognized":
                continue
            sidx = -1
            if p_iid and p_st not in ("ambiguous", "unrecognized"):
                for k, ri in enumerate(resolved_items):
                    if ri["itemId"] == p_iid:
                        sidx = k
                        break
            if sidx < 0 and not p_raw:
                raw_si = str(ch.get("slot_index", "")).strip()
                if raw_si.isdigit():
                    cand_i = int(raw_si)
                    if 0 <= cand_i < len(resolved_items):
                        sidx = cand_i
            if 0 <= sidx < len(resolved_items) and a_iid != resolved_items[sidx]["itemId"]:
                if (sidx, a_iid) not in seen_choice_pairs:
                    seen_choice_pairs.add((sidx, a_iid))
                    slot_choices.append({
                        "slotIndex": sidx,
                        "slot": sidx + 1,
                        "primaryItemId": resolved_items[sidx]["itemId"],
                        "primaryName": resolved_items[sidx]["name"],
                        "altItemId": a_iid,
                        "altName": a_std,
                        "condition": str(ch.get("condition") or "").strip()[:100],
                        "ts": str(ch.get("ts") or "").strip(),
                        "quote": str(ch.get("quote") or "").strip()[:160],
                    })

        # Situational options + mirror explicit replaceItem to core_slot_choices by item name
        sit_opts: list[dict[str, Any]] = []
        for so in (raw_out.get("situational_options") or []):
            if not isinstance(so, dict):
                continue
            s_iid, s_std, s_st = self.extractor.resolve_item_strict(str(so.get("item") or ""), video_id=s1["video_id"])
            if s_st == "ambiguous":
                item_errors.append(f"换装装备歧义:{s_std}")
                continue
            if not s_iid or s_st == "unrecognized" or s_iid in _STARTER_GUARDIAN_ITEMS:
                continue
            rep_raw = str(so.get("replace_item") or "").strip()
            rep_iid, rep_std, rep_st = ("", "", "")
            if rep_raw:
                rep_iid, rep_std, rep_st = self.extractor.resolve_item_strict(rep_raw, video_id=s1["video_id"])
            so_entry = {
                "itemId": s_iid,
                "name": s_std,
                "replaceItem": (rep_std if rep_iid else rep_raw),
                "triggerType": str(so.get("trigger_type") or "enemy").strip(),
                "condition": str(so.get("condition") or "").strip()[:100],
                "ts": str(so.get("ts") or "").strip(),
                "quote": str(so.get("quote") or "").strip()[:160],
            }
            sit_opts.append(so_entry)
            if rep_iid and rep_st not in ("ambiguous", "unrecognized"):
                for k, ri in enumerate(resolved_items):
                    if ri["itemId"] == rep_iid and s_iid != rep_iid and (k, s_iid) not in seen_choice_pairs:
                        seen_choice_pairs.add((k, s_iid))
                        slot_choices.append({
                            "slotIndex": k,
                            "slot": k + 1,
                            "primaryItemId": ri["itemId"],
                            "primaryName": ri["name"],
                            "altItemId": s_iid,
                            "altName": s_std,
                            "condition": so_entry["condition"],
                            "ts": so_entry["ts"],
                            "quote": so_entry["quote"],
                        })
                        break

        # Rule 7: 条件分支显示完整顺序，若后段装备相同则自动接上共享尾部
        cond_orders: list[dict[str, Any]] = []
        for co in (raw_out.get("conditional_build_orders") or []):
            if not isinstance(co, dict):
                continue
            c_txt = str(co.get("condition") or "").strip()
            c_items_out: list[dict[str, str]] = []
            c_seen: set[str] = set()
            for ci in (co.get("items") or []):
                ci_nm = str(ci.get("name") if isinstance(ci, dict) else ci or "").strip()
                ci_ts = str(ci.get("ts") if isinstance(ci, dict) else "" or "").strip()
                ci_iid, ci_std, ci_st = self.extractor.resolve_item_strict(ci_nm, video_id=s1["video_id"])
                if ci_iid and ci_st not in ("ambiguous", "unrecognized") and ci_iid not in _STARTER_GUARDIAN_ITEMS and ci_iid not in c_seen:
                    c_seen.add(ci_iid)
                    c_items_out.append({"itemId": ci_iid, "name": ci_std, "ts": ci_ts})
            if c_items_out and len(c_items_out) < len(resolved_items):
                last_overlap = -1
                for idx, core_it in enumerate(resolved_items):
                    if core_it["itemId"] in c_seen:
                        last_overlap = idx
                if last_overlap >= 0:
                    for tail_it in resolved_items[last_overlap + 1:]:
                        if tail_it["itemId"] not in c_seen:
                            c_seen.add(tail_it["itemId"])
                            c_items_out.append({
                                "itemId": tail_it["itemId"],
                                "name": tail_it["name"],
                                "ts": tail_it["ts"],
                            })
            if c_txt and len(c_items_out) >= 2:
                cond_orders.append({
                    "condition": c_txt,
                    "items": c_items_out,
                    "quote": str(co.get("quote") or "").strip()[:160],
                })

        sk_obj = raw_out.get("skill_order") if isinstance(raw_out.get("skill_order"), dict) else {"order": str(raw_out.get("skill_order") or "")}
        st_obj = raw_out.get("core_stage_note") if isinstance(raw_out.get("core_stage_note"), dict) else {"note": str(raw_out.get("core_stage_note") or "")}

        # Rule 5: 少于 3 件门禁升级——同视频是多路线教学且该路线有明确条件时，保留并标“出装不完整”
        status = "passed"
        reason = ""
        build_incomplete = False
        build_incomplete_note = ""
        has_explicit_cond = bool(flat_augs or route_cond_text)
        if item_errors or aug_errors:
            status = "rejected"
            reason = "；".join(item_errors + aug_errors)
        elif len(resolved_items) == 0:
            status = "isolated_short_build"
            reason = "未提取到有效固定成装（0件），单独隔离"
        elif len(resolved_items) < MIN_FIXED_CORE_ITEMS:
            if total_catalog_routes >= 2 and has_explicit_cond:
                status = "passed"
                build_incomplete = True
                build_incomplete_note = f"出装不完整（原视频仅明确说明前{len(resolved_items)}件：{' → '.join(x['name'] for x in resolved_items)}）"
            else:
                status = "isolated_short_build"
                reason = f"固定装备少于{MIN_FIXED_CORE_ITEMS}件（仅{len(resolved_items)}件：{' → '.join(x['name'] for x in resolved_items)}），单独隔离"

        return {
            "route_id": route["route_id"],
            "catalog_title": route["title"],
            "style_title": str(raw_out.get("style_title") or route["title"]).strip(),
            "time_range": str(raw_out.get("time_range") or (", ".join(tr_list))).strip(),
            "status": status,
            "reason": reason,
            "build_incomplete": build_incomplete,
            "build_incomplete_note": build_incomplete_note,
            "required_augment_groups": resolved_groups,
            "required_augment_groups_names": group_names_only,
            "augment_condition_text": aug_cond_text,
            "route_condition": {
                "text": route_cond_text,
                "ts": str(rc_obj.get("ts") or "").strip(),
                "quote": str(rc_obj.get("quote") or "").strip()[:160],
            },
            "is_universal_route": is_univ,
            "core_items": resolved_items,
            "core_slot_choices": slot_choices,
            "conditional_build_orders": cond_orders,
            "situational_options": sit_opts,
            "skill_order": {
                "order": str(sk_obj.get("order") or "").strip(),
                "ts": str(sk_obj.get("ts") or "").strip(),
                "quote": str(sk_obj.get("quote") or "").strip()[:160],
            },
            "core_stage_note": {
                "note": str(st_obj.get("note") or "").strip(),
                "ts": str(st_obj.get("ts") or "").strip(),
                "quote": str(st_obj.get("quote") or "").strip()[:160],
            },
        }

    # ------------------------------------------------------------------
    # Stage 5: 逐套从原文和对应画面提取
    # ------------------------------------------------------------------
    def _extract_single_route_from_source(
        self,
        s1: dict[str, Any],
        route: dict[str, Any],
        total_catalog_routes: int,
        audit_feedback: str = "",
        use_full_transcript: bool = False,
    ) -> dict[str, Any]:
        tr_list = route.get("time_ranges") or []
        if use_full_transcript or not tr_list:
            sliced_spoken = s1["spoken_transcript"][:11000]
            sliced_ocr = s1["burned_in_ocr"][:3500]
        else:
            sliced_spoken = _slice_lines_by_ranges(s1["spoken_lines"], tr_list, pad_sec=22)
            sliced_ocr = _slice_lines_by_ranges(s1["ocr_lines"], tr_list, pad_sec=22)
        vis_pasted_s = "、".join(s1.get("pasted_item_names") or []) or "无"

        repair_blk = ""
        if audit_feedback:
            repair_blk = (
                f"\n【回查复核指令（仅此一轮，必须回到下方原文核实后再修改，原文没有的严禁编造）】：\n{audit_feedback}\n"
            )

        prompt = (
            "你是英雄联盟【海克斯大乱斗】单套路原文证据提取专家。\n"
            "现在请你**只针对下面定位的这 1 套方案**，直接从【对应原文口播】和【对应画面硬字幕OCR】中精确提取该套路的结构化数据。\n"
            "【绝对铁律（通用规则）】：\n"
            "1. **目录仅用于定位！** 每一件装备、出装顺序、必需符文、换装条件、条件顺序、加点，都必须直接来自下方原文和画面，且**每条必须附带原文 `[MM:SS]` 时间戳和原句**！原文没提的严禁脑补！\n"
            "2. **严格区分「任一即可(OR)」与「同时必需(AND)」，正向海克斯前提必入 `required_augment_groups`**：\n"
            "   - `required_augment_groups` 是二维数组：外层 = AND（同时必需），内层 = OR（任一即可）。\n"
            "   - 例如「拿到A或者B」→ 把 A 和 B 放在**同一个内层数组**里！\n"
            "   - **软件依赖 `required_augment_groups` 匹配符文**：只要该路线（或其所属父级前提）是**正向要求**拿到某海克斯（或 A/B 任一），即使该支线只有 2 件装备，也**必须**把标准海克斯名写入 `required_augment_groups`，严禁只写在 `route_condition` 而把 `required_augment_groups` 留空 `[]`！\n"
            "   - 只有前提明确是「没拿到某海克斯时」（否定前提）→ `required_augment_groups` 才留空 `[]`，把前提填入 `route_condition`，且 `is_universal_route` 必须为 `false`！\n"
            "   - **当前版本海克斯校验（严禁掩盖已移除海克斯）**：如果该套路正向依赖某个原视频点名的海克斯，而该海克斯**不在下方【合法海克斯白名单】中**（属于当前版本已移除的旧海克斯），**严禁悄悄丢弃或把 `required_augment_groups` 留空**！必须把该海克斯原名如实写入 `required_augment_groups` 或 `removed_or_unknown_augments`，交由程序按当前版本清单拒收。\n"
            "3. **装备顺序、同格二选一与条件完整顺序**：\n"
            "   - `core_items` 严格按口播报出的先后顺序排列（只放成装，出门守护者装和过渡散件写入 `core_stage_note`），每件必须附 `ts` 和 `quote`。\n"
            "   - **同格二选一必须入格**：如果原文明确说“第 N 件（或最后一件/第五六件）在装备 A 和装备 B 之间二选一”（如“选先出A还是先出B”），必须把主选 A 放进 `core_items` 对应格，同时把 `{\"primary\": A, \"alt\": B, \"condition\": ..., \"ts\": ..., \"quote\": ...}` 写入 `core_slot_choices`（**系统会按 `primary` 装备名精确挂到对应格子**）。\n"
            "   - **条件分支必须写完整顺序**：如果存在按条件分叉的不同出装顺序（如前期拿到某海克斯先做 A→B→C，没拿到先做 C→B→A，后续第 4~6 件相同），`conditional_build_orders` 的每条分支都**必须接上相同的后续装备，写出完整 1~6 件顺序**，不能只写前三件！\n"
            "   - 如果某条支线原文只讲了 2 件装备，就如实只输出 2 件，**严禁编造第 3 件**！\n"
            "4. **ASR 同音字与通用别名还原**：口播转写可能存在同音错字或黑话（魔切/摩切=魔宗，大天使/炽天使=大天使之杖，巫妖=巫妖之祸，盾书/盾叔=毁坏仪式，法穿/法穿棒=虚空之杖，大帽/帽子=灭世者的死亡之帽，吸蓝刀/西兰刀=夺萃之镰，无尽=无尽之刃，绿叉=幻影之舞，荒野箭=育恩塔尔荒野箭，电刀=斯塔缇克电刃，纳什=纳什之牙）。请严格对照【合法成装白名单】输出标准名或原始词交由程序拼音校验（有歧义会自动拒收，绝不瞎猜）。\n"
            "5. **加点**：原文或画面明确讲了才填 `skill_order`，没讲必须留空 `\"\"`。\n"
            f"{repair_blk}\n"
            f"定位目标方案：#{route['route_id']} {route['title']}（条件定位：{route['condition_summary']} | 时间段：{', '.join(tr_list) or '全片'}）\n"
            f"英雄：{s1['champion_name']} | 标题：{s1['title']}\n"
            f"简介/置顶：{s1['description'] or '无'} {s1['author_notes'] or ''}\n"
            f"【对应原文口播】：\n{sliced_spoken}\n\n"
            f"【对应画面硬字幕OCR】：\n{sliced_ocr or '无'}\n"
            f"【画面贴图装备】：{vis_pasted_s}\n\n"
            f"【合法海克斯白名单】：{', '.join(self._valid_augs_list)}\n"
            f"【合法成装白名单】：{', '.join(self._valid_items_list)}\n\n"
            '严格输出纯 JSON：{"style_title":"简明标题(14字内)","time_range":"01:15-01:55",'
            '"required_augment_groups":[[{"name":"标准海克斯名","ts":"02:10","quote":"[02:10] 原句"}]],'
            '"removed_or_unknown_augments":[],'
            '"optional_augments":[{"name":"适配海克斯名","ts":"03:00","quote":"[03:00] 原句"}],'
            '"route_condition":{"text":"无必需符文但有前提时填(无则空串)","ts":"01:15","quote":"[01:15] 原句"},'
            '"is_universal_route":false,'
            '"core_items":[{"slot":1,"name":"标准成装名","ts":"01:20","quote":"[01:20] 原句"}],'
            '"core_slot_choices":[{"primary":"标准名A(必须与core_items中一致)","alt":"标准名B","condition":"原句条件","ts":"01:45","quote":"[01:45] 原句"}],'
            '"conditional_build_orders":[{"condition":"分支条件","items":[{"name":"第1件","ts":"00:10"},{"name":"第2件","ts":"00:15"}],"quote":"[00:10] 原句"}],'
            '"situational_options":[{"item":"换装标准名","replace_item":"替换哪件(无则空串)","trigger_type":"augment|enemy|stage","condition":"触发条件","ts":"02:40","quote":"[02:40] 原句"}],'
            '"skill_order":{"order":"主Q副E或空串","ts":"","quote":""},'
            '"core_stage_note":{"note":"出门装/散件/卖鞋/节奏说明或空串","ts":"","quote":""}}'
        )
        raw_out = _call_llm_json(self.llm_config, prompt)
        if not raw_out:
            return {
                "route_id": route["route_id"],
                "catalog_title": route["title"],
                "style_title": route["title"],
                "time_range": ", ".join(tr_list),
                "status": "rejected",
                "reason": "单套路提取 LLM 无响应",
                "build_incomplete": False,
                "build_incomplete_note": "",
                "required_augment_groups": [],
                "required_augment_groups_names": [],
                "augment_condition_text": "",
                "route_condition": {"text": "", "ts": "", "quote": ""},
                "is_universal_route": False,
                "core_items": [],
                "core_slot_choices": [],
                "conditional_build_orders": [],
                "situational_options": [],
                "skill_order": {"order": "", "ts": "", "quote": ""},
                "core_stage_note": {"note": "", "ts": "", "quote": ""},
            }
        return self._validate_route_payload(s1, route, raw_out, total_catalog_routes)

    def _summarize_stage5(self, routes: list[dict[str, Any]], total_catalog_routes: int) -> dict[str, Any]:
        passed = [r for r in routes if r["status"] == "passed"]
        incomplete_passed = [r for r in passed if r.get("build_incomplete")]
        isolated = [r for r in routes if str(r["status"]).startswith("isolated")]
        rejected = [r for r in routes if r["status"] == "rejected"]
        return {
            "total_catalog_routes": total_catalog_routes,
            "passed_count": len(passed),
            "incomplete_passed_count": len(incomplete_passed),
            "isolated_count": len(isolated),
            "rejected_count": len(rejected),
            "routes": routes,
        }

    def run_stage5_route_extractions(self, s1: dict[str, Any], s4: dict[str, Any]) -> dict[str, Any]:
        cat_routes = s4.get("routes") or []
        results = [
            self._extract_single_route_from_source(s1, route, total_catalog_routes=len(cat_routes))
            for route in cat_routes
        ]
        return self._summarize_stage5(results, len(cat_routes))

    # ------------------------------------------------------------------
    # Stage 6 helper: Programmatic duplicate-route detection
    # ------------------------------------------------------------------
    @staticmethod
    def detect_duplicate_routes(routes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Detect redundant routes that only vary a single slot already covered by an earlier route's
        slot choices / situational options (or are exact duplicates), while NEVER flagging routes
        that differ in build order or route-level augment prerequisites.
        """
        passed = [r for r in (routes or []) if r.get("status") == "passed" and (r.get("core_items") or [])]
        duplicates: list[dict[str, Any]] = []
        already_flagged: set[int] = set()

        def _norm_aug_sig(r: dict[str, Any]) -> tuple[tuple[str, ...], ...]:
            groups = r.get("required_augment_groups_names") or []
            return tuple(sorted(tuple(sorted(str(a) for a in g if a)) for g in groups if g))

        def _covered_alt_ids(r: dict[str, Any]) -> dict[int, set[str]]:
            """Map 1-based slot -> set of alternative itemIds covered by slot choices or situational options."""
            slot_by_iid = {str(it.get("itemId") or ""): int(it.get("slot") or 0) for it in (r.get("core_items") or [])}
            slot_by_name = {str(it.get("name") or ""): int(it.get("slot") or 0) for it in (r.get("core_items") or [])}
            cov: dict[int, set[str]] = {}
            for sc in (r.get("core_slot_choices") or []):
                sl = int(sc.get("slot") or 0)
                alt_id = str(sc.get("altItemId") or "")
                if sl > 0 and alt_id:
                    cov.setdefault(sl, set()).add(alt_id)
            for so in (r.get("situational_options") or []):
                rep = str(so.get("replaceItem") or "")
                alt_id = str(so.get("itemId") or "")
                sl = slot_by_name.get(rep) or slot_by_iid.get(rep) or 0
                if sl > 0 and alt_id:
                    cov.setdefault(sl, set()).add(alt_id)
            return cov

        for i in range(len(passed)):
            r1 = passed[i]
            rid1 = int(r1.get("route_id") or (i + 1))
            if rid1 in already_flagged:
                continue
            ids1 = [str(it.get("itemId") or "") for it in (r1.get("core_items") or [])]
            aug1 = _norm_aug_sig(r1)
            cov1 = _covered_alt_ids(r1)
            for j in range(i + 1, len(passed)):
                r2 = passed[j]
                rid2 = int(r2.get("route_id") or (j + 1))
                if rid2 in already_flagged:
                    continue
                ids2 = [str(it.get("itemId") or "") for it in (r2.get("core_items") or [])]
                aug2 = _norm_aug_sig(r2)

                # Must have same length to be a slot-aligned duplicate; different build order is NEVER duplicate
                if len(ids1) != len(ids2) or len(ids1) < 2:
                    continue
                diff_positions = [k for k in range(len(ids1)) if ids1[k] != ids2[k]]

                # Case A: Exact same core_items order AND exact same augment prerequisite
                if len(diff_positions) == 0 and aug1 == aug2:
                    already_flagged.add(rid2)
                    duplicates.append({
                        "route_id": rid2,
                        "duplicate_of_route_id": rid1,
                        "reason": f"与路线#{rid1}（{r1.get('style_title')}）核心出装顺序与符文前提完全一致，属于重复卡",
                    })
                    continue

                # Case B: Single-slot difference where the differing item is already covered by r1's
                # core_slot_choices / situational_options at that exact slot (all other slots identical in order)
                if len(diff_positions) == 1:
                    diff_k = diff_positions[0]
                    slot_1based = diff_k + 1
                    alt_iid = ids2[diff_k]
                    if alt_iid in cov1.get(slot_1based, set()):
                        diff_name = next((it.get("name") for it in r2["core_items"] if str(it.get("itemId")) == alt_iid), alt_iid)
                        already_flagged.add(rid2)
                        duplicates.append({
                            "route_id": rid2,
                            "duplicate_of_route_id": rid1,
                            "reason": f"仅第{slot_1based}格替换为「{diff_name}」，其余出装顺序与路线#{rid1}（{r1.get('style_title')}）完全一致，且该替换已并入路线#{rid1}第{slot_1based}格二选一，属于重复拆卡",
                        })
        return duplicates

    @staticmethod
    def _is_confirmed_duplicate_issue(it: Any) -> bool:
        """仅当 LLM 明确判定为重复卡时返回 True；若结论为“不重复/应分开保留”或 is_duplicate=False，绝不隔离。"""
        if not isinstance(it, dict):
            return False
        if not str(it.get("route_id", "")).isdigit():
            return False
        if it.get("is_duplicate") is False:
            return False
        issue_txt = str(it.get("issue") or it.get("reason") or "").strip()
        if issue_txt and _NON_DUPLICATE_CONCLUSION_RE.search(issue_txt):
            return False
        return True

    # ------------------------------------------------------------------
    # Stage 6: 回查遗漏与重复卡检查（只报真实成装/顺序/二选一/条件/分支/重复问题）
    # ------------------------------------------------------------------
    def run_stage6_omission_audit(
        self,
        s1: dict[str, Any],
        s4: dict[str, Any],
        s5: dict[str, Any],
    ) -> dict[str, Any]:
        discrepancies: list[str] = []
        cat_n = len(s4.get("routes") or [])
        pass_n = int(s5.get("passed_count") or 0)
        iso_n = int(s5.get("isolated_count") or 0)
        rej_n = int(s5.get("rejected_count") or 0)
        inc_n = int(s5.get("incomplete_passed_count") or 0)
        if cat_n != pass_n or inc_n > 0:
            discrepancies.append(
                f"目录规划 {cat_n} 套，通过 {pass_n} 套（其中标“出装不完整”保留 {inc_n} 套），隔离 {iso_n} 套，拒收 {rej_n} 套"
            )
            for r in (s5.get("routes") or []):
                if r["status"] != "passed":
                    discrepancies.append(f"路线#{r['route_id']} {r['style_title']} [{r['status']}]: {r['reason']}")
                elif r.get("build_incomplete"):
                    discrepancies.append(f"路线#{r['route_id']} {r['style_title']} [保留·出装不完整]: {r['build_incomplete_note']}")

        missing_ts: list[str] = []
        for r in (s5.get("routes") or []):
            for it in (r.get("core_items") or []):
                if not it.get("ts"):
                    missing_ts.append(f"路线#{r['route_id']} 装备[{it['name']}]缺时间戳")
            for g in (r.get("required_augment_groups") or []):
                for a in g:
                    if not a.get("ts"):
                        missing_ts.append(f"路线#{r['route_id']} 符文[{a['name']}]缺时间戳")

        programmatic_dups = self.detect_duplicate_routes(s5.get("routes") or [])
        programmatic_aug_issues: list[dict[str, Any]] = []
        for r in (s5.get("routes") or []):
            if r.get("status") != "passed":
                continue
            if r.get("required_augment_groups_names"):
                continue
            rc_txt = str((r.get("route_condition") or {}).get("text") or "").strip()
            if not rc_txt:
                continue
            # Check for positive augment requirement in route_condition while required_augment_groups is empty
            has_pos_kw = bool(re.search(r"(?:拿到|拥有|获得|有.{0,8}(?:海克斯|符文)|(?:海克斯|符文))", rc_txt))
            has_neg_kw = bool(re.search(r"(?:没拿到|未拿到|没有|未获得|无.{0,8}(?:海克斯|符文)|缺.{0,6}(?:海克斯|符文))", rc_txt))
            if has_pos_kw and not has_neg_kw:
                programmatic_aug_issues.append({
                    "route_id": int(r["route_id"]),
                    "issue": f"该路线前提描述包含正向海克斯条件（{rc_txt}），但 required_augment_groups 为空 []，软件无法按符文匹配；请回全片原文（含前导前提段落）核实对应标准海克斯名并填入 required_augment_groups（任一即可用内层数组表示）。",
                })

        compact_s5 = []
        for r in (s5.get("routes") or []):
            compact_s5.append({
                "route_id": r["route_id"],
                "style_title": r["style_title"],
                "status": r["status"],
                "build_incomplete": bool(r.get("build_incomplete")),
                "required_augment_groups": r.get("required_augment_groups_names") or [],
                "augment_condition": r.get("augment_condition_text") or "",
                "route_condition": (r.get("route_condition") or {}).get("text") or "",
                "core_items": [f"格{x['slot']}:{x['name']}@{x['ts']}" for x in (r.get("core_items") or [])],
                "core_slot_choices": [f"格{c['slot']}:{c['primaryName']}/{c['altName']}({c['condition']})" for c in (r.get("core_slot_choices") or [])],
                "conditional_build_orders": [
                    f"{co['condition']}: {'→'.join(i['name'] for i in co['items'])}"
                    for co in (r.get("conditional_build_orders") or [])
                ],
                "situational_options": [f"{s['name']}(换{s['replaceItem'] or '补'}|{s['condition']})" for s in (r.get("situational_options") or [])],
                "core_stage_note": (r.get("core_stage_note") or {}).get("note") or "",
                "skill_order": (r.get("skill_order") or {}).get("order") or "",
            })

        prompt = (
            "你是英雄联盟【海克斯大乱斗】提取质量回查审计员。\n"
            "请把【Stage 5 提取产出】与【全片原文口播 + 硬字幕】逐句核对，检查是否存在**实质性遗漏、错误或重复卡**：\n"
            "1. 遗漏了某条视频明确给出装备的路线（`missing_routes`）；\n"
            "2. 某套路线遗漏了口播明确提到的**成装**（含 ASR 同音词对应的成装）、或成装顺序与原句不符（`item_order_issues`）；\n"
            "3. 必需符文的「或(OR)」被错写成「且(AND)」，或路线是**正向海克斯前提**（如「拿到A或B」）却未把标准海克斯名填入 `required_augment_groups`（仍为空数组 `[]`）（`augment_condition_issues`）；\n"
            "4. 同格二选一错绑了格子/遗漏同格二选一、条件出装分支未写完整后续顺序、或遗漏明确换装/加点（`branch_swap_skill_issues`）；\n"
            "5. **重复卡检查（`duplicate_route_issues`）**：若某套路线与前面已有路线相比，只改变了某 1 个格子的单格换装/尾件选择（且已在已有路线的同格二选一里覆盖），没有改变整体出装顺序或核心符文前提，必须标为重复卡（`is_duplicate: true`）；**反之**，只要装备顺序不同或核心符文前提不同，必须分开保留，**严禁将结论为“不重复/应分开保留”的路线写入 `duplicate_route_issues`（必须留空 `[]`）**！\n"
            "【审计边界（严禁误报）】：\n"
            "- 出门装（守护者之刃/战锤/法球/号角、女神之泪）和前期过渡散件（爆裂魔杖、长剑等）只需写在 `core_stage_note` 中，**不属于** `core_items` 遗漏！\n"
            "- 某条支线原视频本就只讲了 2 件装备且已标 `build_incomplete: true` 如实保留的，**不属于**遗漏！\n"
            "- 核对顺序时必须先核对槽位序号（如格3在格4前、格4在格5前），不要把与原句一致的顺序误判为“相反”。\n"
            "- 否定前提（如「没拿到某海克斯时」）的 `required_augment_groups` 本就应为空 `[]`，只要 `route_condition` 写了前提就不属于遗漏。\n"
            "- 如果没有实质性问题，对应数组必须返回 `[]` 且 `audit_pass: true`。\n\n"
            f"全片口播转写：\n{s1['spoken_transcript'][:10000]}\n"
            f"画面硬字幕OCR：\n{s1['burned_in_ocr'][:3000] or '无'}\n\n"
            f"Stage 5 提取产出：\n{json.dumps(compact_s5, ensure_ascii=False, indent=2)}\n\n"
            '严格输出纯 JSON：{"audit_pass":true,"flagged_route_ids":[],"missing_routes":[],'
            '"item_order_issues":[{"route_id":1,"issue":"..."}],'
            '"augment_condition_issues":[{"route_id":1,"issue":"..."}],'
            '"branch_swap_skill_issues":[{"route_id":1,"issue":"..."}],'
            '"duplicate_route_issues":[{"route_id":3,"duplicate_of_route_id":1,"is_duplicate":true,"issue":"..."}],'
            '"summary":"一句话审计结论"}'
        )
        llm_audit = _call_llm_json(self.llm_config, prompt) or {
            "audit_pass": False,
            "flagged_route_ids": [],
            "missing_routes": [],
            "item_order_issues": [],
            "augment_condition_issues": [],
            "branch_swap_skill_issues": [],
            "duplicate_route_issues": [],
            "summary": "回查阶段 LLM 无响应",
        }
        raw_dup_issues = list(llm_audit.get("duplicate_route_issues") or [])
        confirmed_dup_issues: list[dict[str, Any]] = []
        non_dup_notes: list[dict[str, Any]] = []
        for it in raw_dup_issues:
            if self._is_confirmed_duplicate_issue(it):
                confirmed_dup_issues.append(it)
            elif isinstance(it, dict):
                non_dup_notes.append(it)
        llm_audit["duplicate_route_issues"] = confirmed_dup_issues
        if non_dup_notes:
            llm_audit["non_duplicate_notes"] = non_dup_notes

        non_dup_rids = {
            int(it["route_id"])
            for it in non_dup_notes
            if str(it.get("route_id", "")).isdigit()
        }
        flagged: set[int] = set()
        dup_rids: set[int] = set()
        other_issue_rids: set[int] = set()
        for k in ("item_order_issues", "augment_condition_issues", "branch_swap_skill_issues"):
            for it in (llm_audit.get(k) or []):
                if isinstance(it, dict) and str(it.get("route_id", "")).isdigit():
                    rid = int(it["route_id"])
                    flagged.add(rid)
                    other_issue_rids.add(rid)
        for it in confirmed_dup_issues:
            rid = int(it["route_id"])
            flagged.add(rid)
            dup_rids.add(rid)
        for rid in (llm_audit.get("flagged_route_ids") or []):
            if str(rid).isdigit():
                r_int = int(rid)
                # 若 LLM 仅因“不重复”的讨论把某路线放进了 flagged_route_ids，绝不连带标错或隔离
                if r_int in non_dup_rids and r_int not in other_issue_rids and r_int not in dup_rids:
                    continue
                flagged.add(r_int)
        for d_it in programmatic_dups:
            rid = int(d_it["route_id"])
            flagged.add(rid)
            dup_rids.add(rid)
        for a_it in programmatic_aug_issues:
            rid = int(a_it["route_id"])
            flagged.add(rid)
            llm_audit.setdefault("augment_condition_issues", []).append(a_it)
        has_issues = bool(
            flagged
            or (llm_audit.get("missing_routes") or [])
            or (llm_audit.get("item_order_issues") or [])
            or (llm_audit.get("augment_condition_issues") or [])
            or (llm_audit.get("branch_swap_skill_issues") or [])
            or confirmed_dup_issues
            or programmatic_dups
            or programmatic_aug_issues
            or missing_ts
        )
        llm_audit["audit_pass"] = not has_issues
        llm_audit["flagged_route_ids"] = sorted(flagged)
        return {
            "count_discrepancies": discrepancies,
            "missing_timestamps": missing_ts,
            "programmatic_duplicate_routes": programmatic_dups,
            "duplicate_route_ids": sorted(dup_rids),
            "llm_audit": llm_audit,
        }

    # ------------------------------------------------------------------
    # Stage 6 Repair (STRICTLY 1 round, grounded in original transcript; still failing -> isolate route)
    # ------------------------------------------------------------------
    def _run_single_repair_round(
        self,
        s1: dict[str, Any],
        s4: dict[str, Any],
        s5: dict[str, Any],
        s6_init: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        audit = s6_init["llm_audit"]
        cat_by_id = {int(r["route_id"]): r for r in (s4.get("routes") or [])}
        routes_out = [dict(r) for r in (s5.get("routes") or [])]
        flagged_ids: set[int] = set(audit.get("flagged_route_ids") or [])
        dup_ids: set[int] = set(s6_init.get("duplicate_route_ids") or [])
        dup_reasons: dict[int, str] = {}
        for d_it in (s6_init.get("programmatic_duplicate_routes") or []):
            dup_reasons[int(d_it["route_id"])] = str(d_it.get("reason") or "重复拆卡")
        for d_it in (audit.get("duplicate_route_issues") or []):
            if isinstance(d_it, dict) and str(d_it.get("route_id", "")).isdigit():
                dup_reasons.setdefault(int(d_it["route_id"]), str(d_it.get("issue") or "重复拆卡"))

        for r in routes_out:
            if r["status"] == "isolated_short_build" and len(r.get("core_items") or []) == 0:
                flagged_ids.add(int(r["route_id"]))

        issues_by_rid: dict[int, list[str]] = {}
        for k in ("item_order_issues", "augment_condition_issues", "branch_swap_skill_issues"):
            for it in (audit.get(k) or []):
                if isinstance(it, dict) and str(it.get("route_id", "")).isdigit():
                    rid = int(it["route_id"])
                    issues_by_rid.setdefault(rid, []).append(str(it.get("issue") or ""))

        repaired_ids: list[int] = []
        isolated_duplicate_ids: list[int] = []
        total_cat = len(s4.get("routes") or [])
        for idx, r in enumerate(routes_out):
            rid = int(r["route_id"])
            if rid in dup_ids and r["status"] == "passed":
                r["status"] = "isolated_duplicate_route"
                r["reason"] = "重复卡检查命中，已隔离：" + dup_reasons.get(rid, "仅单格替换的重复拆卡")
                isolated_duplicate_ids.append(rid)
                continue
            if rid not in flagged_ids:
                continue
            cat_route = cat_by_id.get(rid) or {
                "route_id": rid,
                "title": r.get("catalog_title") or r.get("style_title") or "",
                "condition_summary": (r.get("route_condition") or {}).get("text") or "",
                "time_ranges": [],
            }
            fb_lines = issues_by_rid.get(rid) or [f"初次提取未在原定位段找到足够装备（当前状态：{r['status']}），请回全片原文核实该路线实际提及的装备与时间戳。"]
            repaired_r = self._extract_single_route_from_source(
                s1,
                cat_route,
                total_catalog_routes=total_cat,
                audit_feedback="\n".join(f"- {x}" for x in fb_lines),
                use_full_transcript=True,
            )
            routes_out[idx] = repaired_r
            repaired_ids.append(rid)

        s5_repaired = self._summarize_stage5(routes_out, total_cat)
        s6_final = self.run_stage6_omission_audit(s1, s4, s5_repaired)

        still_flagged = set(s6_final["llm_audit"].get("flagged_route_ids") or [])
        final_issues_by_rid: dict[int, list[str]] = {}
        for k in ("item_order_issues", "augment_condition_issues", "branch_swap_skill_issues", "duplicate_route_issues"):
            for it in (s6_final["llm_audit"].get(k) or []):
                if isinstance(it, dict) and str(it.get("route_id", "")).isdigit():
                    final_issues_by_rid.setdefault(int(it["route_id"]), []).append(str(it.get("issue") or ""))

        isolated_after_repair: list[int] = list(isolated_duplicate_ids)
        if still_flagged:
            for r in routes_out:
                rid = int(r["route_id"])
                if rid in still_flagged and r["status"] == "passed":
                    if rid in set(s6_final.get("duplicate_route_ids") or []):
                        r["status"] = "isolated_duplicate_route"
                        r["reason"] = "重复卡检查命中，已隔离：" + "；".join(final_issues_by_rid.get(rid) or ["重复拆卡"])
                    else:
                        r["status"] = "isolated_audit_failed"
                        r["reason"] = "一轮回查复核仍未通过，已隔离：" + "；".join(final_issues_by_rid.get(rid) or ["存在未解决审计问题"])
                    isolated_after_repair.append(rid)
            s5_repaired = self._summarize_stage5(routes_out, total_cat)

        repair_meta = {
            "triggered": True,
            "max_rounds": 1,
            "repaired_route_ids": repaired_ids,
            "isolated_duplicate_route_ids": isolated_duplicate_ids,
            "isolated_after_repair_route_ids": isolated_after_repair,
        }
        return repair_meta, s5_repaired, s6_final

    # ------------------------------------------------------------------
    # Orchestrator: Run full 6-stage pipeline & save intermediate artifacts
    # ------------------------------------------------------------------
    def run_on_cached_evidence(
        self,
        evidence: dict[str, Any],
        publish_date: str = "",
        save_path: Path | None = None,
    ) -> dict[str, Any]:
        t0 = time.time()
        s1 = self.run_stage1_transcript(evidence, publish_date=publish_date)
        s2 = self.run_stage2_admission(s1)

        out: dict[str, Any] = {
            "video_id": s1["video_id"],
            "title": s1["title"],
            "author": s1["author"],
            "publish_date": s1["publish_date"],
            "champion_name": s1["champion_name"],
            "elapsed_sec": 0.0,
            "stage1_transcript": {
                "spoken_line_count": s1["spoken_line_count"],
                "ocr_line_count": s1["ocr_line_count"],
                "duration_sec": s1["duration_sec"],
                "pasted_item_names": s1["pasted_item_names"],
                "hud_item_names": s1["hud_item_names"],
                "spoken_transcript": s1["spoken_transcript"],
                "burned_in_ocr": s1["burned_in_ocr"],
            },
            "stage2_admission": s2,
            "stage3_timeline_nodes": None,
            "stage4_route_catalog": None,
            "stage5_route_extractions_initial": None,
            "stage6_omission_audit_initial": None,
            "stage6_repair_round": None,
            "stage5_route_extractions_final": None,
            "stage6_omission_audit_final": None,
        }

        if s2["admitted"]:
            s3 = self.run_stage3_timeline_nodes(s1)
            out["stage3_timeline_nodes"] = s3
            s4 = self.run_stage4_route_catalog(s1, s3)
            out["stage4_route_catalog"] = s4
            s5_init = self.run_stage5_route_extractions(s1, s4)
            out["stage5_route_extractions_initial"] = s5_init
            s6_init = self.run_stage6_omission_audit(s1, s4, s5_init)
            out["stage6_omission_audit_initial"] = s6_init

            if not s6_init["llm_audit"].get("audit_pass"):
                repair_meta, s5_final, s6_final = self._run_single_repair_round(s1, s4, s5_init, s6_init)
                out["stage6_repair_round"] = repair_meta
                out["stage5_route_extractions_final"] = s5_final
                out["stage6_omission_audit_final"] = s6_final
            else:
                out["stage6_repair_round"] = {"triggered": False, "max_rounds": 1, "repaired_route_ids": [], "isolated_after_repair_route_ids": []}
                out["stage5_route_extractions_final"] = s5_init
                out["stage6_omission_audit_final"] = s6_init

        out["elapsed_sec"] = round(time.time() - t0, 2)
        if save_path is not None:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        return out
