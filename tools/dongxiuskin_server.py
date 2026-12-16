"""换肤服务端（常驻）：对齐开源 Rose (Alban1911/Rose) + ikun 标准协议。

完整协议链路：
  1. 客户端由原生 ROSE-UI + ROSE-SkinMonitor + ROSE-ChromaWheel 驱动（无多插件冲突）
  2. 服务端推送 phase-change（Lobby 重置状态 / InProgress 停用客户端轮询零开销）
  3. 选人/大乱斗期间只记录最新皮肤名 -> ID 并回推 skin-state（零弹回、零卡顿）
  4. 大乱斗换英雄时自动清旧状态、立刷当前英雄皮肤表与 owned 集合，并触发前端重报
  5. 到达 injection_threshold（FINALIZATION 剩余 <= 2.5s / GAME_STARTING / 退出选人瞬间）：
     - 原皮或账号已拥有皮肤 -> 跳过注入（原版直通）
     - 未拥有皮肤 -> 先发 skip-base-skin -> 等 80ms -> 再发 force_base_skin -> 构建并注入 WAD
     - 最后 2.5 秒内继续切换 -> 后台 Latest-Wins 线程自动追最新一款
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        if _stream and hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.noconsole import install_no_console_patch
install_no_console_patch()

from dongxiuskin.core.app import DongxiuSkinApp
from dongxiuskin.core.lcu import DongxiuSkinLcuClient
from dongxiuskin.core.skinfetch import dongxiuskin_ensure_skin_pack

INJECTION_THRESHOLD_SEC = 2.5

app = DongxiuSkinApp()
app.dongxiuskin_start()
print("DongxiuSkin server ready on port", app.config.bridge_port, flush=True)
print("Protocol: Rose standard (ROSE-UI + ROSE-SkinMonitor + injection_threshold)", flush=True)

valid_skin_set: set[int] = set()
skin_paths_by_id: dict[int, list[str]] = {}
for _s in app.library.skins:
    try:
        _sid = int(_s["skin_id"])
        valid_skin_set.add(_sid)
        _p = str(_s.get("path") or "")
        if _p:
            skin_paths_by_id.setdefault(_sid, []).append(_p)
    except (KeyError, TypeError, ValueError):
        pass
print(f"[valid-skins] {len(valid_skin_set)} skins indexed in local library", flush=True)


def _skin_is_downloaded(skin_id: int) -> bool:
    return any(os.path.exists(p) for p in skin_paths_by_id.get(skin_id, ()))


def _ensure_remote_skin_in_library(skin_id: int) -> bool:
    """遇到本地索引未收录的新版本皮肤（如 106038）时，自动通过国内多镜像按需拉取并动态注册。"""
    if _skin_is_downloaded(skin_id):
        return True
    if skin_id <= 1000 or skin_id % 1000 == 0:
        return False
    cid = skin_id // 1000
    # 优先用已有索引条目，否则按 Alban1911/LeagueSkins 标准路径构造
    entry = None
    for s in app.library.skins:
        try:
            if int(s.get("skin_id", 0)) == skin_id:
                entry = s
                break
        except (TypeError, ValueError):
            pass
    if entry is None:
        rel = f"skins/{cid}/{skin_id}/{skin_id}.fantome"
        entry = {
            "skin_id": skin_id,
            "champion_id": cid,
            "champion": str(cid),
            "name": lcu_skin_names.get(skin_id, f"skin_{skin_id}"),
            "rel_path": rel,
            "path": str((app.library.root / rel).resolve()),
        }
    fetched = dongxiuskin_ensure_skin_pack(entry, app.library.root, logger=app.logger)
    if fetched and fetched.exists():
        p_str = str(fetched.resolve())
        entry["path"] = p_str
        if skin_id not in valid_skin_set:
            valid_skin_set.add(skin_id)
            app.library.skins.append(entry)
        paths = skin_paths_by_id.setdefault(skin_id, [])
        if p_str not in paths:
            paths.append(p_str)
        print(f"[on-demand] fetched new skin {skin_id} -> {p_str}", flush=True)
        return True
    return False


def _broadcast_available_skins(champ_id: int) -> None:
    """向 ROSE-UI 广播当前英雄本地不可用（未下载且未拥有）的皮肤，使其保持未解锁状态。"""
    if champ_id <= 0 or len(app.bridge._ws_clients) <= 0:
        return
    unavail_ids: list[int] = []
    unavail_names: list[str] = []
    for sid, sname in lcu_skin_names.items():
        if sid // 1000 != champ_id or sid % 1000 == 0:
            continue
        if sid in lcu_owned_skins or _skin_is_downloaded(sid):
            continue
        unavail_ids.append(sid)
        if sname:
            unavail_names.append(sname)
    app.bridge.broadcast_ws("available-skins", {
        "championId": int(champ_id),
        "unavailableIds": unavail_ids,
        "unavailableNames": unavail_names,
    })

def _sync_game_dir_from_lcu(client: DongxiuSkinLcuClient) -> None:
    """从运行中的 LeagueClientUx 进程同步真实游戏目录，避免新电脑自定义安装路径导致 WAD 找不到。"""
    gdir = str(getattr(client, "game_dir", "") or "").strip()
    if not gdir:
        return
    p = Path(gdir)
    if not (p / "Game").exists():
        return
    cur = Path(app.overlay.game_root)
    target = (p / "Game").resolve()
    if cur.resolve() != target:
        app.config.game_dir = p.as_posix()
        app.overlay.game_dir = p
        app.pengu.game_root = p
        app.pengu.client_dir = p / "LeagueClient"
        try:
            app.config.save()
        except OSError:
            pass
        print(f"[game-dir] auto-synced from LCU: {p}", flush=True)


lcu = DongxiuSkinLcuClient.dongxiuskin_from_running_client(pem_path=app.config.pem_path, game_dir=app.config.game_path)
if lcu.connected:
    _sync_game_dir_from_lcu(lcu)
    print(f"LCU ready: port={lcu.lock.port} token={lcu.lock.password[:12]}...", flush=True)
else:
    print("LCU not connected yet (will retry each poll)", flush=True)

# ---- 运行态 ----
desired = {"skin_id": 0, "champ_id": 0, "name": "", "ts": 0.0}
pending_name = {"name": "", "champ_id": 0, "ts": 0.0}
_applied = {"skin_id": 0}
_current_champ_id = 0
_last_locked_champ = 0
_in_champ_select = False
_last_phase = ""
_threshold_triggered_for = {"skin_id": 0}
_forced_base_for = {"champ_id": 0}

# LCU 皮肤映射表（随英雄切换实时刷新）
lcu_skin_map: dict[str, int] = {}
lcu_skin_names: dict[int, str] = {}
lcu_skin_chromas: dict[int, bool] = {}
lcu_owned_skins: set[int] = set()
lcu_skin_map_ts = 0.0
lcu_skin_map_champ = 0
_last_skin_map_sig: tuple[int, int, int] = (0, 0, 0)

# Latest-Wins 后台构建线程（绝不阻塞主轮询）
_apply_cond = threading.Condition()
_apply_pending: dict[str, object] = {"req": None, "busy": False, "queued_id": 0}
_prewarm_done: set[int] = set()
_prewarm_busy = False
_stop_worker = False

_orig_handler = app.bridge._on_event


def _norm_skin_name(name: str) -> str:
    return re.sub(r"[\s·・\-_:：'\"’‘]+", "", str(name or "")).lower()


def resolve_skin_name(name: str, champ_id: int = 0) -> int:
    """精准匹配皮肤名：
    1. 原始精确匹配 -> 去空格/标点精确匹配
    2. 仅对非原皮（v % 1000 != 0）做最长子串匹配，绝不让原皮名子串误命中！
    """
    if not name:
        return 0
    cid = champ_id or _current_champ_id
    norm = _norm_skin_name(name)
    if not norm:
        return 0

    def _search(items: list[tuple[str, int]]) -> int:
        for k, v in items:
            if k == name:
                return v
        for k, v in items:
            if _norm_skin_name(k) == norm:
                return v
        best_v = 0
        best_score = 0
        for k, v in items:
            if v % 1000 == 0:
                continue
            kn = _norm_skin_name(k)
            if not kn:
                continue
            if norm in kn or kn in norm:
                score = min(len(norm), len(kn))
                if score > best_score:
                    best_score = score
                    best_v = v
        return best_v

    all_items = list(lcu_skin_map.items())
    if cid > 0:
        champ_items = [(k, v) for k, v in all_items if v // 1000 == cid]
        hit = _search(champ_items)
        if hit:
            return hit
    return _search(all_items)


def _broadcast_skin_state(skin_id: int, champ_id: int, skin_name: str = "") -> None:
    """回推 Rose 标准 skin-state，同步 window.__roseSkinState 与炫彩轮盘。"""
    if len(app.bridge._ws_clients) <= 0:
        return
    app.bridge.broadcast_ws("skin-state", {
        "skinId": int(skin_id),
        "championId": int(champ_id),
        "skinName": skin_name or lcu_skin_names.get(skin_id, ""),
        "hasChromas": bool(lcu_skin_chromas.get(skin_id, False)),
    })


def _stop_and_clear_overlay(reason: str) -> None:
    """停用旧注入器并清理 overlay WAD（用于换英雄、切回原皮或选中已拥有皮肤直通）。"""
    if _applied["skin_id"] == 0 and app.overlay._injector is None:
        return
    print(f"[overlay-clear] {reason} (was skin {_applied['skin_id']})", flush=True)
    _applied["skin_id"] = 0
    app._skin_pick_done = 0
    try:
        with app._skin_pick_lock:
            app.overlay.dongxiuskin_stop_injector()
            if app.overlay.overlay_dir.exists():
                for old_wad in app.overlay.overlay_dir.rglob("*.wad.client"):
                    try:
                        old_wad.unlink()
                    except OSError:
                        pass
    except Exception as exc:  # noqa: BLE001
        print(f"[overlay-clear] warn: {exc}", flush=True)


def reset_for_champion_switch(old_champ: int, new_champ: int) -> None:
    """大乱斗/选人切换英雄：清旧意愿、取消旧队列、停旧注入器。"""
    print(f"[champ-switch] {old_champ} -> {new_champ}", flush=True)
    with _apply_cond:
        _apply_pending["req"] = None
        _apply_pending["queued_id"] = 0
    desired["skin_id"] = 0
    desired["champ_id"] = new_champ
    desired["name"] = ""
    desired["ts"] = 0.0
    pending_name["name"] = ""
    _threshold_triggered_for["skin_id"] = 0
    _forced_base_for["champ_id"] = 0
    app.overlay.dongxiuskin_cancel_prewarm()
    _stop_and_clear_overlay(f"champ-switch {old_champ}->{new_champ}")


def apply_target(skin_id: int, champ_id: int, source: str) -> None:
    """严格按 Rose / ikun 顺序执行：
      1) 已拥有皮肤或原皮 -> 跳过注入（清旧 overlay 让游戏原生加载）
      2) 未拥有皮肤 -> 先发 skip-base-skin -> 等 80ms -> 再发 force_base_skin -> 构建并注入 WAD
    """
    cid = champ_id or (skin_id // 1000 if skin_id > 0 else 0)
    if skin_id <= 0 or skin_id % 1000 == 0:
        _stop_and_clear_overlay(f"{source}: base skin")
        return
    if skin_id in lcu_owned_skins:
        print(f"[skip-owned] skin {skin_id} is owned -> native client load", flush=True)
        _stop_and_clear_overlay(f"{source}: owned skin {skin_id}")
        return
    if skin_id not in valid_skin_set or not _skin_is_downloaded(skin_id):
        if not _ensure_remote_skin_in_library(skin_id):
            print(f"[skip-missing] skin {skin_id} not in local library or remote mirrors", flush=True)
            _stop_and_clear_overlay(f"{source}: missing skin {skin_id}")
            return

    t0 = time.monotonic()
    print(f"[apply] {source} -> skin {skin_id} (champ {cid}, unowned)", flush=True)

    app.lcu = lcu
    app.state.lcu_connected = lcu.connected
    base_id = cid * 1000

    # 严格时序：1) 先向 ROSE-UI 广播 skip-base-skin，让其武装 5s 一次性拦截器
    try:
        app.bridge.broadcast_ws("skip-base-skin", {"baseSkinId": base_id, "championId": cid})
        time.sleep(0.08)
    except Exception:
        pass

    # 严格时序：2) 再检查 LCU 当前槽位，若非基础皮肤才 PATCH 到基础皮肤（ROSE-UI 静默吃掉回显）
    try:
        cur_sid = lcu.dongxiuskin_selected_skin_id()
        if cur_sid != base_id:
            r = lcu.dongxiuskin_force_base_skin(cid)
            print(
                f"[force-base] base={r['base_id']} method={r['method']} "
                f"confirmed={r['confirmed']} current={r.get('current')}",
                flush=True,
            )
    except Exception as exc:
        print(f"[force-base] failed: {exc}", flush=True)

    # 严格时序：3) 构建 WAD Overlay 并启动注入器（同一款已挂载则不重复构建）
    if skin_id != _applied["skin_id"]:
        with app._skin_pick_lock:
            app._dongxiuskin_apply_skin_pick(
                {"skinId": skin_id, "championId": cid, "from": source}
            )
        if app._skin_pick_done == skin_id:
            _applied["skin_id"] = skin_id
            print(f"[apply-done] skin {skin_id} mounted in {time.monotonic() - t0:.2f}s", flush=True)
        else:
            err_msg = app.state.overlay_message or "unknown overlay error"
            print(f"[apply-failed] skin {skin_id}: {err_msg}", flush=True)


def enqueue_apply(skin_id: int, champ_id: int, source: str) -> None:
    """非阻塞提交挂载任务；后台正忙时自动合并覆盖为最新一款（Latest-Wins）。"""
    with _apply_cond:
        if skin_id > 0 and skin_id == _applied["skin_id"] and _apply_pending["req"] is None:
            return
        if _apply_pending["queued_id"] == skin_id and (_apply_pending["busy"] or _apply_pending["req"] is not None):
            return
        _apply_pending["req"] = (skin_id, champ_id, source)
        _apply_pending["queued_id"] = skin_id
        _apply_cond.notify()


def _apply_worker_loop() -> None:
    while True:
        with _apply_cond:
            while _apply_pending["req"] is None and not _stop_worker:
                _apply_cond.wait(timeout=1.0)
            if _stop_worker:
                return
            req = _apply_pending["req"]
            _apply_pending["req"] = None
            _apply_pending["busy"] = True
        try:
            sid, cid, src = req  # type: ignore[misc]
            apply_target(sid, cid, src)
        except Exception as exc:  # noqa: BLE001
            print(f"[apply-err] {exc}", flush=True)
        finally:
            with _apply_cond:
                _apply_pending["busy"] = False
                if _apply_pending["req"] is None:
                    _apply_pending["queued_id"] = 0


threading.Thread(target=_apply_worker_loop, daemon=True, name="DongxiuApplyWorker").start()


def _prewarm_skin_async(skin_id: int) -> None:
    """选人期静默预热 WAD 缓存（不碰 LCU/注入器），防止含 Map WAD 的大皮肤在最后 2.5s 超时。"""
    global _prewarm_busy
    if _prewarm_busy or skin_id in _prewarm_done or skin_id <= 0 or skin_id % 1000 == 0:
        return
    if skin_id in lcu_owned_skins or skin_id not in valid_skin_set:
        return
    items = [s for s in app.library.skins if int(s.get("skin_id", 0)) == skin_id]
    if not items:
        return
    _prewarm_busy = True

    def _run() -> None:
        global _prewarm_busy
        try:
            from dongxiuskin.core.skinfetch import dongxiuskin_ensure_skin_pack
            from dongxiuskin.core.skinpack import DongxiuSkinPack
            pack_path = dongxiuskin_ensure_skin_pack(items[0], app.library.root, app.logger)
            pack = DongxiuSkinPack.open(pack_path)
            mod_dir = app.overlay.mods_dir / str(skin_id)
            if not (mod_dir / "WAD").exists() or not any(mod_dir.rglob("*.wad.client")):
                app.overlay.dongxiuskin_prepare_mod(pack)
            t0 = time.monotonic()
            if app.overlay.dongxiuskin_prewarm_cache([str(skin_id)]):
                _prewarm_done.add(skin_id)
                print(f"[prewarm] skin {skin_id} cached in {time.monotonic() - t0:.2f}s", flush=True)
        except Exception:
            pass
        finally:
            _prewarm_busy = False

    threading.Thread(target=_run, daemon=True, name="DongxiuPrewarm").start()


def _proactive_force_base_async(cid: int) -> None:
    """账号拥有该英雄非原皮皮肤时，一旦切到未拥有皮肤就提前静默切 LCU 回原皮。

    避免大乱斗/选人倒计时进入 GAME_STARTING 后 LCU 锁槽导致 force-base 失败（进游戏变成已拥有皮肤）。
    先发 skip-base-skin 武装 ROSE-UI 拦截器，轮播视觉绝不弹回。
    """
    if cid <= 0 or not lcu.connected:
        return
    base_id = cid * 1000

    def _run() -> None:
        try:
            cur_sid = lcu.dongxiuskin_selected_skin_id()
            if cur_sid == base_id:
                return
            try:
                app.bridge.broadcast_ws("skip-base-skin", {"baseSkinId": base_id, "championId": cid})
                time.sleep(0.08)
            except Exception:
                pass
            r = lcu.dongxiuskin_force_base_skin(cid)
            print(
                f"[force-base-early] base={r['base_id']} method={r['method']} "
                f"confirmed={r['confirmed']} current={r.get('current')}",
                flush=True,
            )
            if not r.get("confirmed"):
                # 未确认成功则允许后续重试
                if _forced_base_for["champ_id"] == cid:
                    _forced_base_for["champ_id"] = 0
        except Exception:
            if _forced_base_for["champ_id"] == cid:
                _forced_base_for["champ_id"] = 0

    threading.Thread(target=_run, daemon=True, name="DongxiuForceBase").start()


def _record_desired(sid: int, cid: int, label: str, source: str) -> None:
    """记录内存中的当前皮肤意愿并回推 skin-state（选人期不触发 WAD/LCU 动作）。"""
    if sid <= 0:
        return
    real_cid = cid or (sid // 1000)
    if sid % 1000 == 0:
        if desired["skin_id"] != 0:
            desired["skin_id"] = 0
            desired["champ_id"] = real_cid
            desired["name"] = label
            desired["ts"] = time.time()
            print(f"[skin] base skin selected ({label or sid}), custom overlay cleared", flush=True)
        _broadcast_skin_state(sid, real_cid, label)
        return
    if desired["skin_id"] != sid:
        app.overlay.dongxiuskin_cancel_prewarm()
        desired["skin_id"] = sid
        desired["champ_id"] = real_cid
        desired["name"] = label or lcu_skin_names.get(sid, "")
        desired["ts"] = time.time()
        pending_name["name"] = ""
        is_owned = sid in lcu_owned_skins
        owned_tag = "owned" if is_owned else "unowned"
        print(f"[skin] tracked {sid} ({desired['name']}) [{owned_tag}] via {source}", flush=True)
        _broadcast_skin_state(sid, real_cid, desired["name"])
        if is_owned:
            # 用户主动切回已拥有皮肤：允许下次再切未拥有皮肤时重新提前归零
            if _forced_base_for["champ_id"] == real_cid:
                _forced_base_for["champ_id"] = 0
        elif len(lcu_owned_skins) > 1 and _forced_base_for["champ_id"] != real_cid:
            # 账号拥有其他皮肤（如特种部队 41005）且当前选了未拥有皮肤：趁 LCU 未锁槽提前切回原皮
            _forced_base_for["champ_id"] = real_cid
            _proactive_force_base_async(real_cid)


def _on_bridge(kind: str, payload) -> None:
    """接收 ROSE-SkinMonitor / ROSE-ChromaWheel 事件，仅更新内存意愿。"""
    if kind in ("event", "skin-sync") and isinstance(payload, dict):
        raw_name = str(payload.get("skin") or "").strip()
        if not raw_name:
            return
        sid = resolve_skin_name(raw_name, _current_champ_id)
        if sid > 0:
            _record_desired(sid, _current_champ_id or sid // 1000, raw_name, kind)
        else:
            pending_name["name"] = raw_name
            pending_name["champ_id"] = _current_champ_id
            pending_name["ts"] = time.time()
            print(f"[skin] pending '{raw_name}' (champ={_current_champ_id}, map={len(lcu_skin_map)})", flush=True)
        return

    if kind == "chroma-selection" and isinstance(payload, dict):
        chroma_id = int(payload.get("chromaId") or payload.get("skinId") or 0)
        base_skin_id = int(payload.get("baseSkinId") or 0)
        cid = int(payload.get("championId") or _current_champ_id or (chroma_id // 1000 if chroma_id else 0))
        cname = str(payload.get("chromaName") or "")
        target_id = chroma_id if chroma_id in valid_skin_set else (base_skin_id or chroma_id)
        if target_id > 0:
            _record_desired(target_id, cid, cname, "chroma-selection")
        return

    if kind == "skin-picked" and isinstance(payload, dict):
        if payload.get("from") == "session-poll":
            return
        sid = int(payload.get("skinId") or 0)
        cid = int(payload.get("championId") or (sid // 1000 if sid else 0))
        if sid > 0:
            _record_desired(sid, cid, str(payload.get("name") or ""), "skin-picked")
        return

    if kind in ("skin-picked-by-name", "dxs-debug", "yh-debug"):
        return

    if _orig_handler:
        _orig_handler(kind, payload)


app.bridge._on_event = _on_bridge


def refresh_lcu_skin_map(force: bool = False, target_champ: int = 0) -> None:
    """从 LCU /skin-carousel-skins 拉取当前英雄的皮肤名映射、炫彩标记和 owned 集合。"""
    global lcu_skin_map, lcu_skin_names, lcu_skin_chromas, lcu_owned_skins
    global lcu_skin_map_ts, lcu_skin_map_champ, _last_skin_map_sig
    if not force and time.time() - lcu_skin_map_ts < 15 and (not target_champ or lcu_skin_map_champ == target_champ):
        return
    try:
        data = lcu.dongxiuskin_get("/lol-champ-select/v1/skin-carousel-skins")
    except Exception:
        return
    if not data:
        return
    items = data if isinstance(data, list) else (data.get("skins") or [])
    new_map: dict[str, int] = {}
    new_names: dict[int, str] = {}
    new_chromas: dict[int, bool] = {}
    new_owned: set[int] = set()
    detected_champ = target_champ
    for s in items:
        if not isinstance(s, dict):
            continue
        sid = int(s.get("id") or 0)
        name = str(s.get("name") or "")
        child_skins = s.get("childSkins") or []
        own = bool((s.get("ownership") or {}).get("owned"))
        if sid > 0:
            if not detected_champ:
                detected_champ = sid // 1000
            new_chromas[sid] = bool(child_skins)
            if own:
                new_owned.add(sid)
        if sid > 0 and name:
            new_map[name] = sid
            new_names[sid] = name
        for c in child_skins:
            if isinstance(c, dict) and int(c.get("id") or 0) > 0:
                csid = int(c["id"])
                cname = str(c.get("name") or "")
                if cname:
                    new_map[cname] = csid
                    new_names[csid] = cname
                if (c.get("ownership") or {}).get("owned"):
                    new_owned.add(csid)
    if new_map:
        lcu_skin_map = new_map
        lcu_skin_names = new_names
        lcu_skin_chromas = new_chromas
        lcu_owned_skins = new_owned
        lcu_skin_map_champ = detected_champ
        lcu_skin_map_ts = time.time()
        sig = (detected_champ, len(new_map), len(new_owned))
        if sig != _last_skin_map_sig:
            _last_skin_map_sig = sig
            print(
                f"[skin-map] champ={detected_champ} entries={len(new_map)} owned={len(new_owned)}",
                flush=True,
            )
        if pending_name["name"] and time.time() - pending_name["ts"] <= 6.0:
            resolved = resolve_skin_name(pending_name["name"], detected_champ)
            if resolved > 0 and (not detected_champ or resolved // 1000 == detected_champ):
                _record_desired(resolved, detected_champ, pending_name["name"], "pending-resolve")
                pending_name["name"] = ""


def _parse_timer(timer: dict) -> tuple[str, float]:
    phase = str(timer.get("phase") or "").upper()
    left_ms = timer.get("adjustedTimeLeftInPhase")
    if left_ms is None:
        left_ms = timer.get("timeLeftInPhase")
    try:
        left_s = max(0.0, float(left_ms) / 1000.0) if left_ms is not None else 99.0
    except (TypeError, ValueError):
        left_s = 99.0
    return phase, left_s


def _sync_gameflow_phase() -> str:
    """读取 LCU gameflow-phase 并向 ROSE-UI / ROSE-SkinMonitor 广播 phase-change。"""
    global _last_phase
    try:
        phase = lcu.dongxiuskin_game_phase()
    except Exception:
        return _last_phase
    if phase and phase != _last_phase:
        old = _last_phase
        _last_phase = phase
        print(f"[phase] {old or 'Init'} -> {phase}", flush=True)
        if len(app.bridge._ws_clients) > 0:
            app.bridge.broadcast_ws("phase-change", {"phase": phase})
        if phase in ("Lobby", "None", "Matchmaking"):
            desired["skin_id"] = 0
            desired["champ_id"] = 0
            desired["name"] = ""
            _threshold_triggered_for["skin_id"] = 0
            _stop_and_clear_overlay(f"returned to {phase}")
    return _last_phase


_last_lcu_err_ts = 0.0
_lcu_fail_streak = 0
_last_ws_count = 0
_last_phase_poll_ts = 0.0

try:
    while True:
        # 选人界面 0.35s 轮询（最后 2.5 秒毫秒级触发），大厅/对局 1.0s 低开销
        time.sleep(0.35 if _in_champ_select else 1.0)

        if not lcu.connected:
            lcu = DongxiuSkinLcuClient.dongxiuskin_from_running_client(pem_path=app.config.pem_path, game_dir=app.config.game_path)
            if lcu.connected:
                _sync_game_dir_from_lcu(lcu)
                print(f"LCU ready: port={lcu.lock.port} token={lcu.lock.password[:12]}...", flush=True)
                _lcu_fail_streak = 0
            else:
                continue

        # 新 WS 插件连入时，立即同步当前 gameflow 阶段
        cur_ws_count = len(app.bridge._ws_clients)
        if cur_ws_count > _last_ws_count and _last_phase:
            app.bridge.broadcast_ws("phase-change", {"phase": _last_phase})
        _last_ws_count = cur_ws_count

        # 定期同步 gameflow-phase（每 1.5s，或不在选人界面时每轮）
        now = time.time()
        if not _in_champ_select or (now - _last_phase_poll_ts >= 1.5):
            _sync_gameflow_phase()
            _last_phase_poll_ts = now

        try:
            session = lcu.dongxiuskin_get("/lol-champ-select/v1/session")
            _lcu_fail_streak = 0
        except Exception as exc:
            msg = str(exc)
            if "HTTP 404" in msg:
                _lcu_fail_streak = 0
                if _in_champ_select:
                    _in_champ_select = False
                    phase_now = _sync_gameflow_phase()
                    # 仅当真正进入游戏加载（非秒退回大厅）时执行退场终极兜底
                    if phase_now not in ("Lobby", "None", "Matchmaking"):
                        did = desired["skin_id"]
                        dchamp = desired["champ_id"] or _last_locked_champ
                        if did > 0 and (not _last_locked_champ or did // 1000 == _last_locked_champ):
                            if did != _applied["skin_id"]:
                                print(f"[lock] champ-select exit -> rush apply skin {did}", flush=True)
                                enqueue_apply(did, dchamp, "champ-select-exit-rush")
                    else:
                        _stop_and_clear_overlay("champ-select dodged/aborted")
                    _current_champ_id = 0
                    _last_locked_champ = 0
                    pending_name["name"] = ""
                    _threshold_triggered_for["skin_id"] = 0
                    _forced_base_for["champ_id"] = 0
                continue

            _lcu_fail_streak += 1
            if _lcu_fail_streak >= 3 and now - _last_lcu_err_ts >= 10.0:
                print(f"[lcu-warn] {msg}", flush=True)
                _last_lcu_err_ts = now
            if _lcu_fail_streak >= 3:
                lcu = DongxiuSkinLcuClient.dongxiuskin_from_running_client(pem_path=app.config.pem_path, game_dir=app.config.game_path)
                if lcu.connected:
                    _sync_game_dir_from_lcu(lcu)
                    print(f"LCU reconnected: port={lcu.lock.port} token={lcu.lock.password[:12]}...", flush=True)
                _lcu_fail_streak = 0
            continue

        if not isinstance(session, dict):
            continue
        if not _in_champ_select:
            _in_champ_select = True
            _sync_gameflow_phase()

        local_cell = int(session.get("localPlayerCellId") or 0)
        champ_id = 0
        for member in session.get("myTeam") or []:
            if not isinstance(member, dict):
                continue
            if local_cell and int(member.get("cellId") or -1) != local_cell:
                continue
            champ_id = int(member.get("championId") or 0)
            break
        if champ_id <= 0:
            my = session.get("mySelection") or {}
            champ_id = int(my.get("championId") or 0)

        # 大乱斗/选人换英雄：立刻重置状态、拉取新英雄皮肤表并通知 ROSE-SkinMonitor 重报当前皮肤
        if champ_id > 0 and champ_id != _current_champ_id:
            old_champ = _current_champ_id
            _current_champ_id = champ_id
            if old_champ > 0:
                reset_for_champion_switch(old_champ, champ_id)
                if len(app.bridge._ws_clients) > 0:
                    # 触发 ROSE-SkinMonitor 清空 lastLoggedSkin，下一拍 (250ms) 重新上报新英雄皮肤
                    app.bridge.broadcast_ws("phase-change", {"phase": "Lobby"})
                    app.bridge.broadcast_ws("phase-change", {"phase": "ChampSelect"})
            refresh_lcu_skin_map(force=True, target_champ=champ_id)
        elif champ_id > 0:
            refresh_lcu_skin_map(force=False, target_champ=champ_id)

        timer_phase, left_s = _parse_timer(session.get("timer") or {})
        is_bench_mode = bool(session.get("benchEnabled"))

        locked = False
        for rnd in session.get("actions") or []:
            for act in rnd or []:
                if not isinstance(act, dict):
                    continue
                if act.get("actorCellId") == local_cell and act.get("type") == "pick" \
                        and act.get("completed", False):
                    locked = True
                    champ_id = int(act.get("championId") or champ_id)
                    break
            if locked:
                break
        if not locked and champ_id > 0 and (is_bench_mode or timer_phase in ("FINALIZATION", "GAME_STARTING")):
            locked = True

        if not locked:
            _last_locked_champ = 0
            continue

        _last_locked_champ = champ_id
        desired_id = desired["skin_id"]

        # 选人期停留 >= 0.8s 且距开局还早时，静默后台预热硬链接缓存（切皮肤会立即取消旧构建）
        if (
            desired_id > 0
            and desired_id not in _prewarm_done
            and (not champ_id or desired_id // 1000 == champ_id)
            and time.time() - float(desired["ts"] or 0.0) >= 0.8
            and not _apply_pending["busy"]
        ):
            _prewarm_skin_async(desired_id)

        # Rose 标准 injection_threshold：平时零干扰，仅在开局倒计时 <= 2.5s 或 GAME_STARTING 时触发！
        at_threshold = (timer_phase == "GAME_STARTING") or (
            timer_phase == "FINALIZATION" and left_s <= INJECTION_THRESHOLD_SEC
        )
        if at_threshold:
            if desired_id > 0 and (not champ_id or desired_id // 1000 == champ_id):
                if desired_id != _threshold_triggered_for["skin_id"] and desired_id != _applied["skin_id"]:
                    _threshold_triggered_for["skin_id"] = desired_id
                    print(
                        f"[lock] injection_threshold ({timer_phase} left={left_s:.1f}s) -> skin {desired_id}",
                        flush=True,
                    )
                    enqueue_apply(desired_id, champ_id or desired["champ_id"], "rose-threshold")
            elif desired_id == 0 and _applied["skin_id"] != 0:
                enqueue_apply(0, champ_id, "rose-threshold-base")
except KeyboardInterrupt:
    _stop_worker = True
    with _apply_cond:
        _apply_cond.notify_all()
    app.dongxiuskin_stop()
