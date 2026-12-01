using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    /// <summary>
    /// 负责把优选出的 IP 写入系统 hosts 文件。
    /// 以 # START-OF-LLC-BABEL-{Tag} / # END-OF-LLC-BABEL-{Tag} 作为标记块，
    /// 已存在则整块替换，不存在则追加；写入前自动备份。
    /// </summary>
    public sealed partial class HostsWriter : IHostsWriteService
    {
        private static readonly CdnTarget[] ManagedTargets =
        {
            CdnTarget.Cloudflare,
            CdnTarget.CloudFront,
        };

        private readonly string _hostsPath;

        public HostsWriter(string? hostsPath = null)
        {
            _hostsPath = hostsPath ?? DefaultHostsPath();
        }

        public string HostsPath => _hostsPath;

        public string BackupPath => GetBackupPath(_hostsPath);

        public static string DefaultHostsPath()
        {
            string sys = Environment.GetFolderPath(Environment.SpecialFolder.System);
            return Path.Combine(sys, "drivers", "etc", "hosts");
        }

        /// <summary>
        /// 把逐域名 hosts 映射更新进受管标记块。返回备份文件路径。
        /// </summary>
        public async Task<string> UpdateAsync(
            IReadOnlyList<HostMapping> mappings,
            Action<string>? log = null,
            CancellationToken ct = default)
        {
            IReadOnlyList<HostMapping> normalized = NormalizeMappings(mappings);
            ct.ThrowIfCancellationRequested();

            bool hostsExists = File.Exists(_hostsPath);
            if (!hostsExists && normalized.Count == 0)
            {
                log?.Invoke("没有受管 hosts 映射，跳过更新。");
                return string.Empty;
            }

            HostsDocument document = hostsExists
                ? await ReadDocumentAsync(_hostsPath, ct).ConfigureAwait(false)
                : HostsDocument.CreateEmpty();

            if (normalized.Count == 0 && !ContainsManagedBlock(document.Lines))
            {
                log?.Invoke("没有受管 hosts 标记块，跳过更新。");
                return string.Empty;
            }

            foreach (CdnTarget target in ManagedTargets)
            {
                List<HostMapping> targetMappings = normalized
                    .Where(mapping => ReferenceEquals(mapping.Target, target))
                    .ToList();

                RewriteTargetBlock(document.Lines, target, targetMappings, log);
            }

            string tempPath = CreateTempPath();
            try
            {
                ct.ThrowIfCancellationRequested();
                await WriteTempAsync(tempPath, document, ct).ConfigureAwait(false);
                ct.ThrowIfCancellationRequested();

                if (hostsExists)
                {
                    string backup = BackupPath;
                    if (File.Exists(backup))
                        File.Delete(backup);

                    File.Replace(tempPath, _hostsPath, backup, ignoreMetadataErrors: true);
                    log?.Invoke($"hosts 已原子更新：{_hostsPath}");
                    log?.Invoke($"更新前内容已备份到：{backup}");
                    return backup;
                }

                File.Move(tempPath, _hostsPath);
                log?.Invoke($"hosts 不存在，已原子创建：{_hostsPath}");
                return string.Empty;
            }
            finally
            {
                TryDeleteTemp(tempPath);
            }
        }

        /// <summary>
        /// 从上次写入前生成的备份文件还原 hosts。返回备份文件路径。
        /// </summary>
        public async Task<string> RestoreBackupAsync(
            Action<string>? log = null,
            CancellationToken ct = default)
        {
            string backup = BackupPath;
            if (!File.Exists(backup))
                throw new FileNotFoundException($"找不到 hosts 备份文件：{backup}", backup);

            await using FileStream source = new(backup, FileMode.Open, FileAccess.Read, FileShare.Read);
            await using FileStream target = new(_hostsPath, FileMode.Create, FileAccess.Write, FileShare.None);
            await source.CopyToAsync(target, ct).ConfigureAwait(false);

            log?.Invoke($"已从备份还原 hosts：{backup}");
            log?.Invoke($"hosts 已还原：{_hostsPath}");
            return backup;
        }

        internal static IReadOnlyList<HostMapping> NormalizeMappings(
            IReadOnlyList<HostMapping> mappings)
        {
            ArgumentNullException.ThrowIfNull(mappings);

            var desired = new Dictionary<CdnTarget, Dictionary<string, HostMapping>>();
            foreach (HostMapping? mapping in mappings)
            {
                if (mapping is null)
                    throw new ArgumentException("hosts 映射不能为 null。", nameof(mappings));

                HostMapping normalized = NormalizeMapping(mapping);
                if (!desired.TryGetValue(normalized.Target, out Dictionary<string, HostMapping>? byDomain))
                {
                    byDomain = new Dictionary<string, HostMapping>(StringComparer.OrdinalIgnoreCase);
                    desired.Add(normalized.Target, byDomain);
                }

                byDomain[normalized.Domain] = normalized;
            }

            var result = new List<HostMapping>();
            foreach (CdnTarget target in ManagedTargets)
            {
                if (!desired.TryGetValue(target, out Dictionary<string, HostMapping>? byDomain))
                    continue;

                foreach (string domain in target.Domains)
                {
                    if (byDomain.TryGetValue(domain, out HostMapping? mapping))
                        result.Add(mapping);
                }
            }

            return result;
        }

        internal static HostMapping NormalizeMapping(HostMapping mapping)
        {
            ArgumentNullException.ThrowIfNull(mapping);

            CdnTarget target = ResolveManagedTarget(mapping.Target);
            string suppliedDomain = mapping.Domain?.Trim() ?? string.Empty;
            string? canonicalDomain = target.Domains.FirstOrDefault(domain =>
                string.Equals(domain, suppliedDomain, StringComparison.OrdinalIgnoreCase));
            if (canonicalDomain is null)
            {
                throw new ArgumentException(
                    $"域名 {mapping.Domain} 不属于受管分组 {target.Tag}。",
                    nameof(mapping));
            }

            string suppliedIp = mapping.Ip?.Trim() ?? string.Empty;
            if (!IPAddress.TryParse(suppliedIp, out IPAddress? address))
                throw new ArgumentException($"无效的 IP 地址：{mapping.Ip}", nameof(mapping));

            return new HostMapping(target, canonicalDomain, address.ToString());
        }

        internal static CdnTarget ResolveManagedTarget(CdnTarget? target)
        {
            if (target is null)
                throw new ArgumentException("hosts 分组不能为 null。", nameof(target));

            return ResolveManagedTarget(target.Tag);
        }

        internal static CdnTarget ResolveManagedTarget(string? tag)
        {
            foreach (CdnTarget target in ManagedTargets)
            {
                if (string.Equals(target.Tag, tag, StringComparison.OrdinalIgnoreCase))
                    return target;
            }

            throw new ArgumentException($"未知 hosts 分组：{tag}", nameof(tag));
        }

        private static string GetBackupPath(string hostsPath) => hostsPath + ".llcbabel.bak";

        private string CreateTempPath()
        {
            string fullHostsPath = Path.GetFullPath(_hostsPath);
            string directory = Path.GetDirectoryName(fullHostsPath)
                ?? throw new InvalidOperationException("无法定位 hosts 文件目录。");
            string fileName = Path.GetFileName(fullHostsPath);
            return Path.Combine(directory, $".{fileName}.{Guid.NewGuid():N}.tmp");
        }

        private static bool ContainsManagedBlock(IReadOnlyList<HostsLine> lines)
        {
            foreach (HostsLine line in lines)
            {
                foreach (CdnTarget target in ManagedTargets)
                {
                    if (IsMarker(line, target.StartMarker))
                        return true;
                }
            }

            return false;
        }

        private static void RewriteTargetBlock(
            List<HostsLine> lines,
            CdnTarget target,
            IReadOnlyList<HostMapping> mappings,
            Action<string>? log)
        {
            List<string>? newBlock = mappings.Count == 0 ? null : BuildBlock(target, mappings);
            bool inserted = false;

            for (int index = 0; index < lines.Count;)
            {
                if (!IsMarker(lines[index], target.StartMarker))
                {
                    index++;
                    continue;
                }

                int end = FindMarker(lines, index, target.EndMarker);
                int last = end >= index ? end : lines.Count - 1;
                int count = last - index + 1;

                if (newBlock is not null && !inserted)
                {
                    string newLine = FindPreferredNewLine(lines, index, last);
                    string terminal = lines[last].Terminator;
                    List<HostsLine> replacement = CreateBlockLines(newBlock, newLine, terminal);
                    lines.RemoveRange(index, count);
                    lines.InsertRange(index, replacement);
                    index += replacement.Count;
                    inserted = true;
                    log?.Invoke($"已替换受管标记块 {target.StartMarker}");
                    continue;
                }

                lines.RemoveRange(index, count);
                log?.Invoke(end >= index
                    ? $"已移除受管标记块 {target.StartMarker}"
                    : $"标记块 {target.StartMarker} 缺少结束标记，已清理到文件末尾。");
            }

            if (newBlock is null || inserted)
                return;

            AppendBlock(lines, newBlock);
            log?.Invoke($"已追加受管标记块 {target.StartMarker}");
        }

        private static List<string> BuildBlock(
            CdnTarget target,
            IReadOnlyList<HostMapping> mappings)
        {
            var block = new List<string> { target.StartMarker };
            foreach (HostMapping mapping in mappings)
                block.Add($"{mapping.Ip}\t{mapping.Domain}");
            block.Add(target.EndMarker);
            return block;
        }

        private static void AppendBlock(List<HostsLine> lines, IReadOnlyList<string> block)
        {
            string newLine = FindPreferredNewLine(lines, 0, lines.Count - 1);
            if (lines.Count > 0)
            {
                HostsLine last = lines[^1];
                if (last.Terminator.Length == 0)
                    last.Terminator = newLine;

                if (!string.IsNullOrWhiteSpace(last.Content))
                    lines.Add(new HostsLine(string.Empty, newLine));
            }

            foreach (string content in block)
                lines.Add(new HostsLine(content, newLine));
        }

        private static List<HostsLine> CreateBlockLines(
            IReadOnlyList<string> block,
            string newLine,
            string terminal)
        {
            var result = new List<HostsLine>(block.Count);
            for (int i = 0; i < block.Count; i++)
            {
                string terminator = i == block.Count - 1 ? terminal : newLine;
                result.Add(new HostsLine(block[i], terminator));
            }

            return result;
        }

        private static int FindMarker(
            IReadOnlyList<HostsLine> lines,
            int start,
            string marker)
        {
            for (int i = start; i < lines.Count; i++)
            {
                if (IsMarker(lines[i], marker))
                    return i;
            }

            return -1;
        }

        private static bool IsMarker(HostsLine line, string marker) =>
            string.Equals(line.Content.Trim(), marker, StringComparison.Ordinal);

        private static string FindPreferredNewLine(
            IReadOnlyList<HostsLine> lines,
            int start,
            int end)
        {
            int boundedStart = Math.Max(0, start);
            int boundedEnd = Math.Min(end, lines.Count - 1);
            for (int i = boundedStart; i <= boundedEnd; i++)
            {
                if (lines[i].Terminator.Length > 0)
                    return lines[i].Terminator;
            }

            foreach (HostsLine line in lines)
            {
                if (line.Terminator.Length > 0)
                    return line.Terminator;
            }

            return Environment.NewLine;
        }

        private static async Task<HostsDocument> ReadDocumentAsync(
            string path,
            CancellationToken ct, bool strict = false)
        {
            byte[] bytes = await File.ReadAllBytesAsync(path, ct).ConfigureAwait(false);
            (Encoding encoding, int preambleLength) = DetectEncoding(bytes);
            if (strict)
            {
                encoding = Encoding.GetEncoding(encoding.CodePage,
                    EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback);
            }
            string text = encoding.GetString(bytes, preambleLength, bytes.Length - preambleLength);
            byte[] preamble = new byte[preambleLength];
            if (preambleLength > 0)
                Buffer.BlockCopy(bytes, 0, preamble, 0, preambleLength);

            return new HostsDocument(encoding, preamble, ParseLines(text));
        }

        private static async Task WriteTempAsync(
            string tempPath,
            HostsDocument document,
            CancellationToken ct)
        {
            byte[] content = document.Encoding.GetBytes(Render(document.Lines));
            await using var stream = new FileStream(
                tempPath,
                FileMode.CreateNew,
                FileAccess.Write,
                FileShare.None,
                bufferSize: 4096,
                options: FileOptions.Asynchronous | FileOptions.SequentialScan);

            if (document.Preamble.Length > 0)
                await stream.WriteAsync(document.Preamble, ct).ConfigureAwait(false);
            await stream.WriteAsync(content, ct).ConfigureAwait(false);
            await stream.FlushAsync(ct).ConfigureAwait(false);
            stream.Flush(flushToDisk: true);
        }

        private static (Encoding Encoding, int PreambleLength) DetectEncoding(byte[] bytes)
        {
            if (bytes.Length >= 4 &&
                bytes[0] == 0x00 && bytes[1] == 0x00 && bytes[2] == 0xFE && bytes[3] == 0xFF)
            {
                return (new UTF32Encoding(bigEndian: true, byteOrderMark: false), 4);
            }

            if (bytes.Length >= 4 &&
                bytes[0] == 0xFF && bytes[1] == 0xFE && bytes[2] == 0x00 && bytes[3] == 0x00)
            {
                return (new UTF32Encoding(bigEndian: false, byteOrderMark: false), 4);
            }

            if (bytes.Length >= 3 &&
                bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF)
            {
                return (new UTF8Encoding(encoderShouldEmitUTF8Identifier: false), 3);
            }

            if (bytes.Length >= 2 && bytes[0] == 0xFE && bytes[1] == 0xFF)
                return (new UnicodeEncoding(bigEndian: true, byteOrderMark: false), 2);

            if (bytes.Length >= 2 && bytes[0] == 0xFF && bytes[1] == 0xFE)
                return (new UnicodeEncoding(bigEndian: false, byteOrderMark: false), 2);

            return (new UTF8Encoding(encoderShouldEmitUTF8Identifier: false), 0);
        }

        private static List<HostsLine> ParseLines(string text)
        {
            var lines = new List<HostsLine>();
            int lineStart = 0;
            int index = 0;

            while (index < text.Length)
            {
                if (text[index] != '\r' && text[index] != '\n')
                {
                    index++;
                    continue;
                }

                int terminatorLength = text[index] == '\r' &&
                    index + 1 < text.Length &&
                    text[index + 1] == '\n'
                    ? 2
                    : 1;
                lines.Add(new HostsLine(
                    text.Substring(lineStart, index - lineStart),
                    text.Substring(index, terminatorLength)));
                index += terminatorLength;
                lineStart = index;
            }

            if (lineStart < text.Length)
                lines.Add(new HostsLine(text[lineStart..], string.Empty));

            return lines;
        }

        private static string Render(IReadOnlyList<HostsLine> lines)
        {
            var builder = new StringBuilder();
            foreach (HostsLine line in lines)
            {
                builder.Append(line.Content);
                builder.Append(line.Terminator);
            }

            return builder.ToString();
        }

        private static void TryDeleteTemp(string tempPath)
        {
            try
            {
                if (File.Exists(tempPath))
                    File.Delete(tempPath);
            }
            catch
            {
                // Best-effort cleanup; preserve the original write/replace failure.
            }
        }

        private sealed class HostsDocument
        {
            public HostsDocument(Encoding encoding, byte[] preamble, List<HostsLine> lines)
            {
                Encoding = encoding;
                Preamble = preamble;
                Lines = lines;
            }

            public Encoding Encoding { get; }

            public byte[] Preamble { get; }

            public List<HostsLine> Lines { get; }

            public static HostsDocument CreateEmpty() =>
                new(new UTF8Encoding(encoderShouldEmitUTF8Identifier: false), Array.Empty<byte>(), new List<HostsLine>());
        }

        private sealed class HostsLine
        {
            public HostsLine(string content, string terminator)
            {
                Content = content;
                Terminator = terminator;
            }

            public string Content { get; }

            public string Terminator { get; set; }
        }
    }
}
