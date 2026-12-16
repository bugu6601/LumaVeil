// Minimal .NET entry point. It can explain an incomplete extraction even if
// the bundled x64 Python or Qt runtime cannot initialize.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using System.Reflection;
using System.Web.Script.Serialization;

[assembly: AssemblyTitle("启动译幕")]
[assembly: AssemblyProduct("译幕 AB 版")]
[assembly: AssemblyDescription("共同基础版 · Windows 启动检查")]
[assembly: AssemblyVersion("1.21.1.0")]

internal static class TransferLauncher
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct VersionInfo
    {
        internal int size, major, minor, build, platform;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        internal string service;
    }
    [DllImport("ntdll.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int RtlGetVersion(ref VersionInfo version);

    private static string Validate()
    {
        VersionInfo os = new VersionInfo();
        os.size = Marshal.SizeOf(typeof(VersionInfo));
        if (!Environment.Is64BitOperatingSystem)
            throw new Exception("此电脑运行的是 32 位系统。译幕需要 64 位 Windows 10 2004 或更新版本，建议 Windows 11 x64。");
        if (RtlGetVersion(ref os) == 0 && (os.major < 10 || os.build < 19041))
            throw new Exception("Windows 版本过低（内部版本 " + os.build + "）。请更新到 Windows 10 2004 或更新版本。");

        string root = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "程序");
        string[] required = {
            "译幕.exe", "transfer.json", @"_internal\python313.dll", @"_internal\base_library.zip",
            @"_internal\vcruntime140.dll", @"_internal\PySide6\Qt6Core.dll",
            @"_internal\PySide6\Qt6Widgets.dll", @"_internal\PySide6\plugins\platforms\qwindows.dll"
        };
        foreach (string name in required)
        {
            var info = new FileInfo(Path.Combine(root, name));
            if (!info.Exists || info.Length == 0)
                throw new Exception("缺少或损坏的文件：程序\\" + name +
                    "\n请将搬运包全部解压到本机的短路径，再打开「启动译幕.exe」。请勿在压缩包里直接运行，也不要只复制启动文件。");
        }
        return root;
    }

    [STAThread]
    public static int Main(string[] args)
    {
        bool diagnostic = args.Length == 2 && (args[0] == "--preflight" || args[0] == "--check-video" || args[0] == "--check-launch");
        string output = null;
        try
        {
            if (diagnostic) output = Path.GetFullPath(args[1]);
            string root = Validate();
            var start = new ProcessStartInfo(Path.Combine(root, "译幕.exe"));
            start.UseShellExecute = false;
            start.EnvironmentVariables.Remove("YIMU_BUNDLE");
            start.WorkingDirectory = root;
            start.CreateNoWindow = true;
            if (diagnostic) start.Arguments = args[0] + " \"" + output + "\"";
            string key = @"Local\YimuReady" + Guid.NewGuid().ToString("N");
            using (EventWaitHandle ready = new EventWaitHandle(false, EventResetMode.ManualReset, key))
            {
                if (!diagnostic) start.EnvironmentVariables["YIMU_READY_EVENT"] = key;
                using (var process = Process.Start(start))
                {
                    if (diagnostic)
                    {
                        process.WaitForExit();
                        if (File.Exists(output)) return process.ExitCode;
                    }
                    else
                    {
                        while (!process.HasExited)
                            if (ready.WaitOne(125)) return 0;
                        if (ready.WaitOne(0) || process.ExitCode == 0) return 0;
                    }
                    throw new Exception("主程序在打开界面前退出，错误代码 0x" + process.ExitCode.ToString("X8") +
                        "。\n请重新完整解压到本机磁盘，并检查 Windows 更新和 Microsoft Visual C++ x64 运行库。");
                }
            }
        }
        catch (Exception error)
        {
            string message = error.Message;
            if (error is PathTooLongException)
                message = "解压路径过长。请解压到较短的本地路径，例如 D:\\Yimu。";
            else if (error is UnauthorizedAccessException || error is System.ComponentModel.Win32Exception)
                message = "无法启动或读取程序文件。请确认文件完整且此账户拥有运行权限，建议解压到本机文档目录。\n" + message;
            if (!diagnostic)
                MessageBox.Show(message, "译幕 AB 版 · 启动检查未通过", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            else if (output != null)
                try {
                    var check = new {name="启动环境", status="error", message=message};
                    File.WriteAllText(output, new JavaScriptSerializer().Serialize(
                        new {passed=false, checks=new[] {check}}), new UTF8Encoding(false));
                } catch (Exception) { }
            return 1;
        }
    }
}
