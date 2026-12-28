"""轻量级零落盘性能监控模块（DongxiuSkin 自身 + 系统内存/换页 + LOL 进程概况）。"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator

try:
    import psutil  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    psutil = None  # type: ignore[assignment]


@dataclass
class PerfSnapshot:
    app_cpu_pct: float = 0.0
    app_rss_mb: float = 0.0
    sys_cpu_pct: float = 0.0
    sys_ram_used_mb: float = 0.0
    sys_ram_total_mb: float = 0.0
    sys_ram_pct: float = 0.0
    sys_swap_used_mb: float = 0.0
    sys_swap_total_mb: float = 0.0
    lol_game_mb: float = 0.0
    lol_client_mb: float = 0.0
    warning: str = ""
    warning_level: str = "ok"  # "ok" | "warn" | "err"
    timings: dict[str, dict[str, float]] = field(default_factory=dict)

    def sidebar_lines(self) -> tuple[str, str]:
        line1 = f"本软件 {self.app_cpu_pct:.1f}% · {self.app_rss_mb:.0f}MB"
        swap_gb = self.sys_swap_used_mb / 1024.0
        if swap_gb >= 0.5:
            line2 = f"内存 {self.sys_ram_pct:.0f}% · 换页 {swap_gb:.1f}G"
        else:
            line2 = f"系统 CPU {self.sys_cpu_pct:.0f}% · RAM {self.sys_ram_pct:.0f}%"
        return line1, line2

    def tooltip_text(self) -> str:
        lines = [
            f"本软件 (PID {os.getpid()}): CPU {self.app_cpu_pct:.1f}% · 内存 {self.app_rss_mb:.1f} MB",
            f"系统总计: CPU {self.sys_cpu_pct:.1f}% · RAM {self.sys_ram_used_mb:.0f}/{self.sys_ram_total_mb:.0f} MB ({self.sys_ram_pct:.1f}%)",
            f"虚拟内存换页: {self.sys_swap_used_mb:.0f}/{self.sys_swap_total_mb:.0f} MB",
        ]
        if self.lol_game_mb > 0 or self.lol_client_mb > 0:
            lines.append(f"LOL 游戏本体: {self.lol_game_mb:.0f} MB · 大厅客户端: {self.lol_client_mb:.0f} MB")
        if self.timings:
            lines.append("— 轮询耗时 (最近 / 均值 / 峰值 ms) —")
            for k, st in sorted(self.timings.items()):
                lines.append(f"{k}: {st['last']:.1f} / {st['avg']:.1f} / {st['max']:.1f} ms")
        if self.warning:
            lines.append(f"⚠ {self.warning}")
        return "\n".join(lines)


class PerfMonitor:
    """线程安全、零磁盘写入的轻量性能采样器。"""

    def __init__(self, max_samples: int = 60, lol_scan_every: int = 4) -> None:
        self._lock = threading.Lock()
        self._timings: dict[str, deque[float]] = {}
        self._max_samples = max(10, int(max_samples))
        self._lol_scan_every = max(1, int(lol_scan_every))
        self._lol_scan_interval_sec = 10.0
        self._last_lol_scan_ts = 0.0
        self._lol_scan_running = False
        self._last_lol_game_mb = 0.0
        self._last_lol_client_mb = 0.0
        self._last_swap_used_mb = 0.0
        self._last_swap_total_mb = 0.0
        self._proc = None
        self._logical_cpus = max(1, os.cpu_count() or 1)
        if psutil is not None:
            try:
                self._proc = psutil.Process(os.getpid())
                self._proc.cpu_percent(None)
                psutil.cpu_percent(None)
            except Exception:
                self._proc = None

    def record_duration(self, name: str, duration_ms: float) -> None:
        val = max(0.0, float(duration_ms))
        with self._lock:
            buf = self._timings.get(name)
            if buf is None:
                buf = deque(maxlen=self._max_samples)
                self._timings[name] = buf
            buf.append(val)

    @contextmanager
    def track_duration(self, name: str) -> Iterator[None]:
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.record_duration(name, (time.perf_counter() - t0) * 1000.0)

    def _timing_stats(self) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        with self._lock:
            for k, buf in self._timings.items():
                if not buf:
                    continue
                out[k] = {
                    "last": buf[-1],
                    "avg": sum(buf) / len(buf),
                    "max": max(buf),
                }
        return out

    def _scan_lol_memory(self) -> tuple[float, float]:
        if psutil is None:
            return 0.0, 0.0
        game_bytes = 0
        client_bytes = 0
        try:
            for p in psutil.process_iter(["name", "memory_info"]):
                nm = (p.info.get("name") or "").lower()
                if nm == "league of legends.exe":
                    mi = p.info.get("memory_info")
                    if mi is not None:
                        game_bytes += int(mi.rss)
                elif nm in ("leagueclient.exe", "leagueclientux.exe", "leagueclientuxrender.exe"):
                    mi = p.info.get("memory_info")
                    if mi is not None:
                        client_bytes += int(mi.rss)
        except Exception:
            pass
        return game_bytes / (1024.0 * 1024.0), client_bytes / (1024.0 * 1024.0)

    def _maybe_refresh_lol_async(self) -> None:
        now = time.monotonic()
        if self._lol_scan_running or (now - self._last_lol_scan_ts) < self._lol_scan_interval_sec:
            return
        self._lol_scan_running = True
        self._last_lol_scan_ts = now

        def _worker() -> None:
            try:
                if psutil is not None:
                    try:
                        sw = psutil.swap_memory()
                        self._last_swap_used_mb = sw.used / (1024.0 * 1024.0)
                        self._last_swap_total_mb = sw.total / (1024.0 * 1024.0)
                    except Exception:
                        pass
                g_mb, c_mb = self._scan_lol_memory()
                self._last_lol_game_mb = g_mb
                self._last_lol_client_mb = c_mb
            finally:
                self._lol_scan_running = False

        threading.Thread(target=_worker, name="PerfLolScan", daemon=True).start()

    def snapshot(self) -> PerfSnapshot:
        snap = PerfSnapshot(timings=self._timing_stats())
        if psutil is None:
            return snap
        try:
            if self._proc is not None:
                raw_cpu = float(self._proc.cpu_percent(None))
                snap.app_cpu_pct = max(0.0, min(100.0, raw_cpu / self._logical_cpus))
                snap.app_rss_mb = self._proc.memory_info().rss / (1024.0 * 1024.0)
        except Exception:
            pass
        try:
            snap.sys_cpu_pct = float(psutil.cpu_percent(None))
            vm = psutil.virtual_memory()
            snap.sys_ram_total_mb = vm.total / (1024.0 * 1024.0)
            snap.sys_ram_used_mb = (vm.total - vm.available) / (1024.0 * 1024.0)
            snap.sys_ram_pct = float(vm.percent)
        except Exception:
            pass

        self._maybe_refresh_lol_async()
        snap.sys_swap_used_mb = self._last_swap_used_mb
        snap.sys_swap_total_mb = self._last_swap_total_mb
        snap.lol_game_mb = self._last_lol_game_mb
        snap.lol_client_mb = self._last_lol_client_mb

        if snap.sys_ram_pct >= 90.0 or snap.sys_swap_used_mb >= 4096.0:
            snap.warning_level = "err"
            snap.warning = f"内存压力极高 ({snap.sys_ram_pct:.0f}% / 换页 {snap.sys_swap_used_mb / 1024.0:.1f}GB)，易导致游戏卡顿"
        elif snap.sys_ram_pct >= 82.0 or snap.sys_swap_used_mb >= 2048.0:
            snap.warning_level = "warn"
            snap.warning = f"内存偏紧 ({snap.sys_ram_pct:.0f}% / 换页 {snap.sys_swap_used_mb / 1024.0:.1f}GB)，建议关闭 LOL 大厅或多余浏览器"
        return snap
