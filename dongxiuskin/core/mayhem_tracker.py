"""DongxiuSkinMayhemTracker - 局内对局状态感知（只读 Riot Live Client API 2999 + LCU 兜底）。

通过本机官方只读接口 https://127.0.0.1:2999/liveclientdata/allgamedata 获取：
  - 是否处于对局中、当前游戏模式与对局时长
  - 当前操控英雄 ID / 名称（兼容大乱斗最后 1 秒换人）
  - 实时英雄等级与已购装备 ID 列表（用于自动标注已出装备与下一件推荐）
"""
from __future__ import annotations

import json
import ssl
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .mayhem_data import DongxiuSkinMayhemDataStore

LIVE_CLIENT_URL = "https://127.0.0.1:2999/liveclientdata/allgamedata"


@dataclass
class MayhemGameSnapshot:
    in_game: bool = False
    game_mode: str = ""
    game_time: float = 0.0
    champion_id: int = 0
    champion_name: str = ""
    level: int = 1
    owned_item_ids: list[str] = field(default_factory=list)
    is_dead: bool = False


class DongxiuSkinMayhemTracker:
    """无侵入式对局状态追踪器。"""

    def __init__(self, store: DongxiuSkinMayhemDataStore) -> None:
        self.store = store
        self._ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._ssl_ctx.check_hostname = False
        self._ssl_ctx.verify_mode = ssl.CERT_NONE
        self._name_to_id: dict[str, int] = {}
        self._rebuild_name_index()

    def _rebuild_name_index(self) -> None:
        mapping: dict[str, int] = {}
        for cid, info in self.store.champions.items():
            try:
                cid_i = int(cid)
            except ValueError:
                continue
            name = str(info.get("name") or "").strip()
            title = str(info.get("title") or "").strip()
            alias = str(info.get("alias") or "").strip()
            for token in (name, title, alias):
                if token:
                    mapping[token] = cid_i
                    mapping[token.lower()] = cid_i
                    compact = token.replace(" ", "").replace("'", "").replace("·", "").lower()
                    if compact:
                        mapping[compact] = cid_i
        self._name_to_id = mapping

    def resolve_champion_id(self, name: str, fallback_cid: int = 0) -> int:
        if not self._name_to_id and self.store.loaded:
            self._rebuild_name_index()
        key = (name or "").strip()
        if not key:
            return fallback_cid
        if key in self._name_to_id:
            return self._name_to_id[key]
        low = key.lower()
        if low in self._name_to_id:
            return self._name_to_id[low]
        # 宽松包含匹配（应对国服称号+名拼接）
        for k, cid in self._name_to_id.items():
            if len(k) >= 2 and (k in key or key in k):
                return cid
        return fallback_cid

    def poll(self, fallback_champion_id: int = 0, timeout: float = 0.8) -> MayhemGameSnapshot:
        """轮询一次 Live Client API；未进入对局时快速返回 in_game=False。"""
        try:
            req = urllib.request.Request(LIVE_CLIENT_URL)
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_ctx) as resp:
                if resp.status != 200:
                    return MayhemGameSnapshot(in_game=False)
                data: dict[str, Any] = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:
            return MayhemGameSnapshot(in_game=False)

        game_data = data.get("gameData") or {}
        active_player = data.get("activePlayer") or {}
        all_players = data.get("allPlayers") or []

        game_mode = str(game_data.get("gameMode") or "")
        game_time = float(game_data.get("gameTime") or 0.0)
        level = int(active_player.get("level") or 1)

        # 定位当前玩家在 allPlayers 中的记录（兼容国服 WeGame/TGP 的 riotIdGameName 与去 # 后缀匹配）
        def _base_name(s: str) -> str:
            return s.split("#", 1)[0].strip().lower() if s else ""

        active_riot_id = str(active_player.get("riotId") or "").strip()
        active_riot_gn = str(active_player.get("riotIdGameName") or "").strip()
        active_summoner = str(active_player.get("summonerName") or "").strip()
        active_bases = {b for b in (_base_name(active_riot_id), _base_name(active_riot_gn), _base_name(active_summoner)) if b}

        champ_name = ""
        raw_champ_name = ""
        owned_items: list[str] = []

        matched_player: dict[str, Any] | None = None
        for p in all_players:
            p_riot = str(p.get("riotId") or "").strip()
            p_riot_gn = str(p.get("riotIdGameName") or "").strip()
            p_sum = str(p.get("summonerName") or "").strip()
            if (
                (active_riot_id and p_riot == active_riot_id)
                or (active_summoner and p_sum == active_summoner)
                or (active_riot_gn and p_riot_gn and p_riot_gn == active_riot_gn)
            ):
                matched_player = p
                break

        if matched_player is None and active_bases:
            for p in all_players:
                p_bases = {
                    b for b in (
                        _base_name(str(p.get("riotId") or "")),
                        _base_name(str(p.get("riotIdGameName") or "")),
                        _base_name(str(p.get("summonerName") or "")),
                    ) if b
                }
                if active_bases & p_bases:
                    matched_player = p
                    break

        is_dead = False
        if matched_player is not None:
            champ_name = str(matched_player.get("championName") or "")
            raw_champ_name = str(matched_player.get("rawChampionName") or "")
            is_dead = bool(matched_player.get("isDead", False))
            for it in (matched_player.get("items") or []):
                iid = it.get("itemID")
                if iid is not None and int(iid) > 0:
                    owned_items.append(str(int(iid)))

        cid = self.resolve_champion_id(champ_name, fallback_cid=0)
        if cid <= 0 and raw_champ_name:
            # 兜底解析 game_character_displayname_Lucian 末尾英文别名
            tail = raw_champ_name.rsplit("_", 1)[-1]
            cid = self.resolve_champion_id(tail, fallback_cid=0)
        if cid <= 0:
            cid = fallback_champion_id
        if not champ_name and cid > 0:
            champ_name = str((self.store.champions.get(str(cid)) or {}).get("name") or "")

        return MayhemGameSnapshot(
            in_game=True,
            game_mode=game_mode,
            game_time=game_time,
            champion_id=cid,
            champion_name=champ_name,
            level=level,
            owned_item_ids=owned_items,
            is_dead=is_dead,
        )
