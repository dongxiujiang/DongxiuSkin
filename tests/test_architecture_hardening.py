"""DongxiuSkin 架构加固专项回归测试：原子写盘、配置容错与边界夹紧、路径穿越防护、日志轮转、Bridge 安全与 RFC6455。"""
from __future__ import annotations

import base64
import json
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from dongxiuskin.core.app import DongxiuSkinApp
from dongxiuskin.core.bridge import (
    DongxiuSkinBridge,
    MAX_EVENT_QUEUE_SIZE,
    MAX_POST_BODY_BYTES,
    MAX_WS_FRAME_BYTES,
)
from dongxiuskin.core.config import DongxiuSkinConfig
from dongxiuskin.core.fsutil import atomic_write_json, safe_read_json
from dongxiuskin.core.library import DongxiuSkinLibrary
from dongxiuskin.core.logger import DongxiuSkinLogger


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestFsUtilAndConfigHardening(unittest.TestCase):
    def test_atomic_write_json_and_corrupt_backup(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dxs_fs_") as td:
            p = Path(td) / "sub" / "state.json"
            atomic_write_json(p, {"ok": True, "count": 42})
            self.assertEqual(safe_read_json(p), {"ok": True, "count": 42})
            # 模拟损坏文件
            p.write_text("{broken json", encoding="utf-8")
            val = safe_read_json(p, default={"recovered": True}, backup_on_corrupt=True)
            self.assertEqual(val, {"recovered": True})
            self.assertFalse(p.exists())
            backups = list(p.parent.glob("state.json.corrupt.*"))
            self.assertEqual(len(backups), 1)

    def test_config_sanitizes_invalid_fields_and_backs_up_corrupt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dxs_cfg_") as td:
            p = Path(td) / "config.json"
            p.write_text(
                json.dumps({
                    "font_scale": 99.0,
                    "theme": "neon-rainbow",
                    "bridge_port": -5,
                    "extra": "not-a-dict",
                    "game_dir": td,
                }),
                encoding="utf-8",
            )
            with mock.patch("dongxiuskin.core.config._detect_lol_game_dir", return_value=""):
                cfg = DongxiuSkinConfig.load(p)
            self.assertEqual(cfg.font_scale, 3.0)
            self.assertEqual(cfg.theme, "dark")
            self.assertEqual(cfg.bridge_port, 50000)
            self.assertEqual(cfg.extra, {})

            # 损坏 JSON 时自动备份并安全回退默认值
            p.write_text("{corrupt", encoding="utf-8")
            with mock.patch("dongxiuskin.core.config._detect_lol_game_dir", return_value=""):
                cfg2 = DongxiuSkinConfig.load(p)
            self.assertEqual(cfg2.bridge_port, 50000)
            self.assertTrue(list(Path(td).glob("config.json.corrupt.*")))


class TestLibraryHardening(unittest.TestCase):
    def test_load_index_blocks_path_traversal_and_recovers_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dxs_lib_") as td:
            root = Path(td) / "skins"
            root.mkdir()
            idx = Path(td) / "index.json"
            idx.write_text(
                json.dumps({
                    "skins": [
                        {"skin_id": 1001, "path": "Annie/test.fantome"},
                        {"skin_id": 9999, "path": "../../Windows/System32/evil.fantome"},
                    ]
                }),
                encoding="utf-8",
            )
            lib = DongxiuSkinLibrary(root, index_path=idx)
            loaded = lib.load_index()
            self.assertEqual([s["skin_id"] for s in loaded], [1001])
            with self.assertRaises(ValueError):
                lib._to_abs_path("../../outside.fantome")

            # 损坏索引文件自动备份并返回空列表，不抛异常
            idx.write_text("not-json", encoding="utf-8")
            self.assertEqual(lib.load_index(), [])
            self.assertTrue(list(Path(td).glob("index.json.corrupt.*")))


class TestLoggerHardening(unittest.TestCase):
    def test_log_rotation_and_tail_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dxs_log_") as td:
            log_path = Path(td) / "run.log"
            logger = DongxiuSkinLogger(log_path, max_bytes=200, backup_count=2)
            self.assertEqual(logger.tail(0), [])
            self.assertEqual(logger.tail(-5), [])
            for i in range(25):
                logger.info(f"payload-line-{i}-" + "x" * 20)
            self.assertTrue(log_path.exists())
            self.assertTrue((Path(td) / "run.log.1").exists())
            self.assertLessEqual(len(logger.tail(3)), 3)
            self.assertEqual(logger.tail(0), [])


class TestBridgeSecurityAndRfc6455(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="dxs_bridge_")
        self.logger = DongxiuSkinLogger(Path(self._td.name) / "bridge.log")
        self.port = _free_port()
        self.bridge = DongxiuSkinBridge(self.port, self.logger, lambda: {"ok": True})
        self.bridge.dongxiuskin_start()

    def tearDown(self) -> None:
        self.bridge.dongxiuskin_stop()
        self._td.cleanup()

    def _raw_http(self, req: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(req)
            s.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                data = s.recv(4096)
                if not data:
                    break
                chunks.append(data)
            return b"".join(chunks)

    def test_post_rejects_oversized_and_invalid_content_length(self) -> None:
        resp_bad = self._raw_http(
            b"POST /bridge/publish HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: abc\r\nConnection: close\r\n\r\n"
        )
        self.assertIn(b"400 ", resp_bad.splitlines()[0])

        huge = MAX_POST_BODY_BYTES + 1024
        resp_big = self._raw_http(
            f"POST /bridge/publish HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: {huge}\r\nConnection: close\r\n\r\n".encode()
        )
        self.assertIn(b"413 ", resp_big.splitlines()[0])

    def test_ws_upgrade_requires_key_and_pong_is_unmasked_rfc6455(self) -> None:
        resp_no_key = self._raw_http(
            b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
        )
        self.assertIn(b"400 ", resp_no_key.splitlines()[0])

        # 正常握手并发送 Masked Ping -> 服务端必须回 Unmasked Pong (0x8a, bit7=0)
        key = base64.b64encode(b"0123456789abcdef").decode()
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(
                f"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
            )
            header = s.recv(1024)
            self.assertIn(b"101 Switching Protocols", header)

            # 构造 Masked Ping frame, payload = b"hi"
            mask = b"\x11\x22\x33\x44"
            payload = b"hi"
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            s.sendall(bytes([0x89, 0x80 | len(payload)]) + mask + masked)

            pong = s.recv(64)
            self.assertGreaterEqual(len(pong), 4)
            self.assertEqual(pong[0], 0x8A)  # FIN + Pong
            self.assertEqual(pong[1] & 0x80, 0)  # RFC 6455: server frames MUST NOT be masked
            self.assertEqual(pong[1] & 0x7F, 2)
            self.assertEqual(pong[2:4], b"hi")

    def test_event_queue_is_bounded(self) -> None:
        for i in range(MAX_EVENT_QUEUE_SIZE + 50):
            self.bridge.publish("tick", {"i": i})
        self.assertLessEqual(self.bridge.events.qsize(), MAX_EVENT_QUEUE_SIZE)

    def test_ws_frame_size_limit_constant_enforced(self) -> None:
        # 发送声明超限长度的 WS 帧头应被立即拒绝断开
        key = base64.b64encode(b"fedcba9876543210").decode()
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(
                f"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
            )
            self.assertIn(b"101 Switching Protocols", s.recv(1024))
            oversized_header = bytes([0x81, 0x80 | 127]) + struct.pack(">Q", MAX_WS_FRAME_BYTES + 1)
            s.sendall(oversized_header)
            # 服务端断开连接，recv 返回空
            self.assertEqual(s.recv(64), b"")


class TestAppMalformedPayloads(unittest.TestCase):
    def test_malformed_skin_pick_payloads_do_not_raise(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dxs_app_") as td:
            cfg = DongxiuSkinConfig(
                skin_library=str(Path(td) / "skins"),
                game_dir=td,
                log_path=str(Path(td) / "run.log"),
            )
            app = DongxiuSkinApp(config=cfg)
            # 非法类型不应抛出未捕获异常
            app._dongxiuskin_on_bridge_event("skin-picked", {"skinId": "not-an-int"})
            app._dongxiuskin_on_bridge_event("skin-picked-by-name", {"name": "Annie", "championId": "bad"})


if __name__ == "__main__":
    unittest.main()
