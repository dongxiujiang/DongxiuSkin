using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Security.Principal;
using System.Windows.Forms;
using Microsoft.Win32;

class DongxiuskinExe {
    [STAThread]
    static void Main(string[] args) {
        Application.EnableVisualStyles();
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;

        if (!IsAdministrator()) {
            try {
                var psi = new ProcessStartInfo {
                    FileName = Application.ExecutablePath,
                    Arguments = string.Join(" ", args),
                    WorkingDirectory = baseDir,
                    UseShellExecute = true,
                    Verb = "runas"
                };
                Process.Start(psi);
            } catch {
                // User cancelled UAC prompt
            }
            return;
        }

        string mainPy = Path.Combine(baseDir, "main.py");
        if (!File.Exists(mainPy)) {
            MessageBox.Show("未在当前目录找到 main.py，请确认已完整解压压缩包。", "dongxiuskin", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }

        bool usingBundled = false;
        string pyw = FindPythonw(baseDir, out usingBundled);
        if (string.IsNullOrEmpty(pyw)) {
            MessageBox.Show(
                "未找到内置或系统 Python 3 运行环境。\n请重新使用最新版安装包安装（已自带独立运行环境）。",
                "dongxiuskin",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning
            );
            return;
        }

        try {
            var startInfo = new ProcessStartInfo {
                FileName = pyw,
                Arguments = "\"" + mainPy + "\"",
                WorkingDirectory = baseDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardError = true
            };
            if (usingBundled) {
                string rtDir = Path.Combine(baseDir, "runtime");
                startInfo.EnvironmentVariables["PYTHONHOME"] = rtDir;
                startInfo.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
                startInfo.EnvironmentVariables["PYTHONPATH"] = "";
                string qtPlugins = Path.Combine(rtDir, "Lib", "site-packages", "PySide6", "plugins");
                if (Directory.Exists(qtPlugins)) {
                    startInfo.EnvironmentVariables["QT_PLUGIN_PATH"] = qtPlugins;
                }
            }
            Process proc = Process.Start(startInfo);
            if (proc != null) {
                if (proc.WaitForExit(1500) && proc.ExitCode != 0) {
                    string err = proc.StandardError.ReadToEnd();
                    if (string.IsNullOrWhiteSpace(err)) {
                        err = "退出代码: " + proc.ExitCode + "\nPython路径: " + pyw;
                    }
                    MessageBox.Show(
                        "启动失败，请检查运行环境：\n\n" + err,
                        "dongxiuskin 启动错误",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                }
            }
        } catch (Exception ex) {
            MessageBox.Show("启动异常: " + ex.Message + "\nPython路径: " + pyw, "dongxiuskin", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    static bool IsAdministrator() {
        using (WindowsIdentity id = WindowsIdentity.GetCurrent()) {
            WindowsPrincipal p = new WindowsPrincipal(id);
            return p.IsInRole(WindowsBuiltInRole.Administrator);
        }
    }

    static bool IsValidPythonExe(string path) {
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return false;
        // Skip Microsoft Store 0-byte WindowsApps stub
        if (path.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0) return false;
        try {
            return new FileInfo(path).Length > 10240;
        } catch {
            return false;
        }
    }

    static string FindPythonw(string baseDir, out bool usingBundled) {
        usingBundled = false;

        // 0. Prefer bundled standalone runtime (works on any PC without Python installed)
        string bundledPyw = Path.Combine(baseDir, "runtime", "pythonw.exe");
        if (IsValidPythonExe(bundledPyw)) {
            usingBundled = true;
            return bundledPyw;
        }
        string bundledPy = Path.Combine(baseDir, "runtime", "python.exe");
        if (IsValidPythonExe(bundledPy)) {
            usingBundled = true;
            return bundledPy;
        }

        var candidates = new List<string>();

        // 1. Search PATH (excluding WindowsApps)
        string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string dir in pathEnv.Split(';')) {
            string d = dir.Trim();
            if (string.IsNullOrEmpty(d)) continue;
            candidates.Add(Path.Combine(d, "pythonw.exe"));
            candidates.Add(Path.Combine(d, "pyw.exe"));
        }

        // 2. Search Registry InstallPath
        foreach (var root in new[] { Registry.CurrentUser, Registry.LocalMachine }) {
            try {
                using (var key = root.OpenSubKey(@"SOFTWARE\Python\PythonCore")) {
                    if (key != null) {
                        foreach (string ver in key.GetSubKeyNames()) {
                            using (var ip = key.OpenSubKey(ver + @"\InstallPath")) {
                                if (ip != null) {
                                    string p = ip.GetValue("ExecutablePath") as string;
                                    if (!string.IsNullOrEmpty(p)) {
                                        candidates.Add(Path.Combine(Path.GetDirectoryName(p), "pythonw.exe"));
                                    }
                                    string dir = ip.GetValue("") as string;
                                    if (!string.IsNullOrEmpty(dir)) {
                                        candidates.Add(Path.Combine(dir, "pythonw.exe"));
                                    }
                                }
                            }
                        }
                    }
                }
            } catch {}
        }

        // 3. Common install directories
        string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string progFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        foreach (string searchRoot in new[] {
            Path.Combine(localApp, @"Programs\Python"),
            progFiles,
            @"C:\"
        }) {
            try {
                if (Directory.Exists(searchRoot)) {
                    foreach (string sub in Directory.GetDirectories(searchRoot, "Python3*")) {
                        candidates.Add(Path.Combine(sub, "pythonw.exe"));
                    }
                }
            } catch {}
        }

        // 4. pyw.exe in C:\Windows
        candidates.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "pyw.exe"));

        foreach (string c in candidates) {
            if (IsValidPythonExe(c)) return c;
        }
        return "";
    }
}
