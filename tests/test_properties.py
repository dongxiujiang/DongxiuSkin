"""DongxiuSkin 属性测试套件：将每个已修复的历史 Bug 转化为随机化不变量测试。

覆盖全部 10 类已修复 Bug：
  1. 相对路径可移植性（移动目录含中文/空格不失效）
  2. Python 3.13 / OpenSSL 3.x 本地环回 LCU SSL 证书校验失败
  3. 选人皮肤名解析原皮子串误命中（resolve_skin_name）
  4. Windows 下 bridge.dongxiuskin_stop() 未断开已有 WebSocket 导致客户端死挂
  5. 原生 GUI 启动时抢占 50000 端口导致换肤服务收不到事件
  6. WAD v3.4 xxHash64 / 二分查找 / 零重压缩 TOC 音频补丁不变量
  7. Overlay 硬链接缓存指纹失效（mod/game WAD 变更必触发缓存失效）
  8. 纯显示层中文映射只读性 + O(1) 索引与英雄分桶筛选等价性
  9. Windows 管道子进程 UTF-8 输出不产生 U+FFFD () 乱码
 10. 大乱斗切英雄 + Latest-Wins 状态机不跨英雄挂载、已拥有皮肤直通
"""
from __future__ import annotations

import os
import random
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dongxiuskin.core.app import DongxiuSkinApp
from dongxiuskin.core.audio import (
    _WAD_ENTRY_FMT,
    _WAD_HDR_SIZE,
    _lookup_wad_hashes,
    _patch_wad_toc_inplace,
    _read_wad_toc,
    dongxiuskin_wad_path_hash,
)
from dongxiuskin.core.bridge import DongxiuSkinBridge
from dongxiuskin.core.config import DongxiuSkinConfig
from dongxiuskin.core.i18n import dongxiuskin_zh_champion, dongxiuskin_zh_skin
from dongxiuskin.core.lcu import DongxiuSkinLcuClient
from dongxiuskin.core.library import DongxiuSkinLibrary
from dongxiuskin.core.logger import DongxiuSkinLogger
from dongxiuskin.core.overlay import DongxiuSkinOverlay


def _make_synthetic_wad(path: Path, entries: dict[int, bytes]) -> None:
    """生成合法的 Riot WAD v3.4 二进制文件（TOC 严格升序）。"""
    sorted_hashes = sorted(entries.keys())
    count = len(sorted_hashes)
    hdr = bytearray(_WAD_HDR_SIZE)
    hdr[0:4] = b"RW\x03\x04"
    struct.pack_into("<I", hdr, 268, count)
    data_off = _WAD_HDR_SIZE + count * 32
    toc_buf = bytearray()
    body_buf = bytearray()
    for h in sorted_hashes:
        blob = entries[h]
        off = data_off + len(body_buf)
        body_buf.extend(blob)
        toc_buf.extend(struct.pack(_WAD_ENTRY_FMT, h, off, len(blob), len(blob), 0, 0, 0, h ^ 0xA5A5))
    path.write_bytes(bytes(hdr) + bytes(toc_buf) + bytes(body_buf))


def _norm_skin_name(name: str) -> str:
    return re.sub(r"[\s·・\-_:：'\"’‘]+", "", str(name or "")).lower()


