"""DongxiuSkinMayhemDouyinHelper - 抖音主播主页视频列表与单视频直链提取模块。

解决两大痛点：
  1. yt-dlp 抓取抖音单视频经常触发 "Fresh cookies are needed" 报错：
     改用移动端官方分享页 https://www.iesdouyin.com/share/video/<aweme_id>/ 的 window._ROUTER_DATA
     直接拿到标题、作者、时长与无水印/标准 MP4 音频源流，配合 ffmpeg + 本地 Whisper 离线转写；
  2. 抖音主播主页 (https://www.douyin.com/user/<sec_uid>) 需浏览器 JS 渲染：
     在独立短生命周期子进程中复用内置 QtWebEngineCore + 本地 auth_cookies.txt，
     既 100% 线程安全（不阻塞 GUI 主线程），又能稳定提取主播最新视频列表。
"""
from __future__ import annotations

import json
import random
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .mayhem_auth import (
    AuthCookieItem,
    get_auth_cookie_path,
    load_douyin_local_storage,
    load_netscape_cookies,
    merge_cookies,
    save_douyin_local_storage,
)


_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def extract_douyin_aweme_id(url: str) -> str:
    """从抖音链接中提取数字 aweme_id（支持 /video/、/shipin/、modal_id= 及 v.douyin.com 短链）。"""
    m = re.search(r"/(?:video|shipin)/(\d+)", url or "")
    if m:
        return m.group(1)
    m2 = re.search(r"modal_id=(\d+)", url or "")
    if m2:
        return m2.group(1)
    if "v.douyin.com" in (url or ""):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _MOBILE_UA})
            with urllib.request.urlopen(req, timeout=10, context=ssl.create_default_context()) as resp:
                final_url = resp.geturl()
            m3 = re.search(r"/(?:video|shipin)/(\d+)", final_url or "")
            if m3:
                return m3.group(1)
        except Exception:
            pass
    return ""


_IESDOUYIN_LOCK = threading.Lock()
_IESDOUYIN_LAST_TS = 0.0
_IESDOUYIN_MIN_INTERVAL = 1.8
_IESDOUYIN_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_IESDOUYIN_CACHE_TTL = 600.0


def _pace_iesdouyin(min_interval: float = _IESDOUYIN_MIN_INTERVAL) -> None:
    """线程安全的 iesdouyin 请求节流器：确保相邻请求至少间隔 min_interval + 随机抖动。"""
    global _IESDOUYIN_LAST_TS
    with _IESDOUYIN_LOCK:
        now = time.monotonic()
        target_gap = min_interval + random.uniform(0.2, 0.7)
        wait = (_IESDOUYIN_LAST_TS + target_gap) - now
        if wait > 0:
            time.sleep(wait)
        _IESDOUYIN_LAST_TS = time.monotonic()


def clear_douyin_info_cache() -> None:
    """清空进程内抖音分享页元数据缓存。"""
    with _IESDOUYIN_LOCK:
        _IESDOUYIN_CACHE.clear()


