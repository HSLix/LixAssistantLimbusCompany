using System.Text.RegularExpressions;

namespace LLC_BABEL.Models;

public sealed partial class HostsWriter
{
    /// <summary>仅更新已选中的域名，使用同目录原子替换，并保留上次可用备份直到提交成功。</summary>
    internal async Task<HashSet<string>> UpdateSelectedAsync(
        IReadOnlyList<HostMapping> mappings, Action<string> log, CancellationToken ct)
    {
        ct.ThrowIfCancellationRequested();
        var selected = NormalizeMappings(mappings);
        var changed = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (selected.Count == 0)
            return changed;

        bool exists = File.Exists(HostsPath);
        var document = exists ? await ReadDocumentAsync(HostsPath, ct, strict: true) : HostsDocument.CreateEmpty();
        var lines = document.Lines;
        string original = Render(lines);
        foreach (var group in selected.GroupBy(mapping => mapping.Target))
        {
            var target = group.Key;
            int start = FindMarker(lines, 0, target.StartMarker);
            int end = FindMarker(lines, 0, target.EndMarker);
            if (start == -1 && end == -1)
            {
                AppendBlock(lines, BuildBlock(target, group.ToArray()));
                changed.UnionWith(group.Select(mapping => mapping.Domain));
                continue;
            }

            if (start < 0 || end <= start ||
                FindMarker(lines, start + 1, target.StartMarker) >= 0 ||
                FindMarker(lines, end + 1, target.EndMarker) >= 0 ||
                lines.Skip(start + 1).Take(end - start - 1).Any(line => ManagedTargets.Any(
                    other => IsMarker(line, other.StartMarker) || IsMarker(line, other.EndMarker))))
                throw new InvalidDataException($"Invalid hosts markers for {target.Tag}.");

            string newline = FindPreferredNewLine(lines, start, end);
            foreach (HostMapping mapping in group)
            {
                bool found = false;
                for (int index = end - 1; index > start; index--)
                {
                    HostsLine line = lines[index];
                    int comment = line.Content.IndexOf('#');
                    string body = comment < 0 ? line.Content : line.Content[..comment];
                    var tokens = Regex.Matches(body, @"\S+");
                    var aliases = tokens.Skip(1).ToArray();
                    var matches = aliases.Where(alias => alias.Value.Equals(
                        mapping.Domain, StringComparison.OrdinalIgnoreCase)).ToArray();
                    if (matches.Length == 0)
                        continue;

                    if (!found && aliases.Length == 1)
                    {
                        var ip = tokens[0];
                        if (ip.Value != mapping.Ip)
                        {
                            lines[index] = new HostsLine(
                                line.Content[..ip.Index] + mapping.Ip + line.Content[(ip.Index + ip.Length)..],
                                line.Terminator);
                            changed.Add(mapping.Domain);
                        }
                        found = true;
                        continue;
                    }

                    // 保留同一行中不属于本次优选的域名和原注释。
                    if (aliases.Length == matches.Length)
                    {
                        if (comment < 0)
                        {
                            lines.RemoveAt(index);
                            end--;
                        }
                        else
                            lines[index] = new HostsLine(line.Content[comment..], line.Terminator);
                    }
                    else
                    {
                        string content = line.Content;
                        foreach (Match match in matches.Reverse())
                            content = content.Remove(match.Index, match.Length);
                        lines[index] = new HostsLine(content, line.Terminator);
                    }
                    changed.Add(mapping.Domain);
                }

                if (!found)
                {
                    lines.Insert(end++, new HostsLine($"{mapping.Ip}\t{mapping.Domain}", newline));
                    changed.Add(mapping.Domain);
                }
            }
        }

        if (changed.Count == 0)
            return changed;

        string staged = CreateTempPath();
        string previous = BackupPath + $".{Guid.NewGuid():N}.pending";
        try
        {
            await WriteTempAsync(staged, document, ct);
            if (exists)
            {
                var latest = await ReadDocumentAsync(HostsPath, ct, strict: true);
                if (Render(latest.Lines) != original ||
                    latest.Encoding.CodePage != document.Encoding.CodePage ||
                    !latest.Preamble.SequenceEqual(document.Preamble))
                    throw new IOException("hosts changed during optimization.");
            }

            ct.ThrowIfCancellationRequested();
            if (!exists)
                File.Move(staged, HostsPath);
            else
            {
                File.Replace(staged, HostsPath, previous, ignoreMetadataErrors: true);
                try { File.Move(previous, BackupPath, overwrite: true); }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException)
                {
                    log($"hosts 已更新，旧内容保留在 {previous}：{error.Message}");
                }
            }
        }
        finally
        {
            TryDeleteTemp(staged);
        }

        return changed;
    }
}
