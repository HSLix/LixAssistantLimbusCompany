using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    public enum CloudFrontSelectionStage
    {
        Qualification,
        Finals,
    }

    public sealed record CloudFrontSelectionProgress(
        string Domain,
        CloudFrontSelectionStage Stage,
        int Completed,
        int Total);

    public sealed record CloudFrontSelectionResult(
        CloudFrontEndpoint Endpoint,
        IPAddress Ip,
        TimeSpan MedianLatency,
        TimeSpan WorstLatency,
        int SuccessCount);

    public interface ICloudFrontEndpointSelector
    {
        /// <summary>
        /// Selects the best reachable IP for one CloudFront endpoint.
        /// </summary>
        /// <remarks>
        /// The selector invokes <paramref name="log"/> and <c>progress.Report</c>
        /// synchronously under a per-instance serialization lock. Callbacks must
        /// return promptly and must not re-enter this selector.
        /// </remarks>
        Task<CloudFrontSelectionResult?> SelectAsync(
            CloudFrontEndpoint endpoint,
            IReadOnlyList<IPAddress> candidates,
            Action<string>? log = null,
            IProgress<CloudFrontSelectionProgress>? progress = null,
            CancellationToken ct = default);
    }

    public sealed class CloudFrontEndpointSelector : ICloudFrontEndpointSelector
    {
        private readonly ICloudFrontEndpointProbe _probe;
        private readonly SemaphoreSlim _probeGate;
        private readonly int _finalistCount;
        private readonly int _finalAttempts;
        private readonly int _requiredFinalSuccesses;
        private readonly object _callbackSync = new();

        public CloudFrontEndpointSelector(
            ICloudFrontEndpointProbe probe,
            int maxConcurrency = 6,
            int finalistCount = 5,
            int finalAttempts = 3)
        {
            ArgumentNullException.ThrowIfNull(probe);
            if (maxConcurrency <= 0)
                throw new ArgumentOutOfRangeException(nameof(maxConcurrency));
            if (finalistCount <= 0)
                throw new ArgumentOutOfRangeException(nameof(finalistCount));
            if (finalAttempts < 2)
            {
                throw new ArgumentOutOfRangeException(
                    nameof(finalAttempts),
                    "At least two final attempts are required.");
            }

            _probe = probe;
            _probeGate = new SemaphoreSlim(maxConcurrency, maxConcurrency);
            _finalistCount = finalistCount;
            _finalAttempts = finalAttempts;
            _requiredFinalSuccesses = Math.Min(2, finalAttempts);
        }

        /// <inheritdoc />
        public async Task<CloudFrontSelectionResult?> SelectAsync(
            CloudFrontEndpoint endpoint,
            IReadOnlyList<IPAddress> candidates,
            Action<string>? log = null,
            IProgress<CloudFrontSelectionProgress>? progress = null,
            CancellationToken ct = default)
        {
            ArgumentNullException.ThrowIfNull(endpoint);
            ArgumentNullException.ThrowIfNull(candidates);
            ct.ThrowIfCancellationRequested();

            IPAddress[] candidateSnapshot = candidates.ToArray();
            if (candidateSnapshot.Any(candidate => candidate is null))
            {
                throw new ArgumentException(
                    "Candidates cannot contain null addresses.",
                    nameof(candidates));
            }
            candidateSnapshot = StableDistinct(candidateSnapshot);

            if (candidateSnapshot.Length == 0)
            {
                WriteLog(log, $"{endpoint.Domain}: qualification skipped (0 candidates).");
                ct.ThrowIfCancellationRequested();
                return null;
            }

            var qualificationCounter = new ProgressCounter();
            Task<CloudFrontProbeResult>[] qualificationTasks = candidateSnapshot
                .Select(candidate => ProbeAndReportAsync(
                    endpoint,
                    candidate,
                    CloudFrontSelectionStage.Qualification,
                    candidateSnapshot.Length,
                    qualificationCounter,
                    progress,
                    ct))
                .ToArray();
            CloudFrontProbeResult[] qualificationResults =
                await Task.WhenAll(qualificationTasks).ConfigureAwait(false);
            ct.ThrowIfCancellationRequested();

            QualifiedCandidate[] finalists = qualificationResults
                .Select((result, index) => new
                {
                    Ip = candidateSnapshot[index],
                    result.Success,
                    result.Elapsed,
                })
                .Where(item => item.Success)
                .OrderBy(item => item.Elapsed)
                .ThenBy(item => item.Ip.ToString(), StringComparer.Ordinal)
                .Take(_finalistCount)
                .Select(item => new QualifiedCandidate(item.Ip))
                .ToArray();

            WriteLog(
                log,
                $"{endpoint.Domain}: qualification {qualificationResults.Count(result => result.Success)}/{candidateSnapshot.Length} successful.");
            ct.ThrowIfCancellationRequested();

            if (finalists.Length == 0)
            {
                WriteLog(log, $"{endpoint.Domain}: no successful qualification candidates.");
                ct.ThrowIfCancellationRequested();
                return null;
            }

            int finalTotal = checked(finalists.Length * _finalAttempts);
            var finalCounter = new ProgressCounter();
            var finalTasks = new Task<CloudFrontProbeResult>[finalTotal];
            int taskIndex = 0;
            foreach (QualifiedCandidate finalist in finalists)
            {
                for (int attempt = 0; attempt < _finalAttempts; attempt++)
                {
                    finalTasks[taskIndex++] = ProbeAndReportAsync(
                        endpoint,
                        finalist.Ip,
                        CloudFrontSelectionStage.Finals,
                        finalTotal,
                        finalCounter,
                        progress,
                        ct);
                }
            }

            CloudFrontProbeResult[] finalResults =
                await Task.WhenAll(finalTasks).ConfigureAwait(false);
            ct.ThrowIfCancellationRequested();

            var eligible = new List<CloudFrontSelectionResult>(finalists.Length);
            for (int finalistIndex = 0; finalistIndex < finalists.Length; finalistIndex++)
            {
                int resultOffset = finalistIndex * _finalAttempts;
                TimeSpan[] successfulLatencies = finalResults
                    .Skip(resultOffset)
                    .Take(_finalAttempts)
                    .Where(result => result.Success)
                    .Select(result => result.Elapsed)
                    .OrderBy(elapsed => elapsed)
                    .ToArray();

                QualifiedCandidate finalist = finalists[finalistIndex];
                if (successfulLatencies.Length < _requiredFinalSuccesses)
                {
                    WriteLog(
                        log,
                        $"{endpoint.Domain}: rejected {finalist.Ip} ({successfulLatencies.Length}/{_finalAttempts} final probes successful).");
                    ct.ThrowIfCancellationRequested();
                    continue;
                }

                eligible.Add(
                    new CloudFrontSelectionResult(
                        endpoint,
                        finalist.Ip,
                        Median(successfulLatencies),
                        successfulLatencies[^1],
                        successfulLatencies.Length));
            }

            WriteLog(
                log,
                $"{endpoint.Domain}: finals {eligible.Count}/{finalists.Length} candidates eligible.");
            ct.ThrowIfCancellationRequested();

            CloudFrontSelectionResult? selected = eligible
                .OrderBy(result => result.MedianLatency)
                .ThenBy(result => result.WorstLatency)
                .ThenByDescending(result => result.SuccessCount)
                .ThenBy(result => result.Ip.ToString(), StringComparer.Ordinal)
                .FirstOrDefault();

            if (selected is null)
            {
                WriteLog(log, $"{endpoint.Domain}: no eligible finalist was selected.");
                ct.ThrowIfCancellationRequested();
                return null;
            }

            WriteLog(
                log,
                $"{endpoint.Domain}: selected {selected.Ip} (median {selected.MedianLatency.TotalMilliseconds:F2} ms, worst {selected.WorstLatency.TotalMilliseconds:F2} ms, {selected.SuccessCount}/{_finalAttempts} successful).");
            ct.ThrowIfCancellationRequested();
            return selected;
        }

        private async Task<CloudFrontProbeResult> ProbeAndReportAsync(
            CloudFrontEndpoint endpoint,
            IPAddress ip,
            CloudFrontSelectionStage stage,
            int total,
            ProgressCounter counter,
            IProgress<CloudFrontSelectionProgress>? progress,
            CancellationToken ct)
        {
            CloudFrontProbeResult result = await ProbeThroughGateAsync(
                endpoint,
                ip,
                ct).ConfigureAwait(false);

            if (progress is not null)
            {
                lock (_callbackSync)
                {
                    int completed = Interlocked.Increment(ref counter.Value);
                    progress.Report(
                        new CloudFrontSelectionProgress(
                            endpoint.Domain,
                            stage,
                            completed,
                            total));
                }
            }

            return result;
        }

        private async Task<CloudFrontProbeResult> ProbeThroughGateAsync(
            CloudFrontEndpoint endpoint,
            IPAddress ip,
            CancellationToken ct)
        {
            await _probeGate.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                return await _probe.ProbeAsync(endpoint, ip, ct).ConfigureAwait(false);
            }
            finally
            {
                _probeGate.Release();
            }
        }

        private void WriteLog(Action<string>? log, string message)
        {
            if (log is null)
                return;

            lock (_callbackSync)
                log(message);
        }

        internal static TimeSpan Median(IReadOnlyList<TimeSpan> sortedLatencies)
        {
            if (sortedLatencies.Any(elapsed => elapsed < TimeSpan.Zero))
            {
                throw new ArgumentOutOfRangeException(
                    nameof(sortedLatencies),
                    "Elapsed values cannot be negative.");
            }

            int middle = sortedLatencies.Count / 2;
            if ((sortedLatencies.Count & 1) == 1)
                return sortedLatencies[middle];

            long lowerTicks = sortedLatencies[middle - 1].Ticks;
            long upperTicks = sortedLatencies[middle].Ticks;
            return TimeSpan.FromTicks(lowerTicks + ((upperTicks - lowerTicks) / 2));
        }

        private static IPAddress[] StableDistinct(IReadOnlyList<IPAddress> candidates)
        {
            var seen = new HashSet<IPAddress>();
            var unique = new List<IPAddress>(candidates.Count);
            foreach (IPAddress candidate in candidates)
            {
                if (seen.Add(candidate))
                    unique.Add(candidate);
            }

            return unique.ToArray();
        }

        private sealed record QualifiedCandidate(IPAddress Ip);

        private sealed class ProgressCounter
        {
            public int Value;
        }
    }
}