def fetch_douyin_video_info(
    url_or_id: str,
    timeout: float = 12.0,
    max_retries: int = 3,
    use_cache: bool = True,
) -> dict[str, Any]:
    """通过 iesdouyin 移动端分享页解析抖音单视频元数据与直链 MP4 URL（内置节流、TTL 缓存与退避重试）。"""
    vid = url_or_id if re.fullmatch(r"\d+", str(url_or_id or "").strip()) else extract_douyin_aweme_id(str(url_or_id))
    if not vid:
        return {}
    if use_cache:
        with _IESDOUYIN_LOCK:
            cached = _IESDOUYIN_CACHE.get(vid)
            if cached and (time.monotonic() - cached[0]) < _IESDOUYIN_CACHE_TTL:
                return dict(cached[1])

    share_url = f"https://www.iesdouyin.com/share/video/{vid}/"
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    backoffs = (2.5, 5.0, 8.0)

    for attempt in range(max(1, max_retries)):
        _pace_iesdouyin()
        req = urllib.request.Request(
            share_url,
            headers={
                "User-Agent": _MOBILE_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
        )
        try:
            with direct_opener.open(req, timeout=timeout) as resp:
                html = resp.read().decode("utf-8", "replace")
            m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})</script>", html)
            if m:
                data = json.loads(m.group(1))
                page = (data.get("loaderData") or {}).get("video_(id)/page") or {}
                items = (page.get("videoInfoRes") or {}).get("item_list") or []
                if items:
                    item = items[0]
                    author = item.get("author") or {}
                    video = item.get("video") or {}
                    play_urls = list((video.get("play_addr") or {}).get("url_list") or [])
                    media_url = ""
                    if play_urls:
                        # 优先去水印直链 play/，否则退回 playwm/
                        media_url = str(play_urls[0]).replace("/playwm/", "/play/")
                    dur_ms = int(video.get("duration") or item.get("duration") or 0)
                    stats = item.get("statistics") or {}
                    result = {
                        "id": vid,
                        "title": str(item.get("desc") or "").strip(),
                        "description": str(item.get("desc") or "").strip(),
                        "uploader": str(author.get("nickname") or "").strip(),
                        "sec_uid": str(author.get("sec_uid") or "").strip(),
                        "view_count": int(stats.get("digg_count") or stats.get("play_count") or 0),
                        "duration": int(dur_ms // 1000) if dur_ms > 1000 else dur_ms,
                        "media_url": media_url,
                        "source_url": f"https://www.douyin.com/video/{vid}",
                    }
                    if media_url and use_cache:
                        with _IESDOUYIN_LOCK:
                            _IESDOUYIN_CACHE[vid] = (time.monotonic(), dict(result))
                    return result
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504):
                break
        except Exception:
            pass

        if attempt + 1 < max_retries:
            delay = backoffs[min(attempt, len(backoffs) - 1)] + random.uniform(0.3, 1.2)
            time.sleep(delay)
    return {}


