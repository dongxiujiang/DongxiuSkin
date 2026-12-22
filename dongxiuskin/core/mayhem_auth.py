"""DongxiuSkinMayhemAuth - B站 / 抖音本地登录态安全存储、过期检测与原生扫码引擎（绝不入库 Git）。

用途：
  - 将扫码登录捕获到的 Cookie（或手动粘贴/导入的 Cookie）以标准 Netscape 格式
    原子落盘至 data/mayhem/auth_cookies.txt；
  - 严格校验核心会话凭证（B站 SESSDATA；抖音 sessionid/sessionid_ss/sid_tt/uid_tt，
    彻底剔除游客 ttwid 误判）及其真实过期时间，并支持后台联网调 B站 /x/web-interface/nav 实时验活；
  - 内置 B站官方原生二维码登录协议（generate + poll + Set-Cookie 解析），零网页直出高清二维码；
  - 严格隔离在本地磁盘（.gitignore 已忽略），支持一键检测登录状态与一键清除。
"""
from __future__ import annotations

import email.utils
import http.cookies
import json
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

AUTH_COOKIE_FILENAME = "auth_cookies.txt"
DY_LOCAL_STORAGE_FILENAME = "dy_local_storage.json"
EXPIRING_SOON_THRESHOLD_SEC = 86400  # 剩余不足 24 小时视为“即将过期”

_BILI_SESSION_COOKIES = frozenset({"SESSDATA"})
_DY_SESSION_COOKIES = frozenset({"sessionid", "sessionid_ss", "sid_tt", "uid_tt"})

_DIRECT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
}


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


def get_douyin_storage_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / DY_LOCAL_STORAGE_FILENAME


def load_douyin_local_storage(data_dir: Path | str) -> dict[str, Any]:
    p = get_douyin_storage_path(data_dir)
    if not p.exists():
        return {"storage": {}, "verify_required": False, "updated_at": 0}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            return {
                "storage": dict(obj.get("storage") or {}),
                "verify_required": bool(obj.get("verify_required", False)),
                "updated_at": int(obj.get("updated_at") or 0),
            }
    except Exception:
        pass
    return {"storage": {}, "verify_required": False, "updated_at": 0}


def save_douyin_local_storage(
    data_dir: Path | str,
    storage_kv: dict[str, str] | None = None,
    verify_required: bool | None = None,
) -> Path:
    """原子持久化抖音 localStorage 风控令牌（xmst / secsdk / SLARDAR 等）与滑块状态（绝不入库 Git）。"""
    cur = load_douyin_local_storage(data_dir)
    merged_kv = dict(cur.get("storage") or {})
    for k, v in (storage_kv or {}).items():
        ks = str(k).strip()
        if ks and v is not None:
            merged_kv[ks] = str(v)
    if verify_required is not None:
        cur["verify_required"] = bool(verify_required)
    cur["storage"] = merged_kv
    cur["updated_at"] = int(time.time())
    p = get_douyin_storage_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return p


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
            line = line[len("#HttpOnly_") :]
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
            expires=int(c.expires if c.expires > 0 else (int(time.time()) + 86400 * 180)),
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


def _eval_session_state(
    session_cookies: list[AuthCookieItem],
    now: int,
) -> tuple[str, int]:
    """评估核心登录 Cookie 状态：('valid' | 'expiring_soon' | 'expired' | 'missing', remaining_sec)。"""
    if not session_cookies:
        return "missing", 0
    # 存在多条核心会话凭证时取最长有效时间（避免单个辅助 Cookie 提前过期误报）
    valid_exps = [c.expires for c in session_cookies if c.expires > 0]
    if not valid_exps:
        return "valid", 86400 * 30
    best_exp = max(valid_exps)
    rem = best_exp - now
    if rem <= 0:
        return "expired", rem
    if rem <= EXPIRING_SOON_THRESHOLD_SEC:
        return "expiring_soon", rem
    return "valid", rem


def format_remaining_duration(remaining_sec: int) -> str:
    if remaining_sec <= 0:
        return "已过期"
    hours = remaining_sec / 3600.0
    if hours < 1.0:
        return f"不足 {max(1, int(remaining_sec // 60))} 分钟"
    if hours < 48.0:
        return f"约 {max(1, int(round(hours)))} 小时"
    return f"约 {max(1, int(round(hours / 24.0)))} 天"


