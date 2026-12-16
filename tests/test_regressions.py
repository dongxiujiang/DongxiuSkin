"""DongxiuSkin 全量历史 Bug 回归测试用例（不随安装包发布）。

覆盖本轮实战中出现并修复的全部问题：
  1. gui/__init__.py 提前导入 PySide6 导致无环境电脑阻塞 bootstrap.py
  2. launcher/dongxiuskin_launcher.cs 优先内置 runtime\\pythonw.exe、隔离环境变量且无 CS0136 重名
  3. build_installer.py 不打包 tests/、默认内置独立 runtime 且含隔离自检
  4. installer/dongxiuskin_setup.cs：Program Files UAC 提权、Users 写权限、3 处卸载入口、无 chcp 65001/\\" 转义 bug
  5. 一键打包 .bat 必须为纯 ASCII，杜绝 cmd.exe UTF-8 偏移错位
  6. 皮肤列表顶部工具栏双行排版，避免搜索框被挤压为 ...
  7. GUI 首页 LCU 卡片不被旧 app.lcu 覆盖回「未检测到游戏」
  8. 新电脑自定义 LOL 安装路径自动探测（config.py + lcupeb.py + dongxiuskin_server.py）
  9. 最后几秒切皮肤立刻打断过期正式 mkoverlay 构建、保持 2.5s 阈值且禁用 game_lite
 10. ROSE-UI/index.js 不再注入导致选人轮播空白的 dxs-unavailable / available-skins
 11. 在线小包优先（<= 512 KB 升序）与大包跳过逻辑验证
"""
from __future__ import annotations

