"""DongxiuSkinPack - .fantome 皮肤包解析。

.fantome 实为 ZIP 容器：
  META/info.json        皮肤元数据 {Name, Author, Description, Version}
  WAD/<Champion>.wad.client   资源覆盖存档（可被 CSLOL/LTK 直接挂载）
  (部分包额外含 .fantome 嵌套或 RAW/ 目录)
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class DongxiuSkinMeta:
    name: str
    author: str = ""
    description: str = ""
    version: str = ""
    champion: str = ""
    skin_id: int = 0
    source: str = "classic"

    @classmethod
    def from_dict(cls, data: dict[str, Any], **extra: Any) -> "DongxiuSkinMeta":
        return cls(
            name=str(data.get("Name") or data.get("name") or ""),
            author=str(data.get("Author") or data.get("author") or ""),
            description=str(data.get("Description") or data.get("description") or ""),
            version=str(data.get("Version") or data.get("version") or ""),
            **extra,
        )


@dataclass
class DongxiuSkinPack:
    path: Path
    meta: DongxiuSkinMeta
    wad_entries: list[str] = field(default_factory=list)
    size: int = 0
    sha256: str = ""

    @property
    def skin_id(self) -> int:
        return self.meta.skin_id or int(self.path.stem or 0)

    @classmethod
    def open(cls, path: str | Path) -> "DongxiuSkinPack":
        p = Path(path)
        size = p.stat().st_size
        with zipfile.ZipFile(p) as zf:
            names = zf.namelist()
            meta_raw: dict[str, Any] = {}
            meta_file = next((n for n in names if n.upper() == "META/INFO.JSON"), None)
            if meta_file:
                try:
                    meta_raw = json.loads(zf.read(meta_file).decode("utf-8-sig", "replace"))
                except (ValueError, KeyError):
                    meta_raw = {}
            wads = [n for n in names if n.lower().endswith(".wad.client")]
            champion = ""
            if wads:
                champion = wads[0].split("/")[-1].removesuffix(".wad.client")
            stem = p.stem
            skin_id = int(stem) if stem.isdigit() else 0
            source = "classic" if "classic" in p.parts[-4:-1] or "classic" in str(p.parent.parent).lower() else "skins"
        meta = DongxiuSkinMeta.from_dict(
            meta_raw,
            champion=champion,
            skin_id=skin_id,
            source=source,
        )
        return cls(path=p, meta=meta, wad_entries=wads, size=size)

    def compute_hash(self) -> str:
        h = hashlib.sha256()
        with self.path.open("rb") as fh:
            while chunk := fh.read(1 << 20):
                h.update(chunk)
        self.sha256 = h.hexdigest()
        return self.sha256

    def extract_wads(self, target: str | Path) -> list[Path]:
        out: list[Path] = []
        target = Path(target)
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(self.path) as zf:
            for name in self.wad_entries:
                dest = target / Path(name).name
                with zf.open(name) as src, dest.open("wb") as dst:
                    while chunk := src.read(1 << 20):
                        dst.write(chunk)
                out.append(dest)
        return out
