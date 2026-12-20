"""DongxiuSkinMayhemDataStore - 海克斯大乱斗数据热更新、本地缓存与图标加载引擎。

特性：
  1. 支持多镜像 CDN（fastly.jsdelivr -> cdn.jsdelivr -> ghfast -> raw.github）自动拉取最新数据包；
  2. 比对 manifest.json 的 patch / seq / sha256，仅在有新版本时增量/原子更新；
  3. 当未配置自定义数据仓库时，支持直接调用本地内置构建器从上游开源统计仓库热更新；
  4. 装备图标按需从腾讯高速 CDN（game.gtimg.cn）异步下载并持久化缓存到 data/mayhem/icons/；
  5. 完全支持离线兜底：断网时零阻塞加载本地最近一次缓存版本。
"""
from __future__ import annotations

import hashlib
import json
import ssl
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .fsutil import atomic_write_json


def _build_repo_mirrors(repo: str, subdir: str = "data/mayhem") -> tuple[str, ...]:
    repo = repo.strip().strip("/")
    sub = subdir.strip().strip("/")
    prefix = f"{sub}/" if sub else ""
    return (
        f"https://fastly.jsdelivr.net/gh/{repo}@main/{prefix}{{rel}}",
        f"https://cdn.jsdelivr.net/gh/{repo}@main/{prefix}{{rel}}",
        f"https://ghfast.top/https://raw.githubusercontent.com/{repo}/main/{prefix}{{rel}}",
        f"https://raw.githubusercontent.com/{repo}/main/{prefix}{{rel}}",
    )


@dataclass
class MayhemUpdateResult:
    ok: bool
    updated: bool
    patch: str = ""
    seq: int = 0
    message: str = ""