def download_douyin_media(
    media_url: str,
    dest_path: Path,
    timeout: float = 35.0,
    max_retries: int = 2,
) -> bool:
    """下载抖音视频/音频流到本地临时文件（含瞬时故障重试）。"""
    if not media_url:
        return False
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(max(1, max_retries)):
        req = urllib.request.Request(
            media_url,
            headers={
                "User-Agent": _MOBILE_UA,
                "Referer": "https://www.iesdouyin.com/",
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
        )
        try:
            with direct_opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
            if len(raw) >= 4096:
                dest_path.write_bytes(raw)
                return True
        except Exception:
            pass
        if attempt + 1 < max_retries:
            time.sleep(1.5 + random.uniform(0.2, 0.8))
    return False


def _parse_cn_count(text: str) -> int:
    m = re.search(r"(\d+(?:\.\d+)?)\s*万", text or "")
    if m:
        return int(float(m.group(1)) * 10000)
    m2 = re.match(r"^\s*(?:置顶\s+)?(\d{2,7})\s+", text or "")
    if m2:
        return int(m2.group(1))
    return 0


def _clean_douyin_card_title(text: str) -> str:
    s = re.sub(r"^\s*置顶\s*", "", text or "")
    s = re.sub(r"^\s*\d+(?:\.\d+)?万?\s+", "", s)
    return s.strip()


def fetch_douyin_user_videos_subprocess(
    channel_url: str,
    data_dir: Path | str,
    max_videos: int = 12,
    timeout_sec: float = 28.0,
) -> list[dict[str, Any]]:
    """通过独立子进程运行无头 QWebEnginePage 提取抖音主播最新视频列表（线程安全）。"""
    cookie_path = get_auth_cookie_path(data_dir)
    if not channel_url or "douyin.com" not in channel_url:
        return []
    cmd = [
        sys.executable,
        "-m",
        "dongxiuskin.core.mayhem_douyin_helper",
        "--user-url",
        channel_url,
        "--cookies",
        str(cookie_path),
        "--limit",
        str(max_videos),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    repo_root = Path(__file__).resolve().parents[2]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            return []
        for line in reversed((proc.stdout or "").splitlines()):
            if line.startswith("DX_DY_JSON:"):
                return json.loads(line[len("DX_DY_JSON:"):])
    except Exception:
        return []
    return []


def fetch_douyin_creators_batch_subprocess(
    channel_urls: list[str],
    data_dir: Path | str,
    max_videos: int = 12,
    timeout_sec: float = 240.0,
    interactive_verify: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """在单次持久化 QWebEngine 会话中批量扫描多位抖音主播主页（显著降低多进程启动开销，支持首次安全验证可见弹窗由用户手动完成）。"""
    import tempfile

    urls = [u for u in channel_urls if u and "douyin.com" in u]
    if not urls:
        return {}
    data_path = Path(data_dir)
    cookie_path = get_auth_cookie_path(data_path)
    profile_dir = data_path / "dy_web_profile"
    repo_root = Path(__file__).resolve().parents[2]
    creationflags = 0 if interactive_verify else getattr(subprocess, "CREATE_NO_WINDOW", 0)
    eff_timeout = max(timeout_sec, len(urls) * 24.0 + (110.0 if interactive_verify else 30.0))
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(urls, tf, ensure_ascii=False)
        batch_path = Path(tf.name)
    try:
        cmd = [
            sys.executable,
            "-m",
            "dongxiuskin.core.mayhem_douyin_helper",
            "--batch-file",
            str(batch_path),
            "--cookies",
            str(cookie_path),
            "--profile-dir",
            str(profile_dir),
            "--limit",
            str(max_videos),
        ]
        if interactive_verify:
            cmd.append("--interactive-verify")
        sub_env = None
        if interactive_verify:
            import os as _os

            sub_env = dict(_os.environ)
            sub_env.pop("QT_QPA_PLATFORM", None)
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            env=sub_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=eff_timeout,
            creationflags=creationflags,
        )
        out_map: dict[str, list[dict[str, Any]]] = {}
        for line in (proc.stdout or "").splitlines():
            if line.startswith("DX_DY_ITEM:"):
                item = json.loads(line[len("DX_DY_ITEM:"):])
                out_map[str(item.get("url") or "")] = list(item.get("videos") or [])
            elif line.startswith("DX_DY_BATCH_JSON:"):
                return json.loads(line[len("DX_DY_BATCH_JSON:"):])
        return out_map
    except subprocess.TimeoutExpired as exc:
        out_map = {}
        raw_out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout.decode("utf-8", "replace") if exc.stdout else "")
        for line in raw_out.splitlines():
            if line.startswith("DX_DY_ITEM:"):
                try:
                    item = json.loads(line[len("DX_DY_ITEM:"):])
                    out_map[str(item.get("url") or "")] = list(item.get("videos") or [])
                except Exception:
                    pass
        return out_map
    except Exception:
        return {}
    finally:
        try:
            batch_path.unlink(missing_ok=True)
        except Exception:
            pass


def unlock_douyin_verify_interactive(data_dir: Path | str, sample_url: str = "") -> bool:
    """仅在用户主动点击「抖音滑块解锁」时运行一次可见验证会话，复用已有登录态并持久化 dy_web_profile 与风控令牌。"""
    data_path = Path(data_dir)
    target = sample_url.strip()
    if not target:
        # 优先使用抖音搜索页完成滑块解锁，因为抖音搜索页风控高于主页，解锁搜索页后主页与站内搜索可同时免验复用
        target = "https://www.douyin.com/search/%E6%B5%B7%E5%85%8B%E6%96%AF%E5%A4%A7%E4%B9%B1%E6%96%97?type=video"
    res = fetch_douyin_creators_batch_subprocess([target], data_path, max_videos=6, timeout_sec=120.0, interactive_verify=True)
    return bool(res.get(target))


def _extract_sec_uid_from_url(user_url: str) -> str:
    m = re.search(r"/user/([A-Za-z0-9_-]+)", user_url or "")
    return m.group(1) if m else ""


def _run_webengine_batch_probe(
    user_urls: list[str],
    cookie_path: Path,
    limit: int = 12,
    profile_dir: Path | None = None,
    interactive_verify: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    from PySide6.QtCore import QEventLoop, Qt, QTimer, QUrl
    from PySide6.QtNetwork import QNetworkCookie, QNetworkProxyFactory
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication

    data_dir = cookie_path.parent
    # 强制国内直连抖音（绕开海外系统代理节点，避免加载卡死与海外 IP 风控）
    QNetworkProxyFactory.setUseSystemConfiguration(False)
    app = QApplication.instance() or QApplication([])
    profile = QWebEngineProfile("dxskin_dy_batch")
    if profile_dir:
        try:
            abs_pdir = Path(profile_dir).resolve()
            abs_pdir.mkdir(parents=True, exist_ok=True)
            profile.setPersistentStoragePath(str(abs_pdir))
            profile.setCachePath(str(abs_pdir / "cache"))
            profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        except Exception:
            pass
    profile.setHttpUserAgent(_DESKTOP_UA)

    saved_ls = (load_douyin_local_storage(data_dir).get("storage") or {})
    ls_init_js = ""
    if saved_ls:
        ls_init_js = (
            f"try {{ if (location.hostname.endsWith('douyin.com')) {{ const d = {json.dumps(saved_ls, ensure_ascii=False)}; "
            "for (const [k, v] of Object.entries(d)) { localStorage.setItem(k, v); } } } catch (e) {}"
        )
    # 注入抖音原生 XHR/fetch 响应拦截器：自动接住浏览器原生带签名的搜索/主页 JSON（含精确标题、作者、点赞、时长）
    hook_js = r"""
    (() => {
      if (window.__dx_dy_hooked) return;
      window.__dx_dy_hooked = true;
      window.__dx_dy_search_items = [];
      const seen = new Set();
      function ingestAweme(it) {
        if (!it || typeof it !== 'object') return;
        const aw = it.aweme_info || it;
        const id = String(aw.aweme_id || '').trim();
        if (!id || !/^\d{15,22}$/.test(id) || seen.has(id)) return;
        const desc = String(aw.desc || '').trim();
        const author = String((aw.author && aw.author.nickname) || '').trim();
        const ct = Number(aw.create_time || 0);
        const st = aw.statistics || {};
        const views = Number(st.digg_count || st.play_count || 0);
        const dur = Math.round(Number((aw.video && aw.video.duration) || aw.duration || 0) / 1000);
        const playUrls = (aw.video && aw.video.play_addr && Array.isArray(aw.video.play_addr.url_list)) ? aw.video.play_addr.url_list : [];
        const mediaUrl = playUrls.length > 0 ? String(playUrls[0]).replace('/playwm/', '/play/') : '';
        seen.add(id);
        window.__dx_dy_search_items.push({
          id: id,
          url: 'https://www.douyin.com/video/' + id,
          title: desc,
          author: author,
          create_time: ct,
          views: views,
          duration_sec: dur,
          media_url: mediaUrl
        });
      }
      function parsePayload(txt) {
        try {
          const obj = JSON.parse(txt);
          if (!obj || typeof obj !== 'object') return;
          if (Array.isArray(obj.aweme_list)) obj.aweme_list.forEach(ingestAweme);
          if (Array.isArray(obj.data)) obj.data.forEach(ingestAweme);
          if (obj.data && Array.isArray(obj.data.aweme_list)) obj.data.aweme_list.forEach(ingestAweme);
          if (obj.aweme_detail) ingestAweme(obj.aweme_detail);
        } catch (e) {}
      }
      const origFetch = window.fetch;
      if (origFetch) {
        window.fetch = function() {
          const u = String(arguments[0] && (arguments[0].url || arguments[0]) || '');
          return origFetch.apply(this, arguments).then(resp => {
            if (u.includes('/aweme/v1/web/search/') || u.includes('/aweme/v1/web/general/search/') || u.includes('/aweme/v1/web/aweme/post/') || u.includes('/aweme/v1/web/aweme/detail/')) {
              try { resp.clone().text().then(parsePayload).catch(() => {}); } catch (e) {}
            }
            return resp;
          });
        };
      }
      const origOpen = XMLHttpRequest.prototype.open;
      const origSend = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function(m, u) {
        this.__dx_u = String(u || '');
        return origOpen.apply(this, arguments);
      };
      XMLHttpRequest.prototype.send = function() {
        const u = this.__dx_u || '';
        if (u.includes('/aweme/v1/web/search/') || u.includes('/aweme/v1/web/general/search/') || u.includes('/aweme/v1/web/aweme/post/') || u.includes('/aweme/v1/web/aweme/detail/')) {
          this.addEventListener('load', function() {
            try { if (typeof this.responseText === 'string') parsePayload(this.responseText); } catch (e) {}
          });
        }
        return origSend.apply(this, arguments);
      };
    })();
    """
    inj = QWebEngineScript()
    inj.setName("dxskin_dy_ls_and_hook")
    inj.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    inj.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    inj.setRunsOnSubFrames(False)
    inj.setSourceCode(ls_init_js + "\n" + hook_js)
    profile.scripts().insert(inj)

    captured_cookies: dict[tuple[str, str, str], AuthCookieItem] = {}
    store = profile.cookieStore()
    _SKIP_WAF_COOKIES = {"__ac_nonce", "__ac_signature", "__ac_referer", "mstoken"}
    if cookie_path.exists():
        for c in load_netscape_cookies(cookie_path):
            if "douyin.com" not in c.domain.lower():
                continue
            if c.name.lower() in _SKIP_WAF_COOKIES:
                continue
            qc = QNetworkCookie(c.name.encode("utf-8"), c.value.encode("utf-8"))
            qc.setDomain(c.domain)
            qc.setPath(c.path or "/")
            qc.setSecure(c.secure)
            store.setCookie(qc, QUrl("https://www.douyin.com/"))

    def _on_cookie_added(qcookie) -> None:
        try:
            dom = bytes(qcookie.domain().encode("utf-8")).decode("utf-8", "replace").strip()
            if "douyin.com" not in dom.lower():
                return
            nm = bytes(qcookie.name()).decode("utf-8", "replace").strip()
            vl = bytes(qcookie.value()).decode("utf-8", "replace").strip()
            pt = str(qcookie.path() or "/")
            exp_dt = qcookie.expirationDate()
            exp = int(exp_dt.toSecsSinceEpoch()) if exp_dt.isValid() else (int(time.time()) + 86400 * 60)
            if nm and vl:
                captured_cookies[(dom.lower(), pt, nm)] = AuthCookieItem(
                    domain=dom,
                    include_subdomains=True,
                    path=pt,
                    secure=bool(qcookie.isSecure()),
                    expires=exp,
                    name=nm,
                    value=vl,
                )
        except Exception:
            pass

    store.cookieAdded.connect(_on_cookie_added)

    view = QWebEngineView()
    view.setWindowTitle("抖音安全验证 — 请手动滑动完成一次验证，通过后自动保存风控令牌并关闭")
    if interactive_verify:
        view.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    else:
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    view.resize(1120, 760)
    page = QWebEnginePage(profile, view)
    page.setAudioMuted(True)
    view.setPage(page)

    def _force_bring_to_front() -> None:
        view.showNormal()
        view.raise_()
        view.activateWindow()
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = int(view.winId())
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE (破除父进程 SW_HIDE 继承)
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:
                pass

    if interactive_verify:
        _force_bring_to_front()
    else:
        view.show()

    # 首次等待 450ms 确保 Cookie 异步写入完成
    settle = QEventLoop()
    QTimer.singleShot(450, settle.quit)
    settle.exec()

    js = r"""
    (() => {
      const title = document.title || '';
      const isVerify = title.includes('验证码') || !!document.querySelector('#captcha_container, .captcha_verify_container, [class*="secsdk-captcha"]');
      const lsDump = {};
      try {
        for (let i = 0; i < localStorage.length; i++) {
          const k = localStorage.key(i);
          if (k) lsDump[k] = localStorage.getItem(k);
        }
      } catch (e) {}
      const apiItems = Array.isArray(window.__dx_dy_api_items) ? window.__dx_dy_api_items : [];
      if (apiItems.length > 0) {
        return JSON.stringify({ is_verify: false, title: title, items: apiItems, ls: lsDump, via: 'api' });
      }
      const searchItems = Array.isArray(window.__dx_dy_search_items) ? window.__dx_dy_search_items : [];
      if (searchItems.length > 0) {
        return JSON.stringify({ is_verify: false, title: title, items: searchItems, ls: lsDump, via: 'xhr_search' });
      }
      const container =
        document.querySelector('[data-e2e="user-post-list"]') ||
        document.querySelector('[data-e2e="scroll-list"]') ||
        document.querySelector('#search-content-area') ||
        document.body;
      const links = container ? Array.from(container.querySelectorAll('a[href*="/video/"]')) : [];
      const seen = new Set();
      const out = [];
      for (const a of links) {
        const href = a.getAttribute('href') || '';
        const m = href.match(/\/video\/(\d+)/);
        if (!m || seen.has(m[1])) continue;
        seen.add(m[1]);
        const txt = (a.innerText || a.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
        const img = a.querySelector('img');
        const alt = img ? (img.getAttribute('alt') || '') : '';
        out.push({ id: m[1], url: 'https://www.douyin.com/video/' + m[1], raw: (txt || alt).slice(0, 180) });
      }
      return JSON.stringify({ is_verify: isVerify && out.length === 0, title: title, items: out, ls: lsDump, via: 'dom' });
    })()
    """

    results: dict[str, list[dict[str, Any]]] = {}
    scroll_rounds = 0 if limit <= 18 else min(14, (limit // 12) + 2)
    base_timeout_ms = (90000 if interactive_verify else 12000) + scroll_rounds * 1500
    shown_for_verify = bool(interactive_verify)

    def _set_visible_for_user(visible: bool) -> None:
        nonlocal shown_for_verify
        if visible == shown_for_verify:
            return
        shown_for_verify = visible
        if not visible and interactive_verify:
            view.hide()
            return
        view.hide()
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, not visible)
        view.show()
        if visible:
            view.raise_()
            view.activateWindow()

    any_verify_blocked = False
    latest_ls: dict[str, str] = {}

    for user_url in user_urls:
        sec_uid = _extract_sec_uid_from_url(user_url)
        box: list[Any] = [None]
        scroll_state = {"done_scrolls": 0, "last_cnt": 0, "stale": 0, "verify_notified": False, "api_fired": False, "timed_out": False, "url_verify_blocked": False}
        loop = QEventLoop()
        poll_timer = QTimer()
        poll_timer.setInterval(850)
        deadline_timer = QTimer()
        deadline_timer.setSingleShot(True)
        def _on_deadline(pt=poll_timer, lp=loop, st=scroll_state) -> None:
            st["timed_out"] = True
            pt.stop()
            if lp.isRunning():
                lp.quit()
        deadline_timer.timeout.connect(_on_deadline)

        def _check_dom(b=box, pt=poll_timer, lp=loop, st=scroll_state, dt=deadline_timer, suid=sec_uid) -> None:
            nonlocal any_verify_blocked, latest_ls
            if suid and not st["api_fired"]:
                st["api_fired"] = True
                api_cnt = min(max(limit, 18), 35)
                page.runJavaScript(
                    f"""
                    (() => {{
                      window.__dx_dy_api_items = null;
                      fetch('/aweme/v1/web/aweme/post/?device_platform=webapp&aid=6383&channel=channel_pc_web&sec_user_id='
                            + encodeURIComponent({json.dumps(suid)}) + '&max_cursor=0&count={api_cnt}', {{ credentials: 'include' }})
                        .then(r => r.json())
                        .then(d => {{
                          const lst = (d && d.aweme_list) || [];
                          if (lst.length > 0) {{
                            window.__dx_dy_api_items = lst
                              .filter(it => !it.create_time || Number(it.create_time) >= 1735689600)
                              .map(it => ({{
                                id: String(it.aweme_id || ''),
                                url: 'https://www.douyin.com/video/' + String(it.aweme_id || ''),
                                title: String(it.desc || '').trim(),
                                views: Number((it.statistics && (it.statistics.digg_count || it.statistics.play_count)) || 0),
                                duration_sec: Math.round(Number((it.video && it.video.duration) || it.duration || 0) / 1000)
                              }}))
                              .filter(x => x.id && x.title);
                          }}
                        }})
                        .catch(() => {{}});
                    }})();
                    """
                )

            def _on_js(res: Any) -> None:
                nonlocal any_verify_blocked, latest_ls
                if not res:
                    return
                try:
                    parsed = json.loads(res)
                except Exception:
                    return
                if isinstance(parsed.get("ls"), dict) and parsed["ls"]:
                    latest_ls.update({str(k): str(v) for k, v in parsed["ls"].items() if k and v is not None})
                if parsed.get("is_verify"):
                    any_verify_blocked = True
                    st["url_verify_blocked"] = True
                    if interactive_verify and not st["verify_notified"]:
                        st["verify_notified"] = True
                        _set_visible_for_user(True)
                        print("DX_DY_VERIFY_REQUIRED:" + user_url, flush=True)
                        dt.start(90000)
                    elif not interactive_verify:
                        pt.stop()
                        if lp.isRunning():
                            lp.quit()
                    return
                items_list = parsed.get("items") or []
                if items_list:
                    any_verify_blocked = False
                    if shown_for_verify:
                        _set_visible_for_user(False)
                    b[0] = items_list
                    if parsed.get("via") == "api":
                        pt.stop()
                        if lp.isRunning():
                            lp.quit()
                        return
                    cur_cnt = len(items_list)
                    if cur_cnt >= limit or st["done_scrolls"] >= scroll_rounds:
                        pt.stop()
                        if lp.isRunning():
                            lp.quit()
                        return
                    if cur_cnt == st["last_cnt"]:
                        st["stale"] += 1
                    else:
                        st["stale"] = 0
                        st["last_cnt"] = cur_cnt
                    if st["stale"] >= 4:
                        pt.stop()
                        if lp.isRunning():
                            lp.quit()
                        return
                    st["done_scrolls"] += 1
                    page.runJavaScript(
                        "window.scrollBy(0, 2600);"
                        "try{document.querySelectorAll('div').forEach(el=>{if(el.scrollHeight>el.clientHeight+400&&el.clientHeight>300)el.scrollTop+=2600;});}catch(e){}"
                    )
            page.runJavaScript(js, _on_js)

        poll_timer.timeout.connect(_check_dom)
        on_fin = lambda _ok, pt=poll_timer: pt.start()
        page.loadFinished.connect(on_fin)
        deadline_timer.start(base_timeout_ms)
        page.load(QUrl(user_url))
        loop.exec()
        poll_timer.stop()
        deadline_timer.stop()
        try:
            page.loadFinished.disconnect(on_fin)
        except Exception:
            pass

        out: list[dict[str, Any]] = []
        parse_error = ""
        if box[0]:
            try:
                for item in box[0][:limit]:
                    if item.get("title") is not None:
                        out.append({
                            "id": str(item.get("id") or ""),
                            "url": str(item.get("url") or ""),
                            "title": str(item.get("title") or "").strip(),
                            "author": str(item.get("author") or "").strip(),
                            "create_time": int(item.get("create_time") or 0),
                            "view_count": int(item.get("views") or 0),
                            "duration": int(item.get("duration_sec") or 0),
                            "media_url": str(item.get("media_url") or ""),
                        })
                    else:
                        raw_txt = str(item.get("raw") or "")
                        out.append({
                            "id": str(item.get("id") or ""),
                            "url": str(item.get("url") or ""),
                            "title": _clean_douyin_card_title(raw_txt),
                            "view_count": _parse_cn_count(raw_txt),
                            "duration": 0,
                        })
            except Exception as exc:
                parse_error = str(exc)
        if out:
            reason = "ok"
        elif parse_error:
            reason = "parse_error"
        elif scroll_state["url_verify_blocked"]:
            reason = "verify_required"
        elif scroll_state["timed_out"]:
            reason = "timeout"
        else:
            reason = "empty_page"
        results[user_url] = out
        payload: dict[str, Any] = {"url": user_url, "videos": out, "reason": reason}
        if parse_error:
            payload["detail"] = parse_error
        print("DX_DY_ITEM:" + json.dumps(payload, ensure_ascii=False), flush=True)

    try:
        if captured_cookies:
            merge_cookies(cookie_path, captured_cookies.values())
        any_ok = any(bool(v) for v in results.values())
        save_douyin_local_storage(
            data_dir,
            latest_ls or None,
            verify_required=(False if any_ok else (True if any_verify_blocked else None)),
        )
    except Exception:
        pass

    _set_visible_for_user(False)
    view.close()
    page.deleteLater()
    view.deleteLater()
    profile.deleteLater()
    return results


def _run_webengine_user_probe(
    user_url: str,
    cookie_path: Path,
    limit: int = 12,
    profile_dir: Path | None = None,
    interactive_verify: bool = False,
) -> list[dict[str, Any]]:
    return _run_webengine_batch_probe(
        [user_url], cookie_path, limit=limit, profile_dir=profile_dir, interactive_verify=interactive_verify
    ).get(user_url, [])


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--user-url", default="")
    ap.add_argument("--batch-file", default="")
    ap.add_argument("--cookies", default="")
    ap.add_argument("--profile-dir", default="")
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--interactive-verify", action="store_true")
    args = ap.parse_args()
    pdir = Path(args.profile_dir) if args.profile_dir else (Path(args.cookies).parent / "dy_web_profile" if args.cookies else None)
    if args.batch_file:
        urls = json.loads(Path(args.batch_file).read_text(encoding="utf-8"))
        batch = _run_webengine_batch_probe(
            urls, Path(args.cookies), limit=args.limit, profile_dir=pdir, interactive_verify=args.interactive_verify
        )
        print("DX_DY_BATCH_JSON:" + json.dumps(batch, ensure_ascii=False), flush=True)
    elif args.user_url:
        rows = _run_webengine_user_probe(
            args.user_url, Path(args.cookies), limit=args.limit, profile_dir=pdir, interactive_verify=args.interactive_verify
        )
        print("DX_DY_JSON:" + json.dumps(rows, ensure_ascii=False), flush=True)