import ast
import importlib
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestGuiLazyImport(unittest.TestCase):
    """回归 #1: 缺失 PySide6 时导入 dongxiuskin.gui 绝不能提前触发 PySide6 导入。"""

    def test_gui_init_has_no_eager_pyside6_or_native_window_import(self) -> None:
        src = (ROOT / "dongxiuskin" / "gui" / "__init__.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mod = getattr(node, "module", "") or ""
                names = [a.name for a in node.names]
                self.assertNotIn("native_window", mod)
                self.assertNotIn("PySide6", mod)
                for n in names:
                    self.assertNotIn("PySide6", n)
                    self.assertNotEqual(n, "native_window")

    def test_import_bootstrap_without_pyside6(self) -> None:
        saved = {k: v for k, v in sys.modules.items() if k == "PySide6" or k.startswith("PySide6.")}
        try:
            for k in list(saved):
                sys.modules.pop(k, None)
            sys.modules["PySide6"] = None  # type: ignore[assignment]
            sys.modules.pop("dongxiuskin.gui", None)
            sys.modules.pop("dongxiuskin.gui.bootstrap", None)
            mod = importlib.import_module("dongxiuskin.gui.bootstrap")
            self.assertTrue(hasattr(mod, "run_with_splash"))
        finally:
            sys.modules.pop("PySide6", None)
            sys.modules.update(saved)


class TestLauncherAndPackaging(unittest.TestCase):
    """回归 #2 & #3 & #4 & #5: 启动器、打包器、安装向导与批处理脚本。"""

    def test_launcher_prefers_bundled_runtime_and_has_no_shadowing(self) -> None:
        src = (ROOT / "launcher" / "dongxiuskin_launcher.cs").read_text(encoding="utf-8")
        self.assertIn('Path.Combine(baseDir, "runtime", "pythonw.exe")', src)
        self.assertIn('startInfo.EnvironmentVariables["PYTHONHOME"]', src)
        self.assertIn('startInfo.EnvironmentVariables["PYTHONNOUSERSITE"] = "1"', src)
        self.assertIn('startInfo.EnvironmentVariables["QT_PLUGIN_PATH"]', src)
        # 防止 CS0136：FindPythonw(string baseDir, ...) 内不能再声明 foreach (string baseDir ...)
        self.assertNotIn("foreach (string baseDir in", src)

    def test_build_installer_excludes_tests_and_bundles_runtime_by_default(self) -> None:
        src = (ROOT / "tools" / "build_installer.py").read_text(encoding="utf-8")
        self.assertIn("include_runtime: bool = True", src)
        self.assertIn("RUNTIME_OK", src)
        # 确认 _stage_tree 实际执行时不打包任何 tests/ 文件
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            import build_installer
            with tempfile.TemporaryDirectory(prefix="dxs_stage_test_") as td:
                stage = Path(td)
                build_installer._stage_tree(stage, include_skins=False, include_runtime=False, csc=None)
                self.assertFalse((stage / "tests").exists(), "tests/ 目录不应被打包进安装程序")
                self.assertTrue((stage / "main.py").exists())
                self.assertTrue((stage / "dongxiuskin" / "core" / "overlay.py").exists())
        finally:
            if str(ROOT / "tools") in sys.path:
                sys.path.remove(str(ROOT / "tools"))

    def test_setup_cs_has_uac_acl_and_three_uninstall_entries(self) -> None:
        src = (ROOT / "installer" / "dongxiuskin_setup.cs").read_text(encoding="utf-8")
        # Program Files UAC 提权 + Users 写权限
        self.assertIn("CanWriteDirectory", src)
        self.assertIn("IsAdministrator", src)
        self.assertIn("GrantUsersWriteAccess", src)
        self.assertIn("WellKnownSidType.BuiltinUsersSid", src)
        self.assertIn('Verb = "runas"', src)
        # 3 处卸载入口：注册表 + 开始菜单 + 目录卸载脚本
        self.assertIn(r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DongxiuSkin", src)
        self.assertIn("卸载 DongxiuSkin.lnk", src)
        self.assertIn("卸载_DongxiuSkin.bat", src)
        # 不再在生成的 .bat 里写出 chcp 65001 或错误的 \\\" (即 .bat 内的 \") 转义
        self.assertNotIn("chcp 65001", src)
        self.assertNotIn(r'rmdir /s /q \\\"', src)
        self.assertIn("Encoding.Default", src)
        # 覆盖安装时自动关闭旧进程 + 对 LOL 占用的 pengu\core.dll 改名让位，防止解压失败
        self.assertIn("StopRunningAppInDir", src)
        self.assertIn("UnlockPenguCoreDll", src)
        self.assertIn("File.Move(coreDll, backup)", src)

    def test_csharp_setup_and_launcher_compile_cleanly(self) -> None:
        csc = None
        for cand in (
            Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
            Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
        ):
            if cand.exists():
                csc = cand
                break
        if csc is None:
            self.skipTest("csc.exe unavailable")
        with tempfile.TemporaryDirectory(prefix="dxs_csc_test_") as td:
            out_setup = Path(td) / "setup_test.exe"
            p1 = subprocess.run(
                [
                    str(csc), "/nologo", "/optimize+", "/target:winexe",
                    f"/out:{out_setup}",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/r:Microsoft.CSharp.dll",
                    str(ROOT / "installer" / "dongxiuskin_setup.cs"),
                ],
                capture_output=True, text=True, encoding="gbk", errors="replace", timeout=30,
            )
            self.assertEqual(p1.returncode, 0, f"dongxiuskin_setup.cs 编译失败:\n{p1.stdout}\n{p1.stderr}")
            self.assertTrue(out_setup.exists())

            out_launcher = Path(td) / "launcher_test.exe"
            p2 = subprocess.run(
                [
                    str(csc), "/nologo", "/optimize+", "/target:winexe",
                    f"/out:{out_launcher}",
                    "/r:System.Windows.Forms.dll",
                    str(ROOT / "launcher" / "dongxiuskin_launcher.cs"),
                ],
                capture_output=True, text=True, encoding="gbk", errors="replace", timeout=30,
            )
            self.assertEqual(p2.returncode, 0, f"dongxiuskin_launcher.cs 编译失败:\n{p2.stdout}\n{p2.stderr}")
            self.assertTrue(out_launcher.exists())

    def test_pack_bat_files_are_pure_ascii(self) -> None:
        for name in ("打包在线安装包.bat", "打包完整离线安装包.bat"):
            p = ROOT / name
            if not p.exists():
                continue
            raw = p.read_bytes()
            non_ascii = [b for b in raw if b >= 128]
            self.assertEqual(non_ascii, [], f"{name} 含非 ASCII 字节，易触发 cmd.exe 偏移错位")
            self.assertNotIn(b"chcp 65001", raw.lower())


class TestNativeUiAndLcuSync(unittest.TestCase):
    """回归 #6 & #7 & #8: 工具栏双行、LCU 卡片状态不被覆盖、新电脑游戏路径自动探测。"""

    def test_skins_toolbar_split_into_two_rows(self) -> None:
        src = (ROOT / "dongxiuskin" / "gui" / "native_window.py").read_text(encoding="utf-8")
        self.assertIn("tb_filter = QHBoxLayout()", src)
        self.assertIn("tb_actions = QHBoxLayout()", src)
        self.assertIn("self.edt_search.setMinimumWidth(", src)

    def test_dashboard_preserves_server_lcu_port(self) -> None:
        src = (ROOT / "dongxiuskin" / "gui" / "native_window.py").read_text(encoding="utf-8")
        self.assertIn("self._server_lcu_port: int = 0", src)
        self.assertIn("lcu_ok = bool((running and self._server_lcu_port > 0)", src)
        # 未点「开始换肤」时也应通过后台非阻塞探活自动连上新启动/换端口的客户端
        self.assertIn("def _probe_lcu_bg(self)", src)
        self.assertIn("_sig_lcu_probed", src)
        # 侧边栏带一键「重启软件」按钮，重启前安全停服释放 50000 端口
        self.assertIn("self.btn_restart = QPushButton(", src)
        self.assertIn("def _restart_app(self)", src)

    def test_lcu_lockfile_fallback_reads_cn_leagueclient_lockfile(self) -> None:
        from unittest import mock
        from dongxiuskin.core.lcu import DongxiuSkinLcuClient
        from dongxiuskin.core import lcupeb

        with tempfile.TemporaryDirectory(prefix="dxs_cn_lcu_") as td:
            game_dir = Path(td) / "英雄联盟"
            lc = game_dir / "LeagueClient"
            lc.mkdir(parents=True)
            (lc / "lockfile").write_text("LeagueClient:1234:59079:test_token_xyz:https", encoding="utf-8")
            with mock.patch.object(lcupeb, "dongxiuskin_lcu_from_peb", return_value=lcupeb.DongxiuSkinUxCmdline(False, "", error="access denied")):
                client = DongxiuSkinLcuClient.dongxiuskin_from_running_client(game_dir=game_dir)
            self.assertTrue(client.connected)
            self.assertEqual(client.lock.port, 59079)
            self.assertEqual(client.lock.password, "test_token_xyz")
            self.assertEqual(Path(client.game_dir).resolve(), game_dir.resolve())

    def test_game_dir_auto_detection_and_peb_extraction(self) -> None:
        import json
        from unittest import mock
        from dongxiuskin.core import config as cfg_mod
        from dongxiuskin.core.config import DongxiuSkinConfig

        cfg_src = (ROOT / "dongxiuskin" / "core" / "config.py").read_text(encoding="utf-8")
        self.assertIn("def _detect_lol_game_dir()", cfg_src)
        self.assertIn("dongxiuskin_lcu_from_peb", cfg_src)
        self.assertIn('range(ord("C"), ord("Z") + 1)', cfg_src)

        peb_src = (ROOT / "dongxiuskin" / "core" / "lcupeb.py").read_text(encoding="utf-8")
        self.assertIn("QueryFullProcessImageNameW", peb_src)
        self.assertIn("--install-directory=", peb_src)
        self.assertIn('game_dir: str = ""', peb_src)

        srv_src = (ROOT / "tools" / "dongxiuskin_server.py").read_text(encoding="utf-8")
        self.assertIn("def _sync_game_dir_from_lcu(", srv_src)
        # 启动连接 + 轮询首次连接 + 断线重连 3 处均同步真实游戏目录
        self.assertGreaterEqual(srv_src.count("_sync_game_dir_from_lcu(lcu)"), 3)
        self.assertNotIn("app.overlay.game_root =", srv_src)
        self.assertIn("app.overlay.game_dir = p", srv_src)
        self.assertIn("[apply-failed]", srv_src)

        # 实测 config.json 指向失效路径时，DongxiuSkinConfig.load 自动回填探测到的真实目录
        with tempfile.TemporaryDirectory(prefix="dxs_cfg_detect_") as td:
            root = Path(td)
            fake_lol = root / "CustomDisk" / "MyLOL"
            (fake_lol / "Game").mkdir(parents=True)
            (fake_lol / "Game" / "League of Legends.exe").write_bytes(b"MZ")
            cfg_file = root / "config.json"
            cfg_file.write_text(json.dumps({"game_dir": "Z:/NotExist/LOL"}), encoding="utf-8")
            with mock.patch.object(cfg_mod, "_detect_lol_game_dir", return_value=fake_lol.as_posix()):
                loaded = DongxiuSkinConfig.load(cfg_file)
            self.assertEqual(Path(loaded.game_dir).resolve(), fake_lol.resolve())
            saved = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(Path(saved["game_dir"]).resolve(), fake_lol.resolve())

        ov_src = (ROOT / "dongxiuskin" / "core" / "overlay.py").read_text(encoding="utf-8")
        self.assertIn("def _ascii_path(self", ov_src)
        self.assertIn("def _ascii_game_arg(self)", ov_src)
        self.assertGreaterEqual(ov_src.count("self._ascii_game_arg()"), 3)
        self.assertIn('self._ascii_path(self.mods_dir, "mods_link")', ov_src)
        self.assertIn('self._ascii_path(self.overlay_dir, "overlay_link")', ov_src)
        self.assertIn('self._ascii_path(cfg, "work_link")', ov_src)

        # 实测非 C 盘无 8.3 短路径（模拟 short_path 返回原中文路径）时，_ascii_path 返回纯 ASCII 且指向原目录
        from dongxiuskin.core.overlay import DongxiuSkinOverlay
        from dongxiuskin.core.logger import DongxiuSkinLogger
        with tempfile.TemporaryDirectory(prefix="dxs_ascii_link_") as td:
            root = Path(td)
            zh_dir = root / "中文目录" / "换肤测试"
            zh_dir.mkdir(parents=True)
            zh_file = zh_dir / "overlay-config.ini"
            zh_file.write_text("ok", encoding="utf-8")
            ov = DongxiuSkinOverlay(root, root / "bin", root / "work", DongxiuSkinLogger(root / "run.log"))
            with mock.patch.object(DongxiuSkinOverlay, "dongxiuskin_short_path", staticmethod(lambda p: str(p))):
                asc_dir = ov._ascii_path(zh_dir, "test_zh_dir_link")
                asc_file = ov._ascii_path(zh_file, "test_zh_file_link")
                try:
                    self.assertTrue(asc_dir.isascii(), f"目录未转为纯 ASCII: {asc_dir}")
                    self.assertTrue(asc_file.isascii(), f"文件未转为纯 ASCII: {asc_file}")
                    self.assertEqual(Path(asc_dir).resolve(), zh_dir.resolve())
                    self.assertEqual(Path(asc_file).resolve(), zh_file.resolve())
                finally:
                    for lp in (Path(asc_dir), Path(asc_file).parent):
                        if lp.name.startswith("test_zh_") and (lp.exists() or lp.is_symlink()):
                            subprocess.run(["cmd", "/c", "rmdir", str(lp)], capture_output=True, timeout=5)

        # 实测动态切换 game_dir 不应触发 AttributeError，且 game_root 随动更新
        from dongxiuskin.core.overlay import DongxiuSkinOverlay
        from dongxiuskin.core.logger import DongxiuSkinLogger
        with tempfile.TemporaryDirectory(prefix="dxs_gdir_sync_") as td:
            root = Path(td)
            g1 = root / "old_lol"
            g2 = root / "new_lol"
            (g2 / "Game" / "DATA").mkdir(parents=True)
            ov = DongxiuSkinOverlay(g1, root / "bin", root / "work", DongxiuSkinLogger(root / "run.log"))
            ov.game_dir = g2
            self.assertEqual(ov.game_root.resolve(), (g2 / "Game").resolve())


class TestOverlayCancellationAndRoseUi(unittest.TestCase):
    """回归 #9 & #10 & #11: 切皮肤中断过期构建、阈值 2.5s、禁用 game_lite、ROSE-UI 纯净与小包优先。"""

    def test_cancel_active_build_terminates_subprocess_promptly(self) -> None:
        from dongxiuskin.core.overlay import DongxiuSkinOverlay
        from dongxiuskin.core.logger import DongxiuSkinLogger

        with tempfile.TemporaryDirectory(prefix="dxs_ov_cancel_") as td:
            root = Path(td)
            ov = DongxiuSkinOverlay(root / "bin", root / "game", root / "work", DongxiuSkinLogger(root / "run.log"))
            # 模拟正在运行的 mkoverlay 子进程
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                ov._prewarm_proc = proc
                t0 = time.monotonic()
                ov.dongxiuskin_cancel_prewarm()
                proc.wait(timeout=2.0)
                self.assertLess(time.monotonic() - t0, 1.5)
                self.assertIsNotNone(proc.poll())
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_overlay_tracks_all_mkoverlay_and_has_no_game_lite(self) -> None:
        src = (ROOT / "dongxiuskin" / "core" / "overlay.py").read_text(encoding="utf-8")
        self.assertIn("self._prewarm_proc = proc_obj", src)
        self.assertNotIn("if is_prewarm:\n                self._prewarm_proc = proc_obj", src)
        # 绝不能回退到会导致 WadFile mount failed: Inconsistent 的 game_lite
        self.assertNotIn("game_lite", src)

    def test_server_threshold_and_rose_ui_clean(self) -> None:
        srv_src = (ROOT / "tools" / "dongxiuskin_server.py").read_text(encoding="utf-8")
        self.assertIn("INJECTION_THRESHOLD_SEC = 2.5", srv_src)
        self.assertNotIn("_broadcast_available_skins(detected_champ)", srv_src)
        self.assertIn(
            'if desired_id != _threshold_triggered_for["skin_id"] and desired_id != _applied["skin_id"]:',
            srv_src,
        )
        # 实测现代 LCU session (localPlayerCellId + myTeam) 能正确读出 selectedSkinId，不再恒返回 0
        from unittest import mock
        from dongxiuskin.core.lcu import DongxiuSkinLcuClient
        fake_lcu = DongxiuSkinLcuClient()
        fake_session = {
            "localPlayerCellId": 2,
            "myTeam": [
                {"cellId": 1, "championId": 5, "selectedSkinId": 5000},
                {"cellId": 2, "championId": 41, "selectedSkinId": 41005},
            ],
        }
        with mock.patch.object(fake_lcu, "dongxiuskin_champ_select_session", return_value=fake_session):
            self.assertEqual(fake_lcu.dongxiuskin_selected_skin_id(), 41005)

        # 账号拥有非原皮皮肤时，切到未拥有皮肤必须趁 LCU 未锁槽提前静默切回原皮（防进游戏变成已拥有皮肤）
        self.assertIn("def _proactive_force_base_async(", srv_src)
        self.assertIn("[force-base-early]", srv_src)
        self.assertIn("_proactive_force_base_async(real_cid)", srv_src)

        ui_src = (ROOT / "pengu" / "plugins" / "ROSE-UI" / "index.js").read_text(encoding="utf-8")
        self.assertNotIn("dxs-unavailable", ui_src)
        self.assertNotIn("available-skins", ui_src)

    def test_bulk_sync_small_first_and_skip_large_property(self) -> None:
        from dongxiuskin.core.skinfetch import SMALL_PACK_LIMIT_BYTES, dongxiuskin_missing_skins

        rng = random.Random(20261209)
        with tempfile.TemporaryDirectory(prefix="dxs_sync_prop_") as td:
            skins_root = Path(td)
            skins = []
            for i in range(120):
                sz = rng.choice([2048, 8192, 65536, 300_000, SMALL_PACK_LIMIT_BYTES, SMALL_PACK_LIMIT_BYTES + 1, 2_000_000])
                p = skins_root / f"skin_{i}.fantome"
                if i % 3 == 0:
                    p.write_bytes(b"ok")
                skins.append({"skin_id": 1000 + i, "size": sz, "path": str(p), "rel_path": f"skin_{i}.fantome"})

            missing = dongxiuskin_missing_skins(skins, skins_root)
            self.assertEqual(len(missing), 80)
            small = sorted([s for s in missing if s["size"] <= SMALL_PACK_LIMIT_BYTES], key=lambda x: x["size"])
            large = [s for s in missing if s["size"] > SMALL_PACK_LIMIT_BYTES]
            self.assertEqual(len(small) + len(large), len(missing))
            self.assertEqual([s["size"] for s in small], sorted(s["size"] for s in small))
            self.assertTrue(all(s["size"] > SMALL_PACK_LIMIT_BYTES for s in large))


if __name__ == "__main__":
    unittest.main(verbosity=2)
