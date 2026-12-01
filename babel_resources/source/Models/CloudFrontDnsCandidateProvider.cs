using System;
using System.Collections.Generic;
using System.Net;
using System.Net.Sockets;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    public interface ICloudFrontDnsSource
    {
        string Name { get; }

        Task<IReadOnlyList<IPAddress>> ResolveIpv4Async(
            string domain,
            CancellationToken ct = default);
    }

    public interface ICloudFrontDnsCandidateProvider
    {
        Task<IReadOnlyList<IPAddress>> GetCandidatesAsync(
            string domain,
            Action<string>? log = null,
            CancellationToken ct = default);
    }

    public sealed class CloudFrontDnsCandidateProvider : ICloudFrontDnsCandidateProvider
    {
        private static readonly TimeSpan DefaultSourceTimeout = TimeSpan.FromSeconds(3);

        private readonly IReadOnlyList<ICloudFrontDnsSource> _sources;
        private readonly TimeSpan _sourceTimeout;
        private readonly int _maxCandidates;

        public CloudFrontDnsCandidateProvider(
            IReadOnlyList<ICloudFrontDnsSource> sources,
            TimeSpan? sourceTimeout = null,
            int maxCandidates = 24)
        {
            ArgumentNullException.ThrowIfNull(sources);

            _sourceTimeout = sourceTimeout ?? DefaultSourceTimeout;
            if (_sourceTimeout <= TimeSpan.Zero)
                throw new ArgumentOutOfRangeException(nameof(sourceTimeout));
            if (maxCandidates <= 0)
                throw new ArgumentOutOfRangeException(nameof(maxCandidates));

            _sources = new List<ICloudFrontDnsSource>(sources);
            _maxCandidates = maxCandidates;
        }

        public static CloudFrontDnsCandidateProvider CreateDefault() => new(
            new ICloudFrontDnsSource[]
            {
                new SystemDnsSource(),
                new DohJsonDnsSource(
                    "阿里 DoH",
                    new Uri("https://dns.alidns.com/resolve")),
                new DohJsonDnsSource(
                    "DNSPod DoH",
                    new Uri("https://doh.pub/dns-query")),
            });

        public async Task<IReadOnlyList<IPAddress>> GetCandidatesAsync(
            string domain,
            Action<string>? log = null,
            CancellationToken ct = default)
        {
            if (string.IsNullOrWhiteSpace(domain))
                throw new ArgumentException("域名不能为空。", nameof(domain));

            ct.ThrowIfCancellationRequested();

            var sourceTasks = new Task<SourceResolution>[_sources.Count];
            for (int i = 0; i < _sources.Count; i++)
            {
                sourceTasks[i] = ResolveSourceAsync(
                    _sources[i],
                    domain,
                    ct);
            }

            SourceResolution[] sourceResults =
                await Task.WhenAll(sourceTasks).ConfigureAwait(false);
            ct.ThrowIfCancellationRequested();

            foreach (SourceResolution result in sourceResults)
            {
                ct.ThrowIfCancellationRequested();
                if (result.Failure is not null)
                {
                    log?.Invoke(
                        $"DNS 来源 {result.Source.Name} 失败：{result.Failure.Message}");
                    ct.ThrowIfCancellationRequested();
                }

                log?.Invoke(
                    $"DNS 来源 {result.Source.Name} 返回 {result.Addresses.Count} 个 IPv4");
                ct.ThrowIfCancellationRequested();
            }

            var publicSourceResults = new IReadOnlyList<IPAddress>[sourceResults.Length];
            for (int sourceIndex = 0; sourceIndex < sourceResults.Length; sourceIndex++)
            {
                ct.ThrowIfCancellationRequested();
                var publicAddresses = new List<IPAddress>();
                foreach (IPAddress address in sourceResults[sourceIndex].Addresses)
                {
                    ct.ThrowIfCancellationRequested();
                    if (IsPublicIpv4(address))
                        publicAddresses.Add(address);
                }

                publicSourceResults[sourceIndex] = publicAddresses;
            }

            var candidates = new List<IPAddress>(
                Math.Min(_maxCandidates, sourceResults.Length * 4));
            var seen = new HashSet<IPAddress>();
            var sourceIndexes = new int[publicSourceResults.Length];

            while (candidates.Count < _maxCandidates)
            {
                ct.ThrowIfCancellationRequested();
                bool addedThisRound = false;
                for (int sourceIndex = 0;
                    sourceIndex < publicSourceResults.Length;
                    sourceIndex++)
                {
                    ct.ThrowIfCancellationRequested();
                    IReadOnlyList<IPAddress> result = publicSourceResults[sourceIndex];
                    while (sourceIndexes[sourceIndex] < result.Count)
                    {
                        ct.ThrowIfCancellationRequested();
                        IPAddress address = result[sourceIndexes[sourceIndex]++];
                        if (!seen.Add(address))
                            continue;

                        candidates.Add(address);
                        addedThisRound = true;
                        break;
                    }

                    if (candidates.Count == _maxCandidates)
                        break;
                }

                if (!addedThisRound)
                    break;
            }

            ct.ThrowIfCancellationRequested();
            log?.Invoke($"DNS 聚合完成：{candidates.Count} 个唯一公网 IPv4");
            ct.ThrowIfCancellationRequested();
            return candidates;
        }

        internal static bool IsPublicIpv4(IPAddress address)
        {
            if (address.AddressFamily != AddressFamily.InterNetwork)
                return false;

            byte[] bytes = address.GetAddressBytes();
            byte first = bytes[0];
            byte second = bytes[1];
            byte third = bytes[2];

            if (first == 0 || first == 10 || first == 127)
                return false;
            if (first == 100 && second >= 64 && second <= 127)
                return false;
            if (first == 169 && second == 254)
                return false;
            if (first == 172 && second >= 16 && second <= 31)
                return false;
            if (first == 192 && second == 168)
                return false;
            if (first == 192 && second == 0 && third == 0)
                return false;
            if (first == 192 && second == 0 && third == 2)
                return false;
            if (first == 192 && second == 88 && third == 99)
                return false;
            if (first == 198 && (second == 18 || second == 19))
                return false;
            if (first == 198 && second == 51 && third == 100)
                return false;
            if (first == 203 && second == 0 && third == 113)
                return false;
            if (first >= 224)
                return false;

            return true;
        }

        internal static Task ObserveFault(Task task)
        {
            ArgumentNullException.ThrowIfNull(task);
            return task.ContinueWith(
                static completed =>
                {
                    _ = completed.Exception;
                },
                CancellationToken.None,
                TaskContinuationOptions.OnlyOnFaulted |
                    TaskContinuationOptions.ExecuteSynchronously,
                TaskScheduler.Default);
        }

        private async Task<SourceResolution> ResolveSourceAsync(
            ICloudFrontDnsSource source,
            string domain,
            CancellationToken callerToken)
        {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(callerToken);
            timeout.CancelAfter(_sourceTimeout);
            Task<IReadOnlyList<IPAddress>>? sourceTask = null;
            bool completedThroughWait = false;

            try
            {
                sourceTask = source.ResolveIpv4Async(domain, timeout.Token);
                IReadOnlyList<IPAddress> result =
                    await sourceTask.WaitAsync(timeout.Token).ConfigureAwait(false)
                    ?? Array.Empty<IPAddress>();
                completedThroughWait = true;
                callerToken.ThrowIfCancellationRequested();
                return new SourceResolution(source, result, Failure: null);
            }
            catch (OperationCanceledException) when (callerToken.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception ex)
            {
                callerToken.ThrowIfCancellationRequested();
                return new SourceResolution(
                    source,
                    Array.Empty<IPAddress>(),
                    ex);
            }
            finally
            {
                if (sourceTask is not null && !completedThroughWait)
                    _ = ObserveFault(sourceTask);
            }
        }

        private sealed record SourceResolution(
            ICloudFrontDnsSource Source,
            IReadOnlyList<IPAddress> Addresses,
            Exception? Failure);
    }
}
