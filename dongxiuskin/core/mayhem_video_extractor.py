"""DongxiuSkinMayhemVideoExtractor - 视频转文本（字幕/离线ASR）+ 海克斯大乱斗套路结构化分析引擎。

核心设计原则（零造假、全溯源）：
  1. 支持 B站 (BV / bilibili.com / b23.tv) 与 抖音 (douyin.com / v.douyin.com 分享口令) 链接；
  2. 双级文本提取：优先拉取平台现成字幕（快路径），无字幕时仅下载低码率音频并调用本地离线中文 ASR (faster-whisper)；
  3. 结合国服全量英雄外号 + 现役 311 海克斯库 + 玩家高频装备黑话/同音纠错词典 + 技能加点语义提取，
     所有提取出的英雄/海克斯/装备 100% 强制校验本地数据库，绝不凭空编造未提及的装备或加点；
  4. 支持可选的 OpenAI 兼容 LLM 二次精炼（不填 Key 时纯离线零成本稳定运行），并保留原文证据句供人工一眼核验。
"""
from __future__ import annotations

import json
import os
import re
import ssl
import tempfile
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .mayhem_auth import build_cookie_header_for_domain, get_auth_cookie_path, get_auth_status
from .mayhem_bilibili_sync import _BILI_AUGMENT_ALIASES, _CN_CHAMP_NICKNAMES, _build_champion_matcher, _clean_build_title
from .mayhem_data import DongxiuSkinMayhemDataStore

_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？；、）】》]+")
_BVID_RE = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")

# 国服 LOL 玩家高频装备简称 / 黑话 / ASR 常见同音误识别 -> 标准国服装备中文名
ITEM_SLANG_TO_NAME: dict[str, str] = {
    # AP / 冷却 / 灼烧
    "暴击书": "影焰",
    "阴影": "影焰",
    "影验": "影焰",
    "残意": "残疫",
    "残易": "残疫",
    "蝉翼": "残疫",
    "星际驱驰": "星界驱驰",
    "星界驱动": "星界驱驰",
    "星界": "星界驱驰",
    "清界": "星界驱驰",
    "纳时之牙": "纳什之牙",
    "纳什": "纳什之牙",
    "那时": "纳什之牙",
    "纳士之亚": "纳什之牙",
    "纳士": "纳什之牙",
    "电刀": "斯塔缇克电刃",
    "大面": "兰德里的折磨",
    "黄昏与黎明": "黄昏与黎明",
    "皇后的黎明": "黄昏与黎明",
    "黄昏与另一名": "黄昏与黎明",
    "无邀": "巫妖之祸",
    "无腰": "巫妖之祸",
    "巫妖": "巫妖之祸",
    "大帽": "灭世者的死亡之帽",
    "帽子": "灭世者的死亡之帽",
    "死亡之帽": "灭世者的死亡之帽",
    "法穿棒": "虚空之杖",
    "法穿杖": "虚空之杖",
    "虚空杖": "虚空之杖",
    "金身": "中娅沙漏",
    "沙漏": "中娅沙漏",
    "中亚": "中娅沙漏",
    "中娅": "中娅沙漏",
    "大面具": "兰德里的折磨",
    "面具": "兰德里的折磨",
    "兰德里": "兰德里的折磨",
    "兰德里的苦楚": "兰德里的折磨",
    "黑火炬": "黯炎火炬",
    "火炬": "黯炎火炬",
    "暗炎火炬": "黯炎火炬",
    "卢登的伙伴": "卢登的回声",
    "卢登": "卢登的回声",
    "巫妖": "巫妖之祸",
    "冰杖": "瑞莱的冰晶节杖",
    "视界": "视界专注",
    "帝国": "帝国指令",
    "鬼书": "莫雷洛秘典",
    "重伤书": "莫雷洛秘典",
    "峡谷制造者": "裂隙制造者",
    "裂隙": "裂隙制造者",
    "推推棒": "海克斯科技火箭腰带",
    "风暴": "风暴狂涌",
    "月石": "月石再生器",
    "救赎": "救赎",
    # AD / 暴击 / 战士 / 急速
    "青龙刀": "朔极之矛",
    "朔极": "朔极之矛",
    "锁机之矛": "朔极之矛",
    "黑切": "黑色切割者",
    "吸蓝刀": "夺萃之镰",
    "夺萃": "夺萃之镰",
    "迅刃": "纳沃利烁刃",
    "纳沃利迅刃": "纳沃利烁刃",
    "纳沃利": "纳沃利烁刃",
    "无尽": "无尽之刃",
    "海妖": "海妖杀手",
    "破败": "破败王者之刃",
    "飓风": "卢安娜的飓风",
    "绿叉": "幻影之舞",
    "羊刀": "鬼索的狂暴之刃",
    "火炮": "疾射火炮",
    "盾弓": "不朽盾弓",
    "大穿甲": "多米尼克领主的致意",
    "多米尼克": "多米尼克领主的致意",
    "凡性": "凡性的提醒",
    "重伤弓": "凡性的提醒",
    "荒野箭": "育恩塔尔荒野箭",
    "育恩塔尔": "育恩塔尔荒野箭",
    "饮血": "饮血剑",
    "巨九": "巨型九头蛇",
    "贪九": "贪欲九头蛇",
    "贪欲": "贪欲九头蛇",
    "亵渎": "亵渎九头蛇",
    "挺进": "挺进破坏者",
    "三相": "三相之力",
    "血手": "斯特拉克的挑战护手",
    "死舞": "死亡之舞",
    "焚天": "焚天",
    "公理": "公理圆弧",
    "幽梦": "幽梦之灵",
    "夜刃": "夜之锋刃",
    "无穷饥渴": "无穷饥渴",
    "无充机客": "无穷饥渴",
    "证分": "振奋盔甲",
    "猎魔人": "猎魔人弩箭",
    "界弓": "界弓",
    "借弓": "界弓",
    "巨峰": "卢安娜的飓风",
    "智慧末刃": "智慧末刃",
    "收集者": "收集者",
    # 坦克 / 鞋子
    "心之刚": "心之钢",
    "钢": "心之钢",
    "心之钢": "心之钢",
    "狂徒": "狂徒铠甲",
    "振奋": "振奋盔甲",
    "绿甲": "振奋盔甲",
    "无终": "无终恨意",
    "无尽绝望": "无终恨意",
    "贾修": "千变者贾修",
    "假修": "千变者贾修",
    "反甲": "荆棘之甲",
    "日炎": "日炎圣盾",
    "冰拳": "冰脉护手",
    "冰脉": "冰脉护手",
    "兰顿": "兰顿之兆",
    "三速鞋": "轻灵之靴",
    "轻灵鞋": "轻灵之靴",
    "水银鞋": "水银之靴",
    "布甲鞋": "铁板靴",
    "铁板鞋": "铁板靴",
    "护甲鞋": "铁板靴",
    "攻速鞋": "狂战士胫甲",
    "法穿鞋": "法师之靴",
    "cd鞋": "明朗之靴",
    "冷却鞋": "明朗之靴",
    "明朗鞋": "明朗之靴",
}

# 扩展海克斯口语简称 / ASR 常见同音字 -> 标准海克斯名称
AUGMENT_SLANG_TO_NAME: dict[str, str] = {
    **_BILI_AUGMENT_ALIASES,
    "纯粹术师": "纯粹主义者 - 术师",
    "纯粹数师": "纯粹主义者 - 术师",
    "纯粹主义者": "纯粹主义者 - 术师",
    "徐荒王副": "循环往复",
    "循环往复": "循环往复",
    "秘书冲拳": "秘术冲拳",
    "王冠": "王冠之重",
    "大腕": "大腕",
    "大碗": "大腕",
    "尖端": "尖端发明家",
    "油力卡": "尤里卡",
    "虚后武器": "虚幻武器",
    "徐旺五七": "虚幻武器",
    "发明家": "尖端发明家",
    "无限循环": "无限循环往复",
    "基本功": "回归基本功",
    "歌利亚": "歌利亚巨人",
    "双刀": "双刀流",
    "虚幻": "虚幻武器",
    "炼狱导管": "炼狱导管",
    "易损": "易损",
    "牙仙子": "牙仙子",
    "超凡邪恶": "超凡邪恶",
    "灵魂虹吸": "灵魂虹吸",
    "罪恶快感": "罪恶快感",
    "缩小引擎": "缩小引擎",
    "坦克引擎": "坦克引擎",
    "亮出你的剑": "亮出你的剑",
    "拔剑": "亮出你的剑",
    "面包奶酪": "面包和奶酪",
    "面包黄油": "面包和黄油",
    "面包果酱": "面包和果酱",
    "老练狙神": "老练狙神",
    "狙神飞星": "狙神飞星",
    "万用瞄准镜": "万用瞄准镜",
    "战争交响乐": "战争交响乐",
    "圣火": "圣火",
}

_WHISPER_INITIAL_PROMPT = (
    "英雄联盟海克斯大乱斗教学，出装与加点：大法师、珠光护手、王冠之重、纯粹主义者、尤里卡、"
    "终极刷新、踢踏舞、钢化你心、尖端发明家、回归基本功、无限循环往复、虚幻武器、秘术冲拳。"
    "装备：纳什之牙、星界驱驰、影焰、暴击书、振奋盔甲、黑色切割者、灭世者的死亡之帽、"
    "无穷饥渴、朔极之矛、青龙刀、心之钢、冰脉护手、无终恨意、千变者贾修、残疫、卢登、"
    "兰德里、帝国指令、海妖杀手、轻灵之靴、三速鞋、卢安娜的飓风、幻影之舞、界弓、智慧末刃、"
    "夺萃之镰、收集者、无尽之刃、猎魔人弩箭、亵渎九头蛇、明朗之靴。加点：主Q副E、主Q副W、"
    "主W副E、主E副Q、11级前不学W、不学Q、只学一级E、有R点R。"
)

_MODEL_LOCK = threading.Lock()
_CACHED_WHISPER_MODEL: Any = None
_CACHED_WHISPER_NAME: str = ""


