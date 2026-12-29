using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("POYO")]
[assembly: AssemblyDescription("POYO — Minimal Windows AI Voice, Vision & Desktop Companion")]
[assembly: AssemblyProduct("POYO Desktop AI Companion")]
[assembly: AssemblyVersion("1.0.1.0")]
[assembly: AssemblyFileVersion("1.0.1.0")]

namespace PoyoLauncher
{
    internal static class Program
    {
        [STAThread]
        private static int Main()
        {
            try
            {
                string root = AppDomain.CurrentDomain.BaseDirectory;
                if (string.IsNullOrEmpty(root))
                {
                    root = Environment.CurrentDirectory;
                }
                root = Path.GetFullPath(root).TrimEnd('\\', '/');

                CopyIfMissing(
                    Path.Combine(root, "config.example.json"),
                    Path.Combine(root, "config.json")
                );
                CopyIfMissing(
                    Path.Combine(root, "memory.example.txt"),
                    Path.Combine(root, "memory.txt")
                );

                string venvPy = Path.Combine(root, ".venv", "Scripts", "python.exe");
                string setupPs1 = Path.Combine(root, "setup_venv.ps1");
                if (!File.Exists(venvPy))
                {
                    if (!File.Exists(setupPs1))
                    {
                        MessageBox.Show(
                            "未找到 setup_venv.ps1，请确认已完整解压 POYO 便携包后再双击运行。",
                            "POYO 启动提示",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Warning
                        );
                        return 1;
                    }
                    var psPsi = new ProcessStartInfo
                    {
                        FileName = "powershell.exe",
                        Arguments = "-NoProfile -ExecutionPolicy Bypass -File \"" + setupPs1 + "\"",
                        WorkingDirectory = root,
                        UseShellExecute = true,
                        WindowStyle = ProcessWindowStyle.Normal
                    };
                    using (var proc = Process.Start(psPsi))
                    {
                        if (proc != null)
                        {
                            proc.WaitForExit();
                        }
                        if (proc == null || proc.ExitCode != 0 || !File.Exists(venvPy))
                        {
                            MessageBox.Show(
                                "首次 Python 轻量环境初始化未完成。\n\n请确认电脑已安装 Python 3.10+（安装时勾选 Add Python to PATH），然后重新双击 POYO.exe；也可双击 Start_POYO.bat 查看详细日志。",
                                "POYO 首次初始化提示",
                                MessageBoxButtons.OK,
                                MessageBoxIcon.Warning
                            );
                            return 1;
                        }
                    }
                }

                string distExe = Path.Combine(root, "ui_electron", "dist", "Poyo", "Poyo.exe");
                if (File.Exists(distExe))
                {
                    var appPsi = new ProcessStartInfo
                    {
                        FileName = distExe,
                        WorkingDirectory = root,
                        UseShellExecute = true
                    };
                    Process.Start(appPsi);
                    return 0;
                }

                string bat = Path.Combine(root, "Start_POYO.bat");
                if (File.Exists(bat))
                {
                    var batPsi = new ProcessStartInfo
                    {
                        FileName = bat,
                        WorkingDirectory = root,
                        UseShellExecute = true
                    };
                    Process.Start(batPsi);
                    return 0;
                }

                MessageBox.Show(
                    "未找到 POYO 主程序（ui_electron\\dist\\Poyo\\Poyo.exe），请重新解压便携包或运行 Start_POYO.bat。",
                    "POYO 启动提示",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "启动 POYO 时遇到异常：\n" + ex.Message + "\n\n可尝试双击同目录的 Start_POYO.bat 启动。",
                    "POYO 启动提示",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }
        }

        private static void CopyIfMissing(string src, string dst)
        {
            try
            {
                if (!File.Exists(dst) && File.Exists(src))
                {
                    File.Copy(src, dst, false);
                }
            }
            catch
            {
            }
        }
    }
}
