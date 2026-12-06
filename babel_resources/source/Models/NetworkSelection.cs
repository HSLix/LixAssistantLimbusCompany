using System.Diagnostics;
using System.Collections.Concurrent;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;

namespace LLC_BABEL.Models;

/// <summary>并行选择下载与接口地址；只返回验证完成的映射，不写入 hosts。</summary>
internal sealed class NetworkSelection(Action<string, string> log, ICloudFrontEndpointProbe? probe = null,
    ICloudFrontDnsCandidateProvider? candidateProvider = null,
    Func<string, CancellationToken, Task<IPAddress?>>? resolveCurrent = null)
{
    private static readonly TimeSpan SearchLimit = TimeSpan.FromSeconds(60);
    private static readonly string TestUrl = "https://cf.xiu2.xyz/url";
    private readonly object progressLock = new();
    private readonly Dictionary<string, string> progress = new()
    {
        ["下载"] = "准备中", ["游戏 API"] = "准备中", ["公告 API"] = "准备中"
    };
    private readonly ICloudFrontEndpointProbe apiProbe = probe ?? new CloudFrontEndpointProbe(TimeSpan.FromSeconds(4));
    private readonly ICloudFrontDnsCandidateProvider apiCandidates = candidateProvider ?? CloudFrontDnsCandidateProvider.CreateDefault();
    private readonly Func<string, CancellationToken, Task<IPAddress?>> resolveCurrent = resolveCurrent ?? CurrentAsync;
    internal ConcurrentDictionary<string, string> Reasons { get; } = new()
    {
        ["download_cdn"] = "no_usable_address", ["game_api"] = "no_usable_address", ["notice_api"] = "no_usable_address"
    };

    internal async Task<Dictionary<string, HostMapping[]>> RunAsync(CancellationToken ct)
    {
        var gameShared = new TaskCompletionSource<IPAddress?>(TaskCreationOptions.RunContinuationsAsynchronously);
        var noticeShared = new TaskCompletionSource<IPAddress?>(TaskCreationOptions.RunContinuationsAsynchronously);
        Task<HostMapping[]> download = GuardAsync("下载", () => DownloadAsync(ct), null, ct);
        Task<HostMapping[]> game = GuardAsync("游戏 API", () => ApiAsync(CloudFrontEndpoint.Api, gameShared, noticeShared.Task, ct), gameShared, ct);
        Task<HostMapping[]> notice = GuardAsync("公告 API", () => ApiAsync(CloudFrontEndpoint.Notice, noticeShared, gameShared.Task, ct), noticeShared, ct);
        await Task.WhenAll(download, game, notice);
        ct.ThrowIfCancellationRequested();
        var result = new Dictionary<string, HostMapping[]>();
        if (download.Result.Length > 0) result["download_cdn"] = download.Result;
        if (game.Result.Length > 0) result["game_api"] = game.Result;
        if (notice.Result.Length > 0) result["notice_api"] = notice.Result;
        return result;
    }

    private async Task<HostMapping[]> GuardAsync(string name, Func<Task<HostMapping[]>> run,
        TaskCompletionSource<IPAddress?>? shared, CancellationToken ct)
    {
        try { return await run(); }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { throw; }
        catch (Exception error)
        {
            log("warning", $"{name} 优选失败，保留原设置：{error.Message}");
            log("debug", error.ToString());
            SetProgress(name, "优选失败");
            return [];
        }
        finally { shared?.TrySetResult(null); }
    }

    private void SetProgress(string target, string state)
    {
        lock (progressLock)
        {
            progress[target] = state;
            log("progress", string.Join("；", progress.Select(item => $"{item.Key} {item.Value}")));
        }
    }

    private static async Task<IPAddress?> CurrentAsync(string domain, CancellationToken ct)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(5));
        try { return (await Dns.GetHostAddressesAsync(domain, timeout.Token)).FirstOrDefault(ip => ip.AddressFamily == AddressFamily.InterNetwork); }
        catch (Exception ex) when (ex is SocketException or OperationCanceledException && !ct.IsCancellationRequested) { return null; }
    }

    internal async Task<CloudFrontSelectionResult?> VerifyApiAsync(CloudFrontEndpoint endpoint, IPAddress ip, CancellationToken ct)
    {
        var elapsed = new List<TimeSpan>();
        for (int i = 0; i < 3; i++)
        {
            var result = await apiProbe.ProbeAsync(endpoint, ip, ct);
            log("debug", $"{endpoint.Domain} {ip} 探测 {i + 1}/3: {result.Failure}, {result.Elapsed.TotalMilliseconds:F1} ms");
            if (result.Success) elapsed.Add(result.Elapsed);
        }
        if (elapsed.Count < 2) return null;
        elapsed.Sort();
        TimeSpan median = elapsed.Count == 2 ? TimeSpan.FromTicks((elapsed[0].Ticks + elapsed[1].Ticks) / 2) : elapsed[1];
        return new(endpoint, ip, median, elapsed[^1], elapsed.Count);
    }

    internal async Task<HostMapping[]> ApiAsync(CloudFrontEndpoint endpoint, TaskCompletionSource<IPAddress?> publish,
        Task<IPAddress?> shared, CancellationToken ct)
    {
        string name = endpoint == CloudFrontEndpoint.Api ? "游戏 API" : "公告 API";
        IPAddress? current = await resolveCurrent(endpoint.Domain, ct);
        CloudFrontSelectionResult? chosen = null;
        using var search = CancellationTokenSource.CreateLinkedTokenSource(ct);
        search.CancelAfter(SearchLimit);
        try
        {
            SetProgress(name, "搜索中");
            var addresses = await apiCandidates.GetCandidatesAsync(endpoint.Domain, message => log("debug", message), search.Token);
            var tested = new HashSet<IPAddress>();
            bool sharedChecked = false;
            int index = 0;
            while (index < addresses.Count || (!sharedChecked && shared.IsCompletedSuccessfully))
            {
                IPAddress ip;
                if (!sharedChecked && shared.IsCompletedSuccessfully && shared.Result is not null)
                {
                    ip = (await shared)!;
                    sharedChecked = true;
                }
                else if (index < addresses.Count) ip = addresses[index++];
                else break;
                if (!tested.Add(ip)) continue;
                SetProgress(name, $"已测试 {tested.Count}/{addresses.Count}");
                chosen = await VerifyApiAsync(endpoint, ip, search.Token);
                if (chosen is not null)
                {
                    publish.TrySetResult(ip);
                    break;
                }
            }
            if (chosen is null && !sharedChecked)
            {
                publish.TrySetResult(null);
                IPAddress? ip = await shared.WaitAsync(search.Token);
                if (ip is not null && tested.Add(ip))
                    chosen = await VerifyApiAsync(endpoint, ip, search.Token);
            }
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested) { log("info", $"{name} 候选搜索达到 60 秒，停止寻找新候选。"); }
        finally { publish.TrySetResult(null); }
        ct.ThrowIfCancellationRequested();
        SetProgress(name, chosen is null ? "未找到节点" : "已找到节点");
        if (chosen is null) return [];
        Reasons[endpoint == CloudFrontEndpoint.Api ? "game_api" : "notice_api"] = "no_better_address";
        if (current is not null && !current.Equals(chosen.Ip))
        {
            var baseline = await VerifyApiAsync(endpoint, current, ct);
            if (baseline is not null && baseline.MedianLatency <= chosen.MedianLatency)
            {
                log("debug", $"{name} 保留当前 IP {current}: {baseline.MedianLatency.TotalMilliseconds:F1} ms <= {chosen.MedianLatency.TotalMilliseconds:F1} ms");
                return [];
            }
        }
        if (current is not null && current.Equals(chosen.Ip)) return [];
        return [new HostMapping(CdnTarget.CloudFront, endpoint.Domain, chosen.Ip.ToString())];
    }

    private static HttpClient PinnedClient(IPAddress? ip)
    {
        var handler = new SocketsHttpHandler { UseProxy = false, AllowAutoRedirect = true };
        if (ip is not null)
            handler.ConnectCallback = async (context, ct) =>
            {
                var socket = new Socket(ip.AddressFamily, SocketType.Stream, ProtocolType.Tcp);
                try { await socket.ConnectAsync(ip, context.DnsEndPoint.Port, ct); return new NetworkStream(socket, ownsSocket: true); }
                catch { socket.Dispose(); throw; }
            };
        return new HttpClient(handler) { Timeout = Timeout.InfiniteTimeSpan };
    }

    private static async Task<bool> ServiceAvailableAsync(CancellationToken ct)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(8));
        try
        {
            using var client = PinnedClient(null);
            using var response = await client.GetAsync(TestUrl, HttpCompletionOption.ResponseHeadersRead, timeout.Token);
            return response.IsSuccessStatusCode;
        }
        catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException && !ct.IsCancellationRequested) { return false; }
    }

    private static async Task<double?> SpeedAsync(IPAddress ip, CancellationToken ct)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(5));
        long bytes = 0;
        var watch = Stopwatch.StartNew();
        try
        {
            using var client = PinnedClient(ip);
            using var response = await client.GetAsync(TestUrl, HttpCompletionOption.ResponseHeadersRead, timeout.Token);
            if (!response.IsSuccessStatusCode) return null;
            await using var stream = await response.Content.ReadAsStreamAsync(timeout.Token);
            var buffer = new byte[65536];
            while (true)
            {
                int count = await stream.ReadAsync(buffer, timeout.Token);
                if (count == 0) break;
                bytes += count;
            }
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested) { }
        catch (Exception ex) when (ex is HttpRequestException or IOException) { return null; }
        ct.ThrowIfCancellationRequested();
        return bytes > 0 && watch.Elapsed.TotalSeconds > 0 ? bytes / 1048576d / watch.Elapsed.TotalSeconds : null;
    }

    private static async Task<double?> TcpAsync(IPAddress ip, CancellationToken ct)
    {
        double total = 0;
        for (int attempt = 0; attempt < 2; attempt++)
        {
            using var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeout.CancelAfter(TimeSpan.FromSeconds(1));
            var watch = Stopwatch.StartNew();
            try { await socket.ConnectAsync(ip, 443, timeout.Token); total += watch.Elapsed.TotalMilliseconds; }
            catch (Exception ex) when (ex is SocketException or OperationCanceledException && !ct.IsCancellationRequested) { return null; }
        }
        return total / 2;
    }

    private static async Task<bool> CheckDomainAsync(string domain, IPAddress ip, CancellationToken ct)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(4));
        try
        {
            using var client = PinnedClient(ip);
            using var response = await client.GetAsync($"https://{domain}/", HttpCompletionOption.ResponseHeadersRead, timeout.Token);
            return true;
        }
        catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException && !ct.IsCancellationRequested) { return false; }
    }

    private static List<IPAddress> Pool(CancellationToken ct)
    {
        var numbers = new List<uint>();
        var seen = new HashSet<uint>();
        foreach (string line in File.ReadLines(Path.Combine(AppContext.BaseDirectory, "CFST", "ip.txt")))
        {
            string[] parts = line.Trim().Split('/');
            if (parts.Length != 2 || !IPAddress.TryParse(parts[0], out var ip) || ip.AddressFamily != AddressFamily.InterNetwork ||
                !int.TryParse(parts[1], out int bits) || bits < 8 || bits > 32) continue;
            byte[] b = ip.GetAddressBytes();
            uint n = ((uint)b[0] << 24) | ((uint)b[1] << 16) | ((uint)b[2] << 8) | b[3];
            uint mask = bits == 0 ? 0 : uint.MaxValue << (32 - bits);
            uint first = n & mask, last = first | ~mask;
            for (uint value = first; ; value++)
            {
                if ((value & 4095) == 0) ct.ThrowIfCancellationRequested();
                if (seen.Add(value)) numbers.Add(value);
                if (value == last) break;
            }
        }
        var random = Random.Shared;
        for (int i = numbers.Count - 1; i > 0; i--)
        {
            if ((i & 4095) == 0) ct.ThrowIfCancellationRequested();
            int j = random.Next(i + 1); (numbers[i], numbers[j]) = (numbers[j], numbers[i]);
        }
        var addresses = new List<IPAddress>(numbers.Count);
        foreach (uint value in numbers)
        {
            if ((addresses.Count & 4095) == 0) ct.ThrowIfCancellationRequested();
            addresses.Add(new IPAddress(new byte[] { (byte)(value >> 24), (byte)(value >> 16), (byte)(value >> 8), (byte)value }));
        }
        return addresses;
    }

    private sealed record DownloadCandidate(IPAddress Ip, double Latency, double Speed, HashSet<string> Domains);

    private async Task<HostMapping[]> DownloadAsync(CancellationToken ct)
    {
        if (!await ServiceAvailableAsync(ct))
        {
            log("warning", "下载测速服务不可用或无法连接，跳过下载节点优选，保留当前下载设置。");
            SetProgress("下载", "测速服务不可用");
            return [];
        }
        var current = new Dictionary<string, IPAddress?>();
        foreach (string domain in CdnTarget.Cloudflare.Domains) current[domain] = await resolveCurrent(domain, ct);
        var best = new Dictionary<string, DownloadCandidate>();
        int failures = 0, completed = 0;
        using var search = CancellationTokenSource.CreateLinkedTokenSource(ct);
        search.CancelAfter(SearchLimit);
        try
        {
            SetProgress("下载", "搜索中");
            var all = Pool(search.Token);
            var initial = current.Values.Where(ip => ip is not null).Cast<IPAddress>().Distinct().ToArray();
            int total = all.Count + initial.Count(ip => !all.Contains(ip));
            var seen = initial.ToHashSet();
            IEnumerable<IPAddress[]> batches = (initial.Length > 0 ? new[] { initial } : Array.Empty<IPAddress[]>())
                .Concat(all.Where(ip => seen.Add(ip)).Chunk(200));
            foreach (var batch in batches)
            {
                using var batchCancellation = CancellationTokenSource.CreateLinkedTokenSource(search.Token);
                var tasks = batch.Select(async ip => (Ip: ip, Latency: await TcpAsync(ip, batchCancellation.Token))).ToArray();
                var pending = tasks.ToList();
                try
                {
                  while (pending.Count > 0)
                  {
                    var finished = await Task.WhenAny(pending);
                    pending.Remove(finished);
                    var item = await finished;
                    completed++;
                    SetProgress("下载", $"已测试 {completed}/{total}");
                    if (item.Latency is null) continue;
                    double? speed = await SpeedAsync(item.Ip, search.Token);
                    log("debug", $"下载候选 {item.Ip}: {item.Latency:F1} ms, {(speed is null ? "测速失败" : $"{speed:F2} MB/s")}");
                    if (speed is null)
                    {
                        if (++failures >= 3)
                        {
                            failures = 0;
                            if (!await ServiceAvailableAsync(search.Token))
                            {
                                log("warning", "下载测速服务不可用或无法连接，跳过下载节点优选，保留当前下载设置。");
                                SetProgress("下载", "测速服务不可用");
                                return [];
                            }
                        }
                        continue;
                    }
                    failures = 0;
                    var domains = new HashSet<string>();
                    foreach (string domain in CdnTarget.Cloudflare.Domains)
                        if (await CheckDomainAsync(domain, item.Ip, search.Token)) domains.Add(domain);
                    if (domains.Count == 0) continue;
                    var candidate = new DownloadCandidate(item.Ip, item.Latency!.Value, speed.Value, domains);
                    foreach (string domain in domains)
                        if (!best.TryGetValue(domain, out var previous) || candidate.Speed > previous.Speed)
                            best[domain] = candidate;
                    if (candidate.Latency <= 200 && candidate.Speed >= 3 && domains.Count == CdnTarget.Cloudflare.Domains.Count)
                    {
                        log("info", "已找到可用下载节点，提前停止搜索。");
                        goto Finished;
                    }
                  }
                }
                finally
                {
                    batchCancellation.Cancel();
                    try { await Task.WhenAll(tasks); }
                    catch (OperationCanceledException) when (batchCancellation.IsCancellationRequested) { }
                }
            }
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested) { log("info", "下载节点候选搜索达到 60 秒，停止寻找新候选。"); }
        Finished:
        ct.ThrowIfCancellationRequested();
        SetProgress("下载", best.Count == 0 ? "未找到节点" : "搜索完成");
        if (best.Count == 0) return [];
        Reasons["download_cdn"] = "no_better_address";
        var selected = new List<HostMapping>();
        foreach (var (domain, ip) in current)
        {
            if (!best.TryGetValue(domain, out var candidate) || (ip is not null && ip.Equals(candidate.Ip))) continue;
            if (ip is not null && await CheckDomainAsync(domain, ip, ct))
            {
                double? currentSpeed = await SpeedAsync(ip, ct);
                double? currentLatency = await TcpAsync(ip, ct);
                log("debug", $"{domain} 当前 {ip}: {currentLatency:F1} ms, {currentSpeed:F2} MB/s；候选 {candidate.Ip}: {candidate.Latency:F1} ms, {candidate.Speed:F2} MB/s");
                if (!PreferDownload(currentSpeed, currentLatency, candidate.Speed, candidate.Latency)) continue;
            }
            selected.Add(new HostMapping(CdnTarget.Cloudflare, domain, candidate.Ip.ToString()));
        }
        return selected.ToArray();
    }

    internal static bool PreferDownload(double? currentSpeed, double? currentLatency, double candidateSpeed, double candidateLatency) =>
        currentSpeed is not null ? candidateSpeed > currentSpeed : currentLatency is null || candidateLatency < currentLatency;
}
