"""DongxiuSkinAudio - 纯标准库 WAD v3 语音（VO）与技能音效（SFX）重映射引擎。

原理（对齐 Rose / D-Mod / ikun）：
  1. 游戏本体的中文语音位于 Game/DATA/FINAL/Champions/<Hero>.zh_CN.wad.client，
     技能音效位于 Game/DATA/FINAL/Champions/<Hero>.wad.client；
     即使在 .zh_CN.wad.client 内，WAD 虚拟路径哈希仍统一使用 vo/en_us/...（小写 xxHash64）。
  2. 优先解析 mods/<skin_id>/META/rose_sounds.json 中的 copies 列表；
  3. 若皮肤无 rose_sounds.json，自动探测游戏本体 WAD 中是否存在对应 Skin{NN} 的
     VO (audio.bnk / events.bnk / audio.wpk) 与 SFX (audio.bnk / audio.wpk) 条目
     （不触碰 SFX_events.bnk，避免基础事件静音）。
  4. 在 mod-tools mkoverlay 之后、ltk_compat stamp 之前，以零重压缩方式修改 WAD v3
     条目表（TOC），将 Base 槽位哈希指向目标皮肤音频数据偏移，耗时仅 ~20-50ms。
"""
from __future__ import annotations

import json
import shutil
import struct
from dataclasses import dataclass, field
from pathlib import Path

_PRIME1 = 11400714785074694791
_PRIME2 = 14029467366897019727
_PRIME3 = 1609587929392839161
_PRIME4 = 9650029242287828579
_PRIME5 = 2870177450012600261
_MASK64 = 0xFFFFFFFFFFFFFFFF

_WAD_HDR_SIZE = 272
_WAD_ENTRY_SIZE = 32
_WAD_ENTRY_FMT = "<QIIIBBHQ"


