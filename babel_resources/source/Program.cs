using System.Net;
using System.Net.Sockets;
using System.Text.Json;
using LLC_BABEL.Models;

if (args.Length != 2 || args[0] is not ("--optimize" or "--dry-run" or "--self-test") ||
    !Directory.Exists(args[1]))
{
    Console.Error.WriteLine("Usage: LALC.BabelHelper --optimize|--dry-run|--self-test <existing work directory>");
    return 2;
}

string work = Path.GetFullPath(args[1]);
if (args[0] == "--self-test")
{
    await SelfTest.RunAsync(work);
    return 0;
}

if (!OperatingSystem.IsWindows())
{
    WriteResult("failed", "unsupported_platform", []);
    return 0;
}

using var cancellation = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) =>
{
    e.Cancel = true;
    cancellation.Cancel();
};
if (Console.IsInputRedirected)
    _ = Task.Run(() => MonitorParentAsync(cancellation));

CancellationToken ct = cancellation.Token;
var candidates = new Dictionary<string, HostMapping[]>();
try
{
    var selection = new NetworkSelection(WriteEvent);
    candidates = await selection.RunAsync(ct);

    ct.ThrowIfCancellationRequested();
    if (args[0] == "--dry-run")
    {
        var preview = new Dictionary<string, object>();
        foreach (string key in new[] { "download_cdn", "game_api", "notice_api" })
            preview[key] = candidates.TryGetValue(key, out var mappings)
                ? (object)new { status = "would_update", addresses = mappings.Select(mapping => new { mapping.Domain, mapping.Ip }).ToArray() }
                : new { status = "preserved", reason = selection.Reasons[key] };
        WriteResult("dry_run", null, preview);
        return 0;
    }
    HashSet<string> changed = candidates.Count == 0 ? [] :
        await new HostsWriter().UpdateSelectedAsync(
            candidates.Values.SelectMany(mappings => mappings).ToArray(), Console.Error.WriteLine, ct);
    int downloadsChanged = CdnTarget.Cloudflare.Domains.Count(domain => changed.Contains(domain));
    WriteEvent("download_summary", $"更新 {downloadsChanged} 个、保留 {CdnTarget.Cloudflare.Domains.Count - downloadsChanged} 个");
    var targets = new Dictionary<string, object>();
    foreach (string key in new[] { "download_cdn", "game_api", "notice_api" })
    {
        if (!candidates.TryGetValue(key, out var mappings))
            targets[key] = new { status = "preserved", reason = selection.Reasons[key] };
        else
            targets[key] = new { status = mappings.Any(mapping => changed.Contains(mapping.Domain))
                ? "updated" : "unchanged" };
    }
    bool noBetter = selection.Reasons.Values.Any(reason => reason is "no_better_address" or "current_usable");
    WriteResult(candidates.Count switch { 0 when noBetter => "unchanged", 0 => "failed", 3 => "applied", _ => "partially_applied" },
        candidates.Count == 0 && !noBetter ? "no_usable_address" : null, targets);
    return 0;
}
catch (OperationCanceledException) when (ct.IsCancellationRequested)
{
    return 3;
}
catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException or System.Text.DecoderFallbackException)
{
    Console.Error.WriteLine(error.Message);
    WriteResult("failed", "hosts_write_failed", []);
    return 0;
}

static void WriteResult(string status, string? reason, Dictionary<string, object> targets) =>
    Console.WriteLine(JsonSerializer.Serialize(new { status, reason, targets }));

static void WriteEvent(string type, string message) =>
    Console.Error.WriteLine("LALC_EVENT " + JsonSerializer.Serialize(new { type, message }));

static async Task MonitorParentAsync(CancellationTokenSource cancellation)
{
    // 关闭管道或发送 cancel 都会在写入提交前取消操作。
    try
    {
        if (await Console.In.ReadLineAsync() is null or "cancel")
            await cancellation.CancelAsync();
    }
    catch (ObjectDisposedException) { }
}

sealed class InlineProgress<T>(Action<T> report) : IProgress<T>
{
    public void Report(T value) => report(value);
}
