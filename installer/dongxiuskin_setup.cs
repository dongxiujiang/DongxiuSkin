using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace DongxiuSkinSetup
{
    static class Program
    {
        private static readonly byte[] MAGIC = Encoding.ASCII.GetBytes("DXSINST1");

        internal struct PayloadInfo
        {
            public long Offset;
            public long Length;
        }

        internal static bool ReadPayloadFooter(string exePath, out PayloadInfo info)
        {
            info = new PayloadInfo();
            using (var fs = new FileStream(exePath, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                if (fs.Length < 24) return false;
                fs.Seek(-24, SeekOrigin.End);
                byte[] footer = new byte[24];
                if (fs.Read(footer, 0, 24) != 24) return false;
                for (int i = 0; i < 8; i++)
                    if (footer[i] != MAGIC[i]) return false;
                info.Offset = BitConverter.ToInt64(footer, 8);
                info.Length = BitConverter.ToInt64(footer, 16);
                return info.Offset > 0 && info.Length > 0 && (info.Offset + info.Length + 24 <= fs.Length);
            }
        }

        internal static bool IsAdministrator()
        {
            try
            {
                using (var id = WindowsIdentity.GetCurrent())
                {
                    var principal = new WindowsPrincipal(id);
                    return principal.IsInRole(WindowsBuiltInRole.Administrator);
                }
            }
            catch { return false; }
        }

        internal static bool CanWriteDirectory(string targetDir)
        {
            try
            {
                string dir = targetDir.TrimEnd('\\');
                bool existed = Directory.Exists(dir);
                if (!existed) Directory.CreateDirectory(dir);
                string probe = Path.Combine(dir, ".dxs_perm_test_" + Guid.NewGuid().ToString("N"));
                File.WriteAllText(probe, "ok");
                File.Delete(probe);
                if (!existed)
                {
                    try { Directory.Delete(dir, false); } catch { }
                }
                return true;
            }
            catch { return false; }
        }

        internal static void GrantUsersWriteAccess(string targetDir)
        {
            try
            {
                if (!IsAdministrator() || !Directory.Exists(targetDir)) return;
                var sec = Directory.GetAccessControl(targetDir);
                var usersSid = new SecurityIdentifier(WellKnownSidType.BuiltinUsersSid, null);
                var rule = new FileSystemAccessRule(
                    usersSid,
                    FileSystemRights.Modify,
                    InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit,
                    PropagationFlags.None,
                    AccessControlType.Allow);
                sec.AddAccessRule(rule);
                Directory.SetAccessControl(targetDir, sec);
            }
            catch { }
        }

        internal static bool StopRunningAppInDir(string targetDir)
        {
            // 返回 true 表示已全部关闭（或无占用进程）；返回 false 表示仍有提权进程无法以当前权限关闭
            bool blockedByPrivilege = false;
            try
            {
                string prefix = targetDir.TrimEnd('\\') + "\\";
                foreach (string name in new[] { "dongxiuskin", "pythonw", "python", "mod-tools" })
                {
                    foreach (var p in Process.GetProcessesByName(name))
                    {
                        try
                        {
                            string fn = "";
                            try { fn = p.MainModule != null ? p.MainModule.FileName : ""; }
                            catch (Win32Exception)
                            {
                                // 目标进程以管理员身份运行、当前安装器未提权时，读 MainModule 会报 Access denied
                                if (name == "pythonw" || name == "python" || name == "dongxiuskin")
                                    blockedByPrivilege = true;
                                continue;
                            }
                            if (name == "dongxiuskin" || fn.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                            {
                                p.Kill();
                                p.WaitForExit(2000);
                            }
                        }
                        catch (Win32Exception) { blockedByPrivilege = true; }
                        catch { }
                        finally { try { p.Dispose(); } catch { } }
                    }
                }
            }
            catch { }
            return !blockedByPrivilege;
        }

        internal static bool IsRuntimeLocked(string targetDir)
        {
            string pyw = Path.Combine(targetDir.TrimEnd('\\'), "runtime", "pythonw.exe");
            if (!File.Exists(pyw)) return false;
            try
            {
                using (var fs = new FileStream(pyw, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                {
                    return false;
                }
            }
            catch { return true; }
        }

        internal static void UnlockPenguCoreDll(string targetDir)
        {
            // LeagueClientUx.exe 运行时会锁定 pengu\core.dll 禁止覆盖，但 Windows 允许对占用中的 DLL 改名让位
            try
            {
                string penguDir = Path.Combine(targetDir.TrimEnd('\\'), "pengu");
                if (!Directory.Exists(penguDir)) return;
                // 先顺手清理上次残留且已释放的 .old 文件
                foreach (string old in Directory.GetFiles(penguDir, "core.dll.old*"))
                {
                    try { File.Delete(old); } catch { }
                }
                string coreDll = Path.Combine(penguDir, "core.dll");
                if (File.Exists(coreDll))
                {
                    string backup = Path.Combine(penguDir, "core.dll.old." + DateTime.Now.Ticks);
                    try { File.Move(coreDll, backup); } catch { }
                }
            }
            catch { }
        }

        internal static bool IsExistingInstallDir(string dir)
        {
            try
            {
                if (string.IsNullOrWhiteSpace(dir)) return false;
                string clean = dir.Trim().TrimEnd('\\');
                if (!Directory.Exists(clean)) return false;
                return File.Exists(Path.Combine(clean, "dongxiuskin.exe"))
                    || File.Exists(Path.Combine(clean, "main.py"));
            }
            catch { return false; }
        }

        private static string ResolveShortcutDir(string lnkPath)
        {
            try
            {
                if (!File.Exists(lnkPath)) return null;
                Type t = Type.GetTypeFromProgID("WScript.Shell");
                if (t == null) return null;
                dynamic shell = Activator.CreateInstance(t);
                dynamic sc = shell.CreateShortcut(lnkPath);
                string workDir = sc.WorkingDirectory as string;
                if (IsExistingInstallDir(workDir)) return workDir.Trim().TrimEnd('\\');
                string target = sc.TargetPath as string;
                if (!string.IsNullOrWhiteSpace(target))
                {
                    string parent = Path.GetDirectoryName(target);
                    if (IsExistingInstallDir(parent)) return parent.Trim().TrimEnd('\\');
                }
            }
            catch { }
            return null;
        }

        internal static string DetectPreviousInstallDir()
        {
            // 1) 注册表卸载项（HKCU 优先，兜底 HKLM）
            const string keyPath = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\DongxiuSkin";
            foreach (RegistryKey root in new[] { Registry.CurrentUser, Registry.LocalMachine })
            {
                try
                {
                    using (RegistryKey key = root.OpenSubKey(keyPath))
                    {
                        if (key != null)
                        {
                            string loc = key.GetValue("InstallLocation") as string;
                            if (IsExistingInstallDir(loc)) return loc.Trim().TrimEnd('\\');
                        }
                    }
                }
                catch { }
            }

            // 2) 正在运行的 dongxiuskin.exe 进程所在目录
            try
            {
                foreach (var p in Process.GetProcessesByName("dongxiuskin"))
                {
                    try
                    {
                        string fn = p.MainModule != null ? p.MainModule.FileName : "";
                        string parent = !string.IsNullOrEmpty(fn) ? Path.GetDirectoryName(fn) : "";
                        if (IsExistingInstallDir(parent)) return parent.Trim().TrimEnd('\\');
                    }
                    catch { }
                    finally { try { p.Dispose(); } catch { } }
                }
            }
            catch { }

            // 3) 桌面与开始菜单快捷方式指向目录
            string deskLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "DongxiuSkin.lnk");
            string fromDesk = ResolveShortcutDir(deskLnk);
            if (!string.IsNullOrEmpty(fromDesk)) return fromDesk;

            string smLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "DongxiuSkin", "DongxiuSkin.lnk");
            string fromSm = ResolveShortcutDir(smLnk);
            if (!string.IsNullOrEmpty(fromSm)) return fromSm;

            // 4) 默认安装目录
            string defDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "DongxiuSkin");
            if (IsExistingInstallDir(defDir)) return defDir;

            return null;
        }

        internal static string ExtractPayload(string exePath, PayloadInfo info, string targetDir, Action<int, string> onProgress)
        {
            try
            {
                Directory.CreateDirectory(targetDir);
                GrantUsersWriteAccess(targetDir);
                StopRunningAppInDir(targetDir);
                UnlockPenguCoreDll(targetDir);

                // 覆盖更新时自动保留用户原有 config.json（游戏目录、主题、默认皮肤等配置不丢失）
                string cfgPath = Path.Combine(targetDir.TrimEnd('\\'), "config.json");
                byte[] preservedConfig = null;
                if (File.Exists(cfgPath))
                {
                    try { preservedConfig = File.ReadAllBytes(cfgPath); } catch { preservedConfig = null; }
                }

                string tarExe = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "tar.exe");
                if (!File.Exists(tarExe)) tarExe = "tar.exe";

                var psi = new ProcessStartInfo
                {
                    FileName = tarExe,
                    Arguments = "-xJf - -C \"" + targetDir.TrimEnd('\\') + "\"",
                    UseShellExecute = false,
                    RedirectStandardInput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true
                };

                using (var proc = Process.Start(psi))
                {
                    if (proc == null) return "无法启动系统解压组件 tar.exe";
                    string errText = "";
                    var errThread = new Thread(() =>
                    {
                        try { errText = proc.StandardError.ReadToEnd(); } catch { }
                    });
                    errThread.IsBackground = true;
                    errThread.Start();

                    using (var fs = new FileStream(exePath, FileMode.Open, FileAccess.Read, FileShare.Read))
                    {
                        fs.Seek(info.Offset, SeekOrigin.Begin);
                        byte[] buf = new byte[262144];
                        long remaining = info.Length;
                        long sent = 0;
                        int lastPct = -1;
                        while (remaining > 0)
                        {
                            int toRead = (int)Math.Min(buf.Length, remaining);
                            int n = fs.Read(buf, 0, toRead);
                            if (n <= 0) break;
                            proc.StandardInput.BaseStream.Write(buf, 0, n);
                            remaining -= n;
                            sent += n;
                            int pct = (int)((sent * 95L) / Math.Max(1L, info.Length));
                            if (pct != lastPct)
                            {
                                lastPct = pct;
                                double mbDone = sent / 1048576.0;
                                double mbTot = info.Length / 1048576.0;
                                if (onProgress != null)
                                    onProgress(pct, string.Format("正在高速解压安装文件... {0:F1} / {1:F1} MB ({2}%)", mbDone, mbTot, pct));
                            }
                        }
                    }
                    try { proc.StandardInput.BaseStream.Flush(); } catch { }
                    try { proc.StandardInput.Close(); } catch { }
                    proc.WaitForExit();
                    errThread.Join(3000);
                    if (proc.ExitCode != 0)
                        return "解压失败 (exit " + proc.ExitCode + "): " + errText;
                }
                if (preservedConfig != null && preservedConfig.Length > 2)
                {
                    try { File.WriteAllBytes(cfgPath, preservedConfig); } catch { }
                }
                GrantUsersWriteAccess(targetDir);
                return null;
            }
            catch (UnauthorizedAccessException)
            {
                return "目标目录无写入权限，请使用管理员权限运行，或选择其他目录（如 D 盘 / 默认目录）。";
            }
            catch (Exception ex)
            {
                return "解压安装过程出错：" + ex.Message;
            }
        }

        internal static void CreateShortcut(string lnkPath, string targetExe, string workDir, string iconPath, string desc)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(lnkPath));
                Type t = Type.GetTypeFromProgID("WScript.Shell");
                if (t == null) return;
                dynamic shell = Activator.CreateInstance(t);
                dynamic sc = shell.CreateShortcut(lnkPath);
                sc.TargetPath = targetExe;
                sc.WorkingDirectory = workDir;
                if (File.Exists(iconPath)) sc.IconLocation = iconPath + ",0";
                sc.Description = desc;
                sc.Save();
            }
            catch { }
        }

        internal static string ReadVersion(string targetDir)
        {
            try
            {
                string vf = Path.Combine(targetDir, "version.json");
                if (File.Exists(vf))
                {
                    string txt = File.ReadAllText(vf, Encoding.UTF8);
                    int i = txt.IndexOf("\"version\"", StringComparison.OrdinalIgnoreCase);
                    if (i >= 0)
                    {
                        int c = txt.IndexOf(':', i);
                        if (c >= 0)
                        {
                            int q1 = txt.IndexOf('"', c + 1);
                            if (q1 >= 0)
                            {
                                int q2 = txt.IndexOf('"', q1 + 1);
                                if (q2 > q1) return txt.Substring(q1 + 1, q2 - q1 - 1).Trim();
                            }
                        }
                    }
                }
            }
            catch { }
            return "1.0.0";
        }

        internal static int CalcDirSizeKB(string targetDir)
        {
            try
            {
                long total = 0;
                foreach (string f in Directory.GetFiles(targetDir, "*", SearchOption.AllDirectories))
                {
                    try { total += new FileInfo(f).Length; } catch { }
                }
                return (int)Math.Max(1L, Math.Min((long)int.MaxValue, total / 1024L));
            }
            catch { return 10240; }
        }

        internal static string WriteUninstaller(string targetDir)
        {
            string cleanDir = targetDir.TrimEnd('\\');
            string bat = Path.Combine(cleanDir, "卸载_DongxiuSkin.bat");
            try
            {
                string desktopLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "DongxiuSkin.lnk");
                string startDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "DongxiuSkin");
                string content =
                    "@echo off\r\n" +
                    "title 卸载 DongxiuSkin\r\n" +
                    "set \"TARGET_DIR=" + cleanDir + "\"\r\n" +
                    "set \"DESKTOP_LNK=" + desktopLnk + "\"\r\n" +
                    "set \"START_DIR=" + startDir + "\"\r\n" +
                    "\r\n" +
                    "if /i \"%~1\"==\"--quiet\" goto :do_uninstall\r\n" +
                    "echo.\r\n" +
                    "echo ==================================================\r\n" +
                    "echo   DongxiuSkin 卸载程序\r\n" +
                    "echo ==================================================\r\n" +
                    "echo   安装目录: %TARGET_DIR%\r\n" +
                    "echo.\r\n" +
                    "set /p \"CONFIRM=确认要彻底卸载 DongxiuSkin 并删除安装目录吗？(Y/N): \"\r\n" +
                    "if /i not \"%CONFIRM%\"==\"Y\" (\r\n" +
                    "    echo 已取消卸载。\r\n" +
                    "    pause\r\n" +
                    "    exit /b 0\r\n" +
                    ")\r\n" +
                    "\r\n" +
                    ":do_uninstall\r\n" +
                    "echo.\r\n" +
                    "echo [1/4] 正在关闭运行中的 DongxiuSkin...\r\n" +
                    "taskkill /f /im dongxiuskin.exe >nul 2>&1\r\n" +
                    "taskkill /f /im pythonw.exe /fi \"WINDOWTITLE eq DongxiuSkin*\" >nul 2>&1\r\n" +
                    "\r\n" +
                    "echo [2/4] 正在删除桌面与开始菜单快捷方式...\r\n" +
                    "if exist \"%DESKTOP_LNK%\" del /f /q \"%DESKTOP_LNK%\" >nul 2>&1\r\n" +
                    "if exist \"%START_DIR%\" rmdir /s /q \"%START_DIR%\" >nul 2>&1\r\n" +
                    "\r\n" +
                    "echo [3/4] 正在清理 Windows 系统卸载入口...\r\n" +
                    "reg delete \"HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DongxiuSkin\" /f >nul 2>&1\r\n" +
                    "\r\n" +
                    "echo [4/4] 正在清理安装目录...\r\n" +
                    "cd /d \"%TEMP%\"\r\n" +
                    "start \"\" /min cmd /c \"ping -n 3 127.0.0.1 >nul & rmdir /s /q \"%TARGET_DIR%\"\"\r\n" +
                    "echo.\r\n" +
                    "echo 卸载已完成！\r\n" +
                    "ping -n 2 127.0.0.1 >nul\r\n" +
                    "exit /b 0\r\n";
                File.WriteAllText(bat, content, Encoding.Default);
            }
            catch { }
            return bat;
        }

        internal static void RegisterUninstallEntry(string targetDir, string uninstBat)
        {
            try
            {
                const string keyPath = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\DongxiuSkin";
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(keyPath))
                {
                    if (key == null) return;
                    string cleanDir = targetDir.TrimEnd('\\');
                    string ico = Path.Combine(cleanDir, "assets", "dongxiuskin.ico");
                    string appExe = Path.Combine(cleanDir, "dongxiuskin.exe");
                    key.SetValue("DisplayName", "DongxiuSkin (英雄联盟换肤助手)", RegistryValueKind.String);
                    key.SetValue("DisplayVersion", ReadVersion(cleanDir), RegistryValueKind.String);
                    key.SetValue("Publisher", "DongxiuSkin", RegistryValueKind.String);
                    key.SetValue("InstallLocation", cleanDir, RegistryValueKind.String);
                    key.SetValue("DisplayIcon", File.Exists(ico) ? ico : appExe, RegistryValueKind.String);
                    key.SetValue("UninstallString", "cmd.exe /c \"\"" + uninstBat + "\"\"", RegistryValueKind.String);
                    key.SetValue("QuietUninstallString", "cmd.exe /c \"\"" + uninstBat + "\" --quiet\"", RegistryValueKind.String);
                    key.SetValue("EstimatedSize", CalcDirSizeKB(cleanDir), RegistryValueKind.DWord);
                    key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                    key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                }
            }
            catch { }
        }

        [STAThread]
        static int Main(string[] args)
        {
            string exePath = Process.GetCurrentProcess().MainModule.FileName;
            PayloadInfo info;
            if (!ReadPayloadFooter(exePath, out info))
            {
                MessageBox.Show("安装包数据损坏或不完整，请重新下载。", "DongxiuSkin 安装程序", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }

            // 静默验证模式：DongxiuSkin_Setup.exe --extract-to <dir>
            if (args.Length >= 2 && args[0] == "--extract-to")
            {
                string err = ExtractPayload(exePath, info, args[1], null);
                if (err != null)
                {
                    Console.Error.WriteLine(err);
                    return 2;
                }
                WriteUninstaller(args[1]);
                return 0;
            }

            string initDir = null;
            bool autoStart = false;
            bool mkDesktop = true;
            bool mkStart = true;
            bool mkLaunch = true;
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--dir" && i + 1 < args.Length) { initDir = args[++i]; }
                else if (args[i] == "--auto") { autoStart = true; }
                else if (args[i] == "--no-desktop") { mkDesktop = false; }
                else if (args[i] == "--no-start") { mkStart = false; }
                else if (args[i] == "--no-launch") { mkLaunch = false; }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm(exePath, info, initDir, autoStart, mkDesktop, mkStart, mkLaunch));
            return 0;
        }
    }

    sealed class SetupForm : Form
    {
        private readonly string _exePath;
        private readonly Program.PayloadInfo _info;
        private readonly Label _lblDir;
        private readonly TextBox _txtDir;
        private readonly CheckBox _chkDesktop;
        private readonly CheckBox _chkStartMenu;
        private readonly CheckBox _chkLaunch;
        private readonly CheckBox _chkAgree;
        private readonly ProgressBar _bar;
        private readonly Label _lblStatus;
        private readonly Button _btnBrowse;
        private readonly Button _btnInstall;
        private bool _installing;
        private bool _done;

        public SetupForm(string exePath, Program.PayloadInfo info, string initDir, bool autoStart, bool mkDesktop, bool mkStart, bool mkLaunch)
        {
            _exePath = exePath;
            _info = info;

            Text = "DongxiuSkin 安装向导";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(540, 442);
            BackColor = Color.FromArgb(248, 250, 252);
            Font = new Font("Microsoft YaHei UI", 9.5f);
            try { Icon = Icon.ExtractAssociatedIcon(exePath); } catch { }

            // 顶部品牌横幅
            var header = new Panel
            {
                Dock = DockStyle.Top,
                Height = 82,
                BackColor = Color.FromArgb(14, 30, 56)
            };
            var lblTitle = new Label
            {
                Text = "DongxiuSkin · 英雄联盟换肤助手",
                ForeColor = Color.FromArgb(240, 210, 130),
                Font = new Font("Microsoft YaHei UI", 14.5f, FontStyle.Bold),
                AutoSize = true,
                Location = new Point(22, 16)
            };
            double mb = info.Length / 1048576.0;
            string edition = mb < 80.0 ? "在线按需皮肤库版（内置独立环境）" : "完整离线皮肤库版（内置独立环境）";
            var lblSub = new Label
            {
                Text = string.Format("{0} · 国服中文语音/音效 · 大乱斗适配 · 体积 {1:F1} MB", edition, mb),
                ForeColor = Color.FromArgb(190, 215, 240),
                Font = new Font("Microsoft YaHei UI", 9.0f),
                AutoSize = true,
                Location = new Point(24, 48)
            };
            header.Controls.Add(lblTitle);
            header.Controls.Add(lblSub);
            Controls.Add(header);

            _lblDir = new Label
            {
                Text = "安装目录（支持任意中文/英文路径，全绿色可移动）：",
                Location = new Point(24, 100),
                AutoSize = true,
                ForeColor = Color.FromArgb(30, 41, 59)
            };
            string detectedPrev = string.IsNullOrEmpty(initDir) ? Program.DetectPreviousInstallDir() : null;
            string defaultDir = !string.IsNullOrEmpty(initDir)
                ? initDir
                : (!string.IsNullOrEmpty(detectedPrev)
                    ? detectedPrev
                    : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "DongxiuSkin"));
            _txtDir = new TextBox
            {
                Text = defaultDir,
                Location = new Point(24, 126),
                Size = new Size(406, 26)
            };
            _btnBrowse = new Button
            {
                Text = "浏览...",
                Location = new Point(438, 125),
                Size = new Size(78, 27),
                FlatStyle = FlatStyle.System
            };
            _btnBrowse.Click += (s, e) =>
            {
                using (var dlg = new FolderBrowserDialog())
                {
                    dlg.Description = "选择 DongxiuSkin 安装目录";
                    dlg.SelectedPath = _txtDir.Text;
                    if (dlg.ShowDialog(this) == DialogResult.OK)
                    {
                        string chosen = dlg.SelectedPath;
                        if (!Program.IsExistingInstallDir(chosen) && !chosen.EndsWith("DongxiuSkin", StringComparison.OrdinalIgnoreCase))
                            chosen = Path.Combine(chosen, "DongxiuSkin");
                        _txtDir.Text = chosen;
                    }
                }
            };

            _chkDesktop = new CheckBox
            {
                Text = "创建桌面快捷方式",
                Checked = mkDesktop,
                AutoSize = true,
                Location = new Point(26, 166)
            };
            _chkStartMenu = new CheckBox
            {
                Text = "创建开始菜单快捷方式",
                Checked = mkStart,
                AutoSize = true,
                Location = new Point(195, 166)
            };
            _chkLaunch = new CheckBox
            {
                Text = "安装完成后立即启动 DongxiuSkin",
                Checked = mkLaunch,
                AutoSize = true,
                Location = new Point(26, 194)
            };

            var lblDisclaimer = new Label
            {
                Text = "免责声明：本工具仅作技术学习与研究交流，完全免费，严禁任何形式的商用、倒卖或收费分发。"
                     + "使用本工具可能违反游戏服务条款，产生的账号与客户端风险均由使用者自行承担。"
                     + "游戏素材版权归 Riot Games 及腾讯所有；如有侵权请联系 1289227619@qq.com 或 GitHub Issue 第一时间下架。",
                Location = new Point(24, 224),
                Size = new Size(492, 62),
                Padding = new Padding(8, 6, 8, 6),
                BackColor = Color.FromArgb(255, 251, 235),
                ForeColor = Color.FromArgb(146, 64, 14),
                BorderStyle = BorderStyle.FixedSingle,
                Font = new Font("Microsoft YaHei UI", 8.2f)
            };

            _chkAgree = new CheckBox
            {
                Text = "我已阅读并同意上述免责声明（仅限个人非商业技术学习，风险自负）",
                Checked = autoStart,
                AutoSize = true,
                Location = new Point(26, 294),
                ForeColor = Color.FromArgb(30, 41, 59),
                Font = new Font("Microsoft YaHei UI", 8.8f, FontStyle.Bold)
            };

            _bar = new ProgressBar
            {
                Location = new Point(24, 326),
                Size = new Size(492, 20),
                Minimum = 0,
                Maximum = 100
            };
            _lblStatus = new Label
            {
                Text = "请先勾选同意免责声明，然后点击「立即安装」开始解压部署。",
                Location = new Point(24, 352),
                Size = new Size(492, 22),
                ForeColor = Color.FromArgb(71, 85, 105)
            };

            _btnInstall = new Button
            {
                Text = "立即安装",
                Location = new Point(386, 386),
                Size = new Size(130, 36),
                BackColor = Color.FromArgb(2, 132, 199),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat,
                Font = new Font("Microsoft YaHei UI", 10.0f, FontStyle.Bold),
                Cursor = Cursors.Hand,
                Enabled = autoStart
            };
            _btnInstall.FlatAppearance.BorderSize = 0;
            _btnInstall.Click += OnInstallClick;
            _chkAgree.CheckedChanged += (s, e) =>
            {
                if (!_installing && !_done)
                    _btnInstall.Enabled = _chkAgree.Checked;
            };

            Controls.AddRange(new Control[] { _lblDir, _txtDir, _btnBrowse, _chkDesktop, _chkStartMenu, _chkLaunch, lblDisclaimer, _chkAgree, _bar, _lblStatus, _btnInstall });
            _txtDir.TextChanged += (s, e) => UpdateUpgradeModeUi();
            UpdateUpgradeModeUi();
            if (autoStart)
            {
                Shown += (s, e) => OnInstallClick(null, EventArgs.Empty);
            }
        }

        private void UpdateUpgradeModeUi()
        {
            if (_installing || _done) return;
            bool isUpgrade = Program.IsExistingInstallDir(_txtDir.Text.Trim());
            if (isUpgrade)
            {
                string oldVer = Program.ReadVersion(_txtDir.Text.Trim());
                _lblDir.Text = string.Format("已自动识别原安装目录（旧版 v{0}，将覆盖更新并保留配置与皮肤库）：", oldVer);
                _btnInstall.Text = "立即覆盖更新";
                _lblStatus.Text = "检测到已安装旧版，将自动关闭旧进程并平滑覆盖更新。";
            }
            else
            {
                _lblDir.Text = "安装目录（支持任意中文/英文路径，全绿色可移动）：";
                _btnInstall.Text = "立即安装";
                _lblStatus.Text = "准备就绪，点击「立即安装」开始解压部署。";
            }
        }

        private void OnInstallClick(object sender, EventArgs e)
        {
            if (_done)
            {
                if (_chkLaunch.Checked)
                {
                    string appExe = Path.Combine(_txtDir.Text.Trim(), "dongxiuskin.exe");
                    if (File.Exists(appExe))
                        try { Process.Start(new ProcessStartInfo(appExe) { WorkingDirectory = _txtDir.Text.Trim(), UseShellExecute = true }); } catch { }
                }
                Close();
                return;
            }
            if (_installing) return;
            if (!_chkAgree.Checked)
            {
                MessageBox.Show("请先阅读并勾选同意免责声明后再继续安装。", "免责声明", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            string targetDir = _txtDir.Text.Trim();
            if (string.IsNullOrEmpty(targetDir))
            {
                MessageBox.Show("请选择有效的安装目录。", "提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            // 如果目标目录（如 C:\Program Files\DongxiuSkin）需要管理员权限，
            // 或旧版软件正以管理员身份运行导致 runtime 被锁，自动触发 UAC 提权并无缝继续安装
            bool needAdmin = !Program.CanWriteDirectory(targetDir);
            if (!needAdmin)
            {
                Program.StopRunningAppInDir(targetDir);
                if (Program.IsRuntimeLocked(targetDir))
                    needAdmin = true;
            }
            if (needAdmin)
            {
                if (!Program.IsAdministrator())
                {
                    try
                    {
                        var sb = new StringBuilder();
                        sb.Append("--dir \"").Append(targetDir.TrimEnd('\\')).Append("\" --auto");
                        if (!_chkDesktop.Checked) sb.Append(" --no-desktop");
                        if (!_chkStartMenu.Checked) sb.Append(" --no-start");
                        if (!_chkLaunch.Checked) sb.Append(" --no-launch");
                        Process.Start(new ProcessStartInfo
                        {
                            FileName = _exePath,
                            Arguments = sb.ToString(),
                            UseShellExecute = true,
                            Verb = "runas"
                        });
                        Close();
                        return;
                    }
                    catch (Win32Exception)
                    {
                        _lblStatus.Text = "需要关闭旧版软件或授予管理员权限后重试。";
                        MessageBox.Show("检测到目标目录需要管理员权限，或旧版 DongxiuSkin 正在运行。\n\n请先关闭正在运行的 DongxiuSkin 窗口，或在权限提示中点击「是」后重试。", "需要权限或关闭旧版软件", MessageBoxButtons.OK, MessageBoxIcon.Information);
                        return;
                    }
                    catch (Exception ex)
                    {
                        MessageBox.Show("无法请求管理员权限：" + ex.Message, "权限不足", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        return;
                    }
                }
                else
                {
                    MessageBox.Show("无法写入目标目录或旧版软件仍在占用文件，请先关闭 DongxiuSkin 窗口后重试：\n" + targetDir, "目录被占用", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return;
                }
            }

            _installing = true;
            _txtDir.Enabled = false;
            _btnBrowse.Enabled = false;
            _btnInstall.Enabled = false;
            _btnInstall.Text = "正在安装...";

            bool mkDesktop = _chkDesktop.Checked;
            bool mkStart = _chkStartMenu.Checked;

            var worker = new Thread(() =>
            {
                string err = null;
                try
                {
                    err = Program.ExtractPayload(_exePath, _info, targetDir, (pct, msg) =>
                    {
                        BeginInvoke((Action)(() =>
                        {
                            _bar.Value = Math.Max(0, Math.Min(100, pct));
                            _lblStatus.Text = msg;
                        }));
                    });

                    if (err == null)
                    {
                        BeginInvoke((Action)(() =>
                        {
                            _bar.Value = 98;
                            _lblStatus.Text = "正在创建快捷方式并注册卸载入口...";
                        }));
                        string appExe = Path.Combine(targetDir, "dongxiuskin.exe");
                        string ico = Path.Combine(targetDir, "assets", "dongxiuskin.ico");
                        string uninstBat = Program.WriteUninstaller(targetDir);
                        if (mkDesktop)
                        {
                            string desk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "DongxiuSkin.lnk");
                            Program.CreateShortcut(desk, appExe, targetDir, ico, "DongxiuSkin 英雄联盟换肤助手");
                        }
                        if (mkStart)
                        {
                            string smDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "DongxiuSkin");
                            Program.CreateShortcut(Path.Combine(smDir, "DongxiuSkin.lnk"), appExe, targetDir, ico, "DongxiuSkin 英雄联盟换肤助手");
                            Program.CreateShortcut(Path.Combine(smDir, "卸载 DongxiuSkin.lnk"), uninstBat, targetDir, ico, "卸载 DongxiuSkin");
                        }
                        Program.RegisterUninstallEntry(targetDir, uninstBat);
                    }
                }
                catch (Exception ex)
                {
                    err = "安装异常：" + ex.Message;
                }

                BeginInvoke((Action)(() =>
                {
                    _installing = false;
                    if (err != null)
                    {
                        _lblStatus.Text = "安装失败：" + err;
                        _txtDir.Enabled = true;
                        _btnBrowse.Enabled = true;
                        _btnInstall.Enabled = true;
                        _btnInstall.Text = "重试安装";
                        MessageBox.Show(err, "安装失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                    else
                    {
                        _done = true;
                        _bar.Value = 100;
                        _lblStatus.Text = "安装完成！点击「完成」即可启动 DongxiuSkin。";
                        _btnInstall.Enabled = true;
                        _btnInstall.BackColor = Color.FromArgb(5, 150, 105);
                        _btnInstall.Text = "完成";
                    }
                }));
            });
            worker.IsBackground = true;
            worker.Start();
        }
    }
}
