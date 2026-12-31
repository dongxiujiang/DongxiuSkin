"""DongxiuSkinApp - 精简核心编排引擎（组装配置 / 皮肤库 / LCU / Overlay / Bridge）。"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .bridge import DongxiuSkinBridge
from .config import DongxiuSkinConfig
from .lcu import DongxiuSkinLcuClient
from .library import DongxiuSkinLibrary
from .logger import DongxiuSkinLogger
from .overlay import DongxiuSkinOverlay
from .pengu import DongxiuSkinPengu
from .skinfetch import dongxiuskin_ensure_skin_pack
from .skinpack import DongxiuSkinPack
from .sona_switch import DongxiuSkinSonaSwitch

_READY_KINDS = ("sona-ready", "rose-ready", "dongxiuskin-plugin-ready")


@dataclass
class DongxiuSkinAppState:
    version: str = "0.1.0"
    game_running: bool = False
    lcu_connected: bool = False
    lcu_discovered: bool = False
    lcu_port: int = 0
    overlay_status: str = "idle"
    overlay_message: str = ""
    plugin_ready: bool = False
    lcu_verified: bool = False
    skin_count: int = 0
    available_skin_count: int = 0
    unavailable_skin_count: int = 0
    available_skin_ids: list[int] = field(default_factory=list)
    large_skin_ids: list[int] = field(default_factory=list)
    large_skin_warning: str = ""
    skin_map: list[dict] = field(default_factory=list)
    selected_skin_id: int = 0


class DongxiuSkinApp:
    def __init__(self, config: DongxiuSkinConfig | None = None) -> None:
        self.config = config or DongxiuSkinConfig.load()
        self.logger = DongxiuSkinLogger(self.config.resolve(self.config.log_path), echo=False)
        self.library = DongxiuSkinLibrary(self.config.library_dir, index_path=self.config.index_path)
        self.overlay = DongxiuSkinOverlay(
            game_dir=self.config.game_path,
            tools_dir=self.config.bin_dir,
            work_dir=self.config.resolve("data/overlay-engine"),
            logger=self.logger,
            elevate=self.config.injector_elevate,
        )
        self.lcu = DongxiuSkinLcuClient(pem_path=self.config.pem_path)
        self.pengu = DongxiuSkinPengu(loader_dir=self.config.pengu_dir, game_dir=self.config.game_path)
        self.sona_switch = DongxiuSkinSonaSwitch(self.config.pengu_dir / "plugins" / "sona" / "index.js")
        self.bridge = DongxiuSkinBridge(
            self.config.bridge_port, self.logger, self.dongxiuskin_bridge_state,
            asset_root=self.config.resolve("dongxiuskin/gui/assets"),
        )
        self.state = DongxiuSkinAppState()
        self.on_state_change: Callable[[], None] | None = None
        self._selected_pack: DongxiuSkinPack | None = None
        self.bridge.set_event_handler(self._dongxiuskin_on_bridge_event)
        self._skin_pick_lock = threading.Lock()
        self._skin_pick_done = 0

    def dongxiuskin_notify(self) -> None:
        self.dongxiuskin_sync_state()
        if self.on_state_change:
            self.on_state_change()

    def dongxiuskin_sync_state(self) -> None:
        st = self.state
        st.lcu_connected = self.lcu.connected
        st.lcu_discovered = self.lcu.discovered
        st.lcu_port = self.lcu.lock.port if self.lcu.lock else 0
        st.skin_count = len(self.library.skins)
        st.lcu_verified = self.lcu.dongxiuskin_verify() if self.lcu.connected else False

    def _dongxiuskin_resolve_skin_id(self, name: str, champion_id: int = 0) -> int:
        if not name:
            return 0
        for entry in getattr(self.state, "skin_map", []) or []:
            n = str(entry.get("name") or "")
            nl = str(entry.get("nameLocal") or "")
            if name == n or name == nl or name in n or name in nl:
                sid = int(entry.get("id", 0) or 0)
                if sid > 0 and (not champion_id or sid // 1000 == champion_id):
                    return sid
        return 0

    def dongxiuskin_bridge_state(self) -> dict:
        phase = ""
        if self.lcu.connected:
            try:
                phase = self.lcu.dongxiuskin_game_phase()
            except RuntimeError:
                phase = "token_invalid"
        return {
            "version": self.state.version,
            "selected_skin_id": self.state.selected_skin_id,
            "plugin_ready": self.state.plugin_ready,
            "lcu_verified": self.state.lcu_verified,
            "phase": phase,
            "available_skin_count": self.state.available_skin_count,
            "available_skin_ids": list(self.state.available_skin_ids),
            "large_skin_ids": list(self.state.large_skin_ids),
            "large_skin_warning": self.state.large_skin_warning,
        }

    def _dongxiuskin_on_bridge_event(self, kind: str, payload) -> None:
        if kind in _READY_KINDS:
            if not self.state.plugin_ready:
                self.state.plugin_ready = True
                self.logger.emit("plugin_ready", kind=kind)
                self.dongxiuskin_notify()
            return
        if kind == "skin-map":
            data = payload if isinstance(payload, dict) else {}
            mapping = data.get("map") or []
            self.state.skin_map = mapping
            self.logger.emit("skin_map_received", entries=len(mapping))
            return
        if kind == "skin-picked-by-name":
            data = payload if isinstance(payload, dict) else {}
            name = str(data.get("name") or "").strip()
            try:
                champ = int(data.get("championId") or 0)
            except (TypeError, ValueError):
                champ = 0
            if not name:
                return
            sid = self._dongxiuskin_resolve_skin_id(name, champ)
            if sid > 0:
                with self._skin_pick_lock:
                    self._dongxiuskin_apply_skin_pick({"skinId": sid})
                return
            items = [
                s for s in self.library.skins
                if name and (name == s.get("name") or name in str(s.get("name", "")) or str(s.get("name", "")).endswith(name))
            ]
            if champ:
                items = [s for s in items if int(s.get("skin_id", 0)) // 1000 == champ] or items
            if items:
                with self._skin_pick_lock:
                    self._dongxiuskin_apply_skin_pick({"skinId": items[0]["skin_id"]})
            else:
                self.logger.error(f"skin-picked-by-name not in library: {name}", code=60)
            return
        if kind == "skin-picked":
            with self._skin_pick_lock:
                self._dongxiuskin_apply_skin_pick(payload)

    def _dongxiuskin_apply_skin_pick(self, payload) -> None:
        data = payload if isinstance(payload, dict) else {}
        try:
            skin_id = int(data.get("skinId") or 0)
        except (TypeError, ValueError):
            return
        if skin_id <= 0:
            return
        items = [s for s in self.library.skins if int(s.get("skin_id", 0)) == skin_id]
        if not items:
            self.logger.error(f"skin-picked id not in library: {skin_id}", code=60)
            return
        if skin_id == self._skin_pick_done and self.overlay._injector and self.overlay._injector.poll() is None:
            return
        skin = items[0]
        if skin.get("available") is False:
            reason = str(skin.get("unavailable_reason") or "file_missing")
            self.state.overlay_status = "failed"
            self.state.overlay_message = f"该皮肤当前不可用（{reason}），已拦截载入"
            self.logger.error(f"skin-picked unavailable: {skin_id} ({reason})", code=60)
            self.dongxiuskin_notify()
            return
        large_hint = ""
        if skin.get("large_skin"):
            mb = round(int(skin.get("size_bytes") or skin.get("size") or 0) / (1024 * 1024), 1)
            large_hint = f"（提示：大体积皮肤 {mb} MB，载入时间可能较长）"
            self.logger.info(f"large skin selected: {skin_id} {skin.get('name', '')} {mb}MB")
        self.logger.info(f"skin-picked from client: {skin_id} {skin.get('name', '')}")
        try:
            pack_path = dongxiuskin_ensure_skin_pack(skin, self.library.root, self.logger)
            pack = DongxiuSkinPack.open(pack_path)
            self._selected_pack = pack
            self.state.selected_skin_id = skin_id
            mod_dir = self.overlay.mods_dir / str(skin_id)
            if not (mod_dir / "WAD").exists() or not any(mod_dir.rglob("*.wad.client")):
                self.overlay.dongxiuskin_prepare_mod(pack)
                self.logger.info(f"mod prepared: {skin_id}")
            self.overlay.dongxiuskin_stop_injector()
            if os.environ.get("DONGXIUSKIN_SKIP_BUILD") == "1":
                self.logger.info("overlay build skipped (DONGXIUSKIN_SKIP_BUILD=1)")
            else:
                built = self.overlay.dongxiuskin_build_overlay_atomic([str(skin_id)])
                if not built.ok:
                    built = self.overlay.dongxiuskin_build_overlay([str(skin_id)])
                if not built.ok:
                    self.state.overlay_status = "failed"
                    self.state.overlay_message = built.message
                    self.logger.error(f"rebuild overlay failed: {built.message}", code=61)
                    self.dongxiuskin_notify()
                    return
            inj = self.overlay.dongxiuskin_inject(use_ltk=False, wait_timeout=1.0)
            self.state.overlay_status = "ok" if inj.ok else "failed"
            self.state.overlay_message = inj.message + large_hint
            self._skin_pick_done = skin_id if inj.ok else 0
            self.logger.emit("skin_picked_applied", skin_id=skin_id, ok=int(inj.ok), pid=inj.process_pid)
            self.dongxiuskin_notify()
        except Exception as exc:  # noqa: BLE001
            self.state.overlay_status = "failed"
            self.state.overlay_message = str(exc)
            self.logger.error(f"skin-picked apply failed: {exc}", code=70)
            self.dongxiuskin_notify()

    def dongxiuskin_audit_skins(self) -> dict:
        """检查本地皮肤包可用性并识别大体积皮肤，仅把可用皮肤同步给游戏客户端。"""
        rep = self.library.audit_availability()
        st = self.state
        st.available_skin_count = int(rep["available_count"])
        st.unavailable_skin_count = int(rep["unavailable_count"])
        st.available_skin_ids = list(rep["available_skin_ids"])
        st.large_skin_ids = list(rep["large_skin_ids"])
        large_list = rep.get("large_skins") or []
        if large_list:
            top = large_list[0]
            st.large_skin_warning = (
                f"检测到 {len(large_list)} 款大体积皮肤（最大：{top['name']} {top['size_mb']} MB），载入时间可能较长"
            )
            self.logger.info(st.large_skin_warning)
        else:
            st.large_skin_warning = ""
        self.logger.emit(
            "skin_availability_audited",
            total=rep["total"],
            available=rep["available_count"],
            unavailable=rep["unavailable_count"],
            large=rep["large_skin_count"],
        )
        return rep

    def dongxiuskin_start(self, load_index: bool = True, start_bridge: bool = True) -> None:
        self.logger.emit("app_start", version=self.state.version)
        loaded = self.library.load_index() if (load_index and self.library.index_path.exists()) else []
        if not loaded:
            self.library.scan()
            self.library.save_index()
        self.dongxiuskin_audit_skins()
        self.lcu = DongxiuSkinLcuClient.dongxiuskin_from_running_client(
            pem_path=self.config.pem_path, game_dir=self.config.game_path
        )
        self.state.game_running = self.lcu.connected
        if start_bridge:
            self.bridge.dongxiuskin_start()
        self.dongxiuskin_sync_state()

    def dongxiuskin_stop(self) -> None:
        self.overlay.dongxiuskin_stop_injector()
        self.bridge.dongxiuskin_stop()
        self.logger.emit("app_stop")

    def dongxiuskin_set_default_skin(self, skin_id: int) -> bool:
        items = [s for s in self.library.skins if int(s.get("skin_id", 0)) == skin_id]
        if not items:
            self.logger.error(f"default skin id not in library: {skin_id}", code=60)
            return False
        self.config.extra["default_skin_id"] = skin_id
        self.config.save()
        self.state.selected_skin_id = skin_id
        self.logger.emit("default_skin_set", skin_id=skin_id, name=items[0].get("name", ""))
        self.dongxiuskin_notify()
        return True
