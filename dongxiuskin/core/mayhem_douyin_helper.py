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
import re
import ssl
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

from .mayhem_auth import get_auth_cookie_path, load_netscape_cookies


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


def fetch_douyin_video_info(url_or_id: str, timeout: float = 12.0) -> dict[str, Any]:
    """通过 iesdouyin 移动端分享页解析抖音单视频元数据与直链 MP4 URL（零 a_bogus 依赖）。"""
    vid = url_or_id if re.fullmatch(r"\d+", str(url_or_id or "").strip()) else extract_douyin_aweme_id(str(url_or_id))
    if not vid:
        return {}
    share_url = f"https://www.iesdouyin.com/share/video/{vid}/"
    req = urllib.request.Request(share_url, headers={"User-Agent": _MOBILE_UA})
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct_opener.open(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", "replace")
    m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})</script>", html)
    if not m:
        return {}
    data = json.loads(m.group(1))
    page = (data.get("loaderData") or {}).get("video_(id)/page") or {}
    items = ((page.get("videoInfoRes") or {}).get("item_list") or [])
    if not items:
        return {}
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
    return {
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


def download_douyin_media(media_url: str, dest_path: Path, timeout: float = 35.0) -> bool:
    """下载抖音视频/音频流到本地临时文件。"""
    if not media_url:
        return False
    req = urllib.request.Request(
        media_url,
        headers={
            "User-Agent": _MOBILE_UA,
            "Referer": "https://www.iesdouyin.com/",
        },
    )
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct_opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
    if len(raw) < 4096:
        return False
    dest_path.write_bytes(raw)
    return True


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
    timeout_sec: float = 160.0,
) -> dict[str, list[dict[str, Any]]]:
    """在单次无头 QWebEngine 会话中批量扫描多位抖音主播主页（显著降低多进程启动开销）。"""
    import tempfile

    urls = [u for u in channel_urls if u and "douyin.com" in u]
    if not urls:
        return {}
    cookie_path = get_auth_cookie_path(data_dir)
    repo_root = Path(__file__).resolve().parents[2]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    eff_timeout = max(timeout_sec, len(urls) * 15.0 + 25.0)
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
            "--limit",
            str(max_videos),
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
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


def _run_webengine_batch_probe(user_urls: list[str], cookie_path: Path, limit: int = 12) -> dict[str, list[dict[str, Any]]]:
    from PySide6.QtCore import QEventLoop, QTimer, QUrl
    from PySide6.QtNetwork import QNetworkCookie
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    profile = QWebEngineProfile("dxskin_dy_batch")
    profile.setHttpUserAgent(_DESKTOP_UA)
    store = profile.cookieStore()
    if cookie_path.exists():
        for c in load_netscape_cookies(cookie_path):
            if "douyin.com" not in c.domain.lower():
                continue
            qc = QNetworkCookie(c.name.encode("utf-8"), c.value.encode("utf-8"))
            qc.setDomain(c.domain)
            qc.setPath(c.path or "/")
            qc.setSecure(c.secure)
            store.setCookie(qc, QUrl("https://www.douyin.com/"))

    page = QWebEnginePage(profile)
    # 首次等待 350ms 确保 Cookie 异步写入完成
    settle = QEventLoop()
    QTimer.singleShot(350, settle.quit)
    settle.exec()

    js = r"""
    (() => {
      const container =
        document.querySelector('[data-e2e="user-post-list"]') ||
        document.querySelector('[data-e2e="scroll-list"]');
      if (!container) return '[]';
      const links = Array.from(container.querySelectorAll('a[href*="/video/"]'));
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
        out.push({ id: m[1], url: 'https://www.douyin.com/video/' + m[1], raw: (txt || alt).slice(0, 160) });
      }
      return JSON.stringify(out);
    })()
    """

    results: dict[str, list[dict[str, Any]]] = {}
    scroll_rounds = 0 if limit <= 18 else min(8, (limit // 12) + 1)
    per_url_timeout_ms = 9500 + scroll_rounds * 1600
    for user_url in user_urls:
        box: list[Any] = [None]
        scroll_state = {"done_scrolls": 0, "last_cnt": 0, "stale": 0}
        loop = QEventLoop()
        poll_timer = QTimer()
        poll_timer.setInterval(750)

        def _check_dom(b=box, pt=poll_timer, lp=loop, st=scroll_state) -> None:
            def _on_js(res: Any) -> None:
                if res and res != "[]":
                    b[0] = res
                    try:
                        cur_cnt = len(json.loads(res))
                    except Exception:
                        cur_cnt = 0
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
                    if st["stale"] >= 2:
                        pt.stop()
                        if lp.isRunning():
                            lp.quit()
                        return
                    st["done_scrolls"] += 1
                    page.runJavaScript("window.scrollBy(0, 2400);")
            page.runJavaScript(js, _on_js)

        poll_timer.timeout.connect(_check_dom)
        on_fin = lambda _ok, pt=poll_timer: pt.start()
        page.loadFinished.connect(on_fin)
        QTimer.singleShot(per_url_timeout_ms, lambda pt=poll_timer, lp=loop: (pt.stop(), lp.quit() if lp.isRunning() else None))
        page.load(QUrl(user_url))
        loop.exec()
        poll_timer.stop()
        try:
            page.loadFinished.disconnect(on_fin)
        except Exception:
            pass

        out: list[dict[str, Any]] = []
        if box[0]:
            try:
                raw_list = json.loads(box[0])
                for item in raw_list[:limit]:
                    raw_txt = str(item.get("raw") or "")
                    out.append({
                        "id": str(item.get("id") or ""),
                        "url": str(item.get("url") or ""),
                        "title": _clean_douyin_card_title(raw_txt),
                        "view_count": _parse_cn_count(raw_txt),
                        "duration": 0,
                    })
            except Exception:
                pass
        results[user_url] = out
        print("DX_DY_ITEM:" + json.dumps({"url": user_url, "videos": out}, ensure_ascii=False), flush=True)

    page.deleteLater()
    profile.deleteLater()
    return results


def _run_webengine_user_probe(user_url: str, cookie_path: Path, limit: int = 12) -> list[dict[str, Any]]:
    return _run_webengine_batch_probe([user_url], cookie_path, limit=limit).get(user_url, [])


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--user-url", default="")
    ap.add_argument("--batch-file", default="")
    ap.add_argument("--cookies", default="")
    ap.add_argument("--limit", type=int, default=12)
    args = ap.parse_args()
    if args.batch_file:
        urls = json.loads(Path(args.batch_file).read_text(encoding="utf-8"))
        batch = _run_webengine_batch_probe(urls, Path(args.cookies), limit=args.limit)
        print("DX_DY_BATCH_JSON:" + json.dumps(batch, ensure_ascii=False), flush=True)
    elif args.user_url:
        rows = _run_webengine_user_probe(args.user_url, Path(args.cookies), limit=args.limit)
        print("DX_DY_JSON:" + json.dumps(rows, ensure_ascii=False), flush=True)