def _rotl64(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & _MASK64


def _round(acc: int, inp: int) -> int:
    acc = (acc + inp * _PRIME2) & _MASK64
    acc = _rotl64(acc, 31)
    return (acc * _PRIME1) & _MASK64


def _merge_round(acc: int, val: int) -> int:
    val = _round(0, val)
    acc ^= val
    return (acc * _PRIME1 + _PRIME4) & _MASK64


def dongxiuskin_xxh64(data: bytes, seed: int = 0) -> int:
    """纯 Python xxHash64（seed=0），与 Riot WAD v3 路径哈希完全一致。"""
    n = len(data)
    p = 0
    if n >= 32:
        v1 = (seed + _PRIME1 + _PRIME2) & _MASK64
        v2 = (seed + _PRIME2) & _MASK64
        v3 = seed & _MASK64
        v4 = (seed - _PRIME1) & _MASK64
        limit = n - 32
        while p <= limit:
            k1, k2, k3, k4 = struct.unpack_from("<QQQQ", data, p)
            v1 = _round(v1, k1)
            v2 = _round(v2, k2)
            v3 = _round(v3, k3)
            v4 = _round(v4, k4)
            p += 32
        h64 = (_rotl64(v1, 1) + _rotl64(v2, 7) + _rotl64(v3, 12) + _rotl64(v4, 18)) & _MASK64
        h64 = _merge_round(h64, v1)
        h64 = _merge_round(h64, v2)
        h64 = _merge_round(h64, v3)
        h64 = _merge_round(h64, v4)
    else:
        h64 = (seed + _PRIME5) & _MASK64

    h64 = (h64 + n) & _MASK64
    while p + 8 <= n:
        k1 = struct.unpack_from("<Q", data, p)[0]
        h64 ^= _round(0, k1)
        h64 = (_rotl64(h64, 27) * _PRIME1 + _PRIME4) & _MASK64
        p += 8
    if p + 4 <= n:
        k1 = struct.unpack_from("<I", data, p)[0]
        h64 ^= (k1 * _PRIME1) & _MASK64
        h64 = (_rotl64(h64, 23) * _PRIME2 + _PRIME3) & _MASK64
        p += 4
    while p < n:
        h64 ^= (data[p] * _PRIME5) & _MASK64
        h64 = (_rotl64(h64, 11) * _PRIME1) & _MASK64
        p += 1

    h64 ^= h64 >> 33
    h64 = (h64 * _PRIME2) & _MASK64
    h64 ^= h64 >> 29
    h64 = (h64 * _PRIME3) & _MASK64
    h64 ^= h64 >> 32
    return h64


def dongxiuskin_wad_path_hash(path: str) -> int:
    return dongxiuskin_xxh64(path.strip().replace("\\", "/").lower().encode("utf-8"))


@dataclass
class AudioCopyRule:
    wad: str
    localized: bool
    src_hash: int
    dst_hash: int
    src_path: str = ""
    dst_path: str = ""


@dataclass
class AudioPatchReport:
    patched_vo: int = 0
    patched_sfx: int = 0
    wads_touched: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _read_wad_toc(wad_path: Path) -> dict[int, tuple[int, tuple[int, int, int, int, int, int, int]]]:
    """返回 {xxhash64: (entry_index, (offset, csz, usz, typ, dup, sub, sha))}。"""
    toc: dict[int, tuple[int, tuple[int, int, int, int, int, int, int]]] = {}
    with wad_path.open("rb") as fh:
        hdr = fh.read(_WAD_HDR_SIZE)
        if len(hdr) < _WAD_HDR_SIZE or hdr[:2] != b"RW" or hdr[2] != 3:
            return toc
        count = struct.unpack_from("<I", hdr, 268)[0]
        raw_toc = fh.read(count * _WAD_ENTRY_SIZE)
    for idx, (h, off, csz, usz, typ, dup, sub, sha) in enumerate(
        struct.iter_unpack(_WAD_ENTRY_FMT, raw_toc)
    ):
        toc[h] = (idx, (off, csz, usz, typ, dup, sub, sha))
    return toc


def _lookup_wad_hashes(
    wad_path: Path, target_hashes: set[int]
) -> dict[int, tuple[int, tuple[int, int, int, int, int, int, int]]]:
    """利用 Riot WAD v3.4 条目表严格按 xxHash64 升序的特性做 O(log N) 二分查找。"""
    if not target_hashes or not wad_path.exists():
        return {}
    found: dict[int, tuple[int, tuple[int, int, int, int, int, int, int]]] = {}
    with wad_path.open("rb") as fh:
        hdr = fh.read(_WAD_HDR_SIZE)
        if len(hdr) < _WAD_HDR_SIZE or hdr[:2] != b"RW" or hdr[2] != 3:
            return {}
        count = struct.unpack_from("<I", hdr, 268)[0]
        if count <= 0:
            return {}
        unpack = struct.Struct(_WAD_ENTRY_FMT).unpack
        for target in target_hashes:
            lo, hi = 0, count - 1
            while lo <= hi:
                mid = (lo + hi) >> 1
                fh.seek(_WAD_HDR_SIZE + mid * _WAD_ENTRY_SIZE)
                h, off, csz, usz, typ, dup, sub, sha = unpack(fh.read(_WAD_ENTRY_SIZE))
                if h == target:
                    found[h] = (mid, (off, csz, usz, typ, dup, sub, sha))
                    break
                if h < target:
                    lo = mid + 1
                else:
                    hi = mid - 1
    return found


def _patch_wad_toc_inplace(
    target_wad: Path,
    pairs: list[tuple[int, int]],
    fallback_game_wad: Path | None = None,
) -> int:
    """将 target_wad 中每个 (src_hash, dst_hash) 的 dst 条目重定向到 src 的音频数据。"""
    if not target_wad.exists() or not pairs:
        return 0
    needed = {h for pair in pairs for h in pair}
    toc = _lookup_wad_hashes(target_wad, needed)
    if not toc:
        return 0

    fallback_toc = None
    patched = 0
    with target_wad.open("r+b") as fh:
        for src_h, dst_h in pairs:
            if dst_h not in toc:
                continue
            dst_idx, _ = toc[dst_h]
            if src_h in toc:
                _, (off, csz, usz, typ, _dup, sub, sha) = toc[src_h]
                new_entry = struct.pack(_WAD_ENTRY_FMT, dst_h, off, csz, usz, typ, 0, sub, sha)
                fh.seek(_WAD_HDR_SIZE + dst_idx * _WAD_ENTRY_SIZE)
                fh.write(new_entry)
                patched += 1
            elif fallback_game_wad and fallback_game_wad.exists():
                # 兜底：若 overlay WAD 未保留源块，则从游戏本体 WAD 末尾追加原始块（零重压缩）
                if fallback_toc is None:
                    fallback_toc = _lookup_wad_hashes(fallback_game_wad, {s for s, _ in pairs})
                if src_h in fallback_toc:
                    _, (g_off, g_csz, g_usz, g_typ, _g_dup, g_sub, g_sha) = fallback_toc[src_h]
                    with fallback_game_wad.open("rb") as gfh:
                        gfh.seek(g_off)
                        chunk = gfh.read(g_csz)
                    if len(chunk) == g_csz:
                        fh.seek(0, 2)
                        new_off = fh.tell()
                        fh.write(chunk)
                        new_entry = struct.pack(
                            _WAD_ENTRY_FMT, dst_h, new_off, g_csz, g_usz, g_typ, 0, g_sub, g_sha
                        )
                        fh.seek(_WAD_HDR_SIZE + dst_idx * _WAD_ENTRY_SIZE)
                        fh.write(new_entry)
                        patched += 1
    return patched


def _extract_wwise_event_ids(wad_path: Path, entry_meta: tuple[int, int, int, int, int, int, int]) -> set[int]:
    """解析 Wwise .bnk 中 HIRC 段内的 Event(type=4) ID 集合，用于判断两个 events.bnk 是否兼容。"""
    off, csz, usz, typ, _dup, _sub, _sha = entry_meta
    try:
        with wad_path.open("rb") as fh:
            fh.seek(off)
            raw = fh.read(csz)
        if typ == 3:
            import zstandard  # type: ignore[import-not-found]
            raw = zstandard.ZstdDecompressor().decompress(raw, max_output_size=usz + 4096)
        elif typ == 1:
            import gzip
            raw = gzip.decompress(raw)
        elif typ != 0:
            return set()
        idx = raw.find(b"HIRC")
        if idx < 0 or idx + 12 > len(raw):
            return set()
        cnt = struct.unpack_from("<I", raw, idx + 8)[0]
        pos = idx + 12
        ev_ids: set[int] = set()
        for _ in range(min(cnt, 4096)):
            if pos + 9 > len(raw):
                break
            etype = raw[pos]
            esize = struct.unpack_from("<I", raw, pos + 1)[0]
            eid = struct.unpack_from("<I", raw, pos + 5)[0]
            if etype == 4:
                ev_ids.add(eid)
            pos += 5 + esize
        return ev_ids
    except Exception:
        return set()


def _detect_mod_champion(mod_dir: Path) -> str:
    wad_dir = mod_dir / "WAD"
    if not wad_dir.exists():
        return ""
    for p in sorted(wad_dir.glob("*.wad.client")):
        name = p.name
        if name.lower().endswith(".wad.client") and "." not in name[:-11]:
            return name[:-11]
    return ""


def _collect_rules_for_mod(mod_dir: Path, game_champions_dir: Path) -> list[AudioCopyRule]:
    rules: list[AudioCopyRule] = []
    seen_dst: set[tuple[str, bool, int]] = set()

    # 1) 优先读取 META/rose_sounds.json（精确处理跨编号映射，如 157009 -> Skin87 SFX）
    rs_file = mod_dir / "META" / "rose_sounds.json"
    if rs_file.exists():
        try:
            data = json.loads(rs_file.read_text(encoding="utf-8", errors="replace"))
            for item in data.get("copies") or []:
                wad = str(item.get("wad") or "").strip()
                src_p = str(item.get("from") or "").strip()
                dst_p = str(item.get("to") or "").strip()
                loc = bool(item.get("localized", False))
                if not (wad and src_p and dst_p):
                    continue
                sh = dongxiuskin_wad_path_hash(src_p)
                dh = dongxiuskin_wad_path_hash(dst_p)
                key = (wad.lower(), loc, dh)
                if key in seen_dst:
                    continue
                seen_dst.add(key)
                rules.append(AudioCopyRule(wad, loc, sh, dh, src_p, dst_p))
        except (ValueError, OSError):
            pass

    # 2) 自动补充：对无 rose_sounds.json 的皮肤（如灵魂守卫乌迪尔、至高天马尔扎哈等）
    #    探测游戏本体 WAD 是否存在独立 Skin{NN} 语音/技能音效包
    skin_id_str = mod_dir.name
    champ = _detect_mod_champion(mod_dir)
    if skin_id_str.isdigit() and champ:
        skin_num = int(skin_id_str) % 1000
        if skin_num > 0:
            tag = f"Skin{skin_num:02d}"
            # 探测 VO (zh_CN 优先，回退 en_US)
            zh_wad = game_champions_dir / f"{champ}.zh_CN.wad.client"
            vo_probe_wad = zh_wad if zh_wad.exists() else (game_champions_dir / f"{champ}.en_US.wad.client")
            if vo_probe_wad.exists():
                vo_cands = []
                vo_hashes: set[int] = set()
                for ext in ("audio.bnk", "events.bnk", "audio.wpk"):
                    src_p = f"ASSETS/Sounds/Wwise2016/VO/en_US/Characters/{champ}/Skins/{tag}/{champ}_{tag}_VO_{ext}"
                    dst_p = f"ASSETS/Sounds/Wwise2016/VO/en_US/Characters/{champ}/Skins/Base/{champ}_Base_VO_{ext}"
                    sh = dongxiuskin_wad_path_hash(src_p)
                    dh = dongxiuskin_wad_path_hash(dst_p)
                    key = (champ.lower(), True, dh)
                    if key not in seen_dst:
                        vo_cands.append((key, sh, dh, src_p, dst_p))
                        vo_hashes.add(sh)
                        vo_hashes.add(dh)
                if vo_cands:
                    vo_toc = _lookup_wad_hashes(vo_probe_wad, vo_hashes)
                    # 校验 Skin{NN}_VO_events.bnk 与 Base_VO_events.bnk 的 Wwise 事件 ID 是否兼容：
                    # 若事件 ID 完全不重合（如美猴王 62005），覆盖 events.bnk 会导致基础事件全部静音！
                    events_compatible = True
                    for _k, sh, dh, src_p, _dst_p in vo_cands:
                        if src_p.endswith("events.bnk") and sh in vo_toc and dh in vo_toc:
                            src_ids = _extract_wwise_event_ids(vo_probe_wad, vo_toc[sh][1])
                            dst_ids = _extract_wwise_event_ids(vo_probe_wad, vo_toc[dh][1])
                            if src_ids and dst_ids and not (src_ids & dst_ids):
                                events_compatible = False
                            break
                    for key, sh, dh, src_p, dst_p in vo_cands:
                        if not events_compatible and src_p.endswith("events.bnk"):
                            continue
                        if sh in vo_toc and dh in vo_toc:
                            seen_dst.add(key)
                            rules.append(AudioCopyRule(champ, True, sh, dh, src_p, dst_p))

            # 探测 SFX（仅 audio.bnk 与 audio.wpk，绝不覆盖 SFX_events.bnk）
            base_wad = game_champions_dir / f"{champ}.wad.client"
            if base_wad.exists():
                sfx_cands = []
                sfx_hashes: set[int] = set()
                for ext in ("audio.bnk", "audio.wpk"):
                    src_p = f"ASSETS/Sounds/Wwise2016/SFX/Characters/{champ}/Skins/{tag}/{champ}_{tag}_SFX_{ext}"
                    dst_p = f"ASSETS/Sounds/Wwise2016/SFX/Characters/{champ}/Skins/Base/{champ}_Base_SFX_{ext}"
                    sh = dongxiuskin_wad_path_hash(src_p)
                    dh = dongxiuskin_wad_path_hash(dst_p)
                    key = (champ.lower(), False, dh)
                    if key not in seen_dst:
                        sfx_cands.append((key, sh, dh, src_p, dst_p))
                        sfx_hashes.add(sh)
                        sfx_hashes.add(dh)
                if sfx_cands:
                    sfx_toc = _lookup_wad_hashes(base_wad, sfx_hashes)
                    for key, sh, dh, src_p, dst_p in sfx_cands:
                        if sh in sfx_toc and dh in sfx_toc:
                            seen_dst.add(key)
                            rules.append(AudioCopyRule(champ, False, sh, dh, src_p, dst_p))

    return rules


def dongxiuskin_apply_audio_overlay(
    mods_dir: Path,
    mod_names: list[str],
    overlay_dir: Path,
    game_root: Path,
    locales: tuple[str, ...] = ("zh_CN",),
) -> AudioPatchReport:
    """在 mkoverlay 之后为目标皮肤补齐国服语音（.zh_CN.wad.client）与技能音效（.wad.client）。"""
    rep = AudioPatchReport()
    game_ch = game_root / "DATA" / "FINAL" / "Champions"
    ov_ch = overlay_dir / "DATA" / "FINAL" / "Champions"
    if not game_ch.exists() or not ov_ch.exists():
        return rep

    sfx_by_wad: dict[str, list[tuple[int, int]]] = {}
    vo_by_wad: dict[str, list[tuple[int, int]]] = {}

    for mod_name in mod_names:
        mod_dir = mods_dir / str(mod_name)
        if not mod_dir.exists():
            continue
        for rule in _collect_rules_for_mod(mod_dir, game_ch):
            if rule.localized:
                vo_by_wad.setdefault(rule.wad, []).append((rule.src_hash, rule.dst_hash))
            else:
                sfx_by_wad.setdefault(rule.wad, []).append((rule.src_hash, rule.dst_hash))

    # 1) 技能音效 SFX：直接原位修补 overlay/<Hero>.wad.client 的条目表
    for wad, pairs in sfx_by_wad.items():
        dst_wad = ov_ch / f"{wad}.wad.client"
        src_wad = game_ch / f"{wad}.wad.client"
        try:
            n = _patch_wad_toc_inplace(dst_wad, pairs, fallback_game_wad=src_wad)
            if n > 0:
                rep.patched_sfx += n
                rep.wads_touched.append(f"DATA/FINAL/Champions/{dst_wad.name}")
        except OSError as exc:
            rep.errors.append(f"sfx {wad}: {exc}")

    # 2) 国服中文语音 VO：从游戏本体复制 <Hero>.zh_CN.wad.client 并原位重映射条目表
    for wad, pairs in vo_by_wad.items():
        active_locales = [loc for loc in locales if (game_ch / f"{wad}.{loc}.wad.client").exists()]
        if not active_locales and (game_ch / f"{wad}.en_US.wad.client").exists():
            active_locales = ["en_US"]
        for loc in active_locales:
            src_wad = game_ch / f"{wad}.{loc}.wad.client"
            dst_wad = ov_ch / f"{wad}.{loc}.wad.client"
            try:
                src_toc = _lookup_wad_hashes(src_wad, {h for pair in pairs for h in pair})
                valid_pairs = [(sh, dh) for sh, dh in pairs if sh in src_toc and dh in src_toc]
                if not valid_pairs:
                    continue
                shutil.copy2(src_wad, dst_wad)
                n = _patch_wad_toc_inplace(dst_wad, valid_pairs)
                if n > 0:
                    rep.patched_vo += n
                    rep.wads_touched.append(f"DATA/FINAL/Champions/{dst_wad.name}")
                else:
                    dst_wad.unlink(missing_ok=True)
            except OSError as exc:
                rep.errors.append(f"vo {wad}.{loc}: {exc}")

    return rep
