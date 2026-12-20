"""DongxiuSkinSonaSwitch - 控制内置 sona 插件的两个开关。

sona 的配置类 mN.readFromDisk() 逻辑：
    const i = DataStore.get(`sona:${key}`);
    return i !== undefined ? i : Rs[key];   // datastore 无值 -> 用 Rs 默认值
用户从未在 sona UI 改过这两个开关时，datastore 里没有对应键，
因此改源码 Rs 默认值即可生效；GUI 开关通过写回这两个默认值实现。
不触碰加密的 datastore 二进制。

开关：
  autoAcceptMatch  自动接受对局（默认 true）
  benchNoCooldown  大乱斗无CD换英雄（默认 true）
"""
from __future__ import annotations

import re
from pathlib import Path

from .config import DONGXIUSKIN_APP_DIR
from .fsutil import atomic_write_text

DEFAULT_SONA_INDEX = DONGXIUSKIN_APP_DIR / "pengu" / "plugins" / "sona" / "index.js"
SWITCH_DEFAULTS = {"autoAcceptMatch": True, "benchNoCooldown": True}


class DongxiuSkinSonaSwitch:
    def __init__(self, index_js: str | Path = DEFAULT_SONA_INDEX) -> None:
        self.index = Path(index_js)
        self.backup = self.index.with_suffix(".js.bak-dongxiuskin")

    def dongxiuskin_ensure_backup(self) -> None:
        if self.index.exists() and not self.backup.exists():
            shutil_copy(self.index, self.backup)

    def dongxiuskin_read(self) -> dict[str, bool]:
        result = dict(SWITCH_DEFAULTS)
        if not self.index.exists():
            return result
        text = self.index.read_text(encoding="utf-8", errors="replace")
        for key in SWITCH_DEFAULTS:
            m = re.search(rf"\b{re.escape(key)}:\s*(![01]|true|false)", text)
            if m:
                token = m.group(1)
                result[key] = token in ("!0", "true")
        return result

    def dongxiuskin_set(self, key: str, enabled: bool) -> tuple[bool, str]:
        if key not in SWITCH_DEFAULTS:
            return False, f"unknown switch: {key}"
        if not self.index.exists():
            return False, f"missing: {self.index}"
        self.dongxiuskin_ensure_backup()
        text = self.index.read_text(encoding="utf-8", errors="replace")
        token = "!0" if enabled else "!1"
        new_text, count = re.subn(rf"(\b{re.escape(key)}:\s*)(![01]|true|false)",
                                  rf"\g<1>{token}", text, count=1)
        if count == 0:
            return False, f"switch not found: {key}"
        atomic_write_text(self.index, new_text, encoding="utf-8")
        return True, f"{key}={'on' if enabled else 'off'}"

    def dongxiuskin_apply_defaults(self) -> dict[str, tuple[bool, str]]:
        """把两个开关都设为默认开启。"""
        return {k: self.dongxiuskin_set(k, v) for k, v in SWITCH_DEFAULTS.items()}


def shutil_copy(src: Path, dst: Path) -> None:
    import shutil
    shutil.copy2(src, dst)
