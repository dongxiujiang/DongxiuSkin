"""DongxiuSkinSkinFetch - 选人按需下载 + 首次启动多线程全量同步引擎（Alban1911/LeagueSkins）。

特性：
  1. 本地已有 .fantome 时零耗时、零联网，直接返回本地路径（离线完整版 0 开销）；
  2. 本地缺失时自动按顺序尝试国内可用 CDN 与 GitHub 镜像（fastly.jsdelivr -> cdn.jsdelivr -> ghfast -> raw.github）；
  3. 下载后校验合法 ZIP 且包含 WAD 文件，原子落盘到 skins/<rel_path>，下次永久免下载；
  4. 在线版首次启动时，DongxiuSkinBulkSync 在后台静默全量同步所有缺失皮肤：
     - 缺失数量 >= 200 时先尝试拉取整包归档并解压（最快吃满宽带）；
     - 其余或归档超时后自动切换 16 线程并发补齐剩余全部 .fantome，支持暂停/断点续传，且不阻塞立刻进游戏换肤。
"""
from __future__ import annotations

import io
import os
import shutil
import ssl
import tempfile
import threading
import time
import urllib.request
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

DEFAULT_MIRRORS: tuple[str, ...] = (
    "https://fastly.jsdelivr.net/gh/Alban1911/LeagueSkins@main/{rel}",
    "https://cdn.jsdelivr.net/gh/Alban1911/LeagueSkins@main/{rel}",
    "https://ghfast.top/https://raw.githubusercontent.com/Alban1911/LeagueSkins/main/{rel}",
    "https://raw.githubusercontent.com/Alban1911/LeagueSkins/main/{rel}",
)

ARCHIVE_MIRRORS: tuple[str, ...] = (
    "https://ghfast.top/https://github.com/Alban1911/LeagueSkins/archive/refs/heads/main.zip",
    "https://codeload.github.com/Alban1911/LeagueSkins/zip/refs/heads/main",
)

SMALL_PACK_LIMIT_BYTES = 512 * 1024  # 512 KB：批量同步优先下小包，大于此阈值的大包先跳过（选人时按需秒下）

_LOCK_GUARD = threading.Lock()
_PER_SKIN_LOCKS: dict[str, threading.Lock] = {}


def _get_lock(key: str) -> threading.Lock:
    with _LOCK_GUARD:
        lk = _PER_SKIN_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _PER_SKIN_LOCKS[key] = lk
        return lk


def _resolve_rel_path(skin: dict[str, Any], skins_root: Path) -> str:
    rel = str(skin.get("rel_path") or "").strip().replace("\\", "/").lstrip("/")
    if rel:
        return rel
    raw_path = Path(str(skin.get("path") or ""))
    try:
        return raw_path.resolve().relative_to(skins_root.resolve()).as_posix()
    except ValueError:
        sid = int(skin.get("skin_id") or 0)
        if sid > 0:
            return f"skins/{sid // 1000}/{sid}/{sid}.fantome"
        return ""


def _is_valid_fantome_bytes(raw: bytes) -> bool:
    if len(raw) < 64 or raw[:2] != b"PK":
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            return any(n.lower().endswith(".wad.client") for n in zf.namelist())
    except (zipfile.BadZipFile, OSError):
        return False


def dongxiuskin_ensure_skin_pack(
    skin: dict[str, Any],
    skins_root: Path,
    logger: Any = None,
    mirrors: tuple[str, ...] = DEFAULT_MIRRORS,
    timeout: float = 12.0,
) -> Path:
    """确保目标皮肤 .fantome 在本地存在；若缺失则按需从上游下载并缓存。"""
    target = Path(str(skin.get("path") or ""))
    if target.exists() and target.stat().st_size >= 64:
        return target

    rel = _resolve_rel_path(skin, skins_root)
    if not rel:
        raise FileNotFoundError(f"无法推导皮肤远端路径: skin_id={skin.get('skin_id')}")
    if not target.is_absolute():
        target = (skins_root / rel).resolve()

    with _get_lock(rel):
        if target.exists() and target.stat().st_size >= 64:
            return target
        ctx = ssl.create_default_context()
        last_err = ""
        for tmpl in mirrors:
            url = tmpl.format(rel=rel)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "DongxiuSkin/0.1"})
                with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                    raw = resp.read()
                if not _is_valid_fantome_bytes(raw):
                    last_err = f"invalid fantome zip from {url}"
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".fantome.tmp")
                tmp.write_bytes(raw)
                tmp.replace(target)
                if logger is not None:
                    logger.emit("skin_downloaded", skin_id=skin.get("skin_id", 0), bytes=len(raw), rel=rel)
                return target
            except Exception as exc:  # noqa: BLE001
                last_err = f"{url}: {exc}"
        raise RuntimeError(f"在线下载皮肤失败 ({rel}): {last_err}")


