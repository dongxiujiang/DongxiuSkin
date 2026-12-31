"""DongxiuSkinLcuClient - 英雄联盟客户端通信。

对齐原样本的 LeagueClientUx.exe / lockfile 标识与 ROSE-UI 使用的
/lol-champ-select/v1/skin-selector-info、/lol-champ-select/v1/session/my-selection、
/lol-champions/v1/inventories/scouting/champions 等接口。

lockfile 格式：name:pid:port:password:protocol
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class DongxiuSkinLockfile:
    name: str
    pid: int
    port: int
    password: str
    protocol: str

    @classmethod
    def parse(cls, text: str) -> "DongxiuSkinLockfile":
        name, pid, port, password, protocol = text.strip().split(":", 4)
        return cls(name, pid, int(port), password, protocol)

    @property
    def base(self) -> str:
        return f"{self.protocol}://127.0.0.1:{self.port}"


class DongxiuSkinLcuClient:
    def __init__(self, lockfile: DongxiuSkinLockfile | None = None, pem_path: str | Path | None = None, game_dir: str = "") -> None:
        self.lock = lockfile
        self.pem = Path(pem_path) if pem_path else None
        self.game_dir = game_dir
        self._ctx = self.dongxiuskin_ssl_context()
        self._conn_lock = threading.Lock()
        self._conn: http.client.HTTPSConnection | None = None

    def close(self) -> None:
        """主动关闭复用的 Keep-Alive TLS 连接，释放本地套接字。"""
        with self._conn_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def dongxiuskin_ssl_context(self) -> ssl.SSLContext:
        # LCU 仅监听本机 127.0.0.1 并使用 Riot 旧版自签名证书（无 Authority Key Identifier
        # 且无 127.0.0.1 IP SAN），Python 3.13 / OpenSSL 3.x 默认严格校验会报
        # CERTIFICATE_VERIFY_FAILED: Missing Authority Key Identifier。
        # 本地环回通信直接关闭证书链校验。
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    @classmethod
    def dongxiuskin_from_running_client(
        cls,
        pem_path: str | Path | None = None,
        game_dir: str | Path | None = None,
    ) -> "DongxiuSkinLcuClient":
        """定位运行中的 LCU：PEB -> lockfile（含国服 LeagueClient/lockfile）-> CIM 命令行 -> 端口扫描兜底。

        wmic 已从 Win11 移除，且部分环境对进程命令行/文件系统做隔离，
        因此四级降级：PEB 读命令行；lockfile 取 port+password；CIM 取 --app-port 和
        --remoting-auth-token；最后端口扫描只标记「可达但需手动填 token」。
        """
        lock_path = ""

        # 0) PEB 读命令行（原版 ikun 做法）：绕开锁文件独占 / WMI 隔离。
        #    需要服务端以管理员运行（bat 已提权），能读已提权 UX 进程 PEB。
        try:
            from .lcupeb import dongxiuskin_lcu_from_peb
            peb = dongxiuskin_lcu_from_peb()
            if peb.ok and peb.port > 0 and peb.token:
                return cls(DongxiuSkinLockfile("LeagueClientUx", 0, peb.port, peb.token, "https"), pem_path, game_dir=peb.game_dir)
        except Exception:
            pass

        # 1) lockfile 路径（优先国服 game_dir/LeagueClient/lockfile，再兜底外服常见路径）
        lock_candidates: list[Path] = []
        if game_dir:
            gd = Path(game_dir)
            lock_candidates.append(gd / "LeagueClient" / "lockfile")
            lock_candidates.append(gd / "lockfile")
        lock_candidates.extend([
            Path.home() / "AppData/Local/Riot Games/League of Legends/lockfile",
            Path("C:/Riot Games/League of Legends/lockfile"),
            Path("D:/Riot Games/League of Legends/lockfile"),
        ])
        for candidate in lock_candidates:
            try:
                if candidate.exists():
                    lock_path = str(candidate)
                    break
            except OSError:
                continue

        # 2) CIM 命令行提取 install-directory / app-port / auth-token
        app_port = 0
        auth_token = ""
        try:
            ps = (
                "$ErrorActionPreference='SilentlyContinue'; "
                "Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\" | "
                "ForEach-Object { $_.CommandLine }"
            )
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
                creationflags=flags,
            ).stdout.decode("utf-8", "replace")
            m = re.search(r"--install-directory=([^\s\"]+)", out)
            if m and not lock_path:
                candidate = Path(m.group(1)) / "lockfile"
                if candidate.exists():
                    lock_path = str(candidate)
            m = re.search(r"--app-port=(\d+)", out)
            if m:
                app_port = int(m.group(1))
            m = re.search(r"--remoting-auth-token=([^\s\"]+)", out)
            if m:
                auth_token = m.group(1)
        except (OSError, subprocess.SubprocessError):
            pass

        if lock_path:
            try:
                text = Path(lock_path).read_text(encoding="utf-8", errors="replace").strip()
                gdir = str(Path(lock_path).parent.parent) if Path(lock_path).parent.name.lower() == "leagueclient" else str(game_dir or "")
                return cls(DongxiuSkinLockfile.parse(text), pem_path, game_dir=gdir)
            except (ValueError, OSError):
                pass
        if app_port and auth_token:
            return cls(DongxiuSkinLockfile("LeagueClientUx", 0, app_port, auth_token, "https"), pem_path)

        # 3) 端口扫描兜底：建一个 lock 对象，port 有效但密码为空，
        #    connected=False 由调用方判断是否可认证；UI 显示「需手动填 token」。
        try:
            from .lcudiscover import dongxiuskin_probe_lcu_port
            port = dongxiuskin_probe_lcu_port()
            if port:
                return cls(DongxiuSkinLockfile("LeagueClientUx", 0, port, "", "https"), pem_path)
        except ImportError:
            pass
        return cls(None, pem_path)

    @classmethod
    def dongxiuskin_from_manual(cls, port: int, token: str, pem_path: str | Path | None = None) -> "DongxiuSkinLcuClient":
        """手动提供端口与 remoting-auth-token（lockfile 不可读时使用）。"""
        return cls(DongxiuSkinLockfile("LeagueClientUx", 0, int(port), str(token), "https"), pem_path)

    @property
    def connected(self) -> bool:
        """可认证连接：需要 port 与 password(token) 俱全。
        仅表示凭据齐备，不代表请求已成功；用 dongxiuskin_verify() 做真实判定。
        """
        return self.lock is not None and self.lock.port > 0 and bool(self.lock.password)

    def dongxiuskin_verify(self) -> bool:
        """实际发一次 GET，成功才认为可认证连接。"""
        if not self.connected:
            return False
        try:
            self.dongxiuskin_get("/lol-gameflow/v1/gameflow-phase")
            return True
        except RuntimeError:
            return False

    @property
    def discovered(self) -> bool:
        """仅发现端口但未拿到 token —— UI 用来提示手动填写。"""
        return self.lock is not None and self.lock.port > 0 and not self.lock.password

    def dongxiuskin_request(self, method: str, path: str, body: dict | None = None) -> Any:
        if not self.lock:
            raise RuntimeError("LCU not connected")
        data = json.dumps(body).encode() if body is not None else None
        auth = base64.b64encode(f"riot:{self.lock.password}".encode()).decode()
        headers = {
            "Authorization": f"Basic {auth}",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        # 复用单条本地 HTTPS Keep-Alive 连接，避免每小时数千次重复 TLS 握手拖慢客户端
        last_exc: Exception | None = None
        with self._conn_lock:
            for attempt in range(2):
                try:
                    if self._conn is None:
                        self._conn = http.client.HTTPSConnection(
                            "127.0.0.1", self.lock.port, timeout=8, context=self._ctx
                        )
                    self._conn.request(method, path, body=data, headers=headers)
                    resp = self._conn.getresponse()
                    raw = resp.read()
                    status = resp.status
                    reason = resp.reason
                    if status >= 400:
                        raise RuntimeError(f"LCU HTTP {status}: {reason}")
                    return json.loads(raw) if raw else None
                except RuntimeError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    if self._conn is not None:
                        try:
                            self._conn.close()
                        except Exception:
                            pass
                        self._conn = None
                    if attempt == 0:
                        continue
        raise RuntimeError(f"LCU 连接失败: {last_exc}") from last_exc

    def dongxiuskin_get(self, path: str) -> Any:
        return self.dongxiuskin_request("GET", path)

    def dongxiuskin_post(self, path: str, body: dict | None = None) -> Any:
        return self.dongxiuskin_request("POST", path, body)

    def dongxiuskin_put(self, path: str, body: dict | None = None) -> Any:
        return self.dongxiuskin_request("PUT", path, body)

    def dongxiuskin_champ_select_session(self) -> dict | None:
        try:
            return self.dongxiuskin_get("/lol-champ-select/v1/session")
        except RuntimeError:
            return None

    def dongxiuskin_selected_champion_id(self) -> int:
        """获取选人阶段当前玩家选中/摇到的英雄 ID（先查 gameflow-phase，非选人阶段零 404 请求）。"""
        try:
            phase = self.dongxiuskin_game_phase()
        except RuntimeError:
            return 0
        if phase != "ChampSelect":
            return 0
        session = self.dongxiuskin_champ_select_session()
        if isinstance(session, dict):
            local_cell = session.get("localPlayerCellId")
            for member in session.get("myTeam") or []:
                if not isinstance(member, dict):
                    continue
                if local_cell is not None and member.get("cellId") != local_cell:
                    continue
                try:
                    cid = int(member.get("championId") or 0)
                    if cid > 0:
                        return cid
                    sid = int(member.get("selectedSkinId") or 0)
                    if sid > 1000:
                        return sid // 1000
                except (TypeError, ValueError):
                    pass
        try:
            cur = self.dongxiuskin_get("/lol-champ-select/v1/current-champion")
            if isinstance(cur, (int, float)) and int(cur) > 0:
                return int(cur)
        except (RuntimeError, TypeError, ValueError):
            pass
        return 0

    def dongxiuskin_selected_skin_id(self) -> int:
        session = self.dongxiuskin_champ_select_session()
        if isinstance(session, dict):
            # 1) 现代 LCU 标准路径：myTeam 中 cellId == localPlayerCellId 的 selectedSkinId
            local_cell = session.get("localPlayerCellId")
            for member in session.get("myTeam") or []:
                if not isinstance(member, dict):
                    continue
                if local_cell is not None and member.get("cellId") != local_cell:
                    continue
                try:
                    sid = int(member.get("selectedSkinId") or 0)
                    if sid > 0:
                        return sid
                except (TypeError, ValueError):
                    pass
            # 2) 兼容旧字段 mySelection
            my_sel = session.get("mySelection")
            if isinstance(my_sel, dict):
                for key in ("selectedSkinId", "skinId"):
                    try:
                        sid = int(my_sel.get(key) or 0)
                        if sid > 0:
                            return sid
                    except (TypeError, ValueError):
                        pass
        # 3) 兜底直查 /lol-champ-select/v1/session/my-selection
        try:
            ms = self.dongxiuskin_get("/lol-champ-select/v1/session/my-selection")
            if isinstance(ms, dict):
                return int(ms.get("selectedSkinId") or 0)
        except (RuntimeError, TypeError, ValueError):
            pass
        return 0

    def dongxiuskin_skin_carousel(self) -> Any:
        """轮播皮肤列表 —— 原生 0x8FB80 用它做 owned 判定。"""
        return self.dongxiuskin_get("/lol-champ-select/v1/skin-carousel-skins")

    def dongxiuskin_owned_skins(self) -> set[int]:
        """账号库存中已拥有的皮肤 ID —— 原生 0x8FB80 的第二路数据源。"""
        data = self.dongxiuskin_get("/lol-inventory/v2/inventory/CHAMPION_SKIN")
        out: set[int] = set()
        if not isinstance(data, dict):
            return out
        for item in data.get("items", []) or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("ownershipType", "")).lower() != "owned":
                continue
            try:
                out.add(int(item.get("itemId", 0)))
            except (TypeError, ValueError):
                continue
        return out

    def dongxiuskin_skin_selector_info(self) -> Any:
        return self.dongxiuskin_get("/lol-champ-select/v1/skin-selector-info")

    def dongxiuskin_set_selected_skin(self, champion_id: int, skin_id: int) -> Any:
        """选人阶段选中目标皮肤；未拥有皮肤由客户端插件/解锁层负责前置解锁。

        字段名必须是 selectedSkinId —— 原样本 0x195450、sona 26367、
        ROSE-ChromaWheel 3518、ROSE-FormsWheel 5042 一致使用此字段。
        写入后回读校验，避免"PATCH 成功但被客户端弹回基础皮肤"。
        """
        body = {"selectedSkinId": skin_id}
        result = self.dongxiuskin_patch("/lol-champ-select/v1/session/my-selection", body)
        readback_error = ""
        try:
            current = self.dongxiuskin_selected_skin_id()
        except RuntimeError as exc:
            current = 0
            readback_error = str(exc)
        out = {"requested": skin_id, "applied": current, "confirmed": current == skin_id,
               "response": result}
        if readback_error:
            out["readback_error"] = readback_error
        return out

    def dongxiuskin_force_base_skin(self, champion_id: int) -> dict:
        """强制把 LCU 选择设为基础皮肤（champ*1000）——未拥有皮肤换肤的正确前置。

        D-Mod 开源实证：未拥有皮肤时，LCU 不接受目标 ID；正确做法是把
        selectedSkinId 设成基础皮肤（一定 owned），然后 overlay 把基础槽位
        替换成目标皮肤资源。优先 action-based PATCH（pick action 未完成时），
        兜底 my-selection。
        """
        base_id = int(champion_id) * 1000
        errors: list[str] = []
        result: dict[str, Any] = {"base_id": base_id, "method": "", "confirmed": False}
        session = self.dongxiuskin_get("/lol-champ-select/v1/session")
        my_cell = (session or {}).get("localPlayerCellId")
        # 路径1：action-based（首选，pick action 未完成时有效）
        for rnd in (session or {}).get("actions") or []:
            for act in rnd or []:
                if not isinstance(act, dict):
                    continue
                if act.get("actorCellId") == my_cell and act.get("type") == "pick" \
                        and not act.get("completed", False) and act.get("id") is not None:
                    try:
                        self.dongxiuskin_patch(
                            f"/lol-champ-select/v1/session/actions/{act['id']}",
                            {"selectedSkinId": base_id})
                        result["method"] = "action"
                        break
                    except RuntimeError as exc:
                        errors.append(f"action:{exc}")
            if result["method"]:
                break
        # 路径2：my-selection 兜底
        if not result["method"]:
            try:
                self.dongxiuskin_patch("/lol-champ-select/v1/session/my-selection",
                                   {"selectedSkinId": base_id})
                result["method"] = "my-selection"
            except RuntimeError as exc:
                errors.append(f"my-selection:{exc}")
        try:
            current = self.dongxiuskin_selected_skin_id()
            result["confirmed"] = current == base_id
            result["current"] = current
        except RuntimeError as exc:
            errors.append(f"readback:{exc}")
        if errors:
            result["errors"] = errors
        return result

    def dongxiuskin_patch(self, path: str, body: dict) -> Any:
        return self.dongxiuskin_request("PATCH", path, body)

    def dongxiuskin_game_phase(self) -> str:
        data = self.dongxiuskin_get("/lol-gameflow/v1/gameflow-phase")
        return str(data or "")
