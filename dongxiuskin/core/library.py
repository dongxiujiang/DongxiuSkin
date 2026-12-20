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
                    # 防止恶意或损坏索引通过 ".." 逃逸皮肤库目录
                    norm_parts = Path(s.replace("\\", "/")).parts
                    if ".." in norm_parts:
                        continue
                    rec["rel_path"] = s
                    rec["path"] = root_prefix + (s.replace("/", sep) if "/" in s else s)
            loaded.append(rec)
        self.skins = loaded
        return self.skins

    @staticmethod
    def normalize_champion(name: str) -> str:
        """把 WAD 文件名（如 MonsterTaliyah）规整为 LCU champion id 风格。"""
        special = {
            "MonsterTaliyah": "Taliyah", "KaiSa": "Kaisa", "ChoGath": "Chogath",
            "DrMundo": "DrMundo", "JarvanIV": "JarvanIV", "RekSai": "RekSai",
            "Velkoz": "Velkoz", "KogMaw": "KogMaw", "XinZhao": "XinZhao",
        }
        return special.get(name, name)
