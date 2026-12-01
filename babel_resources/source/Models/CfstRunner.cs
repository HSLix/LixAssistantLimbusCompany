using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    /// <summary>
    /// 单次 CFST 测速的结果。
    /// </summary>
    public sealed class CfstResult
    {
        public required string Ip { get; init; }
        public double AvgLatencyMs { get; init; }
        public double DownloadMbps { get; init; }
        public double LossRate { get; init; }
    }

    public sealed class CfstProgress
    {
        public int Current { get; init; }
        public int Total { get; init; }
        public double Percent => Total <= 0 ? 0d : Math.Clamp(Current * 100d / Total, 0d, 100d);
        public required string Message { get; init; }
    }

    public interface ICfstRunner
    {
        Task<CfstResult?> RunCloudflareAsync(
            Action<string>? log = null,
            Action<CfstProgress>? progress = null,
            CancellationToken ct = default);
    }

    /// <summary>
    /// 封装对 cfst.exe (CloudflareSpeedTest) 的调用与结果解析。
    /// </summary>
    public sealed class CfstRunner : ICfstRunner
    {
        private static readonly Regex ProgressRegex = new(@"(?<current>\d+)\s*/\s*(?<total>\d+)", RegexOptions.Compiled);
        private readonly string _cfstDir;
        private readonly string _cfstExe;

        /// <summary>
        /// CFST 默认测速地址。CF 段做下载测速时用它（挂在 Cloudflare 上，连得通）；
        /// 改这里即可切换测速 URL。
        /// </summary>
        public string TestUrl { get; set; } = "https://cf.xiu2.xyz/url";

        public CfstRunner(string? cfstDir = null)
        {
            _cfstDir = cfstDir ?? Path.Combine(AppContext.BaseDirectory, "CFST");
            _cfstExe = Path.Combine(_cfstDir, "cfst.exe");
        }

        public string CfstDirectory => _cfstDir;

        internal string? OutputFile { get; init; }

        /// <summary>
        /// 对 Cloudflare 自带 ip.txt 做下载测速，取下载速度最快的 IP。
        /// </summary>
        public Task<CfstResult?> RunCloudflareAsync(
            Action<string>? log = null,
            Action<CfstProgress>? progress = null,
            CancellationToken ct = default)
        {
            // 默认 IP 文件 ip.txt 已随 CFST 提供；默认即下载测速并按下载速度排序。
            string outFile = OutputFile ?? Path.Combine(_cfstDir, "result_cf.csv");
            string args = BuildCloudflareArguments(TestUrl, outFile);
            return RunAsync(args, outFile, log, progress, ct);
        }

        public static string BuildCloudflareArguments(string testUrl, string outFile) =>
            $"-f \"ip.txt\" -url \"{testUrl}\" -t 2 -dn 25 -dt 5 -p 0 -o \"{outFile}\"";

        private async Task<CfstResult?> RunAsync(
            string arguments,
            string outFile,
            Action<string>? log,
            Action<CfstProgress>? progress,
            CancellationToken ct)
        {
            if (!File.Exists(_cfstExe))
                throw new FileNotFoundException($"找不到 cfst.exe：{_cfstExe}");

            // 删除旧结果，避免解析到上次的数据。
            if (File.Exists(outFile))
                File.Delete(outFile);

            var psi = new ProcessStartInfo
            {
                FileName = _cfstExe,
                Arguments = arguments,
                WorkingDirectory = _cfstDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                RedirectStandardInput = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8,
            };

            log?.Invoke($"执行：cfst.exe {arguments}");

            using var proc = new Process { StartInfo = psi };

            proc.Start();
            using CancellationTokenRegistration killOnCancel =
                ProcessTermination.RegisterKillOnCancellation(proc, ct);
            Task stdoutTask = ReadOutputAsync(proc.StandardOutput, log, progress, ct);
            Task stderrTask = ReadOutputAsync(proc.StandardError, log, progress, ct);

            // CFST 测速结束后会直接退出；写入一个换行以防它在某些情况下等待输入。
            try { await proc.StandardInput.WriteLineAsync().ConfigureAwait(false); } catch { /* 忽略 */ }

            await proc.WaitForExitAsync(ct).ConfigureAwait(false);
            await Task.WhenAll(stdoutTask, stderrTask).ConfigureAwait(false);

            if (!File.Exists(outFile))
            {
                log?.Invoke("CFST 未生成结果文件，可能本次测速结果为 0。");
                return null;
            }

            return ParseFirstResult(outFile, log);
        }

        private static async Task ReadOutputAsync(
            TextReader reader,
            Action<string>? log,
            Action<CfstProgress>? progress,
            CancellationToken ct)
        {
            var buffer = new StringBuilder();
            var chars = new char[256];

            while (true)
            {
                int count = await reader.ReadAsync(chars.AsMemory(0, chars.Length), ct).ConfigureAwait(false);
                if (count == 0)
                    break;

                for (int i = 0; i < count; i++)
                {
                    char c = chars[i];
                    if (c is '\r' or '\n')
                    {
                        FlushOutput(buffer, log, progress);
                    }
                    else
                    {
                        buffer.Append(c);
                    }
                }

                if (TryParseProgress(buffer.ToString(), out CfstProgress parsedProgress))
                    progress?.Invoke(parsedProgress);
            }

            FlushOutput(buffer, log, progress);
        }

        private static void FlushOutput(
            StringBuilder buffer,
            Action<string>? log,
            Action<CfstProgress>? progress)
        {
            if (buffer.Length == 0)
                return;

            string message = buffer.ToString().Trim();
            buffer.Clear();

            if (string.IsNullOrWhiteSpace(message))
                return;

            if (TryParseProgress(message, out CfstProgress parsedProgress))
            {
                progress?.Invoke(parsedProgress);
                return;
            }

            log?.Invoke(message);
        }

        public static bool TryParseProgress(string message, out CfstProgress progress)
        {
            progress = null!;
            MatchCollection matches = ProgressRegex.Matches(message);
            Match match = matches.Count > 0 ? matches[^1] : Match.Empty;
            if (!match.Success)
                return false;

            if (!int.TryParse(match.Groups["current"].Value, NumberStyles.None, CultureInfo.InvariantCulture, out int current))
                return false;
            if (!int.TryParse(match.Groups["total"].Value, NumberStyles.None, CultureInfo.InvariantCulture, out int total))
                return false;

            progress = new CfstProgress
            {
                Current = current,
                Total = total,
                Message = message,
            };
            return true;
        }

        /// <summary>
        /// 解析 CFST 的 result.csv，取第一行数据（已由 CFST 排好序的最优 IP）。
        /// 列：IP 地址,已发送,已接收,丢包率,平均延迟,下载速度(MB/s),地区码
        /// </summary>
        private static CfstResult? ParseFirstResult(string csvPath, Action<string>? log)
        {
            using var reader = new StreamReader(csvPath);
            string? header = reader.ReadLine(); // 跳过表头
            string? first = reader.ReadLine();

            if (string.IsNullOrWhiteSpace(first))
            {
                log?.Invoke("结果文件为空，没有可用 IP。");
                return null;
            }

            if (!TryParseResultLine(first, out CfstResult result, log))
                return null;

            return result;
        }

        private static bool TryParseResultLine(string line, out CfstResult result, Action<string>? log)
        {
            result = null!;

            if (string.IsNullOrWhiteSpace(line))
                return false;

            string[] cols = line.Split(',');
            if (cols.Length < 6)
            {
                log?.Invoke($"结果行格式异常：{line}");
                return false;
            }

            result = new CfstResult
            {
                Ip = cols[0].Trim(),
                LossRate = ParseDouble(cols[3]),
                AvgLatencyMs = ParseDouble(cols[4]),
                DownloadMbps = ParseDouble(cols[5]),
            };
            return true;
        }

        private static double ParseDouble(string s) =>
            double.TryParse(s.Trim(), NumberStyles.Any, CultureInfo.InvariantCulture, out double v) ? v : 0d;
    }
}
