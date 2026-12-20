"""DongxiuSkinMayhemAuth - B站 / 抖音本地登录态安全存储（Netscape cookies.txt 格式，绝不入库 Git）。

用途：
  - 将内置 WebEngine 扫码登录捕获到的 Cookie（或手动粘贴/导入的 Cookie）以标准 Netscape 格式
    原子落盘至 data/mayhem/auth_cookies.txt；
  - 供 mayhem_video_extractor.py（yt-dlp cookiefile + B站接口 Cookie 头）与批处理脚本自动复用；
  - 严格隔离在本地磁盘（.gitignore 已忽略），支持一键检测登录状态与一键清除。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


AUTH_COOKIE_FILENAME = "auth_cookies.txt"


@dataclass
class AuthCookieItem:
    domain: str
    include_subdomains: bool
    path: str
    secure: bool
    expires: int
    name: str
    value: str


def get_auth_cookie_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / AUTH_COOKIE_FILENAME


def load_netscape_cookies(cookie_path: Path | str) -> list[AuthCookieItem]:
    p = Path(cookie_path)
    if not p.exists():
        return []
    out: list[AuthCookieItem] = []
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, flag, path, secure, exp, name, value = parts[:7]
        try:
            exp_i = int(float(exp))
        except Exception:
            exp_i = 0
        out.append(
            AuthCookieItem(
                domain=domain.strip(),
                include_subdomains=(flag.strip().upper() == "TRUE"),
                path=path.strip() or "/",
                secure=(secure.strip().upper() == "TRUE"),
                expires=exp_i,
                name=name.strip(),
                value=value.strip(),
            )
        )
    return out


def save_netscape_cookies(cookie_path: Path | str, cookies: Iterable[AuthCookieItem]) -> Path:
    p = Path(cookie_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    # 按 (domain, path, name) 去重，后者覆盖前者
    dedup: dict[tuple[str, str, str], AuthCookieItem] = {}
    for c in cookies:
        if not c.domain or not c.name:
            continue
        dom = c.domain if c.domain.startswith(".") else f".{c.domain}"
        dedup[(dom.lower(), c.path or "/", c.name)] = AuthCookieItem(
            domain=dom,
            include_subdomains=True,
            path=c.path or "/",
            secure=bool(c.secure),
            expires=int(c.expires or (int(time.time()) + 86400 * 180)),
            name=c.name,
            value=c.value,
        )

    lines = [
        "# Netscape HTTP Cookie File",
        "# Generated locally by DongxiuSkin (never commit to Git)",
        "",
    ]
    for c in dedup.values():
        lines.append(
            "\t".join([
                c.domain,
                "TRUE" if c.include_subdomains else "FALSE",
                c.path,
                "TRUE" if c.secure else "FALSE",
                str(c.expires),
                c.name,
                c.value,
            ])
        )
    tmp = p.with_suffix(".txt.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def merge_cookies(cookie_path: Path | str, new_cookies: Iterable[AuthCookieItem]) -> Path:
    existing = load_netscape_cookies(cookie_path)
    return save_netscape_cookies(cookie_path, list(existing) + list(new_cookies))


def parse_raw_cookie_header(raw_header: str, domain: str) -> list[AuthCookieItem]:
    """将浏览器复制的 `k1=v1; k2=v2` Cookie 字符串转为标准 AuthCookieItem 列表。"""
    text = (raw_header or "").strip()
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    exp = int(time.time()) + 86400 * 180
    dom = domain if domain.startswith(".") else f".{domain}"
    items: list[AuthCookieItem] = []
    for part in text.split(";"):
        kv = part.strip()
        if "=" not in kv:
            continue
        k, v = kv.split("=", 1)
        k, v = k.strip(), v.strip()
        if k and v:
            items.append(
                AuthCookieItem(
                    domain=dom,
                    include_subdomains=True,
                    path="/",
                    secure=True,
                    expires=exp,
                    name=k,
                    value=v,
                )
            )
    return items


def get_auth_status(data_dir: Path | str) -> dict[str, bool | str]:
    """检测本地 auth_cookies.txt 中 B站 与 抖音 的登录态是否有效存在。"""
    p = get_auth_cookie_path(data_dir)
    cookies = load_netscape_cookies(p)
    bili_names = {c.name for c in cookies if "bilibili.com" in c.domain.lower()}
    bili_uid = next((c.value for c in cookies if "bilibili.com" in c.domain.lower() and c.name == "DedeUserID"), "")
    dy_names = {c.name for c in cookies if "douyin.com" in c.domain.lower()}

    bili_ok = "SESSDATA" in bili_names
    dy_ok = bool(dy_names & {"sessionid", "sessionid_ss", "sid_tt", "ttwid", "passport_csrf_token"})
    return {
        "cookie_file": str(p) if p.exists() else "",
        "bilibili_logged_in": bili_ok,
        "bilibili_uid": bili_uid,
        "douyin_logged_in": dy_ok,
        "douyin_cookie_count": len(dy_names),
    }


def build_cookie_header_for_domain(data_dir: Path | str, domain_substr: str) -> str:
    """为指定域名拼装 HTTP Cookie 请求头（用于 B站 API 免 412）。"""
    cookies = load_netscape_cookies(get_auth_cookie_path(data_dir))
    pairs = [f"{c.name}={c.value}" for c in cookies if domain_substr.lower() in c.domain.lower()]
    return "; ".join(pairs)


def clear_auth_cookies(data_dir: Path | str, platform: str = "all") -> None:
    p = get_auth_cookie_path(data_dir)
    if not p.exists():
        return
    if platform == "all":
        try:
            p.unlink()
        except Exception:
            pass
        return
    cookies = load_netscape_cookies(p)
    if platform == "bilibili":
        kept = [c for c in cookies if "bilibili.com" not in c.domain.lower()]
    elif platform == "douyin":
        kept = [c for c in cookies if "douyin.com" not in c.domain.lower()]
    else:
        kept = []
    if kept:
        save_netscape_cookies(p, kept)
    else:
        try:
            p.unlink()
        except Exception:
            pass
