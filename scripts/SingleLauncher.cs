// Windows x64 launcher. The package is a managed assembly resource, not a sidecar.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("译幕")]
[assembly: AssemblyProduct("译幕 AB 版")]
[assembly: AssemblyDescription("译幕 AB 版 · 共同基础版 · Windows x64")]
[assembly: AssemblyVersion("1.21.1.0")]

internal static class SingleLauncher
{
    private const string MainFile = @"Yimu\译幕.exe";
    private static readonly string VersionId = Package.ZipHash.Substring(0, 16);
    private static readonly string Root = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "Yimu", "versions");
    private static readonly string Destination = Path.Combine(Root, VersionId);

    private static string Digest(Stream input)
    {
        using (SHA256 sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(input)).Replace("-", "").ToLowerInvariant();
    }

    private static string EntryPath(string folder, string name)
    {
        string path = Path.GetFullPath(Path.Combine(folder, name.Replace('/', '\\')));
        if (!path.StartsWith(Path.Combine(folder, "Yimu") + "\\", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("程序包内的文件路径有误。");
        return path;
    }

    // The only removable files are the known model files and the allowlisted
    // language JSON entries in this version's embedded ZIP. Never use an
    // untrusted marker line as a path on disk.
    private static bool ReadRemoved(ZipArchive archive, HashSet<string> removed)
    {
        var marker = new FileInfo(Path.Combine(Destination, @"Yimu\removed-packs.txt"));
        if (!marker.Exists) return true;
        if (marker.Length == 0 || marker.Length > 256 ||
            (marker.Attributes & FileAttributes.ReparsePoint) != 0) return false;
        string previous = "";
        string text = Encoding.ASCII.GetString(File.ReadAllBytes(marker.FullName));
        if (!text.EndsWith("\n", StringComparison.Ordinal)) return false;
        foreach (string key in text.Substring(0, text.Length - 1).Split('\n'))
        {
            if (String.CompareOrdinal(previous, key) >= 0) return false;
            previous = key;
            if (key == "multi")
                foreach (string file in new[] { "model.bin", "config.json", "sentencepiece.bpe.model",
                                                "shared_vocabulary.json" })
                    removed.Add("Yimu/_internal/models/m2m100/" + file);
            else if (key == "ko" || key == "eslav")
                removed.Add("Yimu/_internal/models/ocr/" + (key == "ko" ? "korean" : "eslav")
                            + "_PP-OCRv5_rec_mobile.onnx");
            else if (key == "daily" || key == "game")
                removed.Add("Yimu/_internal/lexicons/" + key + ".json");
            else if (key.Length == 6 && key.StartsWith("lex_", StringComparison.Ordinal)
                     && key[4] >= 'a' && key[4] <= 'z' && key[5] >= 'a' && key[5] <= 'z')
                removed.Add("Yimu/_internal/lexicons/" + key.Substring(4) + ".json");
            else return false;
        }
        foreach (string path in removed)
            if (archive.GetEntry(path) == null) return false;
        return true;
    }

    private static bool Ready(ZipArchive archive)
    {
        if (!Directory.Exists(Destination)) return false;
        if (Directory.Exists(Path.Combine(Destination, @"Yimu\.yimu-changing-packs")))
            throw new IOException("语言资源正在变更，请稍后重试。若上次操作意外中断，请使用完整搬运包。");
        var removed = new HashSet<string>(StringComparer.Ordinal);
        if (!ReadRemoved(archive, removed)) return false;
        foreach (ZipArchiveEntry entry in archive.Entries)
        {
            var info = new FileInfo(EntryPath(Destination, entry.FullName));
            if (removed.Contains(entry.FullName))
            {
                if (info.Exists) return false;
                continue;
            }
            if (!info.Exists || info.Length != entry.Length ||
                (info.Attributes & FileAttributes.ReparsePoint) != 0) return false;
        }
        using (var stream = File.OpenRead(Path.Combine(Destination, MainFile)))
            return Digest(stream) == Package.ExeHash;
    }

    private static void Prepare(Stream data, ZipArchive archive, bool silent)
    {
        long total = 0;
        foreach (var entry in archive.Entries) total += entry.Length;
        Directory.CreateDirectory(Root);
        if (new DriveInfo(Path.GetPathRoot(Root)).AvailableFreeSpace < total + 16777216)
            throw new IOException("首次启动需要约 " + (Math.Ceiling((total + 16777216) / 1e8) / 10)
                .ToString("F1") + " GB 可用空间。请清理系统盘后重试。");
        string stage = Path.Combine(Root, "preparing-" + Guid.NewGuid().ToString("N"));
        using (var progress = silent ? null : new PreparationWindow())
        {
            if (progress != null) progress.Report(0);
            data.Position = 0;
            if (Digest(data) != Package.ZipHash)
                throw new InvalidDataException("文件校验失败，请重新复制完整的译幕.exe。");
            long written = 0;
            byte[] buffer = new byte[262144];
            try
            {
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    string path = EntryPath(stage, entry.FullName);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (Stream source = entry.Open())
                    using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    {
                        int count;
                        while ((count = source.Read(buffer, 0, buffer.Length)) > 0)
                        {
                            output.Write(buffer, 0, count);
                            written += count;
                            if (progress != null) progress.Report((int)(written * 100 / total));
                        }
                        if (output.Length != entry.Length)
                            throw new InvalidDataException("程序包中的文件不完整。");
                    }
                }
                using (var stream = File.OpenRead(Path.Combine(stage, MainFile)))
                    if (Digest(stream) != Package.ExeHash)
                        throw new InvalidDataException("译幕主程序校验失败。");
                // Keep a damaged or in-use copy intact when rebuilding the cache.
                if (Directory.Exists(Destination))
                    Directory.Move(Destination, Destination + "-old-" + Guid.NewGuid().ToString("N"));
                Directory.Move(stage, Destination);
            }
            finally
            {
                if (Directory.Exists(stage) && Path.GetDirectoryName(Path.GetFullPath(stage)) == Root
                    && (File.GetAttributes(stage) & FileAttributes.ReparsePoint) == 0)
                    Directory.Delete(stage, true);
            }
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool diagnostic = args.Length == 2 && (args[0] == "--self-test" ||
            args[0] == "--probe-devices" || args[0] == "--check-devices" ||
            args[0] == "--check-languages" || args[0] == "--check-page" || args[0] == "--check-groups" || args[0] == "--preflight" || args[0] == "--check-startup" || args[0] == "--check-video" || args[0] == "--check-launch");
        try
        {
            using (Mutex gate = new Mutex(false, @"Local\YimuUnpack-" + VersionId))
            {
                try
                {
                    if (!gate.WaitOne(diagnostic ? 120000 : 0)) return diagnostic ? 2 : 0;
                }
                catch (AbandonedMutexException) { }
                try
                {
                    using (Stream data = Assembly.GetExecutingAssembly().GetManifestResourceStream("Yimu.zip"))
                    using (var archive = new ZipArchive(data, ZipArchiveMode.Read))
                        if (!Ready(archive)) Prepare(data, archive, diagnostic);
                }
                finally { gate.ReleaseMutex(); }
            }
            string exe = Path.Combine(Destination, MainFile);
            var start = new ProcessStartInfo(exe);
            start.WorkingDirectory = Path.GetDirectoryName(exe);
            start.UseShellExecute = false;
            start.EnvironmentVariables["YIMU_BUNDLE"] = Assembly.GetExecutingAssembly().Location;
            if (diagnostic)
            {
                string report = Path.GetFullPath(args[1]);
                if (report.Contains("\"")) return 2;
                start.Arguments = args[0] + " \"" + report + "\"";
                start.CreateNoWindow = true;
            }
            using (var process = Process.Start(start))
            {
                if (!diagnostic) return 0;
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            if (!diagnostic) MessageBox.Show(error.Message, "译幕 · 无法启动",
                MessageBoxButtons.OK, MessageBoxIcon.Warning);
            else Console.Error.WriteLine(error.Message);
            return 1;
        }
    }
}

internal sealed class PreparationWindow : Form
{
    private readonly ProgressBar bar;
    private readonly Label label;
    private int last = -1;

    internal PreparationWindow()
    {
        Text = "译幕";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        ControlBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.White;
        ClientSize = new Size(440, 143);
        label = new Label { Left = 24, Top = 22, Width = 395, Height = 34,
            Font = new Font("Microsoft YaHei UI", 12, FontStyle.Bold) };
        bar = new ProgressBar { Left = 26, Top = 64, Width = 388, Height = 12 };
        Controls.Add(label);
        Controls.Add(bar);
        Controls.Add(new Label { Text = "只需准备一次，完成后会自动打开译幕。", Left = 24,
            Top = 93, Width = 395, Height = 28, ForeColor = Color.FromArgb(90, 90, 90),
            Font = new Font("Microsoft YaHei UI", 9) });
        Show();
    }

    internal void Report(int percent)
    {
        if (percent == last) return;
        last = percent;
        label.Text = "正在准备离线翻译组件    " + percent + "%";
        bar.Value = percent;
        Application.DoEvents();
    }
}
