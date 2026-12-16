"""在进程命令行被隔离的环境下，通过扫描 TCP 监听端口 + 探测 LCU 特征定位 LCU。

lockfile 不可读时，仍可从进程的 --remoting-auth-token 获取密码；若命令行也隔离，
本模块退化为「端口发现」：标记 LCU 可达端口，供 UI 显示与后续手动填 token。
"""
from __future__ import annotations

import re
import socket
import subprocess
import urllib.error
import urllib.request


def dongxiuskin_probe_lcu_port(timeout: float = 0.35) -> int | None:
    """扫描本机高位监听端口，用 /lol-gameflow/v1/gameflow-phase 的 401 判定 LCU。"""
    import ssl

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    candidates: list[int] = []
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6).stdout
        for line in out.splitlines():
            if "LISTENING" not in line:
                continue
            parts = line.split()
            if len(parts) >= 2:
                port = int(parts[1].rsplit(":", 1)[-1])
                if 40000 <= port <= 65535:
                    candidates.append(port)
    except (OSError, ValueError, subprocess.SubprocessError):
        candidates = list(range(40000, 61000, 1))[:2000]
    for port in dict.fromkeys(candidates):
        try:
            req = urllib.request.Request(f"https://127.0.0.1:{port}/lol-gameflow/v1/gameflow-phase")
            urllib.request.urlopen(req, context=ctx, timeout=timeout)
            return port
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                return port
        except Exception:
            continue
    return None


if __name__ == "__main__":
    print("LCU_PORT=", dongxiuskin_probe_lcu_port())
