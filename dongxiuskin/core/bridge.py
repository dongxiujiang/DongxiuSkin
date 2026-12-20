"""DongxiuSkinBridge - 本地 bridge，协议对齐原 ikun 启动器。

原软件 0xE6200 内置 HTTP/WS 服务暴露：
  GET /bridge-port  -> text/plain 端口号（ROSE 插件 50000-50010 并行探测）
  GET /port         -> text/plain 端口号（旧版端点）
  WS  ws://127.0.0.1:<port>  -> ROSE 的 window.__roseBridge
  GET /preview/...  /asset/... 资源

本实现提供：
  GET  /bridge-port            纯文本端口
  GET  /port                   纯文本端口（兼容旧端点）
  GET  /bridge/port            JSON 端口（复刻自留）
  GET  /bridge/state           挂载状态与当前皮肤
  GET  /bridge/events          长轮询事件流
  POST /bridge/publish         插件事件（skin-picked / sona-ready / ...）
  GET  /asset/<name>           静态资源
  WS   /                       ROSE bridge：send(JSON) / subscribe / publish
WebSocket 用纯标准库实现（无第三方依赖），严格遵循 RFC 6455 并限制请求/帧上限防 DoS。
"""
from __future__ import annotations

import base64
import collections
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import queue
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from .logger import DongxiuSkinLogger

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_POST_BODY_BYTES = 1 * 1024 * 1024   # 1 MiB
MAX_WS_FRAME_BYTES = 2 * 1024 * 1024    # 2 MiB
MAX_EVENT_QUEUE_SIZE = 500