class DongxiuSkinMayhemDataStore:
    """海克斯大乱斗本地数据仓库与自动热更新管理器。"""

    def __init__(
        self,
        data_dir: str | Path,
        data_repo: str = "",
        data_subdir: str = "data/mayhem",
        logger: Any | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.icons_dir = self.data_dir / "icons"
        self.champ_icons_dir = self.data_dir / "champ_icons"
        self.data_repo = data_repo.strip()
        self.data_subdir = data_subdir.strip()
        self.logger = logger

        self._lock = threading.RLock()
        self._manifest: dict[str, Any] = {}
        self._augments: dict[str, dict[str, Any]] = {}
        self._items: dict[str, dict[str, Any]] = {}
        self._champions: dict[str, dict[str, Any]] = {}
        self._augment_items: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._playstyles: dict[str, list[dict[str, Any]]] = {}
        self._trending_playstyles: dict[str, list[dict[str, Any]]] = {}
        self._custom_playstyles: dict[str, list[dict[str, Any]]] = {}
        self._synergy_rules: dict[str, Any] = {}
        self._loaded = False

        self.load_local()

    @property
    def loaded(self) -> bool:
        return self._loaded and bool(self._augments) and bool(self._champions)

    @property
    def patch(self) -> str:
        return str(self._manifest.get("live_patch") or self._manifest.get("patch") or "")

    @property
    def cn_patch(self) -> str:
        return str(self._manifest.get("cn_patch") or self._manifest.get("patch") or "")

    @property
    def seq(self) -> int:
        return int(self._manifest.get("seq") or 0)

    @property
    def manifest(self) -> dict[str, Any]:
        return dict(self._manifest)

    @property
    def augments(self) -> dict[str, dict[str, Any]]:
        return self._augments

    @property
    def items(self) -> dict[str, dict[str, Any]]:
        return self._items

    @property
    def champions(self) -> dict[str, dict[str, Any]]:
        return self._champions

    @property
    def augment_items(self) -> dict[str, dict[str, list[dict[str, Any]]]]:
        return self._augment_items

    @property
    def playstyles(self) -> dict[str, list[dict[str, Any]]]:
        return self._playstyles

    @property
    def trending_playstyles(self) -> dict[str, list[dict[str, Any]]]:
        return self._trending_playstyles

    @property
    def custom_playstyles(self) -> dict[str, list[dict[str, Any]]]:
        return self._custom_playstyles

    def add_custom_playstyle(self, champion_id: int | str, entry: dict[str, Any]) -> dict[str, Any]:
        """将用户自定义/收藏的英雄套路持久化到 custom_playstyles.json（防上游更新覆盖）。"""
        cid = str(champion_id)
        with self._lock:
            lst = list(self._custom_playstyles.get(cid) or [])
            item = dict(entry)
            if not item.get("id"):
                item["id"] = f"custom_{cid}_{int(time.time() * 1000)}"
            lst.insert(0, item)
            self._custom_playstyles[cid] = lst
            self._save_custom_playstyles_locked()
            return item

    def delete_custom_playstyle(self, champion_id: int | str, style_id: str) -> bool:
        cid = str(champion_id)
        with self._lock:
            lst = list(self._custom_playstyles.get(cid) or [])
            new_lst = [x for x in lst if str(x.get("id") or "") != style_id]
            if len(new_lst) == len(lst):
                return False
            if new_lst:
                self._custom_playstyles[cid] = new_lst
            else:
                self._custom_playstyles.pop(cid, None)
            self._save_custom_playstyles_locked()
            return True

    def _save_custom_playstyles_locked(self) -> None:
        p = self.data_dir / "custom_playstyles.json"
        atomic_write_json(p, self._custom_playstyles, ensure_ascii=False, indent=2)

    @property
    def synergy_rules(self) -> list[dict[str, Any]]:
        return list(self._synergy_rules.get("rules") or [])

    @property
    def conflict_rules(self) -> list[dict[str, Any]]:
        return list(self._synergy_rules.get("conflict_rules") or [])

    def _log(self, event: str, **kw: Any) -> None:
        if self.logger and hasattr(self.logger, "emit"):
            try:
                self.logger.emit(event, **kw)
            except Exception:
                pass

    def load_local(self) -> bool:
        """从本地磁盘加载已缓存的数据包（原子读取，无网络开销）。"""
        with self._lock:
            manifest_path = self.data_dir / "manifest.json"
            if not manifest_path.exists():
                self._loaded = False
                return False
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                augments = json.loads((self.data_dir / "augments.json").read_text(encoding="utf-8"))
                items = json.loads((self.data_dir / "items.json").read_text(encoding="utf-8"))
                champions = json.loads((self.data_dir / "champions.json").read_text(encoding="utf-8"))
                aug_items_p = self.data_dir / "augment_items.json"
                aug_items = json.loads(aug_items_p.read_text(encoding="utf-8")) if aug_items_p.exists() else {}
                ps_p = self.data_dir / "playstyles.json"
                playstyles = json.loads(ps_p.read_text(encoding="utf-8")) if ps_p.exists() else {}
                tr_p = self.data_dir / "trending_playstyles.json"
                trending_playstyles = json.loads(tr_p.read_text(encoding="utf-8")) if tr_p.exists() else {}
                cu_p = self.data_dir / "custom_playstyles.json"
                custom_playstyles = json.loads(cu_p.read_text(encoding="utf-8")) if cu_p.exists() else {}
                rules_p = self.data_dir / "synergy_rules.json"
                rules = json.loads(rules_p.read_text(encoding="utf-8")) if rules_p.exists() else {}
            except Exception as exc:  # noqa: BLE001
                self._log("mayhem_data_load_error", error=str(exc))
                self._loaded = False
                return False

            self._manifest = manifest
            self._augments = augments
            self._items = items
            self._champions = champions
            self._augment_items = aug_items
            self._playstyles = playstyles
            self._trending_playstyles = trending_playstyles
            self._custom_playstyles = custom_playstyles
            self._synergy_rules = rules
            self._loaded = True
            return True

    @staticmethod
    def _download_from_mirrors(mirrors: tuple[str, ...], rel: str, timeout: float = 15.0) -> bytes:
        last_err: Exception | None = None
        ctxs = (ssl.create_default_context(), ssl._create_unverified_context())
        for tmpl in mirrors:
            url = tmpl.format(rel=rel.lstrip("/"))
            req = urllib.request.Request(url, headers={"User-Agent": "DongxiuSkin-Mayhem/1.0"})
            for ctx in ctxs:
                try:
                    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                        if resp.status == 200:
                            return resp.read()
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
        raise RuntimeError(f"下载 {rel} 失败: {last_err}")

    def check_and_update(
        self,
        force: bool = False,
        on_progress: Callable[[str], None] | None = None,
    ) -> MayhemUpdateResult:
        """同步检查远端版本并在需要时原子更新本地数据包（上游统计 + 实时版本/符文/热门方案全量同步）。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        base_updated = False
        base_err = ""

        # 1) 尝试同步上游基础胜率统计（失败或打包后无 tools 目录时不阻断实时同步）
        if self.data_repo:
            base_res = self._update_from_custom_repo(force=force)
            base_updated = base_res.updated
            if not base_res.ok:
                base_err = base_res.message
        else:
            base_res = self._update_via_upstream_builder(force=False)
            base_updated = base_res.updated
            if not base_res.ok:
                base_err = base_res.message

        # 2) 实时抓取最新游戏版本、全量现役海克斯符文与热门套路，并自动清理旧版本已移除内容
        from .mayhem_live_sync import sync_live_mayhem_data

        if on_progress:
            on_progress("同步版本与符文...")
        # 若基础统计刚发生更新，强制重跑一次实时合并与清理，避免旧上游覆盖新符文
        live_res = sync_live_mayhem_data(self.data_dir, force=bool(force or base_updated))

        # 3) 用户点击「手动更新数据」(force=True) 时，自动执行多平台头部主播视频增量提取与交叉对比验证
        vid_added = 0
        vid_msg = ""
        if force:
            try:
                self.load_local()
                from .mayhem_video_extractor import sync_creators_video_incremental

                vid_res = sync_creators_video_incremental(
                    self,
                    per_creator=12,
                    max_transcribe=6,
                    whisper_model="base",
                    rate_limit_sec=1.0,
                    on_progress=on_progress,
                )
                if vid_res.get("ok"):
                    vid_added = int(vid_res.get("added") or 0)
                    vid_msg = str(vid_res.get("message") or "")
            except Exception as exc:  # noqa: BLE001
                self._log("mayhem_video_sync_failed", error=str(exc))

        if live_res.ok:
            self.load_local()
            any_updated = bool(base_updated or live_res.updated or vid_added > 0)
            final_msg = f"{live_res.message} · {vid_msg}" if vid_msg else live_res.message
            self._log(
                "mayhem_data_updated",
                patch=live_res.patch or self.patch,
                seq=self.seq,
                updated=any_updated,
                augments=live_res.augments_total,
                builds=live_res.builds_total,
                video_added=vid_added,
            )
            return MayhemUpdateResult(True, any_updated, live_res.patch or self.patch, self.seq, final_msg)

        if base_updated:
            self.load_local()
            return MayhemUpdateResult(True, True, self.patch, self.seq, f"已更新基础统计至 {self.patch}（实时同步跳过：{live_res.message}）")

        err_msg = live_res.message or base_err or "网络不可用"
        self._log("mayhem_update_failed", error=err_msg)
        return MayhemUpdateResult(False, False, self.patch, self.seq, err_msg)

    def _update_from_custom_repo(self, force: bool = False) -> MayhemUpdateResult:
        mirrors = _build_repo_mirrors(self.data_repo, self.data_subdir)
        try:
            m_raw = self._download_from_mirrors(mirrors, "manifest.json", timeout=12.0)
            remote_m = json.loads(m_raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._log("mayhem_update_check_failed", error=str(exc))
            return MayhemUpdateResult(False, False, self.patch, self.seq, f"检查更新失败: {exc}")

        r_patch = str(remote_m.get("patch") or "")
        r_seq = int(remote_m.get("seq") or 0)
        if not force and self.loaded and self.patch == r_patch and self.seq >= r_seq:
            return MayhemUpdateResult(True, False, r_patch, r_seq, f"已是最新版本 ({r_patch} #{r_seq})")

        files_meta: dict[str, dict[str, Any]] = remote_m.get("files") or {}
        downloaded: dict[str, bytes] = {}
        try:
            for fname, meta in files_meta.items():
                raw = self._download_from_mirrors(mirrors, fname, timeout=25.0)
                expected_sha = str(meta.get("sha256") or "")
                if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
                    raise RuntimeError(f"{fname} SHA-256 校验失败")
                downloaded[fname] = raw
        except Exception as exc:  # noqa: BLE001
            self._log("mayhem_update_download_failed", error=str(exc))
            return MayhemUpdateResult(False, False, self.patch, self.seq, f"下载数据包失败: {exc}")

        with self._lock:
            for fname, raw in downloaded.items():
                tmp = self.data_dir / f".{fname}.tmp"
                tmp.write_bytes(raw)
                tmp.replace(self.data_dir / fname)
            tmp_m = self.data_dir / ".manifest.json.tmp"
            tmp_m.write_bytes(m_raw)
            tmp_m.replace(self.data_dir / "manifest.json")

        self.load_local()
        self._log("mayhem_data_updated", patch=r_patch, seq=r_seq)
        return MayhemUpdateResult(True, True, r_patch, r_seq, f"已更新至版本 {r_patch} (#{r_seq})")

    def _update_via_upstream_builder(self, force: bool = False) -> MayhemUpdateResult:
        """未配置独立数据仓库时，直接通过内置构建器从上游多镜像拉取并构建最新数据包。"""
        try:
            import sys
            root = Path(__file__).resolve().parents[2]
            tools_dir = str(root / "tools")
            if tools_dir not in sys.path:
                sys.path.insert(0, tools_dir)
            import build_mayhem_data  # type: ignore[import-not-found]

            old_key = (self.patch, self.seq)
            m = build_mayhem_data.build_dataset(self.data_dir, check_only=not force)
            self.load_local()
            new_key = (str(m.get("patch") or ""), int(m.get("seq") or 0))
            updated = new_key != old_key
            msg = f"已更新至版本 {new_key[0]} (#{new_key[1]})" if updated else f"已是最新版本 ({new_key[0]} #{new_key[1]})"
            self._log("mayhem_data_updated", patch=new_key[0], seq=new_key[1], updated=updated)
            return MayhemUpdateResult(True, updated, new_key[0], new_key[1], msg)
        except Exception as exc:  # noqa: BLE001
            self._log("mayhem_update_builder_failed", error=str(exc))
            return MayhemUpdateResult(False, False, self.patch, self.seq, f"更新失败: {exc}")

    def check_and_update_async(
        self,
        on_done: Callable[[MayhemUpdateResult], None] | None = None,
        force: bool = False,
        on_progress: Callable[[str], None] | None = None,
    ) -> threading.Thread:
        def _worker() -> None:
            res = self.check_and_update(force=force, on_progress=on_progress)
            if on_done:
                try:
                    on_done(res)
                except Exception:
                    pass

        th = threading.Thread(target=_worker, daemon=True, name="MayhemDataUpdate")
        th.start()
        return th

    def get_item_icon_path(self, item_id: str, fetch_if_missing: bool = True) -> Path | None:
        """获取装备图标本地缓存路径；缺失时按需从腾讯 CDN 异步/同步下载。"""
        iid = str(item_id).strip()
        if not iid:
            return None
        self.icons_dir.mkdir(parents=True, exist_ok=True)
        local_p = self.icons_dir / f"{iid}.png"
        if local_p.exists() and local_p.stat().st_size > 200:
            return local_p
        if not fetch_if_missing:
            return None

        info = self._items.get(iid) or {}
        url = str(info.get("icon") or f"https://game.gtimg.cn/images/lol/act/img/item/{iid}.png")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(req, timeout=6.0, context=ctx) as resp:
                raw = resp.read()
            if len(raw) > 200:
                tmp = self.icons_dir / f".{iid}.png.tmp"
                tmp.write_bytes(raw)
                tmp.replace(local_p)
                return local_p
        except Exception:
            pass
        return None

    def get_champion_icon_path(self, champion_id: str | int, fetch_if_missing: bool = True) -> Path | None:
        """获取英雄方形头像本地缓存路径；缺失时按需异步下载并持久化缓存。"""
        cid = str(champion_id).strip()
        if not cid:
            return None
        self.champ_icons_dir.mkdir(parents=True, exist_ok=True)
        local_p = self.champ_icons_dir / f"{cid}.png"
        if local_p.exists() and local_p.stat().st_size > 200:
            return local_p
        if not fetch_if_missing:
            return None

        info = self._champions.get(cid) or {}
        alias = str(info.get("alias") or "").strip()
        cn_icon = str(info.get("icon") or "").strip()
        urls: list[str] = []
        if cn_icon.startswith("https://game.gtimg.cn/"):
            urls.append(cn_icon)
        if alias:
            t_url = f"https://game.gtimg.cn/images/lol/act/img/champion/{alias}.png"
            if t_url not in urls:
                urls.append(t_url)
        urls.extend([
            f"https://cdn.communitydragon.org/latest/champion/{cid}/square",
            f"https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/v1/champion-icons/{cid}.png",
        ])
        ctx = ssl._create_unverified_context()
        for url in urls:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=5.0, context=ctx) as resp:
                    raw = resp.read()
                if len(raw) > 200:
                    tmp = self.champ_icons_dir / f".{cid}.png.tmp"
                    tmp.write_bytes(raw)
                    tmp.replace(local_p)
                    return local_p
            except Exception:
                continue
        return None