def _compose_auth_alerts(status: dict[str, Any]) -> None:
    """根据双平台状态生成面向用户的醒目过期/即将过期告警文案。"""
    warnings: list[str] = []
    expired_plats: list[str] = []
    soon_plats: list[str] = []

    b_state = str(status.get("bilibili_state") or "missing")
    d_state = str(status.get("douyin_state") or "missing")
    b_rem = int(status.get("bilibili_remaining_sec") or 0)
    d_rem = int(status.get("douyin_remaining_sec") or 0)

    if b_state == "expired":
        expired_plats.append("bilibili")
        warnings.append("B站登录已过期，请重新扫码（否则易触发 412 限流且无法拉取官方字幕）")
    elif b_state == "expiring_soon":
        soon_plats.append("bilibili")
        warnings.append(f"B站登录态将于 {format_remaining_duration(b_rem)} 后过期，建议提前扫码续期")

    if d_state == "expired":
        expired_plats.append("douyin")
        warnings.append("抖音登录已过期，请重新扫码以恢复抖音博主抓取")
    elif d_state == "expiring_soon":
        soon_plats.append("douyin")
        warnings.append(f"抖音登录态将于 {format_remaining_duration(d_rem)} 后过期，建议提前扫码续期")

    status["warnings"] = warnings
    if expired_plats:
        status["alert_level"] = "expired"
        status["alert_platform"] = expired_plats[0]
        status["alert_message"] = "；".join(warnings)
    elif soon_plats:
        status["alert_level"] = "expiring_soon"
        status["alert_platform"] = soon_plats[0]
        status["alert_message"] = "；".join(warnings)
    else:
        status["alert_level"] = ""
        status["alert_platform"] = ""
        status["alert_message"] = ""


def get_auth_status(data_dir: Path | str, now_ts: int | None = None) -> dict[str, Any]:
    """检测本地 auth_cookies.txt 中 B站 与 抖音 的真实登录态及过期状态。"""
    now = int(now_ts if now_ts is not None else time.time())
    p = get_auth_cookie_path(data_dir)
    cookies = load_netscape_cookies(p)

    bili_all = [c for c in cookies if "bilibili.com" in c.domain.lower()]
    bili_sess = [c for c in bili_all if c.name in _BILI_SESSION_COOKIES and c.value]
    bili_uid = next((c.value for c in bili_all if c.name == "DedeUserID"), "")

    dy_all = [c for c in cookies if "douyin.com" in c.domain.lower()]
    # 严禁把匿名游客 Cookie (ttwid / passport_csrf_token) 误判为已登录
    dy_sess = [c for c in dy_all if c.name in _DY_SESSION_COOKIES and c.value]

    b_state, b_rem = _eval_session_state(bili_sess, now)
    d_state, d_rem = _eval_session_state(dy_sess, now)
    dy_store = load_douyin_local_storage(data_dir)
    dy_kv = dy_store.get("storage") or {}
    has_antispider_tokens = any(
        k in dy_kv for k in ("xmst", "tt_scid")
    ) or any("secsdk" in k.lower() or "security" in k.lower() for k in dy_kv)

    status: dict[str, Any] = {
        "cookie_file": str(p) if p.exists() else "",
        "bilibili_state": b_state,
        "bilibili_logged_in": b_state in ("valid", "expiring_soon"),
        "bilibili_expired": b_state == "expired",
        "bilibili_expiring_soon": b_state == "expiring_soon",
        "bilibili_remaining_sec": b_rem,
        "bilibili_uid": bili_uid,
        "bilibili_uname": "",
        "douyin_state": d_state,
        "douyin_logged_in": d_state in ("valid", "expiring_soon"),
        "douyin_expired": d_state == "expired",
        "douyin_expiring_soon": d_state == "expiring_soon",
        "douyin_remaining_sec": d_rem,
        "douyin_cookie_count": len(dy_all),
        "douyin_verify_required": bool(dy_store.get("verify_required", False)),
        "douyin_antispider_ready": bool(has_antispider_tokens and not dy_store.get("verify_required", False)),
        "online_verified": False,
    }
    _compose_auth_alerts(status)
    return status


