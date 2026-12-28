from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dongxiuskin.core.mayhem_video_extractor import discover_local_gemini_config

LOG_P = ROOT / "data" / "mayhem" / "candidates" / "staged_pipeline" / "probe_90s.log"
OUT_P = ROOT / "data" / "mayhem" / "candidates" / "staged_pipeline" / "probe_90s_result.json"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    with LOG_P.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def probe_model(api_url: str, api_key: str, model: str, timeout: int = 90, max_attempts: int = 3) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": 'Return pure JSON: {"ok": true}'}]}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
        }
    ).encode("utf-8")
    url = f"{api_url}/v1beta/models/{model}:generateContent"
    attempts = []
    passed = False
    for idx in range(1, max_attempts + 1):
        t0 = time.time()
        err_str = ""
        http_status = None
        snippet = ""
        ok = False
        try:
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with opener.open(req, timeout=timeout) as resp:
                http_status = getattr(resp, "status", 200)
                raw = resp.read().decode("utf-8", "replace")
                snippet = raw[:200]
                parsed = json.loads(raw)
                txt = str(
                    ((((parsed.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text"))
                    or ""
                )
                ok = bool(txt.strip()) and ("ok" in txt.lower() or "true" in txt.lower())
                if not ok:
                    err_str = f"unexpected_body: {txt[:120]}"
        except urllib.error.HTTPError as he:
            http_status = he.code
            err_body = ""
            try:
                err_body = he.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            err_str = f"HTTPError {he.code}: {he.reason} | {err_body}"
        except Exception as e:
            err_str = repr(e)
        elapsed = round(time.time() - t0, 2)
        rec = {
            "attempt": idx,
            "elapsed_sec": elapsed,
            "ok": ok,
            "http_status": http_status,
            "error": err_str,
            "snippet": snippet[:120] if ok else "",
        }
        attempts.append(rec)
        log(f"PROBE model={model} attempt={idx}/{max_attempts} elapsed={elapsed}s ok={ok} status={http_status} err={err_str or 'NONE'}")
        if ok:
            passed = True
            break
        if idx < max_attempts:
            wait_s = 2 ** idx  # 2s, 4s exponential backoff
            log(f"BACKOFF {wait_s}s before attempt {idx + 1}...")
            time.sleep(wait_s)
    return {"model": model, "passed": passed, "attempts": attempts}


def main() -> None:
    LOG_P.parent.mkdir(parents=True, exist_ok=True)
    LOG_P.write_text("", encoding="utf-8")
    cfg = discover_local_gemini_config()
    api_url = str(cfg.get("api_url") or "").rstrip("/")
    api_key = str(cfg.get("api_key") or "")
    default_model = str(cfg.get("model") or "gemini-3.8-flash")
    log(f"START_PROBE api_url={api_url} default_model={default_model} timeout=90s max_attempts=3")
    res_default = probe_model(api_url, api_key, default_model, timeout=90, max_attempts=3)
    out = {
        "execution_source": "脚本调用",
        "api_url": api_url,
        "default_model": default_model,
        "timeout_sec": 90,
        "max_attempts": 3,
        "results": [res_default],
    }
    OUT_P.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"PROBE_DONE default_passed={res_default['passed']}")


if __name__ == "__main__":
    main()