@dataclass
class VideoExtractionResult:
    ok: bool
    source_url: str
    platform: str = ""
    video_id: str = ""
    title: str = ""
    author: str = ""
    creator_fans: int = 0
    views: int = 0
    duration_sec: int = 0
    transcript_source: str = ""  # "subtitle" | "asr" | "metadata_only"
    transcript_text: str = ""
    champion_id: str = ""
    champion_name: str = ""
    style_name: str = ""
    core_augments: list[str] = field(default_factory=list)
    core_item_ids: list[str] = field(default_factory=list)
    core_item_names: list[str] = field(default_factory=list)
    skill_order: str = ""
    skill_tip: str = ""
    evidence_quotes: list[str] = field(default_factory=list)
    summary: str = ""
    error: str = ""

    def to_playstyle_entry(self) -> dict[str, Any]:
        cid_tag = self.video_id or str(abs(hash(self.source_url)) % 10**8)
        prefix = "bili" if "B站" in self.platform else ("dy" if "抖音" in self.platform else "vid")
        view_txt = f"{self.views / 10000:.1f}万播" if self.views >= 10000 else (f"{self.views}播" if self.views > 0 else "视频实证")
        augs_txt = " / ".join(self.core_augments[:3]) if self.core_augments else "原视频核对"
        return {
            "id": f"{prefix}_ext_{cid_tag}",
            "name": self.style_name or _clean_build_title(self.title) or "视频提取套路",
            "platform": self.platform or "视频实证",
            "hotTag": view_txt,
            "summary": self.summary or f"{self.author or 'UP主'}({view_txt})：{self.title}",
            "coreAugments": list(self.core_augments[:4]),
            "optionalAugments": [],
            "coreItemIds": list(self.core_item_ids[:6]),
            "skillOrder": self.skill_order,
            "skillTip": self.skill_tip,
            "whenToUse": f"抽到【{augs_txt}】参考本视频路线" + ("（原视频未口播完整装备，请点链接核对画面）" if len(self.core_item_ids) < 2 else ""),
            "whenNotToUse": "",
            "sourceUrl": self.source_url,
            "transcriptSource": self.transcript_source,
            "evidenceQuotes": list(self.evidence_quotes[:5]),
        }


def normalize_video_input(raw_input: str) -> tuple[str, str, str]:
    """解析用户粘贴的链接/BV号/抖音分享口令，返回 (clean_url, platform, video_id)。"""
    text = (raw_input or "").strip()
    if not text:
        return "", "", ""
    m_bv = _BVID_RE.search(text)
    if m_bv and "douyin" not in text.lower():
        bvid = m_bv.group(1)
        return f"https://www.bilibili.com/video/{bvid}", "B站视频实证", bvid
    m_url = _URL_RE.search(text)
    url = m_url.group(0) if m_url else text
    low = url.lower()
    if "bilibili.com" in low or "b23.tv" in low:
        return url, "B站视频实证", m_bv.group(1) if m_bv else ""
    if "douyin.com" in low or "iesdouyin.com" in low:
        vid_m = re.search(r"/video/(\d+)", url)
        return url, "抖音视频实证", vid_m.group(1) if vid_m else ""
    return url, "视频实证", ""


def has_video_extractor_runtime() -> dict[str, bool]:
    """检测本机视频拉取与离线中文 ASR 依赖就绪情况。"""
    import importlib.util

    return {
        "yt_dlp": importlib.util.find_spec("yt_dlp") is not None,
        "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
        "ffmpeg": bool(_resolve_ffmpeg_exe()),
    }


def _resolve_ffmpeg_exe() -> str:
    import shutil

    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg  # type: ignore

        return str(imageio_ffmpeg.get_ffmpeg_exe() or "")
    except Exception:
        return ""


def _get_whisper_model(model_size: str = "small") -> Any:
    """线程安全单例加载 faster-whisper 模型（自动启用国内镜像加速首次下载）。"""
    global _CACHED_WHISPER_MODEL, _CACHED_WHISPER_NAME
    with _MODEL_LOCK:
        if _CACHED_WHISPER_MODEL is not None and _CACHED_WHISPER_NAME == model_size:
            return _CACHED_WHISPER_MODEL
        local_dir = Path.home() / ".cache" / "dxskin_whisper" / model_size
        model_ref: str = model_size
        if (local_dir / "model.bin").exists() and (local_dir / "model.bin").stat().st_size > 50_000_000:
            model_ref = str(local_dir)  # 优先使用本地已下载完整模型，免联网
        elif not os.environ.get("HF_ENDPOINT"):
            os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
        from faster_whisper import WhisperModel  # type: ignore

        try:
            import ctranslate2  # type: ignore

            has_cuda = getattr(ctranslate2, "get_cuda_device_count", lambda: 0)() > 0
        except Exception:
            has_cuda = False
        device = "cuda" if has_cuda else "cpu"
        compute_type = "float16" if has_cuda else "int8"
        _CACHED_WHISPER_MODEL = WhisperModel(model_ref, device=device, compute_type=compute_type)
        _CACHED_WHISPER_NAME = model_size
        return _CACHED_WHISPER_MODEL


