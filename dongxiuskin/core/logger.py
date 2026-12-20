"""DongxiuSkinLogger - 结构化事件日志（支持线程安全自动轮转与安全尾读）。

输出格式与挂载诊断对齐：
  2026-12-07T13:35:44.832Z event=game_detected step=-1 state=0 code=0
"""
from __future__ import annotations

import collections
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MiB
DEFAULT_BACKUP_COUNT = 3


def dongxiuskin_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DongxiuSkinLogger:
    def __init__(
        self,
        path: str | Path,
        echo: bool = False,
        *,
        max_bytes: int = DEFAULT_MAX_LOG_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.echo = echo
        self.max_bytes = max(0, int(max_bytes))
        self.backup_count = max(0, int(backup_count))
        self._lock = threading.Lock()

    def _rotate_locked(self) -> None:
        if self.max_bytes <= 0:
            return
        try:
            if not self.path.exists() or self.path.stat().st_size < self.max_bytes:
                return
        except OSError:
            return
        if self.backup_count == 0:
            try:
                self.path.write_text("", encoding="utf-8")
            except OSError:
                pass
            return
        for idx in range(self.backup_count, 0, -1):
            src = self.path if idx == 1 else self.path.with_name(f"{self.path.name}.{idx - 1}")
            dst = self.path.with_name(f"{self.path.name}.{idx}")
            if src.exists():
                try:
                    os.replace(src, dst)
                except OSError:
                    pass

    def emit(self, event: str, **fields: Any) -> str:
        parts = [f"event={event}"]
        for key, value in fields.items():
            parts.append(f"{key}={value}")
        line = f"{dongxiuskin_utc_now()} " + " ".join(parts)
        with self._lock:
            try:
                self._rotate_locked()
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass
            if self.echo:
                print(line, flush=True)
        return line

    def info(self, message: str, **fields: Any) -> str:
        return self.emit("info", message=json.dumps(message, ensure_ascii=False), **fields)

    def error(self, message: str, code: int = 0, **fields: Any) -> str:
        return self.emit("error", message=json.dumps(message, ensure_ascii=False), code=code, **fields)

    def tail(self, n: int = 50) -> list[str]:
        if n <= 0:
            return []
        with self._lock:
            if not self.path.exists():
                return []
            try:
                with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                    return list(collections.deque(fh, maxlen=n))
            except OSError:
                return []
