"""DongxiuSkinOverlay - 游戏内 WAD overlay 构建与注入。

把选中的 .fantome 皮肤包转成游戏可读的 overlay，并经原工具链的
ltk_compat + mod-tools mkoverlay + ltk-manager runoverlay 挂载。

工具链（来自原安装 tools/）：
  ltk_compat.exe normalize <modsdir> <game>    规范 mod 的 champion WAD
  mod-tools.exe   mkoverlay <modsdir> <overlay> --game:<path> --mods:<name> --noTFT --ignoreConflict
  ltk_compat.exe stamp <overlay> <game>        标记 overlay WAD
  ltk-manager.exe runoverlay <overlay> --game:<path>   （stdin 保持打开，进程存活期间注入）

关键判据（对照 ltk-manager 内置协议）：
  hook installed  = SetWindowsHookEx 成功，DLL 未必进入游戏进程
  dll attached    = DLL 真正附着，WAD 覆盖开始生效
  DLL never attached after 3s -- if the game is elevated, run the host elevated
因此只有 `dll attached` 才算真正挂载；游戏完整性级别更高时必须 --elevate。

modsdir 约定：每个 mod 一个目录，内含 WAD/<Champion>.wad.client 与 META/info.json。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .audio import dongxiuskin_apply_audio_overlay
from .logger import DongxiuSkinLogger
from .skinpack import DongxiuSkinPack


@dataclass
class DongxiuSkinOverlayResult:
    ok: bool
    stage: str
    message: str
    overlay_dir: Path | None = None
    process_pid: int = 0
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def attached(self) -> bool:
        return bool(self.details.get("dll_attached"))


class DongxiuSkinOverlay:
    DONGXIUSKIN_FAIL_MARKERS = (
        "hook install failed",
        "failed to load hook dll",
        "never attached",
        "dll detached",
        "setwindowshookex failed",
        "prefix not configured",
        "prefix path does not exist",
        "failed to install integrity hook",
        "failed to install overlay hook",
        "failed to patch",
    )
    # "Status: ..." 只是 helper 进程存活日志，不是 hook 生效证据。
    # injector.log 首行就是 "Status: Waiting for league match to start"。
    DONGXIUSKIN_CSLOL_ATTACH = (
        "redirected wad to:",     # cslol-dll 真正附着并重定向 WAD
        "overlay verified",
        "overlaying",
        "injected",
    )
    DONGXIUSKIN_CSLOL_WAITING = ("waiting for league", "waiting for exit", "waiting for game")

    def __init__(
        self,
        game_dir: str | Path,
        tools_dir: str | Path,
        work_dir: str | Path,
        logger: DongxiuSkinLogger,
        elevate: bool = True,
    ) -> None:
        self.game_dir = Path(game_dir)
        self.tools_dir = Path(tools_dir)
        self.work_dir = Path(work_dir)
        self.logger = logger
        self.elevate = elevate
        self.mods_dir = self.work_dir / "mods"
        self.overlay_dir = self.work_dir / "overlay"
        self._injector: subprocess.Popen | None = None
        self._inject_log = None
        self._build_lock = threading.Lock()
        self._prewarm_proc: subprocess.Popen | None = None

    @staticmethod
    def dongxiuskin_short_path(path: Path) -> str:
        """把含中文的路径转为 8.3 短路径，避免子进程按 GBK 解读 UTF-8 参数。

        原样本运行日志曾出现 C:\\WeGameApps\\鑻遍泟鑱旂洘... 乱码即此问题。
        失败时回退原路径（多数现代工具内部按 UTF-8 处理）。
        """
        try:
            import ctypes
            from ctypes import wintypes
            buf = ctypes.create_unicode_buffer(1024)
            GetShortPathNameW = ctypes.windll.kernel32.GetShortPathNameW
            GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
            GetShortPathNameW.restype = wintypes.DWORD
            if GetShortPathNameW(str(path), buf, 1024):
                return buf.value or str(path)
        except (AttributeError, OSError):
            pass
        return str(path)

    @property
    def game_root(self) -> Path:
        """mod-tools/ltk 需要 --game 指向含 DATA/FINAL 的 Game 子目录。"""
        candidate = self.game_dir / "Game"
        if candidate.exists() and (candidate / "DATA").exists():
            return candidate
        return self.game_dir

    @property
    def mod_tools(self) -> Path:
        return self.tools_dir / "mod-tools.exe"

    @property
    def ltk_manager(self) -> Path:
        return self.tools_dir / "ltk-manager.exe"

    @property
    def ltk_compat(self) -> Path:
        return self.tools_dir / "ltk_compat.exe"

    def dongxiuskin_game_ready(self) -> tuple[bool, str]:
        """检查游戏目录是否为完整可挂载的客户端。"""
        if not self.game_dir.exists():
            return False, f"game_dir 不存在: {self.game_dir}"
        game_bin = self.game_root
        if not game_bin.exists() or not (game_bin / "DATA").exists():
            return False, f"缺少 Game/DATA 目录: {self.game_dir}"
        wads = list(game_bin.rglob("*.wad.client"))
        if not wads:
            return False, f"Game/ 下未找到 .wad.client: {game_bin}"
        return True, f"ready: {len(wads)} wads"

    def dongxiuskin_prepare_mod(self, pack: DongxiuSkinPack) -> Path:
        """把 .fantome 解到 modsdir/<skin_id>/，保留 WAD 与 META 结构。"""
        target = self.mods_dir / str(pack.meta.skin_id)
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(pack.path) as zf:
            target_root = target.resolve()
            for info in zf.infolist():
                dst = (target / info.filename).resolve()
                try:
                    dst.relative_to(target_root)
                except ValueError:
                    continue
                zf.extract(info, target)
        meta = {
            "Name": pack.meta.name,
            "Author": pack.meta.author,
            "Description": pack.meta.description,
            "Version": pack.meta.version,
        }
        from .fsutil import atomic_write_json, atomic_write_text
        atomic_write_json(target / "META" / "info.json", meta, ensure_ascii=False, indent=2)
        # ikun 原版 mod 标记：v3|.fantome|<原始大小>|<hash>
        # 有效 mod 都有此标记，缺失会让 mkoverlay 走降级路径（WAD 小 2.8MB）
        raw_size = pack.path.stat().st_size if hasattr(pack, "path") else 0
        import time as _time
        marker = target / ".lunex-extract-v2"
        atomic_write_text(
            marker,
            f"v3|.fantome|{raw_size}|{int(_time.time() * 1_000_000_000)}",
            encoding="ascii",
        )
        self.logger.emit("overlay_mod_prepared", skin_id=pack.meta.skin_id, path=str(target))
        return target

    def _ascii_path(self, path: Path, link_name: str) -> str:
        """返回可供 mod-tools/ltk_compat 安全读取的纯 ASCII 路径。

        C 盘通常启用 8.3 短路径；但 D/E/F 等非系统盘默认关闭 8.3 短路径，
        无论是游戏目录（如 E:\\WeGameApps\\英雄联盟）还是软件本体目录（如 D:\\工具\\DongxiuSkin），
        只要短路径仍含非 ASCII 字符，就自动在 C:\\ProgramData\\DongxiuSkin\\links\\ 下
        建立纯 ASCII NTFS 目录联接（mklink /J），彻底杜绝 ANSI 参数乱码。
        """
        short = self.dongxiuskin_short_path(path)
        if short.isascii():
            return short
        try:
            is_file = path.exists() and path.is_file()
            real_dir = (path.parent if is_file else path).resolve()
            real_dir.mkdir(parents=True, exist_ok=True)
            # 优先使用纯 ASCII 的 ProgramData 目录存放联接
            base_root = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "DongxiuSkin" / "links"
            if not str(base_root).isascii():
                base_root = Path(r"C:\DongxiuSkinLinks")
            base_root.mkdir(parents=True, exist_ok=True)
            link_path = base_root / link_name
            need_create = True
            if link_path.exists() or link_path.is_symlink():
                try:
                    if link_path.resolve() == real_dir:
                        need_create = False
                except OSError:
                    pass
                if need_create:
                    subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True, timeout=5)
            if need_create:
                res = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link_path), str(real_dir)],
                    capture_output=True, timeout=8,
                )
                if res.returncode != 0 or not link_path.exists():
                    return short
            return str(link_path / path.name) if is_file else str(link_path)
        except Exception:
            return short

    def _ascii_game_arg(self) -> str:
        return self._ascii_path(self.game_root, "game_link")

    def _dongxiuskin_run_compat(self, verb: str, target: Path) -> tuple[bool, str]:
        """调用原版 ltk_compat normalize/stamp；缺失或失败不阻断挂载。"""
        if not self.ltk_compat.exists():
            return True, "ltk_compat missing (skipped)"
        if not target.exists():
            return True, f"{verb} target missing (skipped): {target}"
        cmd = [str(self.ltk_compat), verb, self._ascii_path(target, f"compat_{verb}"), self._ascii_game_arg()]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            self.logger.emit("compat_skipped", verb=verb, error=str(exc))
            return True, str(exc)
        out = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace").strip()
        self.logger.emit("compat_run", verb=verb, target=str(target),
                         code=proc.returncode, out=out[:200])
        return proc.returncode == 0, out[:200]

    def _dongxiuskin_overlay_cache_key(self, mod_names: list[str]) -> str:
        """按 mod WAD 指纹 + 游戏对应英雄 WAD 指纹生成内容寻址缓存键（更新版本自动失效）。"""
        h = hashlib.sha256(b"dxs-ov-cache-v4-full:")
        game_ch = self.game_root / "DATA" / "FINAL" / "Champions"
        for m in sorted(str(x) for x in mod_names):
            h.update(m.encode("utf-8"))
            h.update(b"|")
            mod_dir = self.mods_dir / m
            wad_dir = mod_dir / "WAD"
            if wad_dir.exists():
                for w in sorted(wad_dir.glob("*.wad.client")):
                    st = w.stat()
                    h.update(f"{w.name}:{st.st_size}:{st.st_mtime_ns}|".encode("utf-8"))
                    base = w.name.split(".", 1)[0]
                    for gw_name in (f"{base}.wad.client", f"{base}.zh_CN.wad.client"):
                        gw = game_ch / gw_name
                        if gw.exists():
                            gst = gw.stat()
                            h.update(f"g:{gw_name}:{gst.st_size}:{gst.st_mtime_ns}|".encode("utf-8"))
            rs = mod_dir / "META" / "rose_sounds.json"
            if rs.exists():
                rst = rs.stat()
                h.update(f"rs:{rst.st_size}:{rst.st_mtime_ns}|".encode("utf-8"))
        return h.hexdigest()[:16]

    @staticmethod
    def _hardlink_or_copy(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst.unlink()
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    def dongxiuskin_cancel_prewarm(self) -> None:
        """用户切换了皮肤或英雄时，立刻终止过期的后台预热 mkoverlay，避免阻塞新皮肤构建。"""
        proc = self._prewarm_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def dongxiuskin_build_overlay(self, mod_names: list[str],
                              target: Path | None = None,
                              is_prewarm: bool = False) -> DongxiuSkinOverlayResult:
        """normalize -> mkoverlay -> audio -> stamp，带内容寻址硬链接缓存与互斥锁。"""
        with self._build_lock:
            return self._dongxiuskin_build_overlay_locked(mod_names, target=target, is_prewarm=is_prewarm)

    def _dongxiuskin_build_overlay_locked(self, mod_names: list[str],
                              target: Path | None = None,
                              is_prewarm: bool = False) -> DongxiuSkinOverlayResult:
        out_dir = Path(target) if target else self.overlay_dir
        cache_root = self.work_dir / "cache"
        cache_key = self._dongxiuskin_overlay_cache_key(mod_names)
        cache_dir = cache_root / cache_key

        # 缓存命中：已构建+补音+stamp 的 WAD 直接 NTFS 硬链接就位（~2ms，零额外磁盘占用）
        if cache_dir.exists():
            cached_wads = sorted(cache_dir.rglob("*.wad.client"))
            if cached_wads:
                out_dir.mkdir(parents=True, exist_ok=True)
                for old_wad in out_dir.rglob("*.wad.client"):
                    try:
                        old_wad.unlink()
                    except OSError:
                        pass
                wads_rel: list[str] = []
                total = 0
                for cw in cached_wads:
                    rel = cw.relative_to(cache_dir)
                    dst = out_dir / rel
                    self._hardlink_or_copy(cw, dst)
                    wads_rel.append(rel.as_posix())
                    total += dst.stat().st_size
                from .fsutil import atomic_write_text
                marker = out_dir / ".lunex-overlay"
                atomic_write_text(marker, f"v2|cslol|{total}|{int(time.time() * 1_000_000_000)}|off|0|0", encoding="ascii")
                self.logger.emit("overlay_cache_hit", key=cache_key, wads=len(wads_rel), names=",".join(wads_rel))
                return DongxiuSkinOverlayResult(
                    True, "build", "overlay 缓存秒级命中",
                    overlay_dir=out_dir,
                    details={"wads": wads_rel, "cached": True, "cache_key": cache_key},
                )

        if not self.mod_tools.exists():
            return DongxiuSkinOverlayResult(False, "build", f"缺少 {self.mod_tools}")
        ready, msg = self.dongxiuskin_game_ready()
        if not ready:
            return DongxiuSkinOverlayResult(False, "build", msg)

        self.mods_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        # 关键：清空旧 WAD —— 注入器扫描 overlay 目录，多个英雄 WAD 会冲突（
        # 157097 生效时目录只有 Yasuo.wad.client；64003 失败时残留 LeeSin+Yasuo）。
        for old_wad in out_dir.rglob("*.wad.client"):
            try:
                old_wad.unlink()
            except OSError:
                pass
        self.logger.emit("overlay_cleaned_old_wads")

        # 原版调用链第 1 步：对每个 mod 目录单独 normalize
        # ltk_compat normalize 期望单个 mod 目录（含 META/WAD），传根目录会报 "Normalized 0"
        for mod_name in mod_names:
            mod_dir = self.mods_dir / str(mod_name)
            if mod_dir.exists():
                self._dongxiuskin_run_compat("normalize", mod_dir)

        mods_arg = "/".join(mod_names)
        game_arg = self._ascii_game_arg()
        mods_dir_arg = self._ascii_path(self.mods_dir, "mods_link")
        out_dir_arg = self._ascii_path(out_dir, "out_link")
        cmd = [
            str(self.mod_tools), "mkoverlay",
            mods_dir_arg, out_dir_arg,
            f"--game:{game_arg}",
            f"--mods:{mods_arg}",
            "--noTFT", "--ignoreConflict",
        ]
        self.logger.emit("overlay_build_start", mods=mods_arg, cmd=" ".join(cmd))
        try:
            proc_obj = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self._prewarm_proc = proc_obj
            try:
                stdout_b, stderr_b = proc_obj.communicate(timeout=180)
            finally:
                if self._prewarm_proc is proc_obj:
                    self._prewarm_proc = None
        except (OSError, subprocess.SubprocessError) as exc:
            return DongxiuSkinOverlayResult(False, "build", f"mkoverlay 执行失败: {exc}")

        out = ((stdout_b or b"") + (stderr_b or b"")).decode("utf-8", "replace")
        if proc_obj.returncode != 0:
            if is_prewarm:
                self.logger.emit("overlay_prewarm_cancelled", mods=mods_arg, code=proc_obj.returncode)
                return DongxiuSkinOverlayResult(False, "build", "prewarm cancelled")
            self.logger.error(f"mkoverlay failed: {out[:300]}", code=61)
            return DongxiuSkinOverlayResult(False, "build", f"mkoverlay 退出 {proc_obj.returncode}: {out[:200]}")

        # 音频补全（国服中文语音 .zh_CN.wad.client + 技能音效 .wad.client）
        audio_rep = dongxiuskin_apply_audio_overlay(
            self.mods_dir, mod_names, out_dir, self.game_root
        )
        if audio_rep.patched_vo or audio_rep.patched_sfx:
            self.logger.emit(
                "overlay_audio_patched",
                vo=audio_rep.patched_vo,
                sfx=audio_rep.patched_sfx,
                wads=",".join(audio_rep.wads_touched),
            )
        elif audio_rep.errors:
            self.logger.emit("overlay_audio_warn", errors=";".join(audio_rep.errors[:3]))

        # 原版调用链第 3 步：标记 overlay WAD（会同时 stamp 主 WAD 与 .zh_CN 语音 WAD）
        self._dongxiuskin_run_compat("stamp", out_dir)

        wads = sorted(p.relative_to(out_dir).as_posix()
                      for p in out_dir.rglob("*.wad.client"))

        # 写 ikun 原版 .lunex-overlay 标记（成功生效的 overlay 都有此标记）。
        # 格式: v2|cslol|<size>|<timestamp_ns>|off|0|0
        import time as _time
        marker = out_dir / ".lunex-overlay"
        if wads:
            total = sum((out_dir / w).stat().st_size for w in wads)
            stamp = str(int(_time.time() * 1_000_000_000))
            marker.write_text(f"v2|cslol|{total}|{stamp}|off|0|0", encoding="ascii")
            self.logger.emit("overlay_marker_written", path=str(marker), size=total)

        self.logger.emit("overlay_build_done", overlay=str(out_dir),
                         wads=len(wads), names=",".join(wads))
        if not wads:
            return DongxiuSkinOverlayResult(False, "build", "mkoverlay 未产出 WAD")
        # 写入内容寻址硬链接缓存（按 normalize 后的最终指纹入库，下次切回同一款皮肤 ~2ms 完成）
        try:
            final_key = self._dongxiuskin_overlay_cache_key(mod_names)
            final_cache_dir = cache_root / final_key
            final_cache_dir.mkdir(parents=True, exist_ok=True)
            for rel_s in wads:
                self._hardlink_or_copy(out_dir / rel_s, final_cache_dir / rel_s)
            entries = sorted(cache_root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
            # 最多保留 20 份且非最新条目累计不超过 2 GB（始终保留最新 1 份供本次倒计时秒命中）
            used_bytes = 0
            for idx, ent in enumerate(entries):
                ent_size = sum(f.stat().st_size for f in ent.rglob("*") if f.is_file())
                if idx > 0 and (idx >= 20 or used_bytes + ent_size > 2 * 1024 * 1024 * 1024):
                    shutil.rmtree(ent, ignore_errors=True)
                else:
                    used_bytes += ent_size
        except OSError:
            pass
        return DongxiuSkinOverlayResult(
            True, "build", "overlay 构建完成",
            overlay_dir=out_dir,
            details={"stdout": out[:500], "mods": mod_names, "wads": wads},
        )

    def dongxiuskin_prewarm_cache(self, mod_names: list[str]) -> bool:
        """选人期静默预热缓存：构建到临时目录并入库 cache，绝不触碰当前 overlay_dir 或注入器。"""
        cache_key = self._dongxiuskin_overlay_cache_key(mod_names)
        cache_dir = self.work_dir / "cache" / cache_key
        if cache_dir.exists() and any(cache_dir.rglob("*.wad.client")):
            return True
        self.work_dir.mkdir(parents=True, exist_ok=True)
        # 用普通 mkdir（继承正常 ACL），不用 tempfile.mkdtemp() 避免产生 0700 仅管理员可读文件
        tmp = self.work_dir / f"prewarm-{uuid.uuid4().hex[:8]}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            res = self.dongxiuskin_build_overlay(mod_names, target=tmp, is_prewarm=True)
            return res.ok
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def dongxiuskin_build_overlay_atomic(self, mod_names: list[str]) -> DongxiuSkinOverlayResult:
        """先构建到临时目录，成功后原子替换 overlay_dir，避免注入器读到半成品。"""
        parent = self.overlay_dir.parent
        parent.mkdir(parents=True, exist_ok=True)
        tmp = parent / f"ov-{uuid.uuid4().hex[:8]}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            result = self.dongxiuskin_build_overlay(mod_names, target=tmp)
            if not result.ok:
                return result
            # 旧目录改名 -> 临时目录就位 -> 删旧
            old = parent / (self.overlay_dir.name + ".old")
            if old.exists():
                shutil.rmtree(old, ignore_errors=True)
            if self.overlay_dir.exists():
                self.overlay_dir.rename(old)
            tmp.rename(self.overlay_dir)
            result.overlay_dir = self.overlay_dir
            if old.exists():
                shutil.rmtree(old, ignore_errors=True)
            return result
        except OSError as exc:
            # 回滚：临时目录若未移动则清理
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
            return DongxiuSkinOverlayResult(False, "build", f"原子替换失败: {exc}")

    @staticmethod
    def dongxiuskin_is_admin() -> bool:
        """检测当前进程是否已具管理员完整性级别。"""
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False

    def dongxiuskin_inject(
        self,
        use_ltk: bool = False,
        elevate: bool | None = None,
        wait_timeout: float = 12.0,
    ) -> DongxiuSkinOverlayResult:
        """启动注入器并等待 hook 真正生效。

        原版 ikun 实测用 LTK 后端（ltk-manager.exe → ltk_patcher_host.exe），
        状态链 dll attached / overlay verified / overlaying。CSLOL mod-tools
        在国服 16.23 上只等待不注入。默认走 LTK。
        """
        if not self.overlay_dir.exists():
            return DongxiuSkinOverlayResult(False, "inject", "overlay 未构建")
        if not any(self.overlay_dir.rglob("*.wad.client")):
            return DongxiuSkinOverlayResult(False, "inject", "overlay 目录为空（缺少 .wad.client），已阻止空注入")
        # 关键防冲突：启动新注入器前先停掉旧注入器并释放日志文件句柄，防止双注入器抢 hook 导致进不去游戏
        self.dongxiuskin_stop_injector()
        if elevate is None:
            elevate = self.elevate
        # 已提权时再传 --elevate 会触发二次 UAC 与双进程，这里省掉
        if elevate and self.dongxiuskin_is_admin():
            elevate = False

        use_ltk = use_ltk and self.ltk_manager.exists()
        # mod-tools runoverlay（CSLOL）自带长驻等待对局，无需游戏进程先运行。

        game_arg = self._ascii_game_arg()
        overlay_arg = self._ascii_path(self.overlay_dir, "overlay_link")
        if use_ltk:
            cmd = [str(self.ltk_manager), "runoverlay", overlay_arg]
            if elevate:
                cmd.append("--elevate")
            cmd.append(f"--game:{game_arg}")
        elif self.mod_tools.exists():
            # mod-tools runoverlay 把 <configfile> 作为 cslol profile；
            # 其内容就是 overlay 目录路径（cslol_set_config -> prefix path）。
            from .fsutil import atomic_write_text
            cfg = self.work_dir / "overlay-config.ini"
            atomic_write_text(cfg, overlay_arg + "\r\n", encoding="utf-8")
            cfg_arg = self._ascii_path(cfg, "work_link")
            cmd = [str(self.mod_tools), "runoverlay", overlay_arg, cfg_arg,
                   f"--game:{game_arg}", "--opts:none"]
        else:
            return DongxiuSkinOverlayResult(False, "inject", "无可用注入器")

        injector_kind = "ltk" if use_ltk else "cslol"
        self.logger.emit("overlay_inject_start", cmd=" ".join(cmd),
                         elevate=int(elevate), injector=injector_kind)
        inject_log = self.work_dir / "injector.log"
        try:
            self._inject_log = open(inject_log, "wb")
            self._injector = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=self._inject_log,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            if self._inject_log is not None:
                try:
                    self._inject_log.close()
                except OSError:
                    pass
                self._inject_log = None
            return DongxiuSkinOverlayResult(False, "inject", f"注入器启动失败: {exc}")

        # helper 进程已启动是启动事实，不代表 hook 生效
        self.logger.emit("overlay_helper_started", pid=self._injector.pid,
                         injector=injector_kind)

        # 轮询等待 hook 真正生效；选人阶段传较短 wait_timeout（如 1.0s）确认进程存活即可，不阻塞切皮肤
        deadline = time.monotonic() + max(0.3, float(wait_timeout))
        hook_ok = False
        failed = ""
        waiting = False
        while time.monotonic() < deadline:
            if self._injector.poll() is not None:
                break
            out = self.dongxiuskin_read_inject_log()
            low = out.lower()
            if use_ltk:
                hook_ok = "dll attached" in low
            else:
                hook_ok = any(m in low for m in self.DONGXIUSKIN_CSLOL_ATTACH)
                waiting = any(m in low for m in self.DONGXIUSKIN_CSLOL_WAITING)
            for marker in self.DONGXIUSKIN_FAIL_MARKERS:
                if marker in low:
                    failed = marker
                    break
            if hook_ok or failed:
                break
            time.sleep(0.25)

        out = self.dongxiuskin_read_inject_log()
        low = out.lower()
        if use_ltk:
            hook_ok = "dll attached" in low or hook_ok
        else:
            hook_ok = any(m in low for m in self.DONGXIUSKIN_CSLOL_ATTACH) or hook_ok

        if self._injector.poll() is not None:
            return DongxiuSkinOverlayResult(
                False, "inject", f"注入器退出 {self._injector.returncode}: {out[:300]}",
                details={"injector": injector_kind, "dll_attached": False, "log": out[-500:]},
            )
        if failed:
            return DongxiuSkinOverlayResult(
                False, "inject", f"注入失败 [{failed}]：{out[:200]}",
                process_pid=self._injector.pid,
                details={"injector": injector_kind, "dll_attached": False, "log": out[-500:]},
            )
        if not hook_ok:
            self.logger.emit("overlay_waiting_game", injector=injector_kind)
            return DongxiuSkinOverlayResult(
                True, "inject", "helper 已启动，等待游戏对局（WAD 尚未重定向）",
                process_pid=self._injector.pid,
                details={
                    "injector": injector_kind,
                    "hook_installed": False,
                    "dll_attached": False,
                    "attached": False,
                    "waiting_game": True,
                    "log": out[-500:],
                },
            )

        message = f"{injector_kind.upper()} WAD 重定向已记录"

        self.logger.emit("overlay_injected", pid=self._injector.pid,
                         injector=injector_kind, hook_ok=int(hook_ok))
        return DongxiuSkinOverlayResult(
            True, "inject", message,
            process_pid=self._injector.pid,
            details={
                "injector": injector_kind,
                "hook_installed": hook_ok,
                "dll_attached": hook_ok,  # CSLOL 无 LTK 式 attach 信号，用 WAD 重定向作为等价证据
                "attached": hook_ok,
                "log": out[-500:],
            },
        )

    def dongxiuskin_read_inject_log(self) -> str:
        p = self.work_dir / "injector.log"
        if not p.exists():
            return ""
        try:
            return p.read_bytes().decode("utf-8", "replace")
        except OSError:
            return ""

    def dongxiuskin_stop_injector(self) -> None:
        self.dongxiuskin_cancel_prewarm()
        if self._injector and self._injector.poll() is None:
            self._injector.terminate()
            try:
                self._injector.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._injector.kill()
            self.logger.emit("overlay_injector_stopped", pid=self._injector.pid)
        if getattr(self, "_inject_log", None):
            try:
                self._inject_log.close()
            except OSError:
                pass
            self._inject_log = None
        self._injector = None

    def dongxiuskin_full_mount(self, pack: DongxiuSkinPack) -> DongxiuSkinOverlayResult:
        """完整流程：准备 mod -> normalize -> mkoverlay -> stamp -> 注入。"""
        mod = self.dongxiuskin_prepare_mod(pack)
        built = self.dongxiuskin_build_overlay([mod.name])
        if not built.ok:
            return built
        return self.dongxiuskin_inject()
