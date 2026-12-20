"""fsutil - 面向 Windows 的原子文件写入与容错 JSON 读取工具。

设计目标：
  1. 原子写盘（临时文件 + flush/fsync + os.replace，带 Windows 杀软/索引占用重试），
     杜绝程序崩溃或断电导致的配置文件/缓存半写损坏。
  2. 容错 JSON 读取：遇到截断或语法损坏的 JSON 时，自动备份为 `.corrupt.<ts>`
     后返回默认值，不阻断主程序启动，同时保留现场便于排查。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def atomic_write_bytes(path: str | os.PathLike, data: bytes, *, retries: int = 5) -> Path:
    """原子写入二进制文件（同目录临时文件 + flush/fsync + os.replace）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        last_err: OSError | None = None
        for attempt in range(max(1, retries)):
            try:
                os.replace(tmp_path, target)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.02 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def atomic_write_text(path: str | os.PathLike, text: str, encoding: str = "utf-8") -> Path:
    """原子写入文本文件。"""
    return atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(
    path: str | os.PathLike,
    obj: Any,
    *,
    indent: int | None = 2,
    ensure_ascii: bool = False,
) -> Path:
    """原子写入 JSON 文件。"""
    payload = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent)
    return atomic_write_text(path, payload, encoding="utf-8")


def backup_corrupt_file(path: str | os.PathLike) -> Path | None:
    """将损坏文件重命名备份为 `<name>.corrupt.<timestamp>`，保留排障现场。"""
    src = Path(path)
    if not src.exists():
        return None
    stamp = time.strftime("%Y%m%d_%H%M%S")
    dst = src.with_name(f"{src.name}.corrupt.{stamp}")
    counter = 1
    while dst.exists():
        dst = src.with_name(f"{src.name}.corrupt.{stamp}_{counter}")
        counter += 1
    try:
        os.replace(src, dst)
        return dst
    except OSError:
        return None


def safe_read_json(
    path: str | os.PathLike,
    default: Any = None,
    *,
    backup_on_corrupt: bool = False,
) -> Any:
    """容错读取 JSON；文件不存在或解析失败时返回 default（可选备份损坏文件）。"""
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        if backup_on_corrupt:
            backup_corrupt_file(p)
        return default