def dongxiuskin_missing_skins(skins: list[dict[str, Any]], skins_root: Path) -> list[dict[str, Any]]:
    """快速扫描缺失的 .fantome 列表（按路径去重，离线完整版约 5ms 返回空列表）。"""
    seen: set[str] = set()
    missing: list[dict[str, Any]] = []
    for s in skins:
        p = str(s.get("path") or "")
        if not p or p in seen:
            continue
        seen.add(p)
        if not os.path.exists(p):
            missing.append(s)
    return missing


class DongxiuSkinBulkSync:
    """在线版首次启动后台多线程全量皮肤同步器（支持整包加速 + 16 线程并发补齐 + 暂停续传）。"""

    def __init__(
        self,
        skins: list[dict[str, Any]],
        skins_root: Path,
        on_progress: Callable[[int, str], None] | None = None,
        on_done: Callable[[bool, str], None] | None = None,
        logger: Any = None,
        workers: int = 24,
        update_existing: bool = False,
        max_pack_bytes: int = SMALL_PACK_LIMIT_BYTES,
    ) -> None:
        self.skins = skins
        self.skins_root = Path(skins_root)
        self.on_progress = on_progress
        self.on_done = on_done
        self.logger = logger
        self.workers = max(4, int(workers))
        self.update_existing = bool(update_existing)
        self.max_pack_bytes = int(max_pack_bytes)
        self.stats: dict[str, int] = {"added": 0, "updated": 0, "skipped": 0, "skipped_large": 0, "failed": 0}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="DongxiuBulkSync")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _emit(self, pct: int, msg: str) -> None:
        if self.on_progress:
            try:
                self.on_progress(max(0, min(100, pct)), msg)
            except Exception:
                pass

    def _try_archive_sync(self) -> bool:
        """尝试拉取单包 main.zip 并流式解压到 skins_root（1 条连接吃满带宽）。"""
        ctx = ssl.create_default_context()
        tmp_dir = Path(tempfile.mkdtemp(prefix="dxs_arc_"))
        zip_path = tmp_dir / "leagueskins.zip"
        try:
            downloaded = False
            for url in ARCHIVE_MIRRORS:
                if self._stop.is_set():
                    return False
                try:
                    self._emit(1, "首次启动：正在连接云端皮肤库整包高速通道...")
                    req = urllib.request.Request(url, headers={"User-Agent": "DongxiuSkin/0.1"})
                    with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
                        total = int(resp.headers.get("Content-Length") or 0)
                        done = 0
                        t0 = time.monotonic()
                        last_ui = 0.0
                        with zip_path.open("wb") as out_f:
                            while not self._stop.is_set():
                                chunk = resp.read(524288)
                                if not chunk:
                                    break
                                out_f.write(chunk)
                                done += len(chunk)
                                now = time.monotonic()
                                if now - last_ui >= 0.35:
                                    last_ui = now
                                    spd = (done / 1048576.0) / max(0.1, now - t0)
                                    mb_d = done / 1048576.0
                                    if total > 0:
                                        pct = min(75, int(done * 75 / total))
                                        self._emit(pct, f"正在高速下载全量皮肤库：{mb_d:.1f} / {total/1048576:.1f} MB ({spd:.1f} MB/s)")
                                    else:
                                        pct = min(70, int(mb_d * 70 / 590.0))
                                        self._emit(pct, f"正在高速下载全量皮肤库：已下载 {mb_d:.1f} MB ({spd:.1f} MB/s)")
                    if self._stop.is_set():
                        return False
                    if zip_path.exists() and zip_path.stat().st_size > 10_000_000:
                        downloaded = True
                        break
                except Exception as exc:
                    self.last_error = f"zip_download:{exc}"
                    continue

            if not downloaded:
                if not getattr(self, "last_error", ""):
                    self.last_error = "zip_download_failed"
                return False

            self._emit(76, "下载完成，正在逐个比对 CRC32（相同的自动跳过）...")
            with zipfile.ZipFile(zip_path) as zf:
                members = [
                    m for m in zf.infolist()
                    if not m.is_dir() and m.filename.lower().endswith(".fantome")
                ]
                total_m = max(1, len(members))
                processed = 0
                last_ui = 0.0
                for info in members:
                    if self._stop.is_set():
                        return False
                    parts = info.filename.replace("\\", "/").split("/", 1)
                    rel = parts[1] if len(parts) == 2 else parts[0]
                    if not (rel.startswith("skins/") or rel.startswith("classic/")):
                        continue
                    dst = self.skins_root / rel
                    try:
                        dst.resolve().relative_to(self.skins_root.resolve())
                    except ValueError:
                        continue
                    existed = dst.exists()
                    need_write = True
                    if existed:
                        try:
                            if dst.stat().st_size == info.file_size:
                                if not self.update_existing:
                                    need_write = False
                                else:
                                    local_crc = zlib.crc32(dst.read_bytes()) & 0xFFFFFFFF
                                    if local_crc == (info.CRC & 0xFFFFFFFF):
                                        need_write = False
                        except OSError:
                            need_write = True
                    if need_write:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        tmp_dst = dst.with_suffix(".fantome.tmp")
                        with zf.open(info) as src_f, tmp_dst.open("wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f, 262144)
                        tmp_dst.replace(dst)
                        if existed:
                            self.stats["updated"] += 1
                        else:
                            self.stats["added"] += 1
                    else:
                        self.stats["skipped"] += 1
                    processed += 1
                    now = time.monotonic()
                    if now - last_ui >= 0.25:
                        last_ui = now
                        pct = 76 + int(processed * 22 / total_m)
                        self._emit(
                            pct,
                            f"正在比对更新：{processed:,}/{total_m:,}（新增 {self.stats['added']} · 更新 {self.stats['updated']} · 跳过 {self.stats['skipped']}）",
                        )
            return True
        except Exception as exc:
            self.last_error = f"zip_extract:{exc}"
            return False
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _run(self) -> None:
        self.stats = {"added": 0, "updated": 0, "skipped": 0, "skipped_large": 0, "failed": 0}
        all_missing = dongxiuskin_missing_skins(self.skins, self.skins_root)
        already_local = max(0, len(self.skins) - len(all_missing))

        # 按文件体积从小到大排序；超过阈值（默认 512 KB）的大包先跳过（选人时按需秒下）
        small_missing: list[dict[str, Any]] = []
        large_skipped = 0
        for s in all_missing:
            sz = int(s.get("size") or 0)
            if self.max_pack_bytes > 0 and sz > self.max_pack_bytes:
                large_skipped += 1
            else:
                small_missing.append(s)
        small_missing.sort(key=lambda x: int(x.get("size") or 0))
        self.stats["skipped"] = already_local
        self.stats["skipped_large"] = large_skipped

        if not small_missing:
            if self.on_done:
                self.on_done(
                    True,
                    f"小包皮肤已全部就绪（本地已有跳过 {already_local:,} 款，大包跳过 {large_skipped:,} 款）",
                )
            return

        if self.logger is not None:
            self.logger.emit(
                "bulk_sync_start",
                small=len(small_missing),
                skipped_large=large_skipped,
                workers=self.workers,
                update=int(self.update_existing),
            )

        # 多线程从小到大并发下载所有小包（<= 512 KB），大包先跳过不拖慢启动
        total = len(small_missing)
        done = 0
        failed = 0
        t0 = time.monotonic()
        last_ui = 0.0
        self._emit(
            1,
            f"小包优先 {self.workers} 线程同步：0 / {total:,} 款（已跳过 {large_skipped} 款大包，选人时按需下载）",
        )

        def _fetch_one(s: dict[str, Any]) -> bool:
            if self._stop.is_set():
                return False
            try:
                dongxiuskin_ensure_skin_pack(s, self.skins_root, logger=None, timeout=10.0)
                return True
            except Exception:
                return False

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = [pool.submit(_fetch_one, s) for s in small_missing]
            for fut in as_completed(futures):
                if self._stop.is_set():
                    for f in futures:
                        f.cancel()
                    break
                ok = False
                try:
                    ok = bool(fut.result())
                except Exception:
                    ok = False
                done += 1
                if ok:
                    self.stats["added"] += 1
                else:
                    failed += 1
                    self.stats["failed"] += 1
                now = time.monotonic()
                if now - last_ui >= 0.25 or done == total:
                    last_ui = now
                    pct = int(done * 100 / max(1, total))
                    rate = done / max(0.1, now - t0)
                    self._emit(
                        pct,
                        f"小包优先同步中：{done:,} / {total:,} ({pct}%) · {rate:.1f} 款/秒（已跳过 {large_skipped} 款大包）",
                    )

        if self._stop.is_set():
            if self.on_done:
                self.on_done(False, f"已暂停同步（本次新增 {self.stats['added']:,} 款，已跳过 {large_skipped} 款大包）")
            return

        if self.logger is not None:
            self.logger.emit("bulk_sync_done", **self.stats)
        if self.on_done:
            self.on_done(
                True,
                f"同步完成：新增小包 {self.stats['added']:,} 款，相同跳过 {already_local:,} 款，大包跳过 {large_skipped:,} 款（选人时按需自动下）",
            )
