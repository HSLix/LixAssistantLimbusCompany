using System.Net;
using System.Net.Sockets;
using System.Text.Json;
using LLC_BABEL.Models;

if (args.Length != 2 || args[0] is not ("--optimize" or "--self-test") ||
    !Directory.Exists(args[1]))
{
    Console.Error.WriteLine("Usage: LALC.BabelHelper --optimize|--self-test <existing work directory>");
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
string outputFile = Path.Combine(work, $"babel-{Guid.NewGuid():N}.csv");
var candidates = new Dictionary<string, HostMapping[]>();
try
{
    try
    {
        var runner = new CfstRunner { OutputFile = outputFile };
        var cf = await runner.RunCloudflareAsync(ct: ct);
        if (IPAddress.TryParse(cf?.Ip, out var address) && address.AddressFamily == AddressFamily.InterNetwork)
            candidates["download_cdn"] = CdnTarget.Cloudflare.Domains
                .Select(domain => new HostMapping(CdnTarget.Cloudflare, domain, address.ToString())).ToArray();
    }
    catch (Exception error) when (error is IOException or System.ComponentModel.Win32Exception)
    {
        Console.Error.WriteLine($"Cloudflare: {error.Message}");
    }

    try
    {
        var cloudFront = await CloudFrontOptimizationService.CreateDefault().OptimizeAsync(ct: ct);
        foreach (var (key, endpoint) in new[]
        {
            ("game_api", CloudFrontEndpoint.Api), ("notice_api", CloudFrontEndpoint.Notice)
        })
        {
            if (cloudFront.Results.TryGetValue(endpoint.Domain, out var selected))
                candidates[key] = [new HostMapping(CdnTarget.CloudFront, endpoint.Domain, selected.Ip.ToString())];
        }
    }
    catch (Exception error) when (error is IOException or HttpRequestException or SocketException)
    {
        Console.Error.WriteLine($"CloudFront: {error.Message}");
    }

    ct.ThrowIfCancellationRequested();
    HashSet<string> changed = candidates.Count == 0 ? [] :
        await new HostsWriter().UpdateSelectedAsync(
            candidates.Values.SelectMany(mappings => mappings).ToArray(), Console.Error.WriteLine, ct);
    var targets = new Dictionary<string, object>();
    foreach (string key in new[] { "download_cdn", "game_api", "notice_api" })
    {
        if (!candidates.TryGetValue(key, out var mappings))
            targets[key] = new { status = "preserved", reason = "no_usable_address" };
        else
            targets[key] = new { status = mappings.Any(mapping => changed.Contains(mapping.Domain))
                ? "updated" : "unchanged" };
    }
    WriteResult(candidates.Count switch { 0 => "failed", 3 => "applied", _ => "partially_applied" },
        candidates.Count == 0 ? "no_usable_address" : null, targets);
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
finally
{
    try { File.Delete(outputFile); }
    catch (IOException error) { Console.Error.WriteLine(error.Message); }
    catch (UnauthorizedAccessException error) { Console.Error.WriteLine(error.Message); }
}

static void WriteResult(string status, string? reason, Dictionary<string, object> targets) =>
    Console.WriteLine(JsonSerializer.Serialize(new { status, reason, targets }));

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