class DongxiuSkinBridge:
    def __init__(self, port: int, logger: DongxiuSkinLogger, state_provider: Callable[[], dict], asset_root: Path | None = None) -> None:
        self.port = port
        self.logger = logger
        self.state_provider = state_provider
        self.asset_root = asset_root or Path("assets")
        self.events: queue.Queue[dict] = queue.Queue(maxsize=MAX_EVENT_QUEUE_SIZE)
        self._event_log: collections.deque[dict] = collections.deque(maxlen=200)
        self._event_lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._on_event: Callable[[str, Any], None] | None = None
        self._ws_clients: set[socket.socket] = set()
        self._ws_send_locks: dict[socket.socket, threading.Lock] = {}
        self._ws_lock = threading.Lock()
        self._phase_lock = threading.Lock()
        self._last_phase: str = ""
        self._executor: ThreadPoolExecutor | None = None

    def set_event_handler(self, cb: Callable[[str, Any], None] | None) -> None:
        self._on_event = cb

    def _dispatch_event(self, cb: Callable[[str, Any], None], kind: str, payload: Any) -> None:
        try:
            cb(kind, payload)
        except Exception as exc:  # noqa: BLE001
            self.logger.error(f"bridge event handler error ({kind}): {exc}", code=71)

    def publish(self, kind: str, payload: Any) -> None:
        item = {"kind": kind, "payload": payload, "ts": time.time()}
        with self._event_lock:
            self._event_log.append(item)
        # 有界队列：满时丢弃最旧事件，避免无消费者时内存无限增长
        while True:
            try:
                self.events.put_nowait(item)
                break
            except queue.Full:
                try:
                    self.events.get_nowait()
                except queue.Empty:
                    break
        cb = self._on_event
        if cb:
            ex = self._executor
            if ex is not None:
                try:
                    ex.submit(self._dispatch_event, cb, kind, payload)
                    return
                except RuntimeError:
                    pass
            threading.Thread(
                target=self._dispatch_event,
                args=(cb, kind, payload),
                daemon=True,
                name="DongxiuSkinBridgeEvent",
            ).start()

    def recent_events(self, since_ts: float = 0.0) -> list[dict]:
        """返回 since_ts 之后的事件（不消费），供 ready 轮询抗断连。"""
        with self._event_lock:
            return [e for e in self._event_log if e.get("ts", 0) > since_ts]

    # ---- WebSocket 帧工具 ----
    @staticmethod
    def _ws_build_frame(opcode: int, payload: bytes) -> bytes:
        header = bytearray([0x80 | (opcode & 0x0F)])
        n = len(payload)
        if n < 126:
            header.append(n)
        elif n < (1 << 16):
            header.append(126)
            header.extend(struct.pack(">H", n))
        else:
            header.append(127)
            header.extend(struct.pack(">Q", n))
        return bytes(header) + payload

    @classmethod
    def _ws_send(cls, sock: socket.socket, obj: Any, send_lock: threading.Lock | None = None) -> None:
        raw = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        frame = cls._ws_build_frame(0x1, raw)
        if send_lock is not None:
            with send_lock:
                sock.sendall(frame)
        else:
            sock.sendall(frame)

    @staticmethod
    def _ws_recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("eof")
            buf.extend(chunk)
        return bytes(buf)

    def _ws_read_frame(self, sock: socket.socket) -> tuple[int, bytes]:
        b1, b2 = self._ws_recv_exact(sock, 2)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._ws_recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._ws_recv_exact(sock, 8))[0]
        if length > MAX_WS_FRAME_BYTES:
            raise ValueError(f"ws frame too large: {length}")
        mask = self._ws_recv_exact(sock, 4) if masked else None
        payload = self._ws_recv_exact(sock, length) if length else b""
        if mask:
            payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
        return opcode, payload

    def broadcast_phase(self, phase: str) -> None:
        """向所有已连接的客户端插件广播 gameflow 阶段变化（用于对局期休眠与每局结束重置）。"""
        p = str(phase or "").strip()
        if not p:
            return
        with self._phase_lock:
            if p == self._last_phase:
                return
            self._last_phase = p
        self.broadcast_ws("phase-change", {"phase": p})

    def broadcast_ws(self, kind: str, payload: Any) -> None:
        """向所有 ROSE 插件连接广播 {type, ...} 消息。"""
        msg = {"type": kind}
        if isinstance(payload, dict):
            msg.update(payload)
        else:
            msg["payload"] = payload
        with self._ws_lock:
            clients = [(sock, self._ws_send_locks.get(sock)) for sock in self._ws_clients]
        for sock, slock in clients:
            try:
                self._ws_send(sock, msg, send_lock=slock)
            except OSError:
                with self._ws_lock:
                    self._ws_clients.discard(sock)
                    self._ws_send_locks.pop(sock, None)

    def _handle_ws_upgrade(self, handler: BaseHTTPRequestHandler) -> None:
        """接管底层 socket，完成握手并进入帧循环。"""
        sock = handler.connection
        key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
        if not key:
            handler.send_response(400)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            handler.close_connection = True
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        send_lock = threading.Lock()
        sock.sendall(handshake.encode())
        with self._ws_lock:
            self._ws_clients.add(sock)
            self._ws_send_locks[sock] = send_lock
            client_count = len(self._ws_clients)
        self.logger.emit("bridge_ws_connected", clients=client_count)
        try:
            sock.settimeout(None)
            while True:
                opcode, payload = self._ws_read_frame(sock)
                if opcode == 0x8:  # close
                    break
                if opcode == 0x9:  # ping -> RFC 6455 unmasked pong
                    pong = self._ws_build_frame(0xA, payload[:125])
                    with send_lock:
                        sock.sendall(pong)
                    continue
                if opcode != 0x1:
                    continue
                try:
                    item = json.loads(payload.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("type") or item.get("kind") or "event")
                data = item.get("payload", item)
                # 归一化 ROSE 消息：plugin -> 后端
                self.publish(kind, data)
                # 回环：把消息发给其他插件（ROSE 依赖 __roseBridge.subscribe）
                self.broadcast_ws(kind, data)
                self.logger.emit("bridge_ws_message", type=kind)
        except (OSError, ConnectionError, struct.error, ValueError):
            pass
        finally:
            with self._ws_lock:
                self._ws_clients.discard(sock)
                self._ws_send_locks.pop(sock, None)
            try:
                sock.close()
            except OSError:
                pass
            handler.close_connection = True

    def dongxiuskin_start(self, host: str = "127.0.0.1") -> None:
        bridge = self
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="DongxiuSkinBridgeEvent")

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _send(self, code: int, body: Any, ctype: str = "application/json; charset=utf-8") -> None:
                raw = (json.dumps(body, ensure_ascii=False).encode() if not isinstance(body, bytes) else body)
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
                    self.end_headers()
                    self.wfile.write(raw)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, OSError):
                    # 长轮询/事件流客户端超时断开是常态，不打印堆栈
                    self.close_connection = True

            def do_OPTIONS(self):
                self._send(204, b"")

            def do_GET(self):
                # ROSE 插件 WebSocket 升级：在 HTTP 层接管
                if self.headers.get("Upgrade", "").lower() == "websocket":
                    bridge._handle_ws_upgrade(self)
                    return
                path = self.path.split("?")[0]
                # 纯文本端口端点 —— ROSE-SkinMonitor 探测用
                if path in ("/bridge-port", "/port"):
                    return self._send(200, str(bridge.port).encode(), "text/plain; charset=utf-8")
                if path == "/bridge/port":
                    return self._send(200, {"port": bridge.port, "name": "dongxiuskin"})
                if path == "/bridge/state":
                    return self._send(200, bridge.state_provider())
                if path == "/bridge/events":
                    try:
                        item = bridge.events.get(timeout=10)
                        return self._send(200, item)
                    except queue.Empty:
                        return self._send(200, {"kind": "heartbeat", "payload": None})
                if path == "/bridge/recent":
                    # 非阻塞：返回 since 时间戳之后的所有事件（ready 等待用，抗断连/抗长轮询竞态）
                    from urllib.parse import urlparse, parse_qs
                    q = parse_qs(urlparse(self.path).query)
                    try:
                        since = float(q.get("since", ["0"])[0])
                    except ValueError:
                        since = 0.0
                    return self._send(200, {"events": bridge.recent_events(since)})
                if path.startswith("/asset/"):
                    name = Path(path[len("/asset/"):]).name
                    target = bridge.asset_root / name
                    if target.exists() and target.is_file():
                        return self._send(200, target.read_bytes(), "application/octet-stream")
                    return self._send(404, {"error": "not_found"})
                return self._send(404, {"error": "not_found"})

            def do_POST(self):
                path = self.path.split("?")[0]
                raw_len = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_len)
                except ValueError:
                    return self._send(400, {"error": "invalid_content_length"})
                if length < 0:
                    return self._send(400, {"error": "invalid_content_length"})
                if length > MAX_POST_BODY_BYTES:
                    self.close_connection = True
                    return self._send(413, {"error": "payload_too_large"})
                raw = self.rfile.read(length) if length else b"{}"
                if path == "/bridge/publish":
                    try:
                        payload = json.loads(raw)
                    except ValueError:
                        return self._send(400, {"error": "bad_json"})
                    if not isinstance(payload, dict):
                        return self._send(400, {"error": "bad_json"})
                    kind = str(payload.get("kind", "event"))
                    # 忽略调试噪声事件，避免高频写盘与 WS 广播拖慢系统
                    if kind in ("dxs-debug", "yh-debug"):
                        return self._send(200, {"ok": True})
                    bridge.publish(kind, payload.get("payload"))
                    bridge.broadcast_ws(kind, payload.get("payload"))
                    bridge.logger.emit("bridge_event", kind=kind)
                    return self._send(200, {"ok": True})
                return self._send(404, {"error": "not_found"})

        self._server = ThreadingHTTPServer((host, self.port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="DongxiuSkinBridge")
        self._thread.start()
        self.logger.emit("bridge_started", port=self.port, ws=True)

    def dongxiuskin_stop(self) -> None:
        with self._ws_lock:
            clients = [(sock, self._ws_send_locks.get(sock)) for sock in self._ws_clients]
            self._ws_clients.clear()
            self._ws_send_locks.clear()
        for sock, slock in clients:
            try:
                # 主动发 WS Close 帧并 shutdown(SHUT_RDWR)，强制唤醒 Windows 上阻塞的 recv() 并通知客户端重连
                if slock is not None:
                    with slock:
                        sock.sendall(b"\x88\x00")
                else:
                    sock.sendall(b"\x88\x00")
            except OSError:
                pass
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._server:
            srv = self._server
            self._server = None
            srv.shutdown()
            srv.server_close()
            self.logger.emit("bridge_stopped", port=self.port)
        if self._executor is not None:
            ex = self._executor
            self._executor = None
            ex.shutdown(wait=False, cancel_futures=True)