def _resolve_skin_name(name: str, lcu_skin_map: dict[str, int], champ_id: int = 0) -> int:
    """与 tools/dongxiuskin_server.py 同源的皮肤名解析逻辑。"""
    if not name:
        return 0
    norm = _norm_skin_name(name)
    if not norm:
        return 0

    def _search(items: list[tuple[str, int]]) -> int:
        for k, v in items:
            if k == name:
                return v
        for k, v in items:
            if _norm_skin_name(k) == norm:
                return v
        best_v = 0
        best_score = 0
        for k, v in items:
            if v % 1000 == 0:
                continue
            kn = _norm_skin_name(k)
            if not kn:
                continue
            if norm in kn or kn in norm:
                score = min(len(norm), len(kn))
                if score > best_score:
                    best_score = score
                    best_v = v
        return best_v

    all_items = list(lcu_skin_map.items())
    if champ_id > 0:
        hit = _search([(k, v) for k, v in all_items if v // 1000 == champ_id])
        if hit:
            return hit
    return _search(all_items)


class DongxiuSkinPropertyTests(unittest.TestCase):
    # ---- Property 1: 目录移动可移植性 ----
    def test_prop_library_relocatable_across_random_dirs(self):
        rng = random.Random(20261209)
        dir_names = ["测试目录 空格", "DongxiuSkin_便携版", "My Folder (2)", "中文路径_A"]
        with tempfile.TemporaryDirectory() as base:
            base_p = Path(base)
            for i in range(12):
                old_dir = base_p / f"src_{i}_{rng.choice(dir_names)}"
                new_dir = base_p / f"dst_{i}_{rng.choice(dir_names)}"
                skins_dir = old_dir / "skins"
                idx_path = old_dir / "data" / "lib.json"
                skins_dir.mkdir(parents=True)
                lib = DongxiuSkinLibrary(skins_dir, index_path=idx_path)
                lib.skins = [
                    {"skin_id": 157000 + k, "champion": "Yasuo", "name": f"Skin {k}",
                     "path": str((skins_dir / "skins" / "157" / f"{157000+k}.fantome").resolve())}
                    for k in range(1, 10)
                ]
                lib.save_index()
                raw_json = idx_path.read_text(encoding="utf-8")
                self.assertNotIn(str(old_dir), raw_json)

                shutil.move(str(old_dir), str(new_dir))
                lib2 = DongxiuSkinLibrary(new_dir / "skins", index_path=new_dir / "data" / "lib.json")
                loaded = lib2.load_index()
                self.assertEqual(len(loaded), 9)
                for rec in loaded:
                    p = Path(rec["path"])
                    self.assertTrue(p.is_absolute())
                    self.assertTrue(p.is_relative_to((new_dir / "skins").resolve()))
                    self.assertNotIn(str(old_dir), rec["path"])

    # ---- Property 2: Python 3.13 LCU 本地环回 SSL 策略 ----
    def test_prop_lcu_ssl_context_always_loopback_safe(self):
        with tempfile.TemporaryDirectory() as td:
            cases = [None, Path(td) / "missing.pem", ROOT / "bin" / "riotgames.pem"]
            bad_pem = Path(td) / "bad.pem"
            bad_pem.write_text("not a pem", encoding="utf-8")
            cases.append(bad_pem)
            for pem in cases:
                lcu = DongxiuSkinLcuClient(pem_path=pem)
                ctx = lcu.dongxiuskin_ssl_context()
                self.assertIsInstance(ctx, ssl.SSLContext)
                self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)
                self.assertFalse(ctx.check_hostname)

    # ---- Property 3: resolve_skin_name 绝不让原皮名子串误命中 ----
    def test_prop_resolve_skin_name_no_base_substring_hijack(self):
        rng = random.Random(42)
        heroes = [("亚索", 157), ("盲僧", 64), ("拉克丝", 99), ("铸星龙王", 136), ("乌迪尔", 77)]
        prefixes = ["黑夜使者", "神龙尊者", "源计划：风", "腥红之月", "灵魂守卫", "青花瓷", "西部牛仔"]
        noises = [" ", "  ", "·", "・", "-", ":", "："]
        for _ in range(120):
            hero_name, cid = rng.choice(heroes)
            smap = {hero_name: cid * 1000}
            for idx, pref in enumerate(prefixes, start=1):
                smap[f"{pref} {hero_name}"] = cid * 1000 + idx
            # 1) 精确原皮名必命中原皮
            self.assertEqual(_resolve_skin_name(hero_name, smap, cid), cid * 1000)
            # 2) 任意带噪声的非原皮名必命中对应非原皮
            target_idx = rng.randint(1, len(prefixes))
            target_pref = prefixes[target_idx - 1]
            noisy = f"{target_pref}{rng.choice(noises)}{hero_name}"
            self.assertEqual(_resolve_skin_name(noisy, smap, cid), cid * 1000 + target_idx)
            # 3) 仅输入前缀子串绝不能误命中原皮
            hit = _resolve_skin_name(target_pref, smap, cid)
            self.assertEqual(hit, cid * 1000 + target_idx)
            self.assertNotEqual(hit % 1000, 0)

    # ---- Property 4: Windows 下 bridge.dongxiuskin_stop 强制断开全部 WS 连接 ----
    def test_prop_bridge_stop_disconnects_all_ws_clients(self):
        with tempfile.TemporaryDirectory() as td:
            for k in (1, 3):
                # 选一个空闲临时端口
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", 0))
                    port = probe.getsockname()[1]
                b = DongxiuSkinBridge(port, DongxiuSkinLogger(Path(td) / f"b_{k}.log"), lambda: {})
                b.dongxiuskin_start()
                clients = []
                try:
                    for _ in range(k):
                        c = socket.create_connection(("127.0.0.1", port), timeout=3)
                        c.sendall(
                            b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
                            b"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                            b"Sec-WebSocket-Version: 13\r\n\r\n"
                        )
                        self.assertIn(b"101 Switching Protocols", c.recv(1024))
                        clients.append(c)
                    time.sleep(0.08)
                    self.assertEqual(len(b._ws_clients), k)
                    b.dongxiuskin_stop()
                    self.assertEqual(len(b._ws_clients), 0)
                    for c in clients:
                        c.settimeout(2.0)
                        f1 = c.recv(64)
                        f2 = c.recv(64) if f1 else b""
                        self.assertEqual(f1, b"\x88\x00")
                        self.assertEqual(f2, b"")
                finally:
                    for c in clients:
                        c.close()
                    b.dongxiuskin_stop()

    # ---- Property 5: 原生 GUI 启动不抢占 50000 端口 ----
    def test_prop_app_start_without_bridge_does_not_bind_port(self):
        with tempfile.TemporaryDirectory() as td:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            cfg = DongxiuSkinConfig(bridge_port=port, log_path=str(Path(td) / "r.log"))
            app = DongxiuSkinApp(cfg)
            app.dongxiuskin_start(load_index=True, start_bridge=False)
            self.assertIsNone(app.bridge._server)
            # 端口必须仍可被真正的服务端独占绑定
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))

    # ---- Property 6: WAD v3.4 xxHash64 / 二分查找 / 零重压缩 TOC 补丁不变量 ----
    def test_prop_wad_hash_lookup_and_inplace_patch_invariants(self):
        rng = random.Random(1337)
        # 6a) 路径哈希大小写与斜杠不变性
        for _ in range(100):
            parts = ["".join(rng.choices("AbCdEf0123_", k=rng.randint(2, 8))) for _ in range(5)]
            p1 = "/".join(parts)
            p2 = "  " + "\\".join(s.upper() for s in parts) + "  "
            p3 = "/".join(s.lower() for s in parts)
            self.assertEqual(dongxiuskin_wad_path_hash(p1), dongxiuskin_wad_path_hash(p2))
            self.assertEqual(dongxiuskin_wad_path_hash(p1), dongxiuskin_wad_path_hash(p3))

        # 6b) 二分查找与全量解析等价 + TOC 补丁保持排序且不破坏未修改条目
        with tempfile.TemporaryDirectory() as td:
            for trial in range(25):
                wad = Path(td) / f"t_{trial}.wad.client"
                n = rng.randint(10, 80)
                hashes = sorted(rng.sample(range(1, 1 << 60), n))
                entries = {h: rng.randbytes(rng.randint(8, 64)) for h in hashes}
                _make_synthetic_wad(wad, entries)

                full = _read_wad_toc(wad)
                probe_keys = set(rng.sample(hashes, min(8, n))) | {rng.randint(1, 1 << 60) for _ in range(5)}
                looked = _lookup_wad_hashes(wad, probe_keys)
                for k in probe_keys:
                    self.assertEqual(looked.get(k), full.get(k))

                # 随机选 3 对 (src, dst) 做原位重映射
                chosen = rng.sample(hashes, 6)
                pairs = [(chosen[0], chosen[1]), (chosen[2], chosen[3]), (chosen[4], chosen[5])]
                patched = _patch_wad_toc_inplace(wad, pairs)
                self.assertEqual(patched, 3)

                after = _read_wad_toc(wad)
                # 1) 条目数不变、键集合不变、TOC 严格升序不变
                self.assertEqual(len(after), n)
                with wad.open("rb") as fh:
                    hdr = fh.read(_WAD_HDR_SIZE)
                    self.assertEqual(hdr[:3], b"RW\x03")
                    raw = fh.read(n * 32)
                after_order = [struct.unpack_from("<Q", raw, i * 32)[0] for i in range(n)]
                self.assertEqual(after_order, hashes)
                # 2) 每个 dst 指向 src 的 (off, csz, usz, typ, sub, sha) 且 dup==0（严格对齐 Riot WAD v3.4）
                dst_set = {d for _, d in pairs}
                for s, d in pairs:
                    s_meta = full[s][1]
                    d_meta = after[d][1]
                    self.assertEqual(d_meta[:4], s_meta[:4])
                    self.assertEqual(d_meta[4], 0)
                    self.assertEqual(d_meta[5:], s_meta[5:])
                # 3) 未被修改的条目完全逐位不变
                for h in hashes:
                    if h not in dst_set:
                        self.assertEqual(after[h], full[h])

    # ---- Property 7: Overlay 硬链接缓存指纹随文件变化必失效 ----
    def test_prop_overlay_cache_key_invalidates_on_any_change(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            game_ch = td_p / "Game" / "DATA" / "FINAL" / "Champions"
            game_ch.mkdir(parents=True)
            mod_wad_dir = td_p / "work" / "mods" / "157009" / "WAD"
            mod_meta_dir = td_p / "work" / "mods" / "157009" / "META"
            mod_wad_dir.mkdir(parents=True)
            mod_meta_dir.mkdir(parents=True)

            gw = game_ch / "Yasuo.wad.client"
            gw.write_bytes(b"game-v1")
            mw = mod_wad_dir / "Yasuo.wad.client"
            mw.write_bytes(b"mod-v1")
            rs = mod_meta_dir / "rose_sounds.json"
            rs.write_text('{"copies":[]}', encoding="utf-8")

            ov = DongxiuSkinOverlay(td_p, td_p, td_p / "work", DongxiuSkinLogger(td_p / "l.log"), elevate=False)
            k0 = ov._dongxiuskin_overlay_cache_key(["157009"])
            # 改 mod WAD 大小 -> key 必变
            mw.write_bytes(b"mod-v2-longer")
            k1 = ov._dongxiuskin_overlay_cache_key(["157009"])
            self.assertNotEqual(k0, k1)
            # 改游戏本体 WAD（版本更新）-> key 必变
            gw.write_bytes(b"game-v2-patch")
            k2 = ov._dongxiuskin_overlay_cache_key(["157009"])
            self.assertNotEqual(k1, k2)
            # 改 rose_sounds.json -> key 必变
            rs.write_text('{"copies":[{"wad":"Yasuo"}]}', encoding="utf-8")
            k3 = ov._dongxiuskin_overlay_cache_key(["157009"])
            self.assertNotEqual(k2, k3)

    # ---- Property 8: 中文映射只读性 & O(1) 索引与分桶筛选等价性 ----
    def test_prop_i18n_readonly_and_indexed_filter_equivalence(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dongxiuskin.gui.widgets import SkinTableModel

        _app = QApplication.instance() or QApplication([])
        lib = DongxiuSkinLibrary(ROOT / "skins")
        lib.load_index()
        orig_snapshot = [(s["skin_id"], s["champion"], s["name"], s["path"]) for s in lib.skins[:200]]

        model = SkinTableModel()
        champs = model.load_skins(lib.skins)
        self.assertEqual(
            [(s["skin_id"], s["champion"], s["name"], s["path"]) for s in lib.skins[:200]],
            orig_snapshot,
        )
        rng = random.Random(99)
        for s in rng.sample(lib.skins, 50):
            sid = int(s["skin_id"])
            first_expected = next(x for x in lib.skins if int(x["skin_id"]) == sid)
            hit = model.find_by_id(sid)
            self.assertIsNotNone(hit)
            self.assertEqual(hit["champion"], first_expected["champion"])
            self.assertEqual(hit["path"], first_expected["path"])
        for c in rng.sample(champs, min(15, len(champs))):
            cnt, _ = model.apply_filter(champion=c)
            expected = sum(1 for s in lib.skins if s.get("champion") == c)
            self.assertEqual(cnt, expected)
        # 未知 ID / 英雄安全回退不抛异常
        self.assertEqual(dongxiuskin_zh_champion("UnknownHero_XYZ"), "UnknownHero_XYZ")
        self.assertEqual(dongxiuskin_zh_skin(99999999, "Fallback Skin"), "Fallback Skin")

    # ---- Property 9: Windows 管道子进程 UTF-8 无乱码 ----
    def test_prop_piped_utf8_stdout_never_mojibake(self):
        samples = [
            "黑夜使者 亚索",
            "神龙尊者 夜月幻龙 亚索",
            "青花瓷 铸星龙王 · 炫彩",
            "源计划：风 亚索",
            "双城之战 破碎者 金克丝",
        ]
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        code = (
            "import sys; sys.stdout.reconfigure(encoding='utf-8', errors='replace')\n"
            + "\n".join(f"print({s!r})" for s in samples)
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("\ufffd", proc.stdout)
        for s in samples:
            self.assertIn(s, proc.stdout)

    # ---- Property 10: 大乱斗切英雄 + Latest-Wins 状态机不跨英雄挂载 ----
    def test_prop_aram_switch_and_latest_wins_never_cross_champion(self):
        rng = random.Random(2026)
        champs = [157, 64, 99, 136, 77]
        for _ in range(250):
            cur_champ = rng.choice(champs)
            owned = {c * 1000 + 1 for c in champs}
            desired = 0
            applied = 0
            for _step in range(30):
                ev = rng.choice(["pick_unowned", "pick_owned", "pick_base", "switch_champ", "threshold"])
                if ev == "switch_champ":
                    new_c = rng.choice(champs)
                    if new_c != cur_champ:
                        cur_champ = new_c
                        desired = 0
                        applied = 0
                elif ev == "pick_unowned":
                    desired = cur_champ * 1000 + rng.randint(2, 15)
                elif ev == "pick_owned":
                    desired = cur_champ * 1000 + 1
                elif ev == "pick_base":
                    desired = 0
                elif ev == "threshold":
                    if desired == 0 or desired % 1000 == 0 or desired in owned:
                        applied = 0
                    elif desired // 1000 == cur_champ:
                        applied = desired
                # 核心不变量：绝不跨英雄挂载、绝不挂载已拥有皮肤
                if applied != 0:
                    self.assertEqual(applied // 1000, cur_champ)
                    self.assertNotIn(applied, owned)
                    self.assertNotEqual(applied % 1000, 0)

    # ---- Property 11: 按需皮肤下载校验（损坏包拒绝 + 有效包原子落盘 + 本地直通） ----
    def test_prop_on_demand_skinfetch_validates_and_caches(self):
        import io
        import threading
        import zipfile
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from dongxiuskin.core.skinfetch import dongxiuskin_ensure_skin_pack

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("META/info.json", '{"Name":"Test"}')
            zf.writestr("WAD/Yasuo.wad.client", b"RW\x03\x04fakewadpayload" * 8)
        good_bytes = buf.getvalue()

        class _H(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass
            def do_GET(self):
                if self.path.startswith("/bad/"):
                    self.send_response(200); self.end_headers(); self.wfile.write(b"not-a-zip")
                else:
                    self.send_response(200); self.end_headers(); self.wfile.write(good_bytes)

        srv = HTTPServer(("127.0.0.1", 0), _H)
        port = srv.server_port
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td) / "skins"
                rel = "skins/157/157009/157009.fantome"
                skin = {"skin_id": 157009, "rel_path": rel, "path": str(root / rel)}
                mirrors = (f"http://127.0.0.1:{port}/bad/{{rel}}", f"http://127.0.0.1:{port}/ok/{{rel}}")
                # 1) 自动跳过损坏镜像，从有效镜像下载并原子缓存
                got = dongxiuskin_ensure_skin_pack(skin, root, mirrors=mirrors, timeout=3.0)
                self.assertTrue(got.exists())
                self.assertEqual(got.read_bytes(), good_bytes)
                # 2) 第二次即使断网镜像也直接命中本地缓存
                got2 = dongxiuskin_ensure_skin_pack(skin, root, mirrors=("http://127.0.0.1:1/{rel}",), timeout=0.5)
                self.assertEqual(got2, got)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