def verify_auth_online(data_dir: Path | str, timeout: float = 6.0) -> dict[str, Any]:
    """在本地过期检查基础上，直连 B站 /x/web-interface/nav 实时核验登录态是否已被服务端吊销/过期。"""
    status = get_auth_status(data_dir)
    if not status["bilibili_logged_in"]:
        return status

    bili_ck = build_cookie_header_for_domain(data_dir, "bilibili.com")
    if not bili_ck:
        return status

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    hdr = {**_DIRECT_HEADERS, "Cookie": bili_ck}
    try:
        req = urllib.request.Request("https://api.bilibili.com/x/web-interface/nav", headers=hdr)
        with opener.open(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", "replace"))
        code = int(obj.get("code") or 0)
        data = obj.get("data") or {}
        status["online_verified"] = True
        if code == -101 or data.get("isLogin") is False:
            status["bilibili_state"] = "expired"
            status["bilibili_logged_in"] = False
            status["bilibili_expired"] = True
            status["bilibili_expiring_soon"] = False
            status["bilibili_remaining_sec"] = 0
        elif data.get("isLogin") is True:
            status["bilibili_uname"] = str(data.get("uname") or "").strip()
    except Exception:
        # 断网或接口瞬时超时时保留本地有效期结论，绝不误判为过期
        pass

    _compose_auth_alerts(status)
    return status


def build_cookie_header_for_domain(data_dir: Path | str, domain_substr: str) -> str:
    """为指定域名拼装有效 HTTP Cookie 请求头（自动跳过已过期 Cookie）。"""
    now = int(time.time())
    cookies = load_netscape_cookies(get_auth_cookie_path(data_dir))
    pairs = [
        f"{c.name}={c.value}"
        for c in cookies
        if domain_substr.lower() in c.domain.lower() and (c.expires <= 0 or c.expires > now)
    ]
    return "; ".join(pairs)


def clear_auth_cookies(data_dir: Path | str, platform: str = "all") -> None:
    p = get_auth_cookie_path(data_dir)
    if platform in ("all", "douyin"):
        try:
            get_douyin_storage_path(data_dir).unlink(missing_ok=True)
        except Exception:
            pass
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


# ---- B站官方原生二维码扫码登录协议（零网页直出高清二维码） ----

def _parse_set_cookie_headers(set_cookie_values: list[str], default_domain: str = ".bilibili.com") -> list[AuthCookieItem]:
    now = int(time.time())
    out: list[AuthCookieItem] = []
    for raw_hdr in set_cookie_values:
        sc = http.cookies.SimpleCookie()
        try:
            sc.load(raw_hdr)
        except Exception:
            continue
        for name, morsel in sc.items():
            val = str(morsel.value or "").strip()
            if not name or not val:
                continue
            dom = str(morsel["domain"] or default_domain).strip() or default_domain
            if not dom.startswith("."):
                dom = f".{dom}"
            path = str(morsel["path"] or "/").strip() or "/"
            exp = now + 86400 * 180
            max_age = str(morsel["max-age"] or "").strip()
            expires_str = str(morsel["expires"] or "").strip()
            if max_age.lstrip("-").isdigit():
                exp = now + int(max_age)
            elif expires_str:
                try:
                    dt = email.utils.parsedate_to_datetime(expires_str)
                    if dt is not None:
                        exp = int(dt.timestamp())
                except Exception:
                    pass
            out.append(
                AuthCookieItem(
                    domain=dom,
                    include_subdomains=True,
                    path=path,
                    secure=bool(morsel["secure"]) or True,
                    expires=exp,
                    name=name,
                    value=val,
                )
            )
    return out


def generate_bilibili_qrcode(timeout: float = 8.0) -> dict[str, Any]:
    """直连 B站官方接口生成扫码二维码 URL 与 qrcode_key。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
        headers=_DIRECT_HEADERS,
    )
    with opener.open(req, timeout=timeout) as resp:
        obj = json.loads(resp.read().decode("utf-8", "replace"))
    raw_code = obj.get("code")
    if raw_code is None or int(raw_code) != 0:
        raise RuntimeError(f"B站二维码接口返回错误: {obj.get('message') or raw_code}")
    data = obj.get("data") or {}
    qr_url = str(data.get("url") or "").strip()
    qr_key = str(data.get("qrcode_key") or "").strip()
    if not qr_url or not qr_key:
        raise RuntimeError("B站二维码数据为空")
    return {"url": qr_url, "qrcode_key": qr_key}


def poll_bilibili_qrcode(qrcode_key: str, timeout: float = 8.0) -> dict[str, Any]:
    """轮询 B站二维码扫码状态；登录成功时自动提取完整 Set-Cookie 凭证列表。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    poll_url = (
        "https://passport.bilibili.com/x/passport-login/web/qrcode/poll?qrcode_key="
        + urllib.parse.quote(qrcode_key)
    )
    req = urllib.request.Request(poll_url, headers=_DIRECT_HEADERS)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        set_cookies = resp.headers.get_all("Set-Cookie") or []
    obj = json.loads(raw)
    data = obj.get("data") or {}
    code = int(data.get("code") if data.get("code") is not None else -1)
    msg = str(data.get("message") or "")
    cookies: list[AuthCookieItem] = []
    if code == 0:
        cookies = _parse_set_cookie_headers(set_cookies, default_domain=".bilibili.com")
        # 兜底：若响应体 url 中也携带了 SESSDATA / DedeUserID / bili_jct 查询参数则补齐
        cb_url = str(data.get("url") or "")
        if cb_url and "?" in cb_url:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(cb_url).query)
            existing_names = {c.name for c in cookies}
            exp_fallback = int(time.time()) + 86400 * 180
            if qs.get("Expires") and str(qs["Expires"][0]).isdigit():
                exp_fallback = int(qs["Expires"][0])
            for k in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid"):
                if k not in existing_names and qs.get(k):
                    cookies.append(
                        AuthCookieItem(
                            domain=".bilibili.com",
                            include_subdomains=True,
                            path="/",
                            secure=True,
                            expires=exp_fallback,
                            name=k,
                            value=str(qs[k][0]),
                        )
                    )
    return {"code": code, "message": msg, "cookies": cookies}


def render_qr_matrix(text: str):
    """使用内置 OpenCV QRCodeEncoder 将任意 URL 编码为带 2 格白边的二值灰度矩阵 (uint8 0/255)。"""
    import cv2
    import numpy as np

    enc = cv2.QRCodeEncoder_create()
    mat = enc.encode(str(text or ""))
    if mat is None or mat.size == 0:
        return None
    # 添加 2 格静区白边，确保手机扫码器毫秒级对焦识别
    return np.pad(mat, pad_width=2, mode="constant", constant_values=255)
