"""DongxiuSkinI18n - 纯显示层国服官方中文名称映射（只读，绝不改动底层 skin_id/path/WAD）。

数据来源：data/dongxiuskin-zh-cn.json（离线静态映射表，随文件夹移动不失效）。
支持：
  - 英雄英文标识 -> 国服中文名 / 称号（如 Yasuo -> 亚索 / 疾风剑豪）
  - skin_id -> 国服官方皮肤/炫彩中文名（如 157009 -> 黑夜使者 亚索）
  - 缺失条目自动回退原英文名，绝不报错、绝不影响挂载与 LCU 通信。
"""
from __future__ import annotations

import json
from pathlib import Path

from .config import DONGXIUSKIN_APP_DIR


class DongxiuSkinZhMap:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (DONGXIUSKIN_APP_DIR / "data" / "dongxiuskin-zh-cn.json")
        self._loaded = False
        self._champions: dict[str, str] = {}
        self._champions_lower: dict[str, str] = {}
        self._titles: dict[str, str] = {}
        self._titles_lower: dict[str, str] = {}
        self._skins: dict[str, str] = {}

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        champs = data.get("champions") or {}
        titles = data.get("champion_titles") or {}
        skins = data.get("skins") or {}
        if isinstance(champs, dict):
            self._champions = {str(k): str(v) for k, v in champs.items() if k and v}
            self._champions_lower = {k.lower(): v for k, v in self._champions.items()}
        if isinstance(titles, dict):
            self._titles = {str(k): str(v) for k, v in titles.items() if k and v}
            self._titles_lower = {k.lower(): v for k, v in self._titles.items()}
        if isinstance(skins, dict):
            self._skins = {str(k): str(v) for k, v in skins.items() if k and v}

    def reload(self) -> None:
        self._loaded = False
        self._ensure_loaded()

    def champion_name(self, en_champ: str) -> str:
        if not self._loaded:
            self._ensure_loaded()
        if not en_champ:
            return ""
        hit = self._champions.get(en_champ)
        if hit:
            return hit
        key = str(en_champ).strip()
        if not key:
            return ""
        low = key.lower()
        hit = self._champions.get(key) or self._champions_lower.get(low)
        if hit:
            return hit
        # 兼容极少数带语言后缀的包名，如 Jinx.en_US / Mordekaiser.en_US
        base = key.split(".", 1)[0]
        if base != key:
            hit = self._champions.get(base) or self._champions_lower.get(base.lower())
            if hit:
                return hit
        if low == "common":
            return "通用"
        return key

    def champion_title(self, en_champ: str) -> str:
        if not self._loaded:
            self._ensure_loaded()
        if not en_champ:
            return ""
        hit = self._titles.get(en_champ)
        if hit:
            return hit
        key = str(en_champ).strip()
        if not key:
            return ""
        hit = self._titles.get(key) or self._titles_lower.get(key.lower())
        if hit:
            return hit
        base = key.split(".", 1)[0]
        if base != key:
            return self._titles.get(base) or self._titles_lower.get(base.lower()) or ""
        return ""

    def champion_label(self, en_champ: str) -> str:
        key = str(en_champ or "").strip()
        if not key:
            return ""
        zh = self.champion_name(key)
        return f"{zh} ({key})" if zh and zh != key else key

    def skin_name(self, skin_id: int | str, fallback: str = "") -> str:
        if not self._loaded:
            self._ensure_loaded()
        if not skin_id:
            return str(fallback or "")
        sid = str(skin_id)
        hit = self._skins.get(sid)
        if hit is not None:
            return hit
        sid_s = sid.strip()
        if sid_s != sid:
            hit = self._skins.get(sid_s)
            if hit is not None:
                return hit
        return str(fallback or "")

    def search_haystack(self, skin_id: int | str, en_name: str, en_champ: str) -> str:
        zh_s = self.skin_name(skin_id, "")
        zh_c = self.champion_name(en_champ)
        zh_t = self.champion_title(en_champ)
        return f"{skin_id} {zh_s} {zh_c} {zh_t} {en_name} {en_champ}".lower()


_DEFAULT_ZH_MAP = DongxiuSkinZhMap()


def dongxiuskin_zh_champion(en_champ: str) -> str:
    return _DEFAULT_ZH_MAP.champion_name(en_champ)


def dongxiuskin_zh_champion_title(en_champ: str) -> str:
    return _DEFAULT_ZH_MAP.champion_title(en_champ)


def dongxiuskin_zh_champion_label(en_champ: str) -> str:
    return _DEFAULT_ZH_MAP.champion_label(en_champ)


def dongxiuskin_zh_skin(skin_id: int | str, fallback: str = "") -> str:
    return _DEFAULT_ZH_MAP.skin_name(skin_id, fallback)


def dongxiuskin_search_haystack(skin_id: int | str, en_name: str, en_champ: str) -> str:
    return _DEFAULT_ZH_MAP.search_haystack(skin_id, en_name, en_champ)
