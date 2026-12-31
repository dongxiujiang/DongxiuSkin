"""DongxiuSkinLibrary - 扫描 .fantome 库并建立可移植相对路径索引。

索引文件 data/dongxiuskin-library.json，结构：
  { "generated": "...", "root": "skins", "count": N, "skins": [ {..meta.., "path": "<相对路径>"} ] }
加载索引时动态拼接为当前目录下的绝对路径，移动文件夹不失效。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .config import DONGXIUSKIN_APP_DIR
from .fsutil import atomic_write_json, backup_corrupt_file
from .skinpack import DongxiuSkinPack

# 大体积皮肤提醒阈值（默认 50 MB，载入耗时明显较长）
LARGE_SKIN_THRESHOLD_BYTES = 50 * 1024 * 1024


class DongxiuSkinLibrary:
    def __init__(self, root: str | Path, index_path: str | Path | None = None) -> None:
        self.root = Path(root).resolve()
        self.index_path = (
            Path(index_path)
            if index_path
            else DONGXIUSKIN_APP_DIR / "data" / "dongxiuskin-library.json"
        )
        self.skins: list[dict] = []

    def _to_rel_path(self, path_str: str | Path) -> str:
        p = Path(path_str)
        if not p.is_absolute():
            return p.as_posix()
        try:
            return p.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return str(p)

    def _to_abs_path(self, path_str: str) -> str:
        p = Path(path_str)
        if p.is_absolute():
            return str(p)
        resolved = (self.root / p).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"path escapes skin library root: {path_str}") from exc
        return str(resolved)

    def scan(self, limit: int | None = None) -> list[dict]:
        found: Iterable[Path] = self.root.rglob("*.fantome")
        result: list[dict] = []
        for idx, path in enumerate(found):
            if limit is not None and idx >= limit:
                break
            try:
                pack = DongxiuSkinPack.open(path)
            except (OSError, ValueError, KeyError):
                continue
            rec = asdict(pack.meta)
            patch_match = re.search(r"Patch\s*([\d.]+)", rec.get("version", ""), re.I)
            rec["patch"] = patch_match.group(1) if patch_match else ""
            rec.update({"path": str(path.resolve()), "size": pack.size, "file": path.name})
            result.append(rec)
        self.skins = result
        return result

    def save_index(self) -> Path:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = []
        for item in self.skins:
            rec = dict(item)
            if "path" in rec:
                rec["path"] = self._to_rel_path(rec["path"])
            serialized.append(rec)
        payload = {
            "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "root": self.root.name,
            "count": len(serialized),
            "skins": serialized,
        }
        return atomic_write_json(self.index_path, payload, ensure_ascii=False, indent=1)

    def load_index(self) -> list[dict]:
        if not self.index_path.exists():
            return []
        try:
            payload = json.loads(self.index_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("index root must be a JSON object")
            raw_skins = payload.get("skins", [])
            if not isinstance(raw_skins, list):
                raise ValueError("index skins field must be a list")
        except (ValueError, OSError):
            backup_corrupt_file(self.index_path)
            self.skins = []
            return []
        root_prefix = str(self.root) + os.sep
        sep = os.sep
        loaded: list[dict] = []
        for item in raw_skins:
            if not isinstance(item, dict):
                continue
            rec = dict(item)
            raw = rec.get("path")
            if raw:
                s = str(raw)
                if not os.path.isabs(s):
                    # 快速路径防穿越：仅当包含 ".." 时才拆段校验，避免对 11,000+ 条目重复构造 Path
                    if ".." in s and ".." in Path(s.replace("\\", "/")).parts:
                        continue
                    rec["rel_path"] = s
                    rec["path"] = root_prefix + (s.replace("/", sep) if "/" in s else s)
            loaded.append(rec)
        self.skins = loaded
        return self.skins

    def audit_availability(self, large_threshold_bytes: int = LARGE_SKIN_THRESHOLD_BYTES) -> dict:
        """启动期快速检查本地皮肤包可用性（仅 stat 零解压），并识别需要长时间载入的大体积皮肤。"""
        threshold = max(1, int(large_threshold_bytes))
        available_ids: list[int] = []
        large_ids: list[int] = []
        large_skins: list[dict] = []
        unavailable_count = 0

        for rec in self.skins:
            sid = int(rec.get("skin_id") or 0)
            p_str = str(rec.get("path") or "").strip()
            size = 0
            reason = ""
            if not p_str or not os.path.isfile(p_str):
                reason = "file_missing"
            else:
                try:
                    size = int(os.path.getsize(p_str))
                except OSError:
                    size = 0
                    reason = "stat_failed"
                else:
                    if size <= 0:
                        reason = "empty_file"

            is_ok = reason == ""
            is_large = is_ok and size >= threshold
            rec["available"] = is_ok
            rec["size_bytes"] = size
            rec["large_skin"] = is_large
            rec["unavailable_reason"] = reason

            if is_ok:
                if sid > 0:
                    available_ids.append(sid)
                if is_large:
                    if sid > 0:
                        large_ids.append(sid)
                    large_skins.append({
                        "skin_id": sid,
                        "name": str(rec.get("name") or f"皮肤#{sid}"),
                        "size_mb": round(size / (1024 * 1024), 1),
                    })
            else:
                unavailable_count += 1

        large_skins.sort(key=lambda x: x["size_mb"], reverse=True)
        return {
            "total": len(self.skins),
            "available_count": len(available_ids),
            "available_skin_ids": available_ids,
            "unavailable_count": unavailable_count,
            "large_skin_count": len(large_skins),
            "large_skin_ids": large_ids,
            "large_skins": large_skins,
        }

    def usable_skins(self) -> list[dict]:
        """仅返回通过本地可用性检查的皮肤列表。"""
        return [s for s in self.skins if s.get("available", False)]

    @staticmethod
    def normalize_champion(name: str) -> str:
        """把 WAD 文件名（如 MonsterTaliyah）规整为 LCU champion id 风格。"""
        special = {
            "MonsterTaliyah": "Taliyah", "KaiSa": "Kaisa", "ChoGath": "Chogath",
            "DrMundo": "DrMundo", "JarvanIV": "JarvanIV", "RekSai": "RekSai",
            "Velkoz": "Velkoz", "KogMaw": "KogMaw", "XinZhao": "XinZhao",
        }
        return special.get(name, name)
