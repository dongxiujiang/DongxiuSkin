"""DongxiuSkinLogger - 结构化事件日志。

输出格式与挂载诊断对齐：
  2026-12-07T13:35:44.832Z event=game_detected step=-1 state=0 code=0
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def dongxiuskin_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DongxiuSkinLogger:
    def __init__(self, path: str | Path, echo: bool = False) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.echo = echo
        self._lock = threading.Lock()

    def emit(self, event: str, **fields: Any) -> str:
        parts = [f"event={event}"]
        for key, value in fields.items():
            parts.append(f"{key}={value}")
        line = f"{dongxiuskin_utc_now()} " + " ".join(parts)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            if self.echo:
                print(line, flush=True)
        return line

    def info(self, message: str, **fields: Any) -> str:
        return self.emit("info", message=json.dumps(message, ensure_ascii=False), **fields)

    def error(self, message: str, code: int = 0, **fields: Any) -> str:
        return self.emit("error", message=json.dumps(message, ensure_ascii=False), code=code, **fields)

    def tail(self, n: int = 50) -> list[str]:
        if not self.path.exists():
            return []
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            return fh.readlines()[-n:]