def _fetch_bili_api_meta(bvid: str, timeout: float = 8.0) -> dict[str, Any]:
    if not bvid:
        return {}
    ctx = ssl.create_default_context()
    req = urllib.request.Request(
        f"https://api.bilibili.com/x/web-interface/view?bvid={urllib.parse.quote(bvid)}",
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
            "Cookie": "buvid3=00000000-0000-0000-0000-000000000000infoc;",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return data.get("data") or {}
    except Exception:
        return {}


def _parse_subtitle_file(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            obj = json.loads(raw)
            body = obj.get("body") if isinstance(obj, dict) else []
            return "。".join(str(x.get("content") or "").strip() for x in (body or []) if x.get("content"))
        except Exception:
            pass
    lines: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("WEBVTT") or "-->" in s or s.isdigit():
            continue
        s = re.sub(r"<[^>]+>", "", s).strip()
        if s and (not lines or lines[-1] != s):
            lines.append(s)
    return "。".join(lines)


class DongxiuSkinMayhemVideoExtractor:
    """视频链接 → 字幕/ASR逐字稿 → 强校验海克斯大乱斗套路分析器。"""

    def __init__(
        self,
        store: DongxiuSkinMayhemDataStore,
        whisper_model_size: str = "base",
        max_audio_seconds: int = 300,
        cookies_from_browser: str = "",
    ) -> None:
        self.store = store
        self.whisper_model_size = whisper_model_size
        self.max_audio_seconds = max_audio_seconds
        self.cookies_from_browser = (cookies_from_browser or "").strip()
        self._champ_matcher = _build_champion_matcher(store.champions)
        self._name_to_item_id = self._build_item_name_index()
        self._valid_aug_names = {str(v.get("name") or "") for v in store.augments.values() if v.get("name")}
        self._sorted_aug_names = sorted(self._valid_aug_names, key=len, reverse=True)

    def _build_item_name_index(self) -> dict[str, str]:
        """标准装备中文名 -> 最优标准 4 位装备 ID。"""
        idx: dict[str, str] = {}
        ranked: list[tuple[int, int, str, str]] = []
        for iid, info in self.store.items.items():
            name = str(info.get("name") or "").strip()
            if len(name) < 2:
                continue
            cat = str(info.get("category") or "")
            total = int(info.get("total") or 0)
            tags = info.get("tags") or []
            if cat == "complete_equipment" or total >= 900 or "boots" in tags:
                is_std = 0 if (iid.isdigit() and len(iid) == 4) else 1
                ranked.append((is_std, -total, name, str(iid)))
        ranked.sort()
        for _, _, name, iid in ranked:
            idx.setdefault(name, iid)
        return idx

    def _download_audio_or_subtitle(
        self,
        url: str,
        work_dir: Path,
        on_progress: Callable[[str], None] | None = None,
    ) -> tuple[dict[str, Any], str, Path | None]:
        """拉取视频元信息、现成字幕或低码率音频文件。"""
        import yt_dlp  # type: ignore

        ffmpeg_exe = _resolve_ffmpeg_exe()
        meta: dict[str, Any] = {}
        sub_text = ""
        audio_path: Path | None = None

        if on_progress:
            on_progress("正在解析视频信息与字幕...")

        common_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 30,
            "retries": 3,
            "outtmpl": str(work_dir / "media.%(ext)s"),
        }
        if ffmpeg_exe:
            common_opts["ffmpeg_location"] = str(Path(ffmpeg_exe).parent)
        cookie_file = get_auth_cookie_path(self.store.data_dir)
        if cookie_file.exists() and cookie_file.stat().st_size > 20:
            common_opts["cookiefile"] = str(cookie_file)
        elif self.cookies_from_browser:
            common_opts["cookiesfrombrowser"] = (self.cookies_from_browser,)

        is_bili = "bilibili.com" in url.lower() or "b23.tv" in url.lower()
        is_douyin = "douyin.com" in url.lower() or "iesdouyin.com" in url.lower()
        bili_authed = bool(get_auth_status(self.store.data_dir).get("bilibili_logged_in"))
        if is_bili or is_douyin:
            # 国内 B站/抖音 直连，避免经过本地代理触发 30s 超时或限速
            common_opts["proxy"] = ""
            common_opts["socket_timeout"] = 18
            common_opts["retries"] = 2

        # 0.5) B站已登录直连官方/AI 字幕极速通道（~0.7s/条，绕开 yt-dlp 启动与代理延迟）
        if is_bili and bili_authed:
            m_bv = _BVID_RE.search(url)
            if m_bv:
                bvid = m_bv.group(0)
                try:
                    bili_ck = build_cookie_header_for_domain(self.store.data_dir, "bilibili.com")
                    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    hdr = {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                        "Referer": "https://www.bilibili.com/",
                        "Cookie": bili_ck,
                    }
                    v_req = urllib.request.Request(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", headers=hdr)
                    with direct_opener.open(v_req, timeout=8) as vr:
                        v_obj = json.loads(vr.read().decode("utf-8", "replace"))
                    v_data = v_obj.get("data") or {}
                    v_cid = v_data.get("cid")
                    if v_cid:
                        p_req = urllib.request.Request(
                            f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={v_cid}", headers=hdr
                        )
                        with direct_opener.open(p_req, timeout=8) as pr:
                            p_obj = json.loads(pr.read().decode("utf-8", "replace"))
                        subs = ((p_obj.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
                        if subs:
                            surl = str(subs[0].get("subtitle_url") or "")
                            if surl.startswith("//"):
                                surl = "https:" + surl
                            if surl.startswith("http"):
                                with direct_opener.open(urllib.request.Request(surl, headers=hdr), timeout=8) as sr:
                                    s_obj = json.loads(sr.read().decode("utf-8", "replace"))
                                sub_fast = "。".join(
                                    str(it.get("content") or "").strip()
                                    for it in (s_obj.get("body") or [])
                                    if str(it.get("content") or "").strip()
                                )
                                if len(sub_fast) >= 60:
                                    return (
                                        {
                                            "title": str(v_data.get("title") or ""),
                                            "description": str(v_data.get("desc") or ""),
                                            "uploader": str((v_data.get("owner") or {}).get("name") or ""),
                                            "view_count": int((v_data.get("stat") or {}).get("view") or 0),
                                            "duration": int(v_data.get("duration") or 0),
                                            "id": bvid,
                                        },
                                        sub_fast,
                                        None,
                                    )
                except Exception:
                    pass

        # 0) 抖音直连快速路径：通过 iesdouyin 移动端分享页直拿 MP4 流，彻底绕开 yt-dlp "Fresh cookies" 限制
        if is_douyin:
            try:
                from .mayhem_douyin_helper import download_douyin_media, fetch_douyin_video_info

                if on_progress:
                    on_progress("正在解析抖音视频直链...")
                dy_info = fetch_douyin_video_info(url, timeout=14.0)
                if dy_info and dy_info.get("media_url"):
                    mp4_path = work_dir / "media.mp4"
                    if on_progress:
                        on_progress("正在下载抖音音频流用于本地转写...")
                    if download_douyin_media(dy_info["media_url"], mp4_path, timeout=35.0):
                        return (
                            {
                                "title": dy_info.get("title", ""),
                                "description": dy_info.get("description", ""),
                                "uploader": dy_info.get("uploader", ""),
                                "view_count": int(dy_info.get("view_count") or 0),
                                "duration": int(dy_info.get("duration") or 0),
                                "id": dy_info.get("id", ""),
                            },
                            "",
                            mp4_path,
                        )
            except Exception:
                pass

        # 1) 非 B 站链接或 B 站已登录时先探测现成字幕（已登录可解锁 B 站官方/AI 字幕，秒级免 ASR！）
        if (not is_bili) or bili_authed:
            try:
                sub_opts = {
                    **common_opts,
                    "skip_download": True,
                    "writesubtitles": True,
                    "writeautomaticsub": True,
                    "subtitleslangs": ["zh-Hans", "zh-CN", "zh", "ai-zh"],
                }
                with yt_dlp.YoutubeDL(sub_opts) as ydl:
                    info = ydl.extract_info(url, download=True) or {}
                meta = {
                    "title": str(info.get("title") or ""),
                    "description": str(info.get("description") or ""),
                    "uploader": str(info.get("uploader") or ""),
                    "view_count": int(info.get("view_count") or 0),
                    "duration": int(info.get("duration") or 0),
                    "id": str(info.get("id") or ""),
                }
                for f in work_dir.glob("media*"):
                    if f.suffix.lower() in (".vtt", ".srt", ".ass", ".json"):
                        sub_text = _parse_subtitle_file(f)
                        if len(sub_text) >= 60:
                            return meta, sub_text, None
            except Exception:
                pass

        # 2) 下载最小体积纯音频流（单次请求，顺带获取字幕若存在）
        if on_progress:
            on_progress("正在下载纯音频用于本地转写...")

        audio_opts = {
            **common_opts,
            "format": "bestaudio[ext=m4a]/bestaudio/worst",
            "postprocessors": [],
        }
        with yt_dlp.YoutubeDL(audio_opts) as ydl:
            info = ydl.extract_info(url, download=True) or {}
            if not meta.get("title"):
                meta = {
                    "title": str(info.get("title") or ""),
                    "description": str(info.get("description") or ""),
                    "uploader": str(info.get("uploader") or ""),
                    "view_count": int(info.get("view_count") or 0),
                    "duration": int(info.get("duration") or 0),
                    "id": str(info.get("id") or ""),
                }
        for f in work_dir.glob("media.*"):
            if f.suffix.lower() not in (".vtt", ".srt", ".ass", ".json", ".part", ".ytdl"):
                audio_path = f
                break

        # 长视频截断至前 max_audio_seconds 秒（用 ffmpeg 零重编码快速切片），避免 40 分钟直播录像卡死
        if audio_path and ffmpeg_exe and self.max_audio_seconds > 0 and meta.get("duration", 0) > self.max_audio_seconds + 15:
            import subprocess

            clipped = work_dir / "clipped.wav"
            try:
                subprocess.run(
                    [
                        ffmpeg_exe, "-y", "-i", str(audio_path),
                        "-t", str(self.max_audio_seconds),
                        "-ar", "16000", "-ac", "1", str(clipped),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=60,
                    check=True,
                )
                if clipped.exists() and clipped.stat().st_size > 1000:
                    audio_path = clipped
            except Exception:
                pass
        elif audio_path and ffmpeg_exe and audio_path.suffix.lower() not in (".wav", ".mp3", ".m4a", ".flac", ".ogg"):
            import subprocess

            wav_out = work_dir / "audio_16k.wav"
            try:
                subprocess.run(
                    [ffmpeg_exe, "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1", str(wav_out)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=60,
                    check=True,
                )
                if wav_out.exists() and wav_out.stat().st_size > 1000:
                    audio_path = wav_out
            except Exception:
                pass

        return meta, sub_text, audio_path

    def _decode_audio_to_f32(self, audio_path: Path) -> Any:
        """通过 ffmpeg 直接解码为 16kHz 单声道 float32 numpy 数组，彻底绕过 PyAV 版本兼容差异。"""
        import subprocess
        import numpy as np

        ffmpeg_exe = _resolve_ffmpeg_exe()
        if not ffmpeg_exe:
            return str(audio_path)
        cmd = [ffmpeg_exe, "-nostdin", "-i", str(audio_path)]
        if self.max_audio_seconds > 0:
            cmd += ["-t", str(self.max_audio_seconds)]
        cmd += ["-f", "f32le", "-acodec", "pcm_f32le", "-ar", "16000", "-ac", "1", "pipe:1"]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90, check=True)
        return np.frombuffer(proc.stdout, dtype=np.float32)

    def _transcribe_audio(
        self,
        audio_path: Path,
        on_progress: Callable[[str], None] | None = None,
    ) -> str:
        if on_progress:
            on_progress(f"正在本地离线中文语音转文本 ({self.whisper_model_size})...")
        audio_input = self._decode_audio_to_f32(audio_path)
        model = _get_whisper_model(self.whisper_model_size)
        segments, _info = model.transcribe(
            audio_input,
            language="zh",
            vad_filter=True,
            beam_size=2,
            initial_prompt=_WHISPER_INITIAL_PROMPT,
        )
        chunks: list[str] = []
        for seg in segments:
            t = str(getattr(seg, "text", "") or "").strip()
            if t:
                chunks.append(t)
        return "。".join(chunks)

    def _ocr_video_keyframes(
        self,
        video_path: Path,
        work_dir: Path,
        max_frames: int = 8,
    ) -> str:
        """从本地视频抽取均匀关键帧并复用内置 WinRT OCR 识别画面文字（抖音/B站一图流出装/加点补全）。"""
        import subprocess
        import numpy as np
        from PIL import Image

        ffmpeg_exe = _resolve_ffmpeg_exe()
        if not ffmpeg_exe or not video_path.exists():
            return ""
        frames_dir = work_dir / "keyframes"
        frames_dir.mkdir(exist_ok=True)
        try:
            subprocess.run(
                [
                    ffmpeg_exe,
                    "-nostdin",
                    "-y",
                    "-i",
                    str(video_path),
                    "-vf",
                    "fps=1/5,scale='min(1080,iw)':-2",
                    "-frames:v",
                    str(max_frames),
                    str(frames_dir / "kf_%02d.png"),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=35,
                check=False,
            )
        except Exception:
            return ""

        frame_files = sorted(frames_dir.glob("kf_*.png"))
        if not frame_files:
            return ""
        try:
            from .mayhem_ocr import _WinRTOcrBridge, has_winrt_ocr_runtime

            if not has_winrt_ocr_runtime():
                return ""
            bridge = _WinRTOcrBridge()
        except Exception:
            return ""

        seen_lines: set[str] = set()
        out_chunks: list[str] = []
        try:
            for fp in frame_files:
                try:
                    rgb = np.asarray(Image.open(fp).convert("RGB"), dtype=np.uint8)
                    res = bridge.recognize_rgb(rgb) or []
                    for _quad, txt, _conf in res:
                        line = str(txt or "").strip()
                        if len(line) >= 2 and line not in seen_lines:
                            seen_lines.add(line)
                            out_chunks.append(line)
                except Exception:
                    continue
        finally:
            try:
                bridge.close()
            except Exception:
                pass
        return "。".join(out_chunks)[:2400]

    def analyze_text(
        self,
        title: str,
        transcript: str,
        description: str = "",
        champion_id_hint: str = "",
        source_url: str = "",
        platform: str = "视频实证",
        video_id: str = "",
        author: str = "",
        views: int = 0,
        duration_sec: int = 0,
        transcript_source: str = "asr",
        llm_config: dict[str, str] | None = None,
    ) -> VideoExtractionResult:
        """纯文本结构化解析（可离线直接单测，绝不凭空编造未出现的装备或加点）。"""
        combined = f"{title}。{description}。{transcript}"

        # 1) 识别英雄（优先外部指定 hint，其次标题，最后正文最高频）
        cid = str(champion_id_hint or "").strip()
        if not cid or cid not in self.store.champions:
            cid = self._detect_champion(title, transcript)
        cname = str((self.store.champions.get(cid) or {}).get("name") or "")

        # 2) 提取海克斯（严格校验 self._valid_aug_names）
        augs, aug_quotes = self._extract_augments_with_quotes(title, transcript)

        # 3) 提取装备（先精准全名 + 黑话/同音词典，严格校验 self._name_to_item_id）
        item_ids, item_names, item_quotes = self._extract_items_with_quotes(title, transcript)

        # 4) 提取技能加点（仅当口播/字幕明确提到加点规则时提取，未提及绝不盲猜！）
        skill_order, skill_tip, skill_quotes = self._extract_skill_order_with_quotes(f"{title}。{transcript}")

        # 5) 可选 OpenAI 兼容 LLM 二次精炼（仅做校验过滤，不覆盖为非法 ID）
        if llm_config and llm_config.get("api_key") and llm_config.get("api_url") and transcript:
            refined = self._refine_with_optional_llm(
                llm_config,
                cname=cname,
                title=title,
                transcript=transcript[:4000],
            )
            if refined:
                if refined.get("core_augments"):
                    augs = [a for a in refined["core_augments"] if a in self._valid_aug_names][:4] or augs
                if refined.get("core_item_ids"):
                    valid_ids = [str(i) for i in refined["core_item_ids"] if str(i) in self.store.items]
                    if valid_ids:
                        item_ids = valid_ids[:6]
                        item_names = [str(self.store.items[i].get("name") or i) for i in item_ids]
                if refined.get("skill_order"):
                    skill_order = str(refined["skill_order"]).strip()
                if refined.get("skill_tip"):
                    skill_tip = str(refined["skill_tip"]).strip()

        quotes: list[str] = []
        for q in skill_quotes + item_quotes + aug_quotes:
            if q and q not in quotes:
                quotes.append(q)
            if len(quotes) >= 5:
                break

        style_name = _clean_build_title(title)
        if len(style_name) < 4 and augs and cname:
            style_name = f"{augs[0]}·{cname}视频套路"

        src_tag = "平台字幕" if transcript_source == "subtitle" else ("本地ASR转写" if transcript_source == "asr" else "简介元信息")
        view_s = f"{views / 10000:.1f}万播" if views >= 10000 else (f"{views}播" if views > 0 else "")
        meta_head = f"{author}({view_s})" if (author and view_s) else (author or platform)
        summary = f"[{src_tag}] {meta_head}：{style_name}"

        return VideoExtractionResult(
            ok=True,
            source_url=source_url,
            platform=platform,
            video_id=video_id,
            title=title,
            author=author,
            views=views,
            duration_sec=duration_sec,
            transcript_source=transcript_source,
            transcript_text=transcript,
            champion_id=cid,
            champion_name=cname,
            style_name=style_name,
            core_augments=augs[:4],
            core_item_ids=item_ids[:6],
            core_item_names=item_names[:6],
            skill_order=skill_order,
            skill_tip=skill_tip,
            evidence_quotes=quotes,
            summary=summary,
        )

    def _detect_champion(self, title: str, transcript: str) -> str:
        for text in (title, transcript[:600]):
            low = (text or "").lower()
            for aug_noise in ("虚幻武器", "命运之武器"):
                low = low.replace(aug_noise, " ")
            best_cid = ""
            best_pos = 10**9
            for kw, cid in self._champ_matcher:
                if kw.isascii():
                    m = re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low)
                    pos = m.start() if m else -1
                else:
                    pos = low.find(kw)
                if 0 <= pos < best_pos:
                    best_pos = pos
                    best_cid = cid
            if best_cid:
                return best_cid
        return ""

    @staticmethod
    def _split_sentences(text: str) -> list[str]:
        parts = re.split(r"[。！？!?；;\n]+", text or "")
        return [p.strip() for p in parts if len(p.strip()) >= 3]

    def _extract_augments_with_quotes(self, title: str, transcript: str) -> tuple[list[str], list[str]]:
        scores: dict[str, float] = {}
        first_pos: dict[str, int] = {}
        quotes: list[str] = []

        def _scan(text: str, weight: float, base_offset: int) -> None:
            if not text:
                return
            for aname in self._sorted_aug_names:
                clean_a = aname.rstrip("！!")
                if len(clean_a) < 2:
                    continue
                cnt = text.count(aname)
                if cnt == 0 and len(clean_a) >= 3:
                    cnt = text.count(clean_a)
                if cnt > 0:
                    scores[aname] = scores.get(aname, 0.0) + weight * min(cnt, 4)
                    pos = text.find(aname if aname in text else clean_a)
                    first_pos.setdefault(aname, base_offset + pos)
            for alias, target in AUGMENT_SLANG_TO_NAME.items():
                if target not in self._valid_aug_names or len(alias) < 2:
                    continue
                cnt = text.count(alias)
                if cnt > 0:
                    scores[target] = scores.get(target, 0.0) + weight * 0.9 * min(cnt, 4)
                    first_pos.setdefault(target, base_offset + text.find(alias))

        _scan(title, 3.0, 0)
        _scan(transcript, 1.0, 1000)

        ranked = sorted(scores.keys(), key=lambda a: (-scores[a], first_pos.get(a, 10**9)))
        chosen = ranked[:4]
        for s in self._split_sentences(transcript):
            if any(a.rstrip("！!") in s or any(al in s for al, tg in AUGMENT_SLANG_TO_NAME.items() if tg == a) for a in chosen):
                quotes.append(s[:110])
                if len(quotes) >= 2:
                    break
        return chosen, quotes

    def _extract_items_with_quotes(self, title: str, transcript: str) -> tuple[list[str], list[str], list[str]]:
        # 构建按关键词长度降序的装备匹配表（全名 + 黑话/同音纠错）
        kw_pairs: list[tuple[str, str, str]] = []  # (keyword, std_name, item_id)
        for name, iid in self._name_to_item_id.items():
            if len(name) >= 2:
                kw_pairs.append((name, name, iid))
        for slang, std_name in ITEM_SLANG_TO_NAME.items():
            iid = self._name_to_item_id.get(std_name)
            if iid and len(slang) >= 2:
                kw_pairs.append((slang, std_name, iid))
        kw_pairs.sort(key=lambda x: -len(x[0]))

        # 优先扫描包含“出装/装备/第一件/第二件/六神/鞋子/合/裸/买/换成”语境的句子，避免把非出装闲聊词误识别成装备
        item_ctx_re = re.compile(r"(出装|初装|装备|第一件|第二件|第三件|第四件|第五件|第六件|六神|两件|三件|神装|裸|合|出个|补个|换成|必出|鞋子|成型|一套)")
        sentences = self._split_sentences(f"{title}。{transcript}")

        found_ids: list[str] = []
        found_names: list[str] = []
        seen_names: set[str] = set()
        quotes: list[str] = []

        def _scan_sentence(sent: str, require_not_ambiguous: bool) -> int:
            low_s = sent.lower()
            hits_in_sent: list[tuple[int, str, str]] = []
            masked = list(low_s)
            for kw, std_name, iid in kw_pairs:
                if require_not_ambiguous and kw in ("钢", "帽子", "风暴", "帝国", "面具", "无尽", "破败", "振奋", "火炬", "贪欲", "亵渎", "视界", "公理", "救赎", "界弓", "那时", "清界", "无邀"):
                    # 短黑话仅在出装语境句中启用，避免日常口语误报
                    continue
                kl = kw.lower()
                cur_str = "".join(masked)
                pos = cur_str.find(kl)
                if pos >= 0:
                    hits_in_sent.append((pos, std_name, iid))
                    for j in range(pos, pos + len(kl)):
                        masked[j] = " "
            hits_in_sent.sort(key=lambda x: x[0])
            added = 0
            for _, std_name, iid in hits_in_sent:
                if iid == "1001" or std_name == "鞋子":
                    continue
                if std_name not in seen_names:
                    seen_names.add(std_name)
                    found_ids.append(iid)
                    found_names.append(std_name)
                    added += 1
                    if len(found_ids) >= 6:
                        break
            return added

        # 第一遍：只扫出装语境句（可安全启用全量黑话，且如果一句里命中 >=2 件装直接高置信收录）
        for sent in sentences:
            if len(found_ids) >= 6:
                break
            if item_ctx_re.search(sent):
                if _scan_sentence(sent, require_not_ambiguous=False) > 0:
                    quotes.append(sent[:110])

        # 第二遍：扫剩余句子，只允许完整装备名或单句命中 >=2 个黑话的清单句（如“纳什星界暴击书振奋黑切帽子”）
        if len(found_ids) < 6:
            for sent in sentences:
                if len(found_ids) >= 6:
                    break
                if item_ctx_re.search(sent):
                    continue
                # 先探单句里总共有几个黑话命中（>=2 视为出装清单连念！）
                probe_hits = set()
                low_s = sent.lower()
                for kw, std_name, _ in kw_pairs:
                    if kw.lower() in low_s:
                        probe_hits.add(std_name)
                if len(probe_hits) >= 2:
                    if _scan_sentence(sent, require_not_ambiguous=False) > 0 and sent[:110] not in quotes:
                        quotes.append(sent[:110])
                else:
                    if _scan_sentence(sent, require_not_ambiguous=True) > 0 and sent[:110] not in quotes:
                        quotes.append(sent[:110])

        return found_ids[:6], found_names[:6], quotes[:2]

    def _extract_skill_order_with_quotes(self, text: str) -> tuple[str, str, list[str]]:
        """仅当逐字稿/字幕明确提到加点规则时才提取，绝不盲猜。"""
        sentences = self._split_sentences(text)
        skip_skills: list[str] = []
        one_level_skills: list[str] = []
        main_sub = ""
        quotes: list[str] = []

        re_main_sub = re.compile(r"主\s*([QWEqwe])\s*副\s*([QWEqwe])")
        re_skip = re.compile(r"(?:不学|别学|不要学|不点|别点|不要点|扣掉?)\s*([QWEqwe])")
        re_lvl1 = re.compile(r"(?:只学|只点|学|点)\s*(?:1|一)\s*级\s*([QWEqwe])")
        re_max_first = re.compile(r"(?:先点满|先满|主升|主点|主加|主)\s*([QWEqwe])")
        re_sub_second = re.compile(r"(?:副升|副点|副加|副)\s*([QWEqwe])")

        main_k = ""
        sub_k = ""
        for sent in sentences:
            hit = False
            m = re_main_sub.search(sent)
            if m and not main_sub:
                main_k, sub_k = m.group(1).upper(), m.group(2).upper()
                main_sub = f"主{main_k}副{sub_k}"
                hit = True
            if not main_k:
                m_mf = re_max_first.search(sent)
                if m_mf:
                    main_k = m_mf.group(1).upper()
                    hit = True
            if not sub_k:
                m_sf = re_sub_second.search(sent)
                if m_sf:
                    sub_k = m_sf.group(1).upper()
                    hit = True
            for sk in re_skip.findall(sent):
                sku = sk.upper()
                if sku not in skip_skills:
                    skip_skills.append(sku)
                    hit = True
            for l1 in re_lvl1.findall(sent):
                l1u = l1.upper()
                if l1u not in one_level_skills:
                    one_level_skills.append(l1u)
                    hit = True
            if hit and sent[:110] not in quotes:
                quotes.append(sent[:110])

        parts: list[str] = []
        if skip_skills:
            parts.append(f"不学{'/'.join(skip_skills)}")
        if one_level_skills:
            parts.append(f"只学1级{'/'.join(one_level_skills)}")
        if main_sub:
            parts.append(main_sub)
        elif main_k and sub_k and main_k != sub_k:
            parts.append(f"主{main_k}副{sub_k}")
        elif main_k:
            parts.append(f"主{main_k}")

        if not parts:
            return "", "", []
        if "有R" not in " ".join(parts) and not any("回归基本功" in q for q in quotes):
            parts.append("有R点R")
        skill_order = " · ".join(parts)
        skill_tip = "；".join(quotes[:2])
        return skill_order, skill_tip, quotes[:2]

    def _refine_with_optional_llm(
        self,
        llm_config: dict[str, str],
        cname: str,
        title: str,
        transcript: str,
    ) -> dict[str, Any] | None:
        """可选 OpenAI 兼容接口精炼（严格校验返回结果，仅当用户主动填写 API Key 时调用）。"""
        api_url = str(llm_config.get("api_url") or "").strip().rstrip("/")
        api_key = str(llm_config.get("api_key") or "").strip()
        model = str(llm_config.get("model") or "deepseek-chat").strip()
        if not api_url or not api_key:
            return None
        endpoint = api_url if api_url.endswith("/chat/completions") else f"{api_url}/chat/completions"
        prompt = (
            f"请仅根据以下英雄联盟海克斯大乱斗视频逐字稿提取 JSON，严禁编造原文没提到的装备或加点。\n"
            f"英雄：{cname or '未知'}\n标题：{title}\n逐字稿：{transcript}\n"
            '输出纯 JSON：{"core_augments":["标准海克斯名"],"core_items":["标准装备中文名"],"skill_order":"原文明确提到的加点(没提留空)","skill_tip":"加点要点(没提留空)"}'
        )
        payload = json.dumps(
            {
                "model": model,
                "temperature": 0.1,
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=25, context=ssl.create_default_context()) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
            content = str((((body.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
            m = re.search(r"\{.*\}", content, flags=re.S)
            if not m:
                return None
            obj = json.loads(m.group(0))
            item_ids: list[str] = []
            for iname in (obj.get("core_items") or []):
                std = ITEM_SLANG_TO_NAME.get(str(iname).strip(), str(iname).strip())
                iid = self._name_to_item_id.get(std)
                if iid and iid not in item_ids:
                    item_ids.append(iid)
            obj["core_item_ids"] = item_ids
            return obj
        except Exception:
            return None

    def extract_from_url(
        self,
        raw_input: str,
        champion_id_hint: str = "",
        llm_config: dict[str, str] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> VideoExtractionResult:
        """端到端：视频链接 → 字幕或音频本地ASR转写 → 严格校验提取海克斯/出装/加点。"""
        url, platform, vid = normalize_video_input(raw_input)
        if not url:
            return VideoExtractionResult(ok=False, source_url="", error="请输入有效的 B 站 BV 号、视频链接或抖音分享口令")

        rt = has_video_extractor_runtime()
        if not rt["yt_dlp"]:
            return VideoExtractionResult(ok=False, source_url=url, error="缺少 yt-dlp 依赖，请先运行 pip install yt-dlp")

        bili_meta = _fetch_bili_api_meta(vid) if vid.startswith("BV") else {}

        with tempfile.TemporaryDirectory(prefix="dxskin_vid_") as td:
            work_dir = Path(td)
            try:
                meta, sub_text, audio_path = self._download_audio_or_subtitle(url, work_dir, on_progress=on_progress)
            except Exception as exc:
                return VideoExtractionResult(
                    ok=False,
                    source_url=url,
                    platform=platform,
                    video_id=vid,
                    error=f"拉取视频音频/字幕失败：{exc}",
                )

            title = str(meta.get("title") or bili_meta.get("title") or "")
            desc = str(meta.get("description") or bili_meta.get("desc") or "")
            author = str(meta.get("uploader") or (bili_meta.get("owner") or {}).get("name") or "")
            views = int(meta.get("view_count") or (bili_meta.get("stat") or {}).get("view") or 0)
            duration = int(meta.get("duration") or bili_meta.get("duration") or 0)
            vid_final = vid or str(meta.get("id") or "")

            transcript = sub_text
            transcript_source = "subtitle" if sub_text else "metadata_only"

            if not transcript and audio_path is not None:
                if not rt["faster_whisper"]:
                    return VideoExtractionResult(
                        ok=False,
                        source_url=url,
                        platform=platform,
                        video_id=vid_final,
                        title=title,
                        error="缺少 faster-whisper 依赖，无法对无字幕视频进行本地中文转写",
                    )
                try:
                    transcript = self._transcribe_audio(audio_path, on_progress=on_progress)
                    transcript_source = "asr"
                except Exception as exc:
                    return VideoExtractionResult(
                        ok=False,
                        source_url=url,
                        platform=platform,
                        video_id=vid_final,
                        title=title,
                        error=f"本地 ASR 语音转文本失败：{exc}",
                    )

            # 画面关键帧 OCR 补全：抖音/B站一图流视频常把装备与加点贴在画面中而口播不全，自动抽帧 OCR 补充
            if audio_path is not None and audio_path.suffix.lower() in (".mp4", ".mkv", ".webm", ".flv"):
                probe_ids, _, _ = self._extract_items_with_quotes(title, transcript)
                if len(probe_ids) < 5:
                    if on_progress:
                        on_progress("正在对视频画面关键帧进行 OCR 识别出装与文字...")
                    ocr_text = self._ocr_video_keyframes(audio_path, work_dir, max_frames=8)
                    if ocr_text:
                        transcript = f"{transcript}。画面文字：{ocr_text}" if transcript else f"画面文字：{ocr_text}"
                        if transcript_source == "asr":
                            transcript_source = "asr+ocr"
                        elif transcript_source == "metadata_only":
                            transcript_source = "ocr"

        if on_progress:
            on_progress("正在对照国服装备/海克斯库结构化提取...")

        return self.analyze_text(
            title=title,
            transcript=transcript,
            description=desc,
            champion_id_hint=champion_id_hint,
            source_url=url,
            platform=platform,
            video_id=vid_final,
            author=author,
            views=views,
            duration_sec=duration,
            transcript_source=transcript_source,
            llm_config=llm_config,
        )

    def search_hero_teaching_videos(
        self,
        champion_id: int | str,
        limit: int = 3,
        min_followers: int = 30000,
        min_play: int = 20000,
    ) -> list[dict[str, Any]]:
        """在 B 站精准检索指定英雄的海克斯大乱斗头部高播教学视频（硬卡粉丝数 >= min_followers 且播放量 >= min_play）。"""
        cid = str(champion_id)
        champ = self.store.champions.get(cid) or {}
        cname = str(champ.get("name") or "")
        if not cname:
            return []

        # 查找国服常用简称（如 泰达米尔 -> 蛮王，普朗克 -> 船长）
        nick = next((k for k, v in _CN_CHAMP_NICKNAMES.items() if v == cname and not k.isascii()), cname)
        queries = [
            f"海克斯大乱斗 {nick} 套路 黑科技",
            f"海克斯大乱斗 {nick} 符文 流派",
        ]
        bili_cookie_hdr = build_cookie_header_for_domain(self.store.data_dir, "bilibili.com")
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://search.bilibili.com/",
            "Cookie": bili_cookie_hdr or "buvid3=00000000-0000-0000-0000-000000000000infoc;",
        }
        seen_bv: set[str] = set()
        candidates: list[dict[str, Any]] = []
        exclude_re = re.compile(
            r"(云顶|金铲铲|铲子|羁绊|手游|吃鸡|三星四费|三星五费|小程序|盘点|全英雄|全位置|"
            r"一图流|全方位攻略|英雄池|陷阱|合集|十大|五个|排行|梯度|通用出装|公式出装|避坑|蓝本|"
            r"更新公告|大更新|线下解说|决赛|热补丁|别再出|各个位置)"
        )
        teach_re = re.compile(r"(教学|攻略|焚诀|焚决|出装|路线|原理|套路|黑科技|玩法|大法师|居家办公|无限|踢踏舞|心之钢|珠光)")

        import time as _time

        fans_cache: dict[str, int] = getattr(self, "_bili_fans_cache", {})
        self._bili_fans_cache = fans_cache
        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _get_fans(mid_s: str) -> int:
            if not mid_s:
                return 0
            if mid_s in fans_cache:
                return fans_cache[mid_s]
            try:
                f_req = urllib.request.Request(f"https://api.bilibili.com/x/relation/stat?vmid={mid_s}", headers=headers)
                with direct_opener.open(f_req, timeout=6) as fr:
                    fd = json.loads(fr.read().decode("utf-8", "replace"))
                val = int((fd.get("data") or {}).get("follower") or 0)
                fans_cache[mid_s] = val
                return val
            except Exception:
                return 0

        for q_idx, kw in enumerate(queries):
            if q_idx > 0:
                if len(candidates) >= limit:
                    break
                _time.sleep(0.4)
            url = (
                "https://api.bilibili.com/x/web-interface/search/type"
                "?search_type=video&order=click&page=1&page_size=20&keyword="
                + urllib.parse.quote(kw)
            )
            try:
                req = urllib.request.Request(url, headers=headers)
                with direct_opener.open(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
                if int(data.get("code") or 0) != 0:
                    _time.sleep(2.0)
                    continue
                for it in ((data.get("data") or {}).get("result") or []):
                    bvid = str(it.get("bvid") or "").strip()
                    if not bvid or bvid in seen_bv:
                        continue
                    title = re.sub(r"<[^>]+>", "", str(it.get("title") or "")).strip()
                    desc = re.sub(r"<[^>]+>", "", str(it.get("description") or "")).strip()
                    if exclude_re.search(title + desc):
                        continue
                    if nick not in title and cname not in title:
                        continue
                    if not any(k in (title + desc) for k in ("海克斯大乱斗", "海斗", "符文大乱斗", "大乱斗")):
                        continue
                    play = int(it.get("play") or 0)
                    if play < 2000:
                        continue
                    mid_s = str(it.get("mid") or "").strip()
                    fans = _get_fans(mid_s) if min_followers > 0 else 0
                    if min_followers > 0:
                        # 真头部双档门槛：20W+大粉博主播放>=2000即采纳；3W+中头部需播放>=min_play(默认2万)
                        is_super_head = fans >= 200000 and play >= 2000
                        is_normal_head = fans >= min_followers and play >= min_play
                        if not (is_super_head or is_normal_head):
                            continue
                    elif play < min_play:
                        continue
                    dur_str = str(it.get("duration") or "0:0")
                    dur_sec = 0
                    try:
                        p = [int(x) for x in dur_str.split(":")]
                        dur_sec = p[0] * 60 + p[1] if len(p) == 2 else (p[0] * 3600 + p[1] * 60 + p[2] if len(p) == 3 else 0)
                    except Exception:
                        dur_sec = 0
                    # 头部大粉 + 教学视频加权
                    fans_boost = 1.6 if fans >= 100000 else 1.2
                    score = play * fans_boost * (2.0 if teach_re.search(title) else 1.0) * (1.4 if 45 <= dur_sec <= 780 else 0.7)
                    seen_bv.add(bvid)
                    candidates.append({
                        "bvid": bvid,
                        "mid": mid_s,
                        "fans": fans,
                        "url": f"https://www.bilibili.com/video/{bvid}",
                        "title": title,
                        "author": str(it.get("author") or ""),
                        "play": play,
                        "duration_sec": dur_sec,
                        "score": score,
                    })
            except Exception:
                continue

        candidates.sort(key=lambda x: -x["score"])
        return candidates[:limit]

    def fetch_creator_channel_videos(
        self,
        creator: dict[str, Any],
        max_videos: int = 15,
        prefetched_raw_entries: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """直接拉取单个头部主播主页最新投稿列表（绕开 B站搜索 API 限流，支持 B站/抖音主页 URL）。"""
        import time as _time
        import yt_dlp  # type: ignore

        ch_url = str(creator.get("channel_url") or "").strip()
        if not ch_url:
            return []

        raw_entries: list[dict[str, Any]] = []
        if prefetched_raw_entries is not None:
            raw_entries = list(prefetched_raw_entries)
        elif "douyin.com" in ch_url.lower():
            from .mayhem_douyin_helper import fetch_douyin_user_videos_subprocess

            raw_entries = fetch_douyin_user_videos_subprocess(
                ch_url, self.store.data_dir, max_videos=max_videos
            )
        else:
            opts: dict[str, Any] = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "playlistend": max_videos,
                "socket_timeout": 20,
            }
            cookie_file = get_auth_cookie_path(self.store.data_dir)
            if cookie_file.exists() and cookie_file.stat().st_size > 20:
                opts["cookiefile"] = str(cookie_file)
            elif self.cookies_from_browser:
                opts["cookiesfrombrowser"] = (self.cookies_from_browser,)

            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(ch_url, download=False) or {}
                    raw_entries = list(info.get("entries") or [])
            except Exception:
                return []

        exclude_re = re.compile(
            r"(云顶|金铲铲|铲子|羁绊|手游|吃鸡|三星四费|三星五费|小程序|合集|盘点|全英雄|全位置|"
            r"更新公告|大更新|热补丁|一图流|全方位攻略|英雄池|陷阱|十大|五个|排行|梯度|通用出装|公式出装|避坑|蓝本|线下解说|决赛)"
        )
        out: list[dict[str, Any]] = []
        for e in raw_entries[:max_videos]:
            vid = str(e.get("id") or "").strip()
            vurl = str(e.get("url") or "").strip()
            title = str(e.get("title") or "").strip()
            views = int(e.get("view_count") or 0)
            dur = int(e.get("duration") or 0)

            # B站 flat-playlist 只给 BV 号，不给标题；用无风控单视频 view 接口补齐标题/时长/播放量
            if vid.startswith("BV"):
                vurl = f"https://www.bilibili.com/video/{vid}"
                if not title or title == "None":
                    bm = _fetch_bili_api_meta(vid, timeout=8.0)
                    title = str(bm.get("title") or "")
                    views = int((bm.get("stat") or {}).get("view") or views)
                    dur = int(bm.get("duration") or dur)
                    _time.sleep(0.25)

            if not title or exclude_re.search(title):
                continue
            cid = self._detect_champion(title, "")
            if not cid:
                continue
            out.append({
                "creator_id": str(creator.get("id") or ""),
                "creator_name": str(creator.get("name") or ""),
                "platform": str(creator.get("platform") or "B站"),
                "priority": int(creator.get("priority") or 5),
                "video_id": vid,
                "url": vurl,
                "title": title,
                "views": views,
                "duration_sec": dur,
                "champion_id": cid,
                "champion_name": str((self.store.champions.get(cid) or {}).get("name") or cid),
            })
        return out


def _extract_prerequisite_tags(core_augments: list[str], title: str = "", transcript: str = "") -> list[str]:
    """提取方案关键前提标签（严格区分有无纯粹主义者、回归基本功、居家办公、大法师等）。"""
    augs_s = " ".join(core_augments or [])
    full_s = f"{title} {augs_s} {(transcript or '')[:500]}"
    tags: list[str] = []
    purist_names = [a for a in (core_augments or []) if "纯粹主义者" in a]
    if purist_names:
        tags.append(f"⚡ 需{purist_names[0]}")
    elif "纯粹主义者" in full_s or "纯粹术师" in full_s:
        tags.append("⚡ 需纯粹主义者")
    else:
        tags.append("✓ 无纯粹主义可用")

    if "回归基本功" in augs_s:
        tags.append("🚫 回归基本功(禁R)")
    if "作弊：我能回城" in augs_s or "居家办公" in title:
        tags.append("🏠 居家办公")
    if "大法师" in augs_s:
        tags.append("🧙 大法师体系")
    if "虚幻武器" in augs_s:
        tags.append("🗡️ 虚幻武器")
    if "踢踏舞" in augs_s:
        tags.append("💃 踢踏舞")
    return tags


_HYBRID_CHAMP_IDS: set[str] = {
    "145", "10", "24", "81", "55", "17", "4", "110", "42", "35", "29",
    "102", "77", "106", "23", "41", "22", "84", "67", "96", "5", "48", "131",
}
_PURE_AP_ITEMS: set[str] = {"3089", "4645", "3118", "6655", "6653", "2503", "3135", "3157", "4628", "4629", "3116", "3100", "3020", "3165", "4646"}
_PURE_AD_ITEMS: set[str] = {"3031", "6676", "3036", "3032", "3094", "3046", "3006", "6333", "3142", "6696", "6694", "3814", "6698", "6699", "6610", "3074", "3071", "3161", "3053", "3078", "6675", "6673"}


def _clean_cross_contaminated_items(
    item_ids: list[str],
    champion_id: str,
    core_augments: list[str],
    title: str,
) -> list[str]:
    """AP/AD 装备防串味自检：非双修/法转物/物转法/大法师/虚幻武器场景下，剔除孤立串味单件。"""
    if len(item_ids) < 2:
        return item_ids
    text = f"{title} {' '.join(core_augments or [])}"
    allow_hybrid = (
        str(champion_id) in _HYBRID_CHAMP_IDS
        or any(k in text for k in ("魔法转物理", "物理转法术", "魔转物", "物转法", "大法师", "虚幻武器", "双修", "混伤", "AP", "ap", "法爆"))
    )
    if allow_hybrid:
        return item_ids
    ap_hits = [i for i in item_ids if i in _PURE_AP_ITEMS]
    ad_hits = [i for i in item_ids if i in _PURE_AD_ITEMS]
    if len(ad_hits) >= 2 and len(ap_hits) == 1:
        return [i for i in item_ids if i not in _PURE_AP_ITEMS]
    if len(ap_hits) >= 2 and len(ad_hits) == 1:
        return [i for i in item_ids if i not in _PURE_AD_ITEMS]
    return item_ids


def build_creator_playstyle_entries(
    extractions: list[VideoExtractionResult],
) -> list[dict[str, Any]]:
    """按【平台 + 博主 + 关键前提】独立成卡，不再把不同主播强行合并成一个大杂烩方案。

    同一博主若发布了多条视频，仅当 URL 相同或（主核心海克斯 + 有无纯粹主义者 + 有无回归基本功）完全相同时去重，
    其余不同流派 / 不同博主一律独立展示，并明确标注平台、博主名与关键前提标签供玩家自由切换。
    """
    valid = [
        r for r in extractions
        if r.ok and (r.core_augments or len(r.core_item_ids) >= 2 or r.skill_order)
    ]
    if not valid:
        return []

    # 信息量更全（装备数多、有加点、播放高）的排前面
    valid.sort(key=lambda x: (-len(x.core_item_ids), -(1 if x.skill_order else 0), -int(x.views or 0)))

    entries: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    seen_creator_keys: set[tuple[str, str, bool, bool]] = set()

    _overview_ban_re = re.compile(
        r"(一图流|全方位攻略|英雄池|陷阱|盘点|合集|十大|五个|排行|梯度|全英雄|全位置|"
        r"通用出装|公式出装|避坑|蓝本|版本答案|别再出|各个位置|怎么出装|更新公告|大更新|线下解说|决赛)"
    )
    _aug_style_hint_re = re.compile(
        r"(大法师|居家办公|心之钢|钢门|虚幻武器|牙仙子|珠光|踢踏舞|双刀|回归基本功|死亡之环|炼狱|小蜜蜂|"
        r"冲拳|坦克引擎|蛋白粉|装甲|命运|终极刷新|循环|亮剑|歌利亚|尤里卡|王冠|无限|法爆|AP|穿甲|核爆|核弹|"
        r"电刀|爆音|奶枪|种田|变大|双烧|暴击|叠角龙|雪球|易损|残暴|连拨|魔转物|物转法|红蓝|全能)",
        re.I,
    )

    for r in valid:
        surl = str(r.source_url or "").strip()
        if surl and surl in seen_urls:
            continue
        title_s = str(r.title or "")
        if _overview_ban_re.search(title_s):
            continue
        # 必须围绕明确海克斯符文/流派展开，过滤纯泛泛讲解或无关整活切片
        has_aug_focus = any(a[:2] in title_s for a in (r.core_augments or []) if len(a) >= 2) or bool(
            _aug_style_hint_re.search(title_s)
        )
        if not has_aug_focus:
            continue
        author = str(r.author or "").strip() or ("抖音主播" if "douyin.com" in surl else "B站UP主")
        prereqs = _extract_prerequisite_tags(r.core_augments, r.title, r.transcript_text)
        has_purist = any("需纯粹主义者" in t or "需纯粹主义者" in t.replace(" ", "") or t.startswith("⚡ 需") for t in prereqs)
        has_btb = any("回归基本功" in t for t in prereqs)
        primary_aug = r.core_augments[0] if r.core_augments else (r.style_name[:12] if r.style_name else "")

        ckey = (author, primary_aug, has_purist, has_btb)
        if ckey in seen_creator_keys:
            continue
        seen_creator_keys.add(ckey)
        if surl:
            seen_urls.add(surl)

        is_dy = ("douyin.com" in surl) or ("抖音" in str(r.platform or ""))
        plat_label = "抖音实证" if is_dy else "B站实证"
        entry = r.to_playstyle_entry()
        clean_iids = _clean_cross_contaminated_items(
            list(entry.get("coreItemIds") or []),
            str(r.champion_id or ""),
            list(r.core_augments or []),
            title_s,
        )
        entry["coreItemIds"] = clean_iids
        if len(clean_iids) < 2 and not entry.get("skillOrder"):
            continue
        entry["platform"] = plat_label
        entry["creator"] = author
        entry["creators"] = [author]
        entry["creatorCount"] = 1
        fans_val = int(getattr(r, "creator_fans", 0) or 0)
        entry["creatorFans"] = fans_val
        entry["prerequisiteTags"] = prereqs
        entry["sourceUrls"] = [surl] if surl else []
        fans_txt = f" · {fans_val / 10000:.1f}万粉" if fans_val >= 10000 else ""
        entry["hotTag"] = f"{'🎵' if is_dy else '📺'} {author}{fans_txt}"
        entries.append(entry)

    return entries


def cross_verify_hero_extractions(
    extractions: list[VideoExtractionResult],
) -> list[dict[str, Any]]:
    """对同一英雄来自多位头部主播的提取结果进行交叉对比验证，生成共识与差异摘要。"""
    valid = [
        r for r in extractions
        if r.ok and (r.core_augments or len(r.core_item_ids) >= 2 or r.skill_order)
    ]
    if not valid:
        return []

    # 按主核心海克斯（或套路方向）聚类，跨主播比较
    clusters: list[list[VideoExtractionResult]] = []
    for r in valid:
        r_augs = set(r.core_augments)
        placed = False
        for cl in clusters:
            cl_augs = set()
            for x in cl:
                cl_augs.update(x.core_augments)
            if r_augs and (r_augs & cl_augs):
                cl.append(r)
                placed = True
                break
        if not placed:
            clusters.append([r])

    verified_entries: list[dict[str, Any]] = []
    for cl in clusters:
        creators = list(dict.fromkeys(r.author or r.platform for r in cl))
        is_consensus = len(creators) >= 2

        # 统计装备与海克斯出现频次（多主播共同提及的排在最前）
        aug_cnt: dict[str, int] = {}
        item_cnt: dict[str, int] = {}
        item_order: list[str] = []
        skill_votes: list[tuple[str, str, str]] = []
        for r in cl:
            for a in r.core_augments:
                aug_cnt[a] = aug_cnt.get(a, 0) + 1
            for iid in r.core_item_ids:
                item_cnt[iid] = item_cnt.get(iid, 0) + 1
                if iid not in item_order:
                    item_order.append(iid)
            if r.skill_order:
                skill_votes.append((r.skill_order, r.skill_tip, r.author))

        best_rep = max(cl, key=lambda x: (len(x.core_item_ids), 1 if x.skill_order else 0, x.views))
        merged_augs = sorted(aug_cnt.keys(), key=lambda a: (-aug_cnt[a], a))[:4]
        merged_items = sorted(item_order, key=lambda i: (-item_cnt[i], item_order.index(i)))[:6]
        consensus_items = [i for i in merged_items if item_cnt[i] >= 2]
        skill_order = skill_votes[0][0] if skill_votes else ""
        skill_tip = skill_votes[0][1] if skill_votes else ""

        entry = best_rep.to_playstyle_entry()
        entry["coreAugments"] = merged_augs
        entry["coreItemIds"] = merged_items
        entry["skillOrder"] = skill_order
        entry["skillTip"] = skill_tip
        entry["creatorCount"] = len(creators)
        entry["creators"] = creators
        entry["sourceUrls"] = list(dict.fromkeys(r.source_url for r in cl if r.source_url))
        if is_consensus:
            entry["platform"] = "多主播共识验证"
            entry["hotTag"] = f"🏆 {len(creators)}位主播共识"
            entry["summary"] = (
                f"经【{' / '.join(creators[:3])}】交叉对比验证（共识核心装备 {len(consensus_items)} 件）："
                f"{best_rep.title}"
            )
        else:
            entry["platform"] = f"{best_rep.platform or 'B站'}头部实证"
        verified_entries.append(entry)

    verified_entries.sort(key=lambda e: (-int(e.get("creatorCount") or 1), -len(e.get("coreItemIds") or [])))
    return verified_entries


def sync_creators_video_incremental(
    store: DongxiuSkinMayhemDataStore,
    per_creator: int = 12,
    max_transcribe: int = 6,
    whisper_model: str = "base",
    rate_limit_sec: float = 1.0,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """供「手动更新数据」按钮直接调用的多主播视频增量提取与交叉对比合库引擎。

    自动读取本地 auth_cookies.txt（B站/抖音登录态）与 creator_pool.json，
    断点续跑、跳过 >15 分钟长录像、严守零造假门槛并保护 bili_verified_* 条目。
    """
    import time as _time
    from collections import defaultdict
    from datetime import datetime
    from .fsutil import atomic_write_json

    data_dir = Path(store.data_dir)
    pool_path = data_dir / "creator_pool.json"
    if not pool_path.exists():
        return {"ok": False, "added": 0, "message": "未找到 creator_pool.json"}

    rt = has_video_extractor_runtime()
    if not (rt["yt_dlp"] and rt["faster_whisper"]):
        return {"ok": False, "added": 0, "message": "缺少 yt-dlp/faster-whisper"}

    pool_cfg = json.loads(pool_path.read_text(encoding="utf-8"))
    creators = [c for c in (pool_cfg.get("creators") or []) if c.get("enabled") and c.get("channel_url")]
    creators.sort(key=lambda c: -int(c.get("priority") or 0))
    if not creators:
        return {"ok": False, "added": 0, "message": "暂无启用的头部主播"}

    extractor = DongxiuSkinMayhemVideoExtractor(
        store,
        whisper_model_size=whisper_model,
        max_audio_seconds=240,
    )

    ckpt_path = data_dir / "multi_creator_checkpoint.json"
    audit_path = data_dir / "multi_creator_audit.md"
    ckpt: dict[str, Any] = {}
    if ckpt_path.exists():
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        except Exception:
            ckpt = {}
    cached_videos: dict[str, dict[str, Any]] = ckpt.setdefault("videos", {})

    by_hero: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ok_creators = 0

    # 1) 抖音博主走单次无头浏览器会话批量扫描（10 位博主共用一次 Chromium 启动，省去 ~60s）
    dy_creators = [c for c in creators if "douyin.com" in str(c.get("channel_url") or "").lower()]
    dy_batch_map: dict[str, list[dict[str, Any]]] = {}
    if dy_creators:
        if on_progress:
            on_progress(f"批量扫描抖音 {len(dy_creators)} 位博主...")
        from .mayhem_douyin_helper import fetch_douyin_creators_batch_subprocess

        dy_batch_map = fetch_douyin_creators_batch_subprocess(
            [str(c.get("channel_url") or "") for c in dy_creators],
            store.data_dir,
            max_videos=per_creator,
        )

    bili_idx = 0
    for c in creators:
        ch_url = str(c.get("channel_url") or "")
        if "douyin.com" in ch_url.lower():
            vids = extractor.fetch_creator_channel_videos(
                c, max_videos=per_creator, prefetched_raw_entries=dy_batch_map.get(ch_url, [])
            )
        else:
            bili_idx += 1
            if bili_idx > 1:
                _time.sleep(0.6)
            if on_progress:
                on_progress(f"扫描B站主播({bili_idx}/{len(creators) - len(dy_creators)})")
            vids = extractor.fetch_creator_channel_videos(c, max_videos=per_creator)
        short_vids = [v for v in vids if int(v.get("duration_sec") or 0) <= 900]
        if short_vids:
            ok_creators += 1
        for v in short_vids:
            by_hero[v["champion_id"]].append(v)

    hero_rank = sorted(
        by_hero.keys(),
        key=lambda cid: (
            -len({v["creator_id"] for v in by_hero[cid]}),
            -max(int(v.get("views") or 0) for v in by_hero[cid]),
        ),
    )

    transcribed_now = 0
    transcribed_by_plat: dict[str, int] = {"bili": 0, "douyin": 0}
    per_plat_cap = max(2, (max_transcribe + 1) // 2)
    hero_raw_results: dict[str, list[VideoExtractionResult]] = defaultdict(list)

    # 先按平台均衡挑出待转写候选，确保 B站 与 抖音 两大平台都能稳定产出实证套路
    bili_heroes = [cid for cid in hero_rank if any("抖音" != str(v.get("platform") or "") for v in by_hero[cid])]
    dy_heroes = [cid for cid in hero_rank if any(str(v.get("platform") or "") == "抖音" for v in by_hero[cid])]
    interleaved_heroes: list[str] = []
    seen_h: set[str] = set()
    max_len = max(len(bili_heroes), len(dy_heroes))
    for i in range(max_len):
        if i < len(dy_heroes) and dy_heroes[i] not in seen_h:
            interleaved_heroes.append(dy_heroes[i])
            seen_h.add(dy_heroes[i])
        if i < len(bili_heroes) and bili_heroes[i] not in seen_h:
            interleaved_heroes.append(bili_heroes[i])
            seen_h.add(bili_heroes[i])
    for cid in hero_rank:
        if cid not in seen_h:
            interleaved_heroes.append(cid)
            seen_h.add(cid)

    _teach_kw_re = re.compile(r"(出装|教学|玩法|焚诀|焚决|一图流|攻略|思路|蓝本)")
    for cid in interleaved_heroes:
        vids = sorted(
            by_hero[cid],
            key=lambda v: (
                -(1 if _teach_kw_re.search(str(v.get("title") or "")) else 0),
                -(1 if 45 <= int(v.get("duration_sec") or 0) <= 600 else 0),
                -int(v.get("priority") or 0),
                -int(v.get("views") or 0),
            ),
        )
        picked_vids: set[str] = set()
        for v in vids:
            if len(picked_vids) >= 5:
                break
            vid_key = v["video_id"] or v["url"]
            if vid_key in picked_vids:
                continue
            if vid_key in cached_videos:
                hero_raw_results[cid].append(VideoExtractionResult(**cached_videos[vid_key]))
                picked_vids.add(vid_key)
                continue
            if transcribed_now >= max_transcribe:
                continue
            plat_bucket = "douyin" if str(v.get("platform") or "") == "抖音" else "bili"
            if dy_heroes and bili_heroes and transcribed_by_plat[plat_bucket] >= per_plat_cap:
                continue

            if on_progress:
                on_progress(f"提取视频({transcribed_now + 1}/{max_transcribe}) [{v['platform']}] {v['champion_name']}")
            res = extractor.extract_from_url(v["url"], champion_id_hint=cid)
            transcribed_now += 1
            transcribed_by_plat[plat_bucket] += 1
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
                picked_vids.add(vid_key)
                ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
                atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
            _time.sleep(rate_limit_sec)

    # 按【平台 + 博主 + 关键前提】独立成卡入库（不强行跨主播合并，严守零造假红线）
    verified_by_hero: dict[str, list[dict[str, Any]]] = {}
    for cid, res_list in hero_raw_results.items():
        entries = build_creator_playstyle_entries(res_list)
        strong = [e for e in entries if e.get("coreAugments") and (len(e.get("coreItemIds") or []) >= 2 or e.get("skillOrder"))]
        if strong:
            verified_by_hero[cid] = strong

    tp_path = data_dir / "trending_playstyles.json"
    tp = json.loads(tp_path.read_text(encoding="utf-8")) if tp_path.exists() else {}
    added = 0
    for cid, entries in verified_by_hero.items():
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
            added += 1
        tp[cid] = cur
    if added > 0:
        atomic_write_json(tp_path, tp, ensure_ascii=False, indent=2)

    # 同步刷新审计表
    lines = [
        f"# 海克斯大乱斗·多平台头部主播独立实证报告 ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})",
        "",
        f"- 有效扫描头部主播：{ok_creators}/{len(creators)} 位 | 覆盖英雄：{len(hero_rank)} 位",
        f"- 本轮新转写：{transcribed_now} 条 | 累计缓存：{len(cached_videos)} 条 | 新增独立实证方案：{added} 套",
        "",
        "| 英雄 | 来源与博主 | 关键前提 | 核心海克斯 | 原视频实证装备 | 技能加点 | 原视频验真链接 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for cid, entries in verified_by_hero.items():
        cname = str((store.champions.get(cid) or {}).get("name") or cid)
        for e in entries:
            inames = [str((store.items.get(str(i)) or {}).get("name") or i) for i in (e.get("coreItemIds") or [])]
            src_col = f"{e.get('platform', '')} · {e.get('creator') or '/'.join(e.get('creators') or [])}"
            prereq_col = " / ".join(e.get("prerequisiteTags") or [])
            lines.append(
                f"| {cname}({cid}) | {src_col} | {prereq_col} | "
                f"{' / '.join(e.get('coreAugments') or [])} | {' + '.join(inames) or '(见原视频)'} | "
                f"{e.get('skillOrder') or '(未提)'} | {e.get('sourceUrl', '')} |"
            )
    audit_path.write_text("\n".join(lines), encoding="utf-8")

    return {
        "ok": True,
        "ok_creators": ok_creators,
        "total_creators": len(creators),
        "heroes_discovered": len(hero_rank),
        "transcribed_now": transcribed_now,
        "added": added,
        "message": f"多主播扫描 {ok_creators}/{len(creators)} 位，新增 {added} 套独立实证方案",
    }


def sync_single_champion_videos(
    store: DongxiuSkinMayhemDataStore,
    champion_id: int | str,
    max_videos: int = 4,
    whisper_model: str = "base",
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """针对单个英雄一键定向搜索 B站 高播教学视频（多流派/多博主），提取并独立成卡写入本地套路库。"""
    import time as _time
    from datetime import datetime
    from .fsutil import atomic_write_json

    cid = str(champion_id)
    champ = store.champions.get(cid) or {}
    cname = str(champ.get("name") or cid)
    if not champ:
        return {"ok": False, "added": 0, "message": f"未找到英雄 {cid}"}

    rt = has_video_extractor_runtime()
    if not rt["yt_dlp"]:
        return {"ok": False, "added": 0, "message": "缺少 yt-dlp 依赖"}

    extractor = DongxiuSkinMayhemVideoExtractor(
        store,
        whisper_model_size=whisper_model,
        max_audio_seconds=200,
    )

    if on_progress:
        on_progress(f"正在定向搜索 {cname} 的 B站 最新海克斯教学视频...")
    candidates = extractor.search_hero_teaching_videos(cid, limit=max(max_videos + 3, 6))
    if not candidates:
        return {"ok": False, "added": 0, "message": f"暂未搜到 {cname} 的高播海克斯教学视频（请检查 B站 登录态）"}

    data_dir = Path(store.data_dir)
    ckpt_path = data_dir / "multi_creator_checkpoint.json"
    ckpt: dict[str, Any] = {}
    if ckpt_path.exists():
        try:
            ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        except Exception:
            ckpt = {}
    cached_videos: dict[str, dict[str, Any]] = ckpt.setdefault("videos", {})

    extracted: list[VideoExtractionResult] = []
    processed = 0
    for cand in candidates:
        if processed >= max_videos:
            break
        bvid = str(cand.get("bvid") or "")
        url = str(cand.get("url") or "")
        if not url:
            continue
        if bvid and bvid in cached_videos:
            extracted.append(VideoExtractionResult(**cached_videos[bvid]))
            processed += 1
            continue
        processed += 1
        if on_progress:
            on_progress(f"正在提取 {cname} 教学 ({processed}/{min(max_videos, len(candidates))})：{cand.get('author', '')}...")
        res = extractor.extract_from_url(url, champion_id_hint=cid)
        if res.ok:
            res.author = str(cand.get("author") or res.author or "B站UP主")
            res.platform = "B站"
            extracted.append(res)
            if bvid:
                cached_videos[bvid] = {
                    "ok": res.ok,
                    "source_url": res.source_url,
                    "platform": "B站",
                    "video_id": res.video_id,
                    "title": res.title,
                    "author": res.author,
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
                ckpt["updated_at"] = datetime.now().isoformat(timespec="seconds")
                atomic_write_json(ckpt_path, ckpt, ensure_ascii=False, indent=2)
        _time.sleep(0.5)

    entries = build_creator_playstyle_entries(extracted)
    strong = [e for e in entries if e.get("coreAugments") and (len(e.get("coreItemIds") or []) >= 2 or e.get("skillOrder"))]

    tp_path = data_dir / "trending_playstyles.json"
    tp = json.loads(tp_path.read_text(encoding="utf-8")) if tp_path.exists() else {}
    cur = list(tp.get(cid) or [])
    existing_urls = {str(x.get("sourceUrl") or "") for x in cur}
    existing_ids = {str(x.get("id") or "") for x in cur}
    added = 0
    for e in strong:
        if e.get("id") in existing_ids or (e.get("sourceUrl") and e.get("sourceUrl") in existing_urls):
            continue
        cur.insert(0, e)
        existing_ids.add(str(e.get("id") or ""))
        existing_urls.add(str(e.get("sourceUrl") or ""))
        added += 1
    if added > 0:
        tp[cid] = cur
        atomic_write_json(tp_path, tp, ensure_ascii=False, indent=2)
        store.load_local()

    return {
        "ok": True,
        "added": added,
        "total_for_hero": len(cur),
        "message": f"{cname} 新增 {added} 套独立实证方案（当前共 {len(cur)} 套）" if added > 0 else f"{cname} 扫描 {processed} 条视频，暂无更多新实证方案（当前共 {len(cur)} 套）",
    }
